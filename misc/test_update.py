"""更新対象の選択とプレリリース設定を検証する。"""

from collections import deque
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
import json
import queue
import shutil
import threading
import time
from urllib.parse import quote
from zipfile import ZipFile
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import requests
from stream_helper_core.github_update import DigestMismatchError, GitHubUpdateError, ReleaseAsset

from src.config import Config
from src.update import GitHubUpdater, UpdateCancelled


def release(tag, *, prerelease=False, draft=False, has_zip=True):
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": draft,
        "body": f"Release notes for {tag}",
        "assets": [{
            "name": "sdvx_helper.zip",
            "state": "uploaded",
            "browser_download_url": (
                "https://github.com/dj-kata/sdvx_helper/releases/download/"
                f"{quote(tag, safe='')}/sdvx_helper.zip"
            ),
            "digest": "sha256:" + "a" * 64,
        }] if has_zip else [],
    }


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.updater = GitHubUpdater(
            github_author="dj-kata",
            github_repo="sdvx_helper",
            zipfile_basename="sdvx_helper",
            current_version="1.5.0pre",
        )
        request = patch("src.update.requests.get")
        self.request = request.start()
        self.addCleanup(request.stop)
        self.response = self.request.return_value

    def test_same_number_stable_updates_from_prerelease(self):
        self.response.json.return_value = release("v.1.5.0")
        available, tag, url = self.updater.check_for_updates()
        self.assertTrue(available)
        self.assertEqual(tag, "v.1.5.0")
        self.assertTrue(url.endswith("/v.1.5.0/sdvx_helper.zip"))
        self.assertEqual(self.updater.last_release_notes, "Release notes for v.1.5.0")
        self.assertFalse(self.updater.last_release_is_prerelease)
        self.assertTrue(self.request.call_args.args[0].endswith("/releases/latest"))

    def test_stable_mode_excludes_both_prerelease_markers(self):
        for entry in (release("1.6.0", prerelease=True), release("1.6.0pre")):
            with self.subTest(tag=entry["tag_name"]):
                self.response.json.return_value = entry
                self.assertEqual(self.updater.check_for_updates(), (False, None, None))

    def test_opt_in_selects_newest_installable_non_draft(self):
        self.updater.include_prerelease_updates = True
        self.response.json.return_value = [
            release("9.0.0", draft=True),
            release("8.0.0", has_zip=False),
            release("v.1.6.0rc2", prerelease=True),
            release("v.1.6.0rc1", prerelease=True),
            release("1.5.0"),
        ]
        available, tag, _ = self.updater.check_for_updates()
        self.assertTrue(available)
        self.assertEqual(tag, "v.1.6.0rc2")
        self.assertTrue(self.updater.last_release_is_prerelease)
        self.assertIn("/releases?per_page=", self.request.call_args.args[0])

    def test_latest_named_asset_with_bad_metadata_is_blocked_not_skipped(self):
        self.updater.include_prerelease_updates = True
        for field, bad in (("digest", None), ("digest", "sha256:bad"),
                           ("state", "new"),
                           ("browser_download_url", "https://example.invalid/sdvx_helper.zip"),
                           ("browser_download_url", "https://github.com/dj-kata/sdvx_helper/releases/download/1.6.0/sdvx_helper.zip")):
            with self.subTest(field=field, bad=bad):
                newest = release("1.7.0")
                newest["assets"][0][field] = bad
                newest["html_url"] = "https://example.invalid/unsafe-release"
                self.response.json.return_value = [newest, release("1.6.0")]
                self.assertEqual(self.updater.check_for_updates(), (False, "1.7.0", None))
                self.assertTrue(self.updater.last_release_blocked)
                self.assertEqual(self.updater.last_release_notes, newest["body"])
                self.assertEqual(self.updater.last_release_url,
                                 "https://github.com/dj-kata/sdvx_helper/releases/tag/1.7.0")

    def test_blocked_release_shows_safe_page_and_never_prepares(self):
        newest = release("1.7.0")
        newest["assets"][0].pop("digest")
        self.response.json.return_value = newest
        with patch("src.update.messagebox.showwarning") as warning, patch.object(
            self.updater, "create_gui"
        ) as gui, patch.object(self.updater, "prepare_update") as prepare:
            self.assertFalse(self.updater.check_and_update())
        self.assertIn(self.updater.last_release_url, warning.call_args.args[1])
        self.assertIn("SHA-256", warning.call_args.args[1])
        gui.assert_not_called()
        prepare.assert_not_called()

    def test_stable_flag_wins_tied_versions(self):
        self.updater.include_prerelease_updates = True
        self.response.json.return_value = [
            release("v.1.7.0", prerelease=True),
            release("1.7.0"),
        ]
        self.assertEqual(self.updater.check_for_updates()[:2], (True, "1.7.0"))
        self.assertFalse(self.updater.last_release_is_prerelease)

    def test_stable_is_newer_than_same_number_prerelease(self):
        self.updater.current_version = "v1.5.0"
        self.updater.include_prerelease_updates = True
        self.response.json.return_value = [release("v.1.5.0pre", prerelease=True)]
        self.assertEqual(self.updater.check_for_updates(), (False, "v.1.5.0pre", None))
        self.assertEqual(self.updater.last_release_notes, "")

    def test_prerelease_option_defaults_off_and_round_trips(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"language": "ja"}), encoding="utf-8")
            config = Config(str(path))
            self.assertFalse(config.include_prerelease_updates)
            config.include_prerelease_updates = True
            config.save_config()
            self.assertTrue(Config(str(path)).include_prerelease_updates)


