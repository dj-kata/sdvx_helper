"""The production release gates, using only temporary ZIPs and a mock API."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import os
import struct
import sys
import warnings
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile, BadZipFile

from misc.release_windows import (
    ARCHIVE, GitHub, Plan, ReleaseError, check_remote, check_updater,
    package_digest, plan_for, publish, verify_package, version_text,
)
from src.play_calibration_resource import SOURCE_PROFILE_PATH
from src.portal_distribution import CLIENT_FILE, encode_client, read_client
from misc.stage_portal_distribution import stage

COMMIT = "a" * 40
MAIN = "b" * 40
TAG_OBJECT = "c" * 40
VERSION = "v.2.3.0"


def tag_event(**changes):
    return {"ref": f"refs/tags/{VERSION}", "created": True, "deleted": False,
            "forced": False, "after": COMMIT, **changes}


class FakeAPI:
    """Stateful stand-in: no network, real policy functions decide writes."""
    def __init__(self, ref=None):
        self.ref = ref
        self.repo = "dj-kata/sdvx_helper"
        self.releases_list = [{"id": 1, "tag_name": "v.2.2.0", "draft": False,
                               "prerelease": False, "assets": []}]
        self.status = "ahead"
        self.writes = []
        self.fail_upload = False
        self.bad_digest = False
        self.move_on_upload = False
        self.newer_on_upload = False

    def tag(self, _tag):
        return self.ref

    def releases(self):
        return iter(self.releases_list)

    def get(self, path):
        if path == "/git/ref/heads/main":
            return {"object": {"sha": MAIN}}
        if path == f"/compare/{COMMIT}...{MAIN}":
            return {"status": self.status}
        if path == "/releases/2":
            return self.releases_list[1]
        if path == "/releases/latest":
            return self.releases_list[1] if not self.releases_list[1]["draft"] else self.releases_list[0]
        raise AssertionError(path)

    def request(self, method, path, *, payload=None, archive=None):
        self.writes.append((method, path))
        if path == "/git/refs":
            assert self.ref is None
            assert payload == {"ref": f"refs/tags/{VERSION}", "sha": COMMIT}
            self.ref = (COMMIT, COMMIT)
            return {}
        if path == "/releases":
            assert payload["draft"] and not payload["prerelease"]
            assert payload["target_commitish"] == COMMIT
            assert payload["make_latest"] == "false"
            draft = {"id": 2, "assets": [], **payload}
            self.releases_list.append(draft)
            return draft
        if path == f"/releases/2/assets?name={ARCHIVE}":
            if self.fail_upload:
                raise ReleaseError("mock upload failure")
            assert archive.name == ARCHIVE
            self.releases_list[1]["assets"] = [
                {"name": archive.name, "state": "uploaded", "size": archive.stat().st_size,
                 "digest": "sha256:" + ("0" * 64 if self.bad_digest else sha256(archive.read_bytes()).hexdigest()),
                 "browser_download_url": f"https://github.com/{self.repo}/releases/download/{VERSION}/{ARCHIVE}"}]
            if self.move_on_upload:
                self.ref = (MAIN, MAIN)
            if self.newer_on_upload:
                self.releases_list.append({"id": 3, "tag_name": "v.2.4.0", "draft": False, "prerelease": False})
            return self.releases_list[1]["assets"][0]
        if path == "/releases/2" and method == "PATCH":
            assert payload == {"draft": False, "make_latest": "true"}
            self.releases_list[1].update(payload)
            return self.releases_list[1]
        raise AssertionError((method, path))


class ReleasePlanTests(unittest.TestCase):
    def test_formal_version(self):
        for suffix in (b"", b"\n", b"\r\n"):
            self.assertEqual(version_text(VERSION.encode() + suffix), VERSION)
        for bad in (b"", b"v.2.3.0\n\n", b"v.2.3.0\r", b"v.2.3.0rc1",
                    b"v.2.3.0 ", b"v.02.3.0", b"2.3.0", b"v.2.3.0\nignored"):
            with self.subTest(bad=bad), self.assertRaises(ReleaseError):
                version_text(bad)

    def test_both_routes_and_verify_only(self):
        manual = plan_for("workflow_dispatch", "refs/heads/main", {}, True, COMMIT, VERSION)
        tag = plan_for("push", f"refs/tags/{VERSION}", tag_event(), False, COMMIT, VERSION)
        self.assertEqual((tag.commit, tag.version), (manual.commit, manual.version))
        self.assertEqual((tag.mode, manual.mode), ("tag", "manual"))
        for event, ref in (("pull_request", "refs/pull/1/merge"),
                           ("push", "refs/heads/main"), ("push", "refs/heads/feature"),
                           ("workflow_dispatch", "refs/heads/main")):
            self.assertFalse(plan_for(event, ref, {}, False, COMMIT, VERSION).publishing)

    def test_reject_invalid_event(self):
        for event in (tag_event(created=False), tag_event(deleted=True), tag_event(forced=True),
                      tag_event(ref="refs/tags/wrong"), tag_event(after="0" * 40)):
            with self.subTest(event=event), self.assertRaises(ReleaseError):
                plan_for("push", f"refs/tags/{VERSION}", event, False, COMMIT, VERSION)
        for ref in ("refs/tags/v.2.3.0rc1", "refs/tags/v.2.1.0", "refs/tags/v.nope"):
            with self.subTest(ref=ref), self.assertRaises(ReleaseError):
                plan_for("push", ref, tag_event(ref=ref), False, COMMIT, VERSION)
        with self.assertRaises(ReleaseError):
            plan_for("workflow_dispatch", "refs/heads/feature", {}, True, COMMIT, VERSION)

    def test_actual_lightweight_and_annotated_tag_peeling(self):
        # All Git refs are created in this disposable local repository only.
        with TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()

            git("init", "-q")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "--allow-empty", "-qm", "local")
            commit = git("rev-parse", "HEAD")
            git("tag", "light")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "tag.gpgsign=false", "tag", "-a", "annotated", "-m", "local")
            api = GitHub("test/repo", "fake-token")
            for label in ("light", "annotated"):
                raw = git("rev-parse", label)
                kind = git("cat-file", "-t", raw)
                mapping = {f"/git/ref/tags/{label}": {"object": {"sha": raw, "type": kind}},
                           f"/git/tags/{raw}": {"object": {"sha": commit, "type": "commit"}}}
                with patch.object(api, "get", side_effect=lambda path, **_: mapping[path]):
                    self.assertEqual(api.tag(label), (raw, commit))
            # Main-membership is checked against captured SHAs by the REST compare contract.
            self.assertEqual(git("merge-base", "HEAD", "annotated"), commit)

    def test_verify_only_cli_uses_committed_version_and_never_needs_token(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            version = work / "version.txt"
            version.write_bytes(VERSION.encode() + b"\n")
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()
            git("init", "-q")
            git("add", "version.txt")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "-qm", "local")
            commit = git("rev-parse", "HEAD")
            event_path = work / "event.json"
            event_path.write_text(json.dumps({}), encoding="utf-8")
            output = work / "outputs"
            env = dict(os.environ, PYTHONPATH=str(root), GITHUB_EVENT_PATH=str(event_path),
                       GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                       GITHUB_SHA=commit, GITHUB_OUTPUT=str(output),
                       PUBLISH_REQUESTED="false")
            env.pop("GH_TOKEN", None)
            def run():
                return subprocess.run([sys.executable, "-B", "-m", "misc.release_windows", "plan"],
                                      cwd=work, env=env, capture_output=True, text=True)
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("mode=verify", output.read_text())
            self.assertIn(f"commit={commit}", output.read_text())
            self.assertIn(f"version={VERSION}", output.read_text())
            output.unlink()
            version.write_bytes(b"v.2.3.1\n")
            self.assertNotEqual(run().returncode, 0)
            self.assertFalse(output.exists())

    def test_release_list_paginates(self):
        api = GitHub("test/repo", "test-token")
        with patch.object(api, "get", side_effect=[[{"id": i} for i in range(100)], [{"id": 100}]]):
            self.assertEqual(len(list(api.releases())), 101)


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / ARCHIVE
        self.make_zip()
        self.digest = package_digest(self.path, VERSION)
        self.manual = Plan("manual", COMMIT, VERSION)
        self.tag = Plan("tag", COMMIT, VERSION, COMMIT)

    def make_zip(self, *, version=VERSION, missing=None, extra=None):
        header = bytearray(70)
        header[:2] = b"MZ"
        struct.pack_into("<I", header, 60, 64)
        header[64:] = b"PE\0\0\x64\x86"
        library = BytesIO()
        with ZipFile(library, "w") as z:
            z.writestr("module.py", "pass")
        entries = {"sdvx_helper/sdvx_helper.exe": header,
                   "sdvx_helper/version.txt": version.encode(),
                   f"sdvx_helper/{CLIENT_FILE}": encode_client("release-test-client-value"),
                   "sdvx_helper/lib/library.zip": library.getvalue(),
                   "sdvx_helper/play-score-calibration.json": SOURCE_PROFILE_PATH.read_bytes()}
        if missing:
            del entries[missing]
        if extra:
            entries.update(extra)
        with ZipFile(self.path, "w") as z:
            for name, data in entries.items():
                z.writestr(name, data)

    def test_bad_portal_package_stops_both_routes_before_writes(self):
        nested = BytesIO()
        with ZipFile(nested, "w") as z:
            z.writestr("a.pyc", b"release-test-client-value", compress_type=8)
        member = f"sdvx_helper/{CLIENT_FILE}"
        nested_duplicate = BytesIO()
        with ZipFile(nested_duplicate, "w") as z:
            z.writestr(member, encode_client("release-test-client-value"))
        for change in ({"missing": member}, {"extra": {member: b"invalid"}},
                       {"extra": {"sdvx_helper/lib/library.zip": nested.getvalue()}},
                       {"extra": {"sdvx_helper/lib/library.zip": nested_duplicate.getvalue()}},
                       {"extra": {"sdvx_helper/portal_secret.txt": b"unused"}},
                       {"extra": {"sdvx_helper/lib/PORTAL-CLIENT.DAT": b"duplicate"}},
                       {"extra": {"sdvx_helper/lib/test.bin": b"x" * (1024 * 1024 - 8) + b"release-test-client-value"}},
                       {"extra": {"sdvx_helper/lib/file.dll": "release-test-client-value".encode("utf-16-le")}}):
            self.make_zip(**change)
            digest = package_digest(self.path, VERSION)
            for plan, ref in ((self.manual, None), (self.tag, (COMMIT, COMMIT))):
                api = FakeAPI(ref)
                with self.subTest(mode=plan.mode, case=list(change)), self.assertRaises((ValueError, AssertionError)):
                    publish(plan, api, self.path, digest, COMMIT if ref else "")
                self.assertEqual(api.writes, [])
        self.make_zip()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)  # intentionally duplicate test entry
            with ZipFile(self.path, "a") as archive:
                archive.writestr(member, encode_client("release-test-client-value"))
        digest = package_digest(self.path, VERSION)
        for plan, ref in ((self.manual, None), (self.tag, (COMMIT, COMMIT))):
            api = FakeAPI(ref)
            with self.assertRaises(ValueError):
                publish(plan, api, self.path, digest, COMMIT if ref else "")
            self.assertEqual(api.writes, [])

    def test_verification_only_requires_no_portal_resource(self):
        with self.assertRaises(ValueError):
            self.assertEqual(verify_package(self.path, VERSION), package_digest(self.path, VERSION))
        self.make_zip(missing=f"sdvx_helper/{CLIENT_FILE}")
        self.assertEqual(verify_package(self.path, VERSION), package_digest(self.path, VERSION))

    def test_staged_formal_zip_cli_modes_and_mock_publish(self):
        # Local throwaway Git and synthetic packaging only. Exercise the same
        # CLI invoked by the workflow, including its manual publish input.
        root = Path(__file__).resolve().parents[1]
        work = Path(self.tmp.name) / "local-repo"
        work.mkdir()
        (work / "version.txt").write_bytes(VERSION.encode() + b"\n")
        def git(*args):
            return subprocess.check_output(["git", "-C", str(work), *args], text=True).strip()
        git("init", "-q")
        git("add", "version.txt")
        git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-qm", "local")
        commit = git("rev-parse", "HEAD")
        output = work / "outputs"
        event_path = work / "event.json"
        client_value = "synthetic-staged-formal-client-fixture"
        self.make_zip(missing=f"sdvx_helper/{CLIENT_FILE}")
        without = self.path.read_bytes()
        stage_root = work / "regular-package"
        with ZipFile(self.path) as archive:
            archive.extractall(stage_root)
        app = stage_root / "sdvx_helper"
        with patch.dict(os.environ, {"SDVX_PORTAL_DISTRIBUTABLE_VALUE": client_value}):
            stage(app)
        self.assertEqual(read_client(app), client_value)
        with ZipFile(self.path, "w") as archive:
            for file in app.rglob("*"):
                if file.is_file():
                    archive.write(file, file.relative_to(stage_root).as_posix())
        with_client = self.path.read_bytes()
        tag_ref = f"refs/tags/{VERSION}"
        cases = [
            ("pull_request", "refs/pull/1/merge", False, {}, False),
            ("push", "refs/heads/main", False, {}, False),
            ("workflow_dispatch", "refs/heads/main", False, {}, False),
            ("workflow_dispatch", "refs/heads/main", True, {}, True),
            ("push", tag_ref, False, tag_event(after=commit), True),
        ]
        for event, ref, requested, payload, publishing in cases:
            for has_client, data in ((False, without), (True, with_client)):
                with self.subTest(event=event, requested=requested, has_client=has_client):
                    self.path.write_bytes(data)
                    output.unlink(missing_ok=True)
                    event_path.write_text(json.dumps(payload), encoding="utf-8")
                    env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1",
                               GITHUB_EVENT_PATH=str(event_path), GITHUB_EVENT_NAME=event,
                               GITHUB_REF=ref, GITHUB_SHA=commit, GITHUB_OUTPUT=str(output),
                               PUBLISH_REQUESTED=str(requested).lower())
                    for key in ("GH_TOKEN", "SDVX_PORTAL_DISTRIBUTABLE_VALUE", "maya2_key"):
                        env.pop(key, None)
                    result = subprocess.run(
                        [sys.executable, "-B", "-m", "misc.release_windows", "verify",
                         "--archive", str(self.path)], cwd=work, env=env,
                        capture_output=True, text=True, encoding="utf-8")
                    self.assertNotIn(client_value, result.stdout + result.stderr)
                    if has_client == publishing:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertIn("digest=" + sha256(data).hexdigest(), output.read_text())
                        self.assertIn("Current updater: asset selection", result.stdout)
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertFalse(output.exists())
        self.path.write_bytes(with_client)
        digest = package_digest(self.path, VERSION)
        for plan, ref in ((self.manual, None), (self.tag, (COMMIT, COMMIT))):
            api = FakeAPI(ref)
            publish(plan, api, self.path, digest, COMMIT if ref else "")
            self.assertEqual(api.releases_list[1]["assets"][0]["digest"], "sha256:" + digest)
            self.assertEqual(self.path.read_bytes(), with_client)

    def test_workflow_input_is_forwarded_to_verification_and_secret_only_to_staging(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/bundled-calibration.yml").read_text(encoding="utf-8")
        staging = workflow.split("- name: Stage the distributable Portal client value for formal releases only", 1)[1].split("- name: Package and verify", 1)[0]
        package = workflow.split("- name: Package and verify the Windows distribution", 1)[1].split("- uses: actions/upload-artifact", 1)[0]
        self.assertIn("steps.plan.outputs.mode == 'tag'", staging)
        self.assertIn("steps.plan.outputs.mode == 'manual'", staging)
        self.assertIn("github.ref == 'refs/heads/main'", staging)
        self.assertIn("PUBLISH_REQUESTED: ${{ inputs.publish || false }}", package)
        self.assertIn("misc.release_windows verify", package)
        self.assertEqual(workflow.count("secrets.SDVX_PORTAL_DISTRIBUTABLE_VALUE"), 1)
        self.assertIn("secrets.SDVX_PORTAL_DISTRIBUTABLE_VALUE", staging)

    def test_identical_inner_zip_for_two_release_routes(self):
        for plan, ref in ((self.manual, None), (self.tag, (COMMIT, COMMIT)),
                          (replace(self.tag, event_after=TAG_OBJECT), (TAG_OBJECT, COMMIT))):
            with self.subTest(mode=plan.mode, ref=ref):
                api = FakeAPI(ref)
                tag_object = check_remote(plan, api)
                self.assertEqual(api.writes, [])
                publish(plan, api, self.path, self.digest, tag_object)
                self.assertEqual(api.writes[-1], ("PATCH", "/releases/2"))
                self.assertEqual(len(api.writes), 4 if plan.mode == "manual" else 3)
                self.assertEqual(api.releases_list[1]["assets"][0]["digest"], "sha256:" + self.digest)
                # Re-run may never modify the same release.
                count = len(api.writes)
                with self.assertRaises(ReleaseError):
                    publish(plan, api, self.path, self.digest, tag_object)
                self.assertEqual(len(api.writes), count)

    def test_verify_only_has_no_mutations(self):
        api = FakeAPI()
        with self.assertRaises(ReleaseError):
            publish(Plan("verify", COMMIT, VERSION), api, self.path, self.digest, "")
        self.assertEqual(api.writes, [])

    def test_remote_rejections_before_any_write(self):
        cases = []
        api = FakeAPI(); api.status = "diverged"; cases.append((self.manual, api, ""))
        cases.append((self.manual, FakeAPI((COMMIT, COMMIT)), ""))
        cases.append((self.tag, FakeAPI(None), COMMIT))
        cases.append((self.tag, FakeAPI((MAIN, MAIN)), COMMIT))
        cases.append((self.tag, FakeAPI((TAG_OBJECT, COMMIT)), COMMIT))
        for tag, draft in ((VERSION, True), (VERSION, False), ("v.2.4.0", False), ("2.3.0", False)):
            api = FakeAPI()
            api.releases_list.append({"id": 3, "tag_name": tag, "draft": draft, "prerelease": False})
            cases.append((self.manual, api, ""))
        for plan, api, obj in cases:
            with self.subTest(mode=plan.mode, releases=api.releases_list), self.assertRaises(ReleaseError):
                publish(plan, api, self.path, self.digest, obj)
            self.assertEqual(api.writes, [])

    def test_package_rejections_before_any_write(self):
        cases = [
            {"version": "v.2.3.1"}, {"version": VERSION + "\n\n"},
            {"missing": "sdvx_helper/sdvx_helper.exe"},
            {"missing": "sdvx_helper/lib/library.zip"},
            {"extra": {"sdvx_helper.zip": b"outer"}},
            {"extra": {"sdvx_helper/sdvx_helper.zip": b"double"}},
        ]
        for kwargs in cases:
            with self.subTest(kwargs=kwargs):
                self.make_zip(**kwargs)
                api = FakeAPI()
                with self.assertRaises(ReleaseError):
                    publish(self.manual, api, self.path, self.digest, "")
                self.assertEqual(api.writes, [])
        self.path.write_bytes(b"corrupt")
        api = FakeAPI()
        with self.assertRaises(BadZipFile):
            publish(self.manual, api, self.path, self.digest, "")
        self.assertEqual(api.writes, [])
        self.make_zip(extra={"sdvx_helper/lib/other.dll": b"different"})
        with self.assertRaises(ReleaseError):
            publish(self.manual, api, self.path, self.digest, "")
        self.assertEqual(api.writes, [])

    def test_failures_after_draft_never_publish_or_replace(self):
        for failure in ("fail_upload", "bad_digest", "move_on_upload", "newer_on_upload"):
            api = FakeAPI()
            setattr(api, failure, True)
            with self.subTest(failure=failure), self.assertRaises(ReleaseError):
                publish(self.manual, api, self.path, self.digest, "")
            self.assertTrue(api.releases_list[1]["draft"])
            self.assertFalse(any(verb == "PATCH" for verb, _ in api.writes))
            self.assertFalse(api.releases_list[0]["draft"])

    def test_existing_updater_accepts_verified_filename_and_version(self):
        check_updater(self.path, VERSION, self.digest)
        self.assertEqual(verify_package(self.path, VERSION, publishing=True), self.digest)

    def test_corrupt_crc_private_data_and_missing_archive_fail_verification(self):
        self.make_zip(extra={"sdvx_helper/lib/data.bin": b"CRC_TEST_DATA"})
        damaged = self.path.read_bytes().replace(b"CRC_TEST_DATA", b"CRC_BAD__DATA")
        self.path.write_bytes(damaged)
        with self.assertRaises((BadZipFile, AssertionError)):
            verify_package(self.path, VERSION, publishing=True)
        self.make_zip(extra={"sdvx_helper/config.json": b"{}"})
        with self.assertRaises(AssertionError):
            verify_package(self.path, VERSION, publishing=True)
        self.path.unlink()
        with self.assertRaises(ReleaseError):
            verify_package(self.path, VERSION, publishing=True)

    def test_upload_transport_uses_exact_inner_bytes_and_fixed_release_id(self):
        api = GitHub("test/repo", "test-token")
        def mock_request(req, **_):
            self.assertEqual(req.full_url, "https://uploads.github.com/repos/test/repo/releases/123/assets?name=sdvx_helper.zip")
            self.assertEqual(req.method, "POST")
            self.assertEqual(req.get_header("Content-type"), "application/zip")
            self.assertEqual(int(req.get_header("Content-length")), self.path.stat().st_size)
            self.assertEqual(req.data.read(), self.path.read_bytes())
            return BytesIO(b'{"state":"uploaded"}')
        with patch("misc.release_windows.urlopen", side_effect=mock_request):
            self.assertEqual(api.request("POST", "/releases/123/assets?name=sdvx_helper.zip", archive=self.path),
                             {"state": "uploaded"})


if __name__ == "__main__":
    unittest.main()
