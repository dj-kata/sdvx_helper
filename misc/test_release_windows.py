"""The production release gates, using only temporary ZIPs and a mock API."""
from contextlib import chdir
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
    MAX_NOTES_BYTES, committed_notes, package_digest, plan_for, publish,
    validate_notes, verify_package, version_text,
)
from src.play_calibration_resource import SOURCE_PROFILE_PATH
from src.portal_distribution import CLIENT_FILE, encode_client, read_client
from misc.stage_portal_distribution import stage

COMMIT = "a" * 40
MAIN = "b" * 40
TAG_OBJECT = "c" * 40
VERSION = "v.2.3.0"
NOTES = '# 更新内容\n\n- "引用" と `$value`、${{ example }}\n- [マニュアル](https://example.invalid/)\n'.encode("utf-8")


def write_notes(work, data=NOTES, version=VERSION):
    path = Path(work) / "release-notes" / (version + ".md")
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return path


def init_git(work):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(work), *args], text=True).strip()
    git("init", "-q")
    git("config", "core.autocrlf", "false")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.invalid")
    git("config", "commit.gpgsign", "false")
    return git


def commit_git(git):
    git("add", ".")
    git("commit", "-qm", "synthetic release")
    return git("rev-parse", "HEAD")


def tag_event(**changes):
    return {"ref": f"refs/tags/{VERSION}", "created": True, "deleted": False,
            "forced": False, "after": COMMIT, **changes}


