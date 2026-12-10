"""更新対象の選択とプレリリース設定を検証する。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.config import Config
from src.update import GitHubUpdater


def release(tag, *, prerelease=False, draft=False, has_zip=True):
    return {
        "tag_name": tag,
        "prerelease": prerelease,
        "draft": draft,
        "body": f"Release notes for {tag}",
        "assets": [{"name": "sdvx_helper.zip"}] if has_zip else [],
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
