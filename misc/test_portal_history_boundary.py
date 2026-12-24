"""#67 の送信履歴に関する追加試験。PR のルートで python -B -m unittest -v review_history を実行。
全データはダミー。通信はモックし、書き込み先はテストごとの一時ディレクトリに限定する。
"""
import builtins
import errno
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from misc import test_portal_distribution as fixture


class PortalHistoryBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.env = fixture.DistributionTests()
        self.addCleanup(self.env.doCleanups)
        self.env.setUp()
        fixture.stage(self.env.app)
        self.env.load_portal()
        self.pm = self.env.pm
        self.manager = self.pm.PortalManager("test-only")
        self.history = self.manager._get_mng()

    def add_history(self, second_music):
        for revision, music in ((18, "7"), (19, second_music)):
            self.history.push(self.pm.OneUploadedScore(
                revision=revision, music_id=music, difficulty="EXH"))
        self.history.save()
        self.file = self.env.root / "out/uploaded_score.pkl"
        self.assertEqual(Path.cwd().resolve(), self.env.root.resolve())

    def test_delete_confirmation_belongs_to_its_own_request(self):
        self.add_history("7")
        # 1件目の削除CSVを書いた直後、2件目の書き込みを挟んで1件目から送信する。
        # ファイルを経由しない実装、直列化した実装でも終了する。
        ready, written, sent_first = (threading.Event() for _ in range(3))
        original_open = builtins.open
        sent = []
        errors = []
        status = {}

        def scheduled_open(name, mode="r", *a, **kw):
            if mode == "rb" and Path(name).name == "portal_modify.csv":
                if threading.current_thread() is first:
                    ready.set()
                    written.wait(1)
                elif threading.current_thread() is second:
                    written.set()
                    sent_first.wait(3)
            return original_open(name, mode, *a, **kw)

        def server(url, **kwargs):
            payload = kwargs["files"]["modify"][1]
            if hasattr(payload, "read"):
                payload = payload.read()
            if isinstance(payload, bytes):
                payload = payload.decode("utf-8")
            rev, row, *_ = payload.splitlines()
            sent.append((int(rev), row.split(",")[0]))
            # 各リビジョンの最初の要求のみ成功、2回目は既に存在しない。
            return SimpleNamespace(status_code=200 if sent.count(sent[-1]) == 1 else 404, text="")

        def delete(rev, music):
            try:
                result = self.manager.delete_score(rev, music, "EXH")
                status[rev] = result.status_code if result is not None else None
            except Exception as exc:
                errors.append(type(exc).__name__)
            finally:
                if rev == 18:
                    ready.set()
                    sent_first.set()

        self.env.http.post.side_effect = server
        first = threading.Thread(target=delete, args=(18, "7"))
        second = threading.Thread(target=delete, args=(19, "7"))
        with patch("builtins.open", scheduled_open):
            first.start()
            ready.wait(2)
            second.start()
            first.join(4)
            second.join(4)
        self.assertFalse(first.is_alive() or second.is_alive())
        self.assertEqual(errors, [])
        local = [s.revision for s in self.pm.ManageUploadedScores().scores]
        self.assertCountEqual(sent, [(18, "7"), (19, "7")],
                              f"sent={sent}, responses={status}, local={local}")
        self.assertEqual(status, {18: 200, 19: 200})
        self.assertEqual(self.pm.ManageUploadedScores().scores, [])



if __name__ == "__main__":
    unittest.main()