class FakeAPI:
    """Stateful stand-in: no network, real policy functions decide writes."""
    def __init__(self, ref=None, commit=COMMIT):
        self.ref = ref
        self.commit = commit
        self.repo = "dj-kata/sdvx_helper"
        self.releases_list = [{"id": 1, "tag_name": "v.2.2.0", "draft": False,
                               "prerelease": False, "assets": []}]
        self.status = "ahead"
        self.writes = []
        self.fail_upload = False
        self.bad_digest = False
        self.move_on_upload = False
        self.newer_on_upload = False
        self.change_body_on_create = False
        self.change_body_on_upload = False
        self.draft_url = f"https://github.com/{self.repo}/releases/download/untagged-1e8bbb3a908c3bf49693/{ARCHIVE}"
        self.public_url = f"https://github.com/{self.repo}/releases/download/{VERSION}/{ARCHIVE}"
        self.upload_changes = {}
        self.draft_asset_changes = {}
        self.published_asset_changes = {}
        self.latest_asset_changes = {}
        self.draft_extra_asset = False
        self.initial_extra_asset = False
        self.public_extra_asset = False
        self.latest_missing_asset = False
        self.bad_draft_release = {}
        self.bad_published_release = {}

    def tag(self, _tag):
        return self.ref

    def releases(self):
        return iter(self.releases_list)

    def get(self, path):
        if path == "/git/ref/heads/main":
            return {"object": {"sha": MAIN}}
        if path == f"/compare/{self.commit}...{MAIN}":
            return {"status": self.status}
        if path == "/releases/2":
            result = self.releases_list[1]
            if result["draft"] and result["assets"]:
                assets = [dict(asset, **self.draft_asset_changes) for asset in result["assets"]]
                if self.draft_extra_asset:
                    assets.append(dict(assets[0], id=999))
                return dict(result, assets=assets, **self.bad_draft_release)
            if not result["draft"]:
                assets = [dict(asset, **self.published_asset_changes) for asset in result["assets"]]
                if self.public_extra_asset:
                    assets.append(dict(assets[0], id=999))
                return dict(result, assets=assets, **self.bad_published_release)
            if self.initial_extra_asset:
                return dict(result, assets=[{"id": 999}])
            return result
        if path == "/releases/latest":
            if self.releases_list[1]["draft"]:
                return self.releases_list[0]
            result = self.releases_list[1]
            return dict(result, assets=[] if self.latest_missing_asset else
                        [dict(asset, **self.latest_asset_changes) for asset in result["assets"]])
        raise AssertionError(path)

    def request(self, method, path, *, payload=None, archive=None):
        self.writes.append((method, path))
        if path == "/git/refs":
            assert self.ref is None
            assert payload == {"ref": f"refs/tags/{VERSION}", "sha": self.commit}
            self.ref = (self.commit, self.commit)
            return {}
        if path == "/releases":
            assert payload["draft"] and not payload["prerelease"]
            assert payload["target_commitish"] == self.commit
            assert payload["make_latest"] == "false"
            assert payload["name"] == VERSION and payload["tag_name"] == VERSION
            assert payload["generate_release_notes"] is False
            assert payload["body"] == NOTES.decode("utf-8")
            draft = {"id": 2, "assets": [], **payload}
            self.releases_list.append(draft)
            if self.change_body_on_create:
                draft["body"] += "\nchanged"
            return draft
        if path == f"/releases/2/assets?name={ARCHIVE}":
            if self.fail_upload:
                raise ReleaseError("mock upload failure")
            assert archive.name == ARCHIVE
            self.releases_list[1]["assets"] = [
                {"id": 101, "name": archive.name, "state": "uploaded", "size": archive.stat().st_size,
                 "digest": "sha256:" + ("0" * 64 if self.bad_digest else sha256(archive.read_bytes()).hexdigest()),
                 "browser_download_url": self.draft_url}]
            if self.change_body_on_upload:
                self.releases_list[1]["body"] += "\nchanged"
            if self.move_on_upload:
                self.ref = (MAIN, MAIN)
            if self.newer_on_upload:
                self.releases_list.append({"id": 3, "tag_name": "v.2.4.0", "draft": False, "prerelease": False})
            return dict(self.releases_list[1]["assets"][0], **self.upload_changes)
        if path == "/releases/2" and method == "PATCH":
            assert payload == {"draft": False, "make_latest": "true"}
            self.releases_list[1].update(payload)
            self.releases_list[1]["assets"][0]["browser_download_url"] = self.public_url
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
        manual = plan_for("workflow_dispatch", "refs/heads/main", {"inputs": {"mode": "正式リリース"}}, COMMIT, VERSION)
        tag = plan_for("push", f"refs/tags/{VERSION}", tag_event(), COMMIT, VERSION)
        self.assertEqual((tag.commit, tag.version), (manual.commit, manual.version))
        self.assertEqual((tag.mode, manual.mode), ("tag", "manual"))
        for event, ref in (("pull_request", "refs/pull/1/merge"),
                           ("push", "refs/heads/main"), ("push", "refs/heads/feature"),
                           ("workflow_dispatch", "refs/heads/main")):
            self.assertFalse(plan_for(event, ref, {}, COMMIT, VERSION).publishing)

    def test_reject_invalid_event(self):
        for event in (tag_event(created=False), tag_event(deleted=True), tag_event(forced=True),
                      tag_event(ref="refs/tags/wrong"), tag_event(after="0" * 40)):
            with self.subTest(event=event), self.assertRaises(ReleaseError):
                plan_for("push", f"refs/tags/{VERSION}", event, COMMIT, VERSION)
        for ref in ("refs/tags/v.2.3.0rc1", "refs/tags/v.2.1.0", "refs/tags/v.nope"):
            with self.subTest(ref=ref), self.assertRaises(ReleaseError):
                plan_for("push", ref, tag_event(ref=ref), COMMIT, VERSION)
        with self.assertRaises(ReleaseError):
            plan_for("workflow_dispatch", "refs/heads/feature", {"inputs": {"mode": "正式リリース"}}, COMMIT, VERSION)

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
            write_notes(work)
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()
            git("init", "-q")
            git("config", "core.autocrlf", "false")
            git("add", "version.txt", "release-notes")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "-qm", "local")
            commit = git("rev-parse", "HEAD")
            event_path = work / "event.json"
            event_path.write_text(json.dumps({}), encoding="utf-8")
            output = work / "outputs"
            env = dict(os.environ, PYTHONPATH=str(root), GITHUB_EVENT_PATH=str(event_path),
                       GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                       GITHUB_SHA=commit, GITHUB_OUTPUT=str(output), PYTHONUTF8="1")
            env.pop("GH_TOKEN", None)
            def run():
                return subprocess.run([sys.executable, "-B", "-m", "misc.release_windows", "plan"],
                                      cwd=work, env=env, capture_output=True, text=True)
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("mode=verify", output.read_text())
            self.assertIn(f"commit={commit}", output.read_text())
            self.assertIn(f"version={VERSION}", output.read_text())
            self.assertIn("notes_digest=" + sha256(NOTES).hexdigest(), output.read_text())
            output.unlink()
            # Validate the real CLI event path and fail before any API call,
            # package generation, or plan output. No API token is available.
            for bad in ({"inputs": {"mode": ""}}, {"inputs": {"mode": "manual"}},
                        {"inputs": {"mode": "正式リリース", "publish": False}},
                        {"inputs": {"publish": True}}, {"inputs": {"dry_run": True}}):
                with self.subTest(bad=bad):
                    event_path.write_text(json.dumps(bad), encoding="utf-8")
                    bad_result = run()
                    self.assertNotEqual(bad_result.returncode, 0)
                    self.assertTrue("invalid manual mode" in bad_result.stderr
                                    or "unexpected or legacy manual inputs" in bad_result.stderr)
                    self.assertFalse(output.exists())
            event_path.write_text(json.dumps({"inputs": {"mode": "通常ビルド"}}), encoding="utf-8")
            self.assertEqual(run().returncode, 0)
            self.assertIn("mode=verify", output.read_text())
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

    def publish(self, plan, api, path, digest, tag_object):
        notes = validate_notes(plan, NOTES)
        return publish(plan, api, path, digest, tag_object, notes, notes.digest)

    def make_zip(self, *, version=VERSION, missing=None, extra=None):
        header = bytearray(70)
        header[:2] = b"MZ"
        struct.pack_into("<I", header, 60, 64)
        header[64:] = b"PE\0\0\x64\x86"
        library = BytesIO()
        with ZipFile(library, "w") as z:
            z.writestr("module.py", "pass")
        entries = {"sdvx_helper/sdvx_helper.exe": header,
                   "sdvx_helper/resources/musiclistv4.sdvxh":
                       (Path(__file__).resolve().parents[1] / "resources/musiclistv4.sdvxh").read_bytes(),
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
                    self.publish(plan, api, self.path, digest, COMMIT if ref else "")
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
                self.publish(plan, api, self.path, digest, COMMIT if ref else "")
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
        write_notes(work)
        def git(*args):
            return subprocess.check_output(["git", "-C", str(work), *args], text=True).strip()
        git("init", "-q")
        git("config", "core.autocrlf", "false")
        git("add", "version.txt", "release-notes")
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
            ("push", "refs/heads/main", False, {}, True),
            ("workflow_dispatch", "refs/heads/main", False, {"inputs": {"mode": "通常ビルド"}}, True),
            ("workflow_dispatch", "refs/heads/feature", False, {"inputs": {"mode": "通常ビルド"}}, False),
            ("workflow_dispatch", "refs/heads/main", True, {"inputs": {"mode": "正式リリース"}}, True),
            ("push", tag_ref, False, tag_event(after=commit), True),
        ]
        for event, ref, requested, payload, portal_required in cases:
            for has_client, data in ((False, without), (True, with_client)):
                with self.subTest(event=event, requested=requested, has_client=has_client):
                    self.path.write_bytes(data)
                    output.unlink(missing_ok=True)
                    event_path.write_text(json.dumps(payload), encoding="utf-8")
                    env = dict(os.environ, PYTHONPATH=str(root), PYTHONUTF8="1",
                               GITHUB_EVENT_PATH=str(event_path), GITHUB_EVENT_NAME=event,
                               GITHUB_REF=ref, GITHUB_SHA=commit, GITHUB_OUTPUT=str(output),
                               EXPECTED_NOTES_DIGEST=sha256(NOTES).hexdigest())
                    for key in ("GH_TOKEN", "SDVX_PORTAL_DISTRIBUTABLE_VALUE", "maya2_key"):
                        env.pop(key, None)
                    result = subprocess.run(
                        [sys.executable, "-B", "-m", "misc.release_windows", "verify",
                         "--archive", str(self.path)], cwd=work, env=env,
                        capture_output=True, text=True, encoding="utf-8")
                    self.assertNotIn(client_value, result.stdout + result.stderr)
                    if has_client == portal_required:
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
            self.publish(plan, api, self.path, digest, COMMIT if ref else "")
            self.assertEqual(api.releases_list[1]["assets"][0]["digest"], "sha256:" + digest)
            self.assertEqual(self.path.read_bytes(), with_client)

    def test_workflow_input_is_forwarded_to_verification_and_secret_only_to_staging(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/bundled-calibration.yml").read_text(encoding="utf-8")
        staging = workflow.split("- name: Stage the distributable Portal client value for trusted builds or dry run", 1)[1].split("- name: Package and verify", 1)[0]
        package = workflow.split("- name: Package and verify the Windows distribution", 1)[1].split("- uses: actions/upload-artifact", 1)[0]
        self.assertIn("steps.plan.outputs.mode == 'tag'", staging)
        self.assertIn("steps.plan.outputs.mode == 'manual'", staging)
        self.assertIn("github.ref == 'refs/heads/main'", staging)
        self.assertIn("inputs.mode == '正式リリース'", staging)
        self.assertIn("inputs.mode == 'Dry Run'", staging)
        self.assertNotIn("PUBLISH_REQUESTED:", workflow)
        self.assertNotIn("DRY_RUN_REQUESTED:", workflow)
        self.assertIn("steps.plan.outputs.mode == 'manual'", package)
        self.assertIn("steps.plan.outputs.mode == 'tag'", package)
        self.assertIn("misc.release_windows verify", package)
        self.assertIn("EXPECTED_NOTES_DIGEST: ${{ steps.plan.outputs.notes_digest }}", package)
        self.assertIn("notes_digest: ${{ steps.package.outputs.notes_digest }}", workflow)
        self.assertIn("EXPECTED_NOTES_DIGEST: ${{ needs.windows-regular-package.outputs.notes_digest }}", workflow)
        self.assertIn("'release-notes/**'", workflow)
        self.assertEqual(workflow.count("secrets.SDVX_PORTAL_DISTRIBUTABLE_VALUE"), 1)
        self.assertIn("secrets.SDVX_PORTAL_DISTRIBUTABLE_VALUE", staging)

    def test_identical_inner_zip_for_two_release_routes(self):
        for plan, ref in ((self.manual, None), (self.tag, (COMMIT, COMMIT)),
                          (replace(self.tag, event_after=TAG_OBJECT), (TAG_OBJECT, COMMIT))):
            with self.subTest(mode=plan.mode, ref=ref):
                api = FakeAPI(ref)
                tag_object = check_remote(plan, api)
                self.assertEqual(api.writes, [])
                self.publish(plan, api, self.path, self.digest, tag_object)
                self.assertEqual(api.writes[-1], ("PATCH", "/releases/2"))
                self.assertEqual(len(api.writes), 4 if plan.mode == "manual" else 3)
                self.assertEqual(api.releases_list[1]["assets"][0]["digest"], "sha256:" + self.digest)
                self.assertEqual(api.get("/releases/latest")["body"], NOTES.decode("utf-8"))
                # Re-run may never modify the same release.
                count = len(api.writes)
                with self.assertRaises(ReleaseError):
                    self.publish(plan, api, self.path, self.digest, tag_object)
                self.assertEqual(len(api.writes), count)

    def test_untagged_draft_download_url_is_not_the_published_url(self):
        # GitHub changes browser_download_url when the draft becomes public.
        # Also accept the already-canonical form if GitHub returns it early.
        for plan, ref in ((self.manual, None), (self.tag, (COMMIT, COMMIT))):
            for canonical in (False, True):
                with self.subTest(mode=plan.mode, canonical=canonical):
                    api = FakeAPI(ref)
                    if canonical:
                        api.draft_url = api.public_url
                    self.publish(plan, api, self.path, self.digest, COMMIT if ref else "")
                    self.assertEqual(api.writes[-1], ("PATCH", "/releases/2"))
                    self.assertFalse(api.releases_list[1]["draft"])
                    self.assertEqual(api.get("/releases/latest")["assets"][0]["browser_download_url"],
                                     api.public_url)

    def test_draft_asset_mismatch_never_publishes(self):
        cases = [
            ({"id": 102}, "asset ID mismatch"),
            ({"id": True}, "asset ID mismatch"),
            ({"name": "other.zip"}, "asset filename mismatch"),
            ({"state": "new"}, "asset upload state mismatch"),
            ({"size": self.path.stat().st_size + 1}, "asset size mismatch"),
            ({"size": str(self.path.stat().st_size)}, "asset size mismatch"),
            ({"digest": "sha256:" + "f" * 64}, "asset SHA-256 mismatch"),
            ({"digest": None}, "asset SHA-256 mismatch"),
        ]
        for change, reason in cases:
            with self.subTest(change=change):
                api = FakeAPI()
                api.draft_asset_changes = change
                with self.assertRaisesRegex(ReleaseError, reason):
                    self.publish(self.manual, api, self.path, self.digest, "")
                self.assertTrue(api.releases_list[1]["draft"])
                self.assertNotIn(("PATCH", "/releases/2"), api.writes)

    def test_upload_id_and_draft_release_mismatch_never_publish(self):
        for bad_id in (None, 0, -1, True, "101"):
            with self.subTest(upload_id=bad_id):
                api = FakeAPI()
                api.upload_changes = {"id": bad_id}
                with self.assertRaisesRegex(ReleaseError, "Uploaded asset: invalid or missing ID"):
                    self.publish(self.manual, api, self.path, self.digest, "")
                self.assertNotIn(("PATCH", "/releases/2"), api.writes)
        for changes, reason in (({"id": 3}, "release ID mismatch"),
                                ({"draft": False}, "draft state mismatch"),
                                ({"prerelease": True}, "prerelease state mismatch"),
                                ({"name": "wrong"}, "release name mismatch"),
                                ({"tag_name": "v.9.0.0"}, "tag name mismatch")):
            with self.subTest(changes=changes):
                api = FakeAPI()
                api.bad_draft_release = changes
                with self.assertRaisesRegex(ReleaseError, reason):
                    self.publish(self.manual, api, self.path, self.digest, "")
                self.assertNotIn(("PATCH", "/releases/2"), api.writes)
        api = FakeAPI()
        api.initial_extra_asset = True
        with self.assertRaisesRegex(ReleaseError, "asset count mismatch"):
            self.publish(self.manual, api, self.path, self.digest, "")
        self.assertEqual(api.writes, [("POST", "/git/refs"), ("POST", "/releases")])
        api = FakeAPI()
        api.draft_extra_asset = True
        with self.assertRaisesRegex(ReleaseError, "asset count mismatch"):
            self.publish(self.manual, api, self.path, self.digest, "")
        self.assertNotIn(("PATCH", "/releases/2"), api.writes)

    def test_public_and_latest_asset_must_match_after_patch(self):
        # After a successful PATCH a mismatch is a failed verification, not a
        # rollback or retry. The real Release must never be modified again.
        for attr in ("published_asset_changes", "latest_asset_changes"):
            for change, reason in (({"browser_download_url": "https://github.com/dj-kata/sdvx_helper/releases/download/untagged-test/sdvx_helper.zip"},
                                    "asset browser_download_url mismatch"),
                                   ({"browser_download_url": "https://example.invalid/sdvx_helper.zip"},
                                    "asset browser_download_url mismatch"),
                                   ({"id": 102}, "asset ID mismatch"),
                                   ({"size": 0}, "asset size mismatch"),
                                   ({"state": "new"}, "asset upload state mismatch"),
                                   ({"name": "changed.zip"}, "asset filename mismatch"),
                                   ({"digest": None}, "asset SHA-256 mismatch")):
                with self.subTest(phase=attr, change=change):
                    api = FakeAPI()
                    setattr(api, attr, change)
                    with self.assertRaisesRegex(ReleaseError, reason):
                        self.publish(self.manual, api, self.path, self.digest, "")
                    self.assertFalse(api.releases_list[1]["draft"])
                    self.assertEqual(api.writes[-1], ("PATCH", "/releases/2"))
                    self.assertEqual(len(api.writes), 4)
        for attr in ("public_extra_asset", "latest_missing_asset"):
            with self.subTest(phase=attr):
                api = FakeAPI()
                setattr(api, attr, True)
                with self.assertRaisesRegex(ReleaseError, "asset count mismatch"):
                    self.publish(self.manual, api, self.path, self.digest, "")
                self.assertEqual(api.writes[-1], ("PATCH", "/releases/2"))
        api = FakeAPI()
        api.bad_published_release = {"id": 3}
        with self.assertRaisesRegex(ReleaseError, "release ID mismatch"):
            self.publish(self.manual, api, self.path, self.digest, "")
        self.assertEqual(api.writes[-1], ("PATCH", "/releases/2"))

    def test_verify_only_has_no_mutations(self):
        api = FakeAPI()
        with self.assertRaises(ReleaseError):
            self.publish(Plan("verify", COMMIT, VERSION), api, self.path, self.digest, "")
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
                self.publish(plan, api, self.path, self.digest, obj)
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
                    self.publish(self.manual, api, self.path, self.digest, "")
                self.assertEqual(api.writes, [])
        self.path.write_bytes(b"corrupt")
        api = FakeAPI()
        with self.assertRaises(BadZipFile):
            self.publish(self.manual, api, self.path, self.digest, "")
        self.assertEqual(api.writes, [])
        self.make_zip(extra={"sdvx_helper/lib/other.dll": b"different"})
        with self.assertRaises(ReleaseError):
            self.publish(self.manual, api, self.path, self.digest, "")
        self.assertEqual(api.writes, [])

    def test_failures_after_draft_never_publish_or_replace(self):
        for failure in ("fail_upload", "bad_digest", "move_on_upload", "newer_on_upload"):
            api = FakeAPI()
            setattr(api, failure, True)
            with self.subTest(failure=failure), self.assertRaises(ReleaseError):
                self.publish(self.manual, api, self.path, self.digest, "")
            self.assertTrue(api.releases_list[1]["draft"])
            self.assertFalse(any(verb == "PATCH" for verb, _ in api.writes))
            self.assertFalse(api.releases_list[0]["draft"])

    def test_existing_updater_accepts_verified_filename_and_version(self):
        check_updater(self.path, VERSION, self.digest, NOTES.decode("utf-8"))
        self.assertEqual(verify_package(self.path, VERSION, portal_required=True), self.digest)

    def test_corrupt_crc_private_data_and_missing_archive_fail_verification(self):
        self.make_zip(extra={"sdvx_helper/lib/data.bin": b"CRC_TEST_DATA"})
        damaged = self.path.read_bytes().replace(b"CRC_TEST_DATA", b"CRC_BAD__DATA")
        self.path.write_bytes(damaged)
        with self.assertRaises((BadZipFile, AssertionError)):
            verify_package(self.path, VERSION, portal_required=True)
        self.make_zip(extra={"sdvx_helper/config.json": b"{}"})
        with self.assertRaises(AssertionError):
            verify_package(self.path, VERSION, portal_required=True)
        self.path.unlink()
        with self.assertRaises(ReleaseError):
            verify_package(self.path, VERSION, portal_required=True)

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


class VersionedNotesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "version.txt").write_bytes(VERSION.encode() + b"\n")
        self.git = init_git(self.root)

    def plan(self, commit):
        return Plan("manual", commit, VERSION)

    def commit_notes(self, data=NOTES):
        write_notes(self.root, data)
        return self.plan(commit_git(self.git))

    def test_exact_version_and_markdown_bytes(self):
        write_notes(self.root, b"# Old", "v.2.2.0")
        write_notes(self.root, b"# Future", "v.3.0.0")
        plan = self.commit_notes()
        notes = committed_notes(plan, self.root)
        self.assertEqual(notes.body.encode(), NOTES)
        self.assertEqual(notes.digest, sha256(NOTES).hexdigest())
        self.assertEqual(notes.commit, plan.commit)
        self.assertEqual(notes.version, VERSION)

    def test_missing_or_wrong_version_never_falls_back(self):
        write_notes(self.root, b"# Other", "v.2.2.0")
        plan = self.plan(commit_git(self.git))
        with self.assertRaisesRegex(ReleaseError, r"v\.2\.3\.0.*missing"):
            committed_notes(plan, self.root)
        # An untracked correct file still cannot be selected.
        write_notes(self.root)
        with self.assertRaises(ReleaseError):
            committed_notes(plan, self.root)

    def test_version_mismatch_and_unvalidated_path(self):
        plan = self.commit_notes()
        for version in ("v.2.4.0", "../other", "v.02.3.0"):
            with self.subTest(version=version), self.assertRaises(ReleaseError):
                committed_notes(replace(plan, version=version), self.root)

    def test_invalid_committed_markdown(self):
        for data in (b"", b" \n\t", b"\xff", b"\xef\xbb\xbf# BOM", b"abc\x00",
                     b"abc\r\n", b"x" * (MAX_NOTES_BYTES + 1)):
            with self.subTest(data=data[:12]):
                plan = self.commit_notes(data)
                with self.assertRaisesRegex(ReleaseError, r"v\.2\.3\.0.*release-notes/"):
                    committed_notes(plan, self.root)

    def test_git_symlink_rejected_even_when_windows_materializes_as_text(self):
        path = write_notes(self.root, b"other.md")
        self.git("add", "version.txt")
        blob = self.git("hash-object", "-w", str(path))
        self.git("update-index", "--add", "--cacheinfo", "120000," + blob + ",release-notes/" + VERSION + ".md")
        self.git("commit", "-qm", "synthetic symlink")
        with self.assertRaisesRegex(ReleaseError, "not a regular committed file"):
            committed_notes(self.plan(self.git("rev-parse", "HEAD")), self.root)

    def test_worktree_edit_missing_and_commit_replacement_rejected(self):
        plan = self.commit_notes()
        expected = committed_notes(plan, self.root)
        path = write_notes(self.root, b"# replaced")
        with self.assertRaisesRegex(ReleaseError, "checkout differs"):
            committed_notes(plan, self.root)
        path.unlink()
        with self.assertRaisesRegex(ReleaseError, "cannot read working"):
            committed_notes(plan, self.root)
        changed = self.commit_notes(b"# replaced")
        from misc.release_windows import check_notes
        with self.assertRaisesRegex(ReleaseError, "SHA-256 mismatch"):
            check_notes(changed, committed_notes(changed, self.root), expected.digest)

    def test_autocrlf_checkout_respects_lf_attributes(self):
        (self.root / ".gitattributes").write_text("release-notes/*.md text eol=lf\n", encoding="utf-8")
        plan = self.commit_notes()
        path = self.root / "release-notes" / (VERSION + ".md")
        for setting in ("true", "false"):
            with self.subTest(setting=setting):
                self.git("config", "core.autocrlf", setting)
                path.unlink()
                self.git("checkout", "HEAD", "--", path.relative_to(self.root).as_posix())
                self.assertEqual(path.read_bytes(), NOTES)
                self.assertEqual(committed_notes(plan, self.root).digest, sha256(NOTES).hexdigest())

    def test_manual_missing_notes_cli_stops_before_api(self):
        plan = self.plan(commit_git(self.git))
        root = Path(__file__).resolve().parents[1]
        event = self.root / "event.json"
        event.write_text(json.dumps({"inputs": {"mode": "正式リリース"}}), encoding="utf-8")
        out = self.root / "outputs"
        env = dict(os.environ, PYTHONPATH=str(root), GITHUB_EVENT_PATH=str(event),
                   GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_REF="refs/heads/main",
                   GITHUB_SHA=plan.commit, GITHUB_OUTPUT=str(out), PYTHONUTF8="1")
        env.pop("GH_TOKEN", None)
        # No token or API access: this must fail with the Markdown reason first.
        result = subprocess.run([sys.executable, "-B", "-m", "misc.release_windows", "plan"],
                                cwd=self.root, env=env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("release-notes/" + VERSION + ".md", result.stderr)
        self.assertIn("missing", result.stderr)
        self.assertFalse(out.exists())


class NotesPublicationTests(unittest.TestCase):
    setUp = PublicationTests.setUp
    make_zip = PublicationTests.make_zip
    publish = PublicationTests.publish
    def test_hash_mismatch_stops_both_routes_before_any_write(self):
        for plan, ref in ((self.manual, None), (self.tag, (COMMIT, COMMIT))):
            api = FakeAPI(ref)
            notes = validate_notes(plan, NOTES)
            with self.assertRaisesRegex(ReleaseError, "SHA-256 mismatch"):
                publish(plan, api, self.path, self.digest, COMMIT if ref else "",
                        notes, "0" * 64)
            self.assertEqual(api.writes, [])

    def test_actual_commit_cli_both_modes_and_verify_only(self):
        from misc import release_windows as release
        work = Path(self.tmp.name) / "git"
        work.mkdir()
        (work / "log").mkdir()  # logger may already be imported before chdir
        (work / "version.txt").write_bytes(VERSION.encode() + b"\n")
        write_notes(work)
        commit = commit_git(init_git(work))
        event_file = work / "event.json"
        out = work / "output.txt"
        inner = self.path
        env = dict(os.environ, GITHUB_EVENT_PATH=str(event_file),
                   GITHUB_SHA=commit, GITHUB_OUTPUT=str(out), GITHUB_REPOSITORY="test/repo",
                   GH_TOKEN="synthetic-test-token")
        notes_hash = sha256(NOTES).hexdigest()
        bodies = []

        def run(cmd, extra=()):
            out.unlink(missing_ok=True)
            with patch.object(sys, "argv", ["release_windows", cmd, *extra]):
                release.main()
            return out.read_text() if out.exists() else ""

        with chdir(work), patch.dict(os.environ, env, clear=True):
            # All verify-only routes plan successfully with zero API construction.
            for event, ref in (("pull_request", "refs/pull/1/merge"),
                               ("push", "refs/heads/main"),
                               ("workflow_dispatch", "refs/heads/main")):
                os.environ.update(GITHUB_EVENT_NAME=event, GITHUB_REF=ref)
                event_file.write_text("{}", encoding="utf-8")
                with patch.object(release, "GitHub", side_effect=AssertionError("unexpected API")) as api:
                    result = run("plan")
                    api.assert_not_called()
                self.assertIn("mode=verify", result)
                self.assertIn("notes_digest=" + notes_hash, result)
            for mode, event, ref, requested, payload in (
                ("manual", "workflow_dispatch", "refs/heads/main", "true", {"inputs": {"mode": "正式リリース"}}),
                ("tag", "push", f"refs/tags/{VERSION}", "false", tag_event(after=commit)),
            ):
                with self.subTest(mode=mode):
                    event_file.write_text(json.dumps(payload), encoding="utf-8")
                    os.environ.update(GITHUB_EVENT_NAME=event, GITHUB_REF=ref)
                    api = FakeAPI(None if mode == "manual" else (commit, commit), commit=commit)
                    with patch.object(release, "GitHub", return_value=api):
                        planned = dict(line.split("=", 1) for line in run("plan").splitlines())
                        self.assertEqual(api.writes, [])
                        self.assertEqual(planned["notes_digest"], notes_hash)
                        self.assertEqual(planned["commit"], commit)
                        os.environ.update(EXPECTED_NOTES_DIGEST=notes_hash)
                        verified = dict(line.split("=", 1) for line in
                                        run("verify", ("--archive", str(inner))).splitlines())
                        self.assertEqual(verified["notes_digest"], notes_hash)
                        os.environ.update(EXPECTED_COMMIT=commit, EXPECTED_VERSION=VERSION,
                                          EXPECTED_MODE=mode, EXPECTED_TAG_OBJECT=planned["tag_object"],
                                          EXPECTED_DIGEST=verified["digest"],
                                          EXPECTED_NOTES_DIGEST="0" * 64)
                        with self.assertRaisesRegex(ReleaseError, "SHA-256 mismatch"):
                            run("publish", ("--archive", str(inner)))
                        self.assertEqual(api.writes, [])
                        # Uncommitted note change is rejected before any write, even with matching expected hash.
                        os.environ["EXPECTED_NOTES_DIGEST"] = notes_hash
                        write_notes(work, b"# different")
                        with self.assertRaisesRegex(ReleaseError, "checkout differs"):
                            run("publish", ("--archive", str(inner)))
                        self.assertEqual(api.writes, [])
                        write_notes(work)
                        run("publish", ("--archive", str(inner)))
                        bodies.append(api.get("/releases/latest")["body"])
                        self.assertEqual(len(api.writes), 4 if mode == "manual" else 3)
        self.assertEqual(bodies, [NOTES.decode("utf-8")] * 2)

    def test_body_changes_after_draft_or_upload_stop_publication(self):
        for plan, ref in ((self.manual, None), (self.tag, (COMMIT, COMMIT))):
            for failure in ("change_body_on_create", "change_body_on_upload"):
                with self.subTest(mode=plan.mode, failure=failure):
                    api = FakeAPI(ref)
                    setattr(api, failure, True)
                    with self.assertRaisesRegex(ReleaseError, "Release body differs"):
                        self.publish(plan, api, self.path, self.digest, COMMIT if ref else "")
                    self.assertTrue(api.releases_list[1]["draft"])
                    self.assertFalse(any(verb == "PATCH" for verb, _ in api.writes))
                    if failure == "change_body_on_create":
                        self.assertFalse(any("/assets?" in path for _, path in api.writes))


if __name__ == "__main__":
    unittest.main()
