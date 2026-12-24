"""Exercise the dry run locally with a dummy client, fake PE and no network."""
from contextlib import chdir, redirect_stderr, redirect_stdout
from io import BytesIO, StringIO
import os
import json
from pathlib import Path
import subprocess
from hashlib import sha256
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from misc import release_windows as release, test_release_windows as fixtures
from misc import verify_bundled_distribution as verifier
from src.portal_distribution import CLIENT_FILE, encode_client, read_client

KEY = "SDVX_PORTAL_DISTRIBUTABLE_VALUE"
VALUE = "offline-only-test-client-配布"
REPO = Path(__file__).resolve().parents[1]


class DryRunTests(unittest.TestCase):
    def test_manual_main_only_and_never_publish(self):
        for event, ref in (("workflow_dispatch", "refs/heads/other"),
                           ("push", "refs/tags/" + fixtures.VERSION),
                           ("push", "refs/heads/main"),
                           ("pull_request", "refs/pull/1/merge")):
            for mode in ("Dry Run", "正式リリース"):
                with self.subTest(event=event, ref=ref, mode=mode), self.assertRaises(release.ReleaseError):
                    release.plan_for(event, ref, {"inputs": {"mode": mode}},
                                     fixtures.COMMIT, fixtures.VERSION)
        plan = release.plan_for("workflow_dispatch", "refs/heads/main",
                                {"inputs": {"mode": "Dry Run"}}, fixtures.COMMIT, fixtures.VERSION)
        self.assertFalse(plan.publishing)
        with self.assertRaises(release.ReleaseError):
            release.publish(plan, None, None, "0" * 64, "", None, None)

    def test_dispatch_choice_and_default(self):
        for inputs, mode in (({"mode": "通常ビルド"}, "verify"),
                             ({"mode": "Dry Run"}, "dry-run"),
                             ({"mode": "正式リリース"}, "manual"), ({}, "verify")):
            plan = release.plan_for("workflow_dispatch", "refs/heads/main", {"inputs": inputs},
                                    fixtures.COMMIT, fixtures.VERSION)
            self.assertEqual(plan.mode, mode)
        plan = release.plan_for("workflow_dispatch", "refs/heads/feature", {},
                                fixtures.COMMIT, fixtures.VERSION)
        self.assertEqual(plan.mode, "verify")

    def test_invalid_or_legacy_inputs_fail_closed(self):
        cases = [{"mode": value} for value in ("", "dry run", "正式リリース ", "manual", "true",
                                              "unknown", True, False, None, [], {})]
        cases += [{"publish": False}, {"dry_run": False}, {"publish": True, "dry_run": True},
                  {"mode": "正式リリース", "publish": False},
                  {"mode": "Dry Run", "dry_run": True}, None, [], "正式リリース"]
        for value in cases:
            with self.subTest(input=value), self.assertRaises(release.ReleaseError):
                release.plan_for("workflow_dispatch", "refs/heads/main", {"inputs": value},
                                 fixtures.COMMIT, fixtures.VERSION)
        for key in ("PUBLISH_REQUESTED", "DRY_RUN_REQUESTED"):
            for value in ("false", "true", ""):
                with patch.dict(os.environ, {key: value}):
                    with self.assertRaisesRegex(release.ReleaseError, "legacy boolean"):
                        release.environment_plan()

    def test_workflow_guards(self):
        wf = (REPO / ".github/workflows/bundled-calibration.yml").read_text(encoding="utf-8")
        self.assertIn("type: choice", wf)
        self.assertIn("default: '通常ビルド'", wf)
        self.assertIn("- '通常ビルド'\n          - 'Dry Run'\n          - '正式リリース'", wf)
        self.assertNotIn("inputs.publish", wf)
        self.assertNotIn("inputs.dry_run", wf)
        stage = wf.split("id: portal", 1)[1].split("- name: Require", 1)[0]
        self.assertIn("success() &&", stage)
        self.assertIn("github.ref == 'refs/heads/main'", stage)
        self.assertIn("inputs.mode == 'Dry Run' && steps.plan.outputs.mode == 'dry-run'", stage)
        self.assertIn("inputs.mode == '正式リリース' && steps.plan.outputs.mode == 'manual'", stage)
        self.assertIn("github.event_name == 'push' && github.ref_type == 'tag' && steps.plan.outputs.mode == 'tag'", stage)
        self.assertIn("misc.release_windows dry-run", stage)
        self.assertIn("& $python -B -m misc.release_windows dry-run", stage)
        prep = wf.split("Prepare isolated dry-run dependencies without Portal value", 1)[1].split("id: portal", 1)[0]
        self.assertIn("uv sync --locked", prep)
        self.assertNotIn("secrets." + KEY, prep)
        self.assertIn("contents: read", wf.split("jobs:", 1)[0])
        self.assertIn("secrets." + KEY, stage)
        self.assertEqual(wf.count("secrets." + KEY), 1)
        upload = wf.split("- uses: actions/upload-artifact@", 1)[1].split("with:", 1)[0]
        self.assertIn("success() && inputs.mode != 'Dry Run'", upload)
        self.assertIn("steps.package.outcome == 'success'", upload)
        self.assertIn("steps.plan.outputs.mode == 'verify'", upload)
        self.assertIn("steps.plan.outputs.mode == 'manual'", upload)
        self.assertIn("steps.plan.outputs.mode == 'tag'", upload)
        package = wf.split("- name: Package and verify the Windows distribution", 1)[1].split("id: artifact", 1)[0]
        self.assertIn("success() && inputs.mode != 'Dry Run'", package)
        self.assertIn("steps.plan.outputs.mode == 'verify'", package)
        self.assertIn("steps.plan.outputs.mode == 'manual'", package)
        self.assertIn("steps.plan.outputs.mode == 'tag'", package)
        publish = wf.split("publish-windows:", 1)[1]
        self.assertIn("success() &&", publish)
        self.assertIn("github.event_name == 'workflow_dispatch' && inputs.mode == '正式リリース'", publish)
        self.assertIn("needs.windows-regular-package.outputs.mode == 'manual'", publish)
        self.assertIn("needs.windows-regular-package.outputs.mode == 'tag'", publish)
        self.assertIn("contents: write", publish)
        self.assertIn("group: sdvx-helper-windows-release", publish)

    def exercise(self, failure=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work, runner = root / "git", root / "runner"
            work.mkdir()
            (work / "version.txt").write_text(fixtures.VERSION, encoding="utf-8")
            notes = fixtures.write_notes(work)
            commit = fixtures.commit_git(fixtures.init_git(work))
            event, output = root / "event.json", root / "out"
            event.write_text(json.dumps({"inputs": {"mode": "Dry Run"}}), encoding="utf-8")
            self.path = root / release.ARCHIVE
            fixtures.PublicationTests.make_zip(self, missing=f"{release.ROOT}/{CLIENT_FILE}")
            with ZipFile(self.path) as z:
                z.extractall(runner / "regular-package")
            app = runner / "regular-package" / release.ROOT
            saved_run = subprocess.run
            seen = []
            temporary_hashes = []

            def fake_compress(cmd, **kwargs):
                self.assertNotIn(KEY, os.environ)
                if cmd[0] != "pwsh":
                    return saved_run(cmd, **kwargs)
                env = kwargs["env"]
                self.assertNotIn(KEY, env)
                self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
                self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
                src = Path(env["SDVX_TEST_APP"])
                self.assertEqual(read_client(src), VALUE)
                if failure == "wrong":
                    (src / CLIENT_FILE).write_bytes(encode_client("other-dummy-client"))
                if failure == "plaintext":
                    (src / "stray.txt").write_bytes(VALUE.encode("utf-16le"))
                if failure == "nested-plaintext":
                    nested = BytesIO()
                    with ZipFile(nested, "w") as inner:
                        inner.writestr("stray.txt", VALUE.encode("utf-8"))
                    (src / "nested.zip").write_bytes(nested.getvalue())
                if failure == "private-file":
                    (src / "config.json").write_text("{}", encoding="utf-8")
                with ZipFile(env["SDVX_TEST_ZIP"], "w") as z:
                    for path in src.rglob("*"):
                        if path.is_file():
                            z.write(path, path.relative_to(src.parent).as_posix())
                temporary_hashes.append(sha256(Path(env["SDVX_TEST_ZIP"]).read_bytes()).hexdigest())
                print(VALUE, file=sys.stderr)  # Python stderr must be suppressed too.

            def fake_exe(path, unrelated=False):
                self.assertNotIn(KEY, os.environ)
                self.assertTrue(path.is_relative_to(runner))
                self.assertFalse(path.is_relative_to(app.parent))
                if failure == "smoke":
                    raise RuntimeError(VALUE)
                print(encode_client(VALUE), temporary_hashes[-1], file=sys.stderr)
                seen.append(unrelated)

            env = dict(os.environ, GITHUB_EVENT_NAME="workflow_dispatch",
                       GITHUB_REF="refs/heads/main", GITHUB_SHA=commit,
                       GITHUB_EVENT_PATH=str(event), GITHUB_OUTPUT=str(output),
                       RUNNER_TEMP=str(runner), EXPECTED_NOTES_DIGEST=release.sha256(notes.read_bytes()).hexdigest())
            env.pop(KEY, None)
            stream = StringIO()
            with (chdir(work), patch.dict(os.environ, env, clear=True),
                  patch.object(release, "GitHub", side_effect=AssertionError("no GitHub")),
                  patch.object(subprocess, "run", side_effect=fake_compress),
                  patch.object(verifier, "check_update_copy") as copy,
                  patch.object(verifier, "smoke", side_effect=fake_exe),
                  redirect_stdout(stream), redirect_stderr(stream)):
                with patch.object(sys, "argv", ["release_windows", "plan"]):
                    release.main()
                plan_out = output.read_text()
                self.assertIn("mode=dry-run", plan_out)
                for command in ("verify", "publish"):
                    with patch.object(sys, "argv", ["release_windows", command]):
                        with self.assertRaises(release.ReleaseError):
                            release.main()
                self.assertEqual(output.read_text(), plan_out)
                if failure != "missing":
                    os.environ[KEY] = VALUE + (" " if failure == "invalid" else "")
                with patch.object(sys, "argv", ["release_windows", "dry-run"]):
                    if failure:
                        with self.assertRaises(release.ReleaseError) as error:
                            release.main()
                        self.assertNotIn(VALUE, str(error.exception))
                        self.assertNotIn("dry run PASS", stream.getvalue())
                    else:
                        release.main()
                        self.assertIn("dry run PASS", stream.getvalue())
                        self.assertEqual(seen, [False, True])
                        copy.assert_called_once()
                self.assertEqual(output.read_text(), plan_out)
            self.assertNotIn(VALUE, stream.getvalue())
            self.assertNotIn(sha256(VALUE.encode()).hexdigest(), stream.getvalue())
            for digest in temporary_hashes:
                self.assertNotIn(digest, stream.getvalue())
                self.assertNotIn(digest, output.read_text())
            self.assertNotIn(encode_client(VALUE)[16:].decode(), stream.getvalue())
            self.assertEqual(list(runner.iterdir()), [app.parent])
            self.assertFalse((app / CLIENT_FILE).exists())
            self.assertFalse((app.parent / release.ARCHIVE).exists())

    def test_success(self):
        self.exercise()

    def test_bad_secret(self):
        for mode in ("missing", "invalid"):
            with self.subTest(mode=mode):
                self.exercise(mode)

    def test_bad_zip(self):
        for mode in ("wrong", "plaintext", "nested-plaintext", "private-file"):
            with self.subTest(mode=mode):
                self.exercise(mode)

    def test_smoke_failure_is_private_and_cleans_up(self):
        self.exercise("smoke")
