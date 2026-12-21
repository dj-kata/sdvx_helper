"""S1 wire compatibility and rolling-log checks with isolated fixtures.

Set SDVX_S1_COMPARE=1 to additionally compare against the pinned pre-S1
handler (git history required). No Windows or external services are needed.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, redirect_stderr
from http import HTTPStatus
from http.client import HTTPConnection
import importlib
import io
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote
from uuid import uuid4

from PIL import Image

from src.classes import clear_lamp, detect_mode, difficulty
from src.mobile_http_server import MobileScoreHTTPServer
from src.result import OneResult
from src.result_database import ResultDatabase

_BASE = "ac55999f91e4934e12b5257507058334694dbcaf"
_ROOT = Path(__file__).resolve().parents[1]


def _before_server():
    path = "src/mobile_http_server.py"
    source = subprocess.check_output(["git", "-C", str(_ROOT), "show", f"{_BASE}:{path}"])
    scope = {}
    exec(compile(source, f"{_BASE}:{path}", "exec"), scope)
    return scope["MobileScoreHTTPServer"]


def _request(server, path):
    conn = HTTPConnection("127.0.0.1", server.httpd.server_port, timeout=5)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.reason, {
            key.lower(): value for key, value in response.getheaders() if key.lower() != "date"
        }, response.read()
    finally:
        conn.close()


class SharedCoreHTTPTests(unittest.TestCase):
    def test_wire_contract_against_fixed_images_and_temp_database(self):
        with TemporaryDirectory() as directory, ExitStack() as stack:
            root = Path(directory)
            stack.enter_context(patch("src.result_database._DB_PATH", str(root / "test.db")))
            stack.enter_context(patch("src.result_database._PLAYLOG_PATH", root / "no-history.sdvxh"))
            previous = _before_server() if os.environ.get("SDVX_S1_COMPARE") == "1" else None
            candidate_module = importlib.import_module("src.mobile_http_server")
            modules = [vars(candidate_module)]
            if previous:
                modules.append(previous._make_handler.__globals__)
            for module in modules:
                stack.enter_context(patch.dict(module, Path=lambda value: root / value))
            for name in ("resources", "jackets", "template", "out"):
                (root / name).mkdir()
            html = "<!doctype html><title>譜面一覧</title>".encode()
            (root / "template/mobile_score_viewer.html").write_bytes(html)
            v1 = root / "out/summary_full.png"
            image = Image.new("RGB", (32, 16), "#123456")
            image.save(v1)
            image.save(root / "resources/tiny.png")
            image.save(root / "jackets/tiny.png")
            saved = root / "saved.jpg"
            image.save(saved)

            db = ResultDatabase()
            stack.callback(db.shutdown)
            db.config = SimpleNamespace(result_image_cache_enabled=True, player_name="")
            db.mobile_receipt_start_time = 0
            result = OneResult("日本語曲", difficulty.exhaust, clear_lamp.clear,
                               score=9876543, timestamp=100, detect_mode=detect_mode.result,
                               image_path=str(saved))
            self.assertTrue(db.add(result))
            # One result can be addressed as a permanent or a session image;
            # those URLs must differ only in their cache policy.
            session = db.cache_session_result_image(result, image)
            self.assertIsNotNone(session)
            cases = {
                "/": (200, "text/html; charset=utf-8", "no-cache", html),
                "/index.html": (200, "text/html; charset=utf-8", "no-cache", html),
                "/jackets/tiny.png": (200, "image/png", "no-cache", v1.read_bytes()),
                "/resources/tiny.png": (200, "image/png", "no-cache", v1.read_bytes()),
                "/api/folders": (200, "application/json; charset=utf-8", "no-store", None),
                "/api/folders/level/16": (200, "application/json; charset=utf-8", "no-store", None),
                "/api/folders/vf": (200, "application/json; charset=utf-8", "no-store", None),
                "/api/folders/current": (200, "application/json; charset=utf-8", "no-store", None),
                "/api/folders/saved-images": (200, "application/json; charset=utf-8", "no-store", None),
                "/api/folders/receipt": (200, "application/json; charset=utf-8", "no-store", None),
                "/api/history?limit=1&offset=0": (200, "application/json; charset=utf-8", "no-store", None),
                f"/api/charts/{quote(result.chart_id)}": (200, "application/json; charset=utf-8", "no-store", None),
                "/api/result-images/100": (200, "image/jpeg", "no-cache", saved.read_bytes()),
                f"/api/result-images/{session}": (200, "image/jpeg", "no-store", saved.read_bytes()),
                f"/api/combined-result-image?ids={session}&ids=0-100": (200, "image/jpeg", "no-store", None),
                "/api/receipt-images/v1": (200, "image/png", "no-store", v1.read_bytes()),
                "/api/receipt-images/v2": (200, "image/png", "no-store", None),
                "/missing": (404, "application/json; charset=utf-8", None, b'{"error": "not found"}'),
                "/api/unknown": (404, "application/json; charset=utf-8", None, b'{"error": "api not found"}'),
                "/api/result-images/missing": (404, "application/json; charset=utf-8", None, b'{"error": "image not found"}'),
                "/resources/missing.png": (404, "application/json; charset=utf-8", None, b'{"error": "file not found"}'),
                "/api/history?limit=invalid": (500, "application/json; charset=utf-8", None, b'{"error": "internal error"}'),
            }

            server = MobileScoreHTTPServer(db, "127.0.0.1", 0)
            servers = [server] + ([previous(db, "127.0.0.1", 0)] if previous else [])
            for instance in servers:
                instance.start()
                stack.callback(instance.stop)
            for path, (status, content_type, cache, body) in cases.items():
                with self.subTest(path=path):
                    wire = _request(server, path)
                    self.assertEqual(wire[0], status)
                    self.assertEqual(wire[2]["content-type"], content_type)
                    self.assertEqual(wire[2].get("cache-control"), cache)
                    self.assertEqual(wire[2]["content-length"], str(len(wire[3])))
                    if body is not None:
                        self.assertEqual(wire[3], body)
                    if path.startswith("/api/history?limit=1"):
                        self.assertIn("日本語曲".encode(), wire[3])
                    if previous:
                        self.assertEqual(wire, _request(servers[1], path))
            for instance in servers:
                instance._stopping.set()
            unavailable = _request(server, "/")
            self.assertEqual(unavailable[0], HTTPStatus.SERVICE_UNAVAILABLE)
            self.assertEqual(unavailable[3], b'{"error": "server stopping"}')
            if previous:
                self.assertEqual(unavailable, _request(servers[1], "/"))

    def test_client_disconnect_does_not_raise_while_sending_error(self):
        handler = object.__new__(MobileScoreHTTPServer(None)._make_handler())
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        for error in (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            with self.subTest(error=error):
                handler.wfile = Mock()
                handler.wfile.write.side_effect = error()
                handler.try_send_json_error(HTTPStatus.SERVICE_UNAVAILABLE, "server stopping")
                handler.wfile.write.assert_called_once()


class SharedCoreLogTests(unittest.TestCase):
    def test_same_basename_concurrent_init_rollover_and_reopen(self):
        log_module = importlib.import_module("src.logger")
        name = uuid4().hex
        logger_names = (f"left.{name}", f"right.{name}")
        console = io.StringIO()
        with TemporaryDirectory() as directory, redirect_stderr(console), patch.object(log_module, "LOG_DIR", directory):
            path = Path(directory) / f"{name}.log"
            path.write_bytes(b"x" * (2 * 1024 * 1024 - 25) + b"\n")
            try:
                with ThreadPoolExecutor(max_workers=8) as pool:
                    instances = list(pool.map(log_module.get_logger, logger_names * 16))
                left, right = instances[:2]
                self.assertTrue(all(variants is instances[i % 2] for i, variants in enumerate(instances)))
                files = [h for h in left.handlers if isinstance(h, RotatingFileHandler)]
                self.assertEqual(len(files), 1)
                shared = files[0]
                self.assertIn(shared, right.handlers)
                self.assertEqual((shared.maxBytes, shared.backupCount, shared.encoding), (2 * 1024 * 1024, 3, "utf-8"))
                self.assertEqual(left.getEffectiveLevel(), logging.DEBUG)
                self.assertFalse(left.propagate)
                left.debug("SDVX-ログ-左")
                right.debug("SDVX-ログ-右")
                shared.close()
                self.assertNotIn(shared, left.handlers)
                self.assertNotIn(shared, right.handlers)
                log_module.get_logger(logger_names[0]).debug("SDVX-ログ-再開")
                output = path.read_text(encoding="utf-8").splitlines()
                self.assertTrue(Path(str(path) + ".1").is_file())
                self.assertEqual([line.rsplit(" - ", 1)[-1] for line in output],
                                 ["SDVX-ログ-左", "SDVX-ログ-右", "SDVX-ログ-再開"])
                self.assertEqual(len(console.getvalue().splitlines()), 3)
            finally:
                for logger_name in logger_names:
                    item = logging.getLogger(logger_name)
                    for handler in item.handlers[:]:
                        item.removeHandler(handler)
                        handler.close()


if __name__ == "__main__":
    unittest.main()
