import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from src.mobile_http_server import MobileScoreHTTPServer


class MobileHttpLockTests(unittest.TestCase):
    def test_slow_client_does_not_block_result_registration(self):
        lock = threading.Lock()
        sending = threading.Event()
        resume = threading.Event()

        def folders():
            self.assertTrue(lock.locked())
            return {"count": 1}

        def slow_send(response):
            sending.set()
            self.assertTrue(resume.wait(5))

        db = SimpleNamespace(_mobile_api_lock=lock, get_mobile_folders_data=folders)
        handler_type = MobileScoreHTTPServer(db)._make_handler()
        handler = handler_type.__new__(handler_type)
        handler._send_response = slow_send
        with ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(handler._handle_api, "/api/folders", {})
            try:
                self.assertTrue(sending.wait(5))
                self.assertTrue(lock.acquire(blocking=False))
                lock.release()
            finally:
                resume.set()
            request.result()