class FakeTk:
    """Pump the real GUI completion callbacks without starting a display."""
    def __init__(self):
        self.callbacks = deque()

    def after(self, _ms, callback):
        self.callbacks.append(callback)

    def wait_variable(self, value):
        deadline = time.monotonic() + 3
        while value.get() is not True and time.monotonic() < deadline:
            self.callbacks.popleft()()
            time.sleep(.001)
        if value.get() is not True:
            raise AssertionError("update worker did not finish")


class VerifiedDownloadTests(unittest.TestCase):
    tag_url = "https://github.com/dj-kata/sdvx_helper/releases/download/1.7.0/sdvx_helper.zip"

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.updater = GitHubUpdater("dj-kata", "sdvx_helper", "sdvx_helper", "1.6.0")
        self.updater.base_dir = self.base
        self.output = self.base / "download.zip"
        self.events = queue.SimpleQueue()
        self.cancel = threading.Event()
        data = BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("sdvx_helper/version.txt", "1.7.0")
            archive.writestr("sdvx_helper/placeholder", "content")
        self.payload = data.getvalue()
        self.updater._verified_asset = ReleaseAsset(
            "sdvx_helper.zip", self.tag_url, "sha256:" + sha256(self.payload).hexdigest()
        )
        self.response = Mock(status_code=200, headers={})
        self.response.iter_content.return_value = [self.payload]
        request = patch("requests.get")
        self.get = request.start()
        self.addCleanup(request.stop)
        self.get.return_value.__enter__.return_value = self.response

    def assert_preserved(self):
        self.assertEqual(self.output.read_bytes(), b"existing")
        self.assertEqual(list(self.base.glob("*.part")), [])

    def test_unknown_length_stays_unmeasurable_but_reports_progress(self):
        self.updater.download_file(self.tag_url, self.output, self.events, self.cancel)
        self.assertEqual(self.output.read_bytes(), self.payload)
        self.assertEqual(self.events.get_nowait(), ("progress", (None, len(self.payload) // 1024)))
        self.assertFalse(self.get.call_args.kwargs["allow_redirects"])

    def test_digest_mismatch_leaves_existing_zip_untouched(self):
        self.output.write_bytes(b"existing")
        self.response.iter_content.return_value = [b"wrong zip"]
        with self.assertRaises(DigestMismatchError):
            self.updater.download_file(self.tag_url, self.output, self.events, self.cancel)
        self.assert_preserved()

    def test_untrusted_redirect_never_downloads_the_target(self):
        self.output.write_bytes(b"existing")
        self.response.status_code = 302
        self.response.headers["Location"] = "https://example.invalid/asset"
        with self.assertRaises(GitHubUpdateError):
            self.updater.download_file(self.tag_url, self.output, self.events, self.cancel)
        self.get.assert_called_once()
        self.assert_preserved()

    def test_cancel_mid_stream_removes_partial_and_keeps_existing_zip(self):
        self.output.write_bytes(b"existing")

        def stream():
            yield self.payload[:100]
            self.cancel.set()
            yield self.payload[100:]

        self.response.iter_content.return_value = stream()
        with self.assertRaises(UpdateCancelled):
            self.updater.download_file(self.tag_url, self.output, self.events, self.cancel)
        self.assert_preserved()
        self.assertEqual(self.events.qsize(), 1)

    def test_failure_or_cancellation_does_not_unpack_or_schedule_restart(self):
        for failure in ("bad_digest", "disconnect", "cancel"):
            with self.subTest(failure=failure):
                installed = self.base / "version.txt"
                installed.write_text("1.6.0", encoding="utf-8")

                def stream():
                    yield b"partial"
                    if failure == "disconnect":
                        raise requests.ConnectionError("disconnected at signed-query-fixture")
                    if failure == "cancel":
                        self.updater.cancelled.set()
                        yield b"cancelled"

                self.response.iter_content.return_value = stream()
                self.updater.root = FakeTk()
                self.updater.status_var = Mock()
                self.updater.progress_var = Mock()
                with patch("src.update.tk.BooleanVar") as var, patch(
                    "src.update.shutil.unpack_archive"
                ) as unpack, patch("src.update.subprocess.Popen") as launch, patch(
                    "src.update.messagebox.showerror"
                ) as error:
                    values = []
                    var.return_value.set.side_effect = values.append
                    var.return_value.get.side_effect = lambda: bool(values)
                    self.assertFalse(self.updater.prepare_update(self.tag_url, "1.7.0"))
                self.assertEqual(installed.read_text(encoding="utf-8"), "1.6.0")
                self.assertFalse(self.updater.temp_dir.exists())
                unpack.assert_not_called()
                launch.assert_not_called()
                self.assertEqual(error.call_count, int(failure != "cancel"))
                if failure == "disconnect":
                    self.assertNotIn("signed-query-fixture", error.call_args.args[1])

    def test_verified_zip_is_extracted_to_stage_before_restart_is_scheduled(self):
        installed = self.base / "version.txt"
        installed.write_text("1.6.0", encoding="utf-8")
        self.updater.root = FakeTk()
        self.updater.status_var = Mock()
        self.updater.progress_var = Mock()
        with patch("src.update.tk.BooleanVar") as var, patch(
            "src.update.subprocess.CREATE_NEW_CONSOLE", 16, create=True
        ), patch("src.update.subprocess.Popen") as launch, patch.object(
            self.updater, "create_restart_script", return_value=self.base / "restart_update.bat"
        ) as restart, patch("src.update.shutil.unpack_archive", wraps=shutil.unpack_archive) as unpack:
            values = []
            var.return_value.set.side_effect = values.append
            var.return_value.get.side_effect = lambda: bool(values)
            self.assertTrue(self.updater.prepare_update(self.tag_url, "1.7.0"))
        unpack.assert_called_once()
        restart.assert_called_once()
        launch.assert_called_once()
        self.assertEqual(installed.read_text(encoding="utf-8"), "1.6.0")
        staged = self.updater.temp_dir / "sdvx_helper" / installed.name
        self.assertEqual(staged.read_text(encoding="utf-8"), "1.7.0")


    def test_selected_release_tag_must_match_zip_version_before_scheduling(self):
        fixtures = (
            ("equivalent", "1.7.0\n", True),
            ("mismatch", "v.1.6.0", False),
            ("missing", None, False),
            ("empty", "  \r\n", False),
            ("malformed", "1.7.0\nnot a version", False),
            ("invalid_utf8", b"\xff", False),
        )
        for name, archive_version, accepted in fixtures:
            with self.subTest(name=name), TemporaryDirectory() as case, ExitStack() as stack:
                base = Path(case)
                installed = base / "version.txt"
                installed.write_text("1.6.0", encoding="utf-8")
                exe = base / "sdvx_helper.exe"
                exe.write_bytes(b"installed")
                data = BytesIO()
                with ZipFile(data, "w") as archive:
                    archive.writestr("sdvx_helper/sdvx_helper.exe", b"replacement")
                    archive.writestr("sdvx_helper/lib/item", b"fixture")
                    if archive_version is not None:
                        archive.writestr("sdvx_helper/version.txt", archive_version)
                payload = data.getvalue()
                metadata = release("v.1.7.0")
                metadata["assets"][0]["digest"] = "sha256:" + sha256(payload).hexdigest()
                self.get.return_value.json.return_value = metadata
                self.get.reset_mock()
                self.response.iter_content.return_value = [payload]
                updater = GitHubUpdater(
                    "dj-kata", "sdvx_helper", "sdvx_helper", "1.6.0",
                    main_exe_name=exe.name,
                )
                updater.base_dir = base
                fake_gui = FakeTk()
                fake_gui.destroy = Mock()
                updater.root = fake_gui
                updater.status_var = Mock()
                updater.progress_var = Mock()
                stack.enter_context(patch.object(updater, "create_gui"))
                stack.enter_context(patch.object(updater, "confirm_update", return_value=True))
                stack.enter_context(patch("src.update.sys")).platform = "win32"
                stack.enter_context(patch("src.update.subprocess.CREATE_NEW_CONSOLE", 16, create=True))
                var = stack.enter_context(patch("src.update.tk.BooleanVar"))
                states = []
                var.return_value.set.side_effect = states.append
                var.return_value.get.side_effect = lambda: bool(states)
                error = stack.enter_context(patch("src.update.messagebox.showerror"))
                restart = stack.enter_context(patch.object(
                    updater, "create_restart_script", wraps=updater.create_restart_script,
                ))
                launch = stack.enter_context(patch("src.update.subprocess.Popen"))

                self.assertIs(updater.check_and_update(), accepted)
                self.assertEqual([call.args[0] for call in self.get.call_args_list], [
                    "https://api.github.com/repos/dj-kata/sdvx_helper/releases/latest",
                    metadata["assets"][0]["browser_download_url"],
                ])
                self.assertEqual(restart.call_count, int(accepted))
                self.assertEqual(launch.call_count, int(accepted))
                self.assertEqual(error.call_count, int(not accepted))
                self.assertEqual((base / "restart_update.bat").exists(), accepted)
                self.assertEqual(updater.temp_dir.exists(), accepted)
                self.assertEqual(installed.read_text(encoding="utf-8"), "1.6.0")
                self.assertEqual(exe.read_bytes(), b"installed")
