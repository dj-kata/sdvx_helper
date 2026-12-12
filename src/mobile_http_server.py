"""スマホ向けスコア閲覧HTTPサーバ。"""

from __future__ import annotations

import json
import mimetypes
import socket
import threading
from contextlib import nullcontext
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from src.logger import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class _Response:
    status: HTTPStatus
    body: bytes
    content_type: str
    cache_control: str | None = None


class _MobileThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    allow_reuse_address = True


class MobileScoreHTTPServer:
    """ResultDatabase の内容をLAN内ブラウザへ配信する軽量HTTPサーバ。"""

    def __init__(self, result_database, host: str = "0.0.0.0", port: int = 8787):
        self.result_database = result_database
        self.host = host
        self.port = int(port)
        self.httpd: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self._stopping = threading.Event()

    def start(self):
        if self.httpd is not None:
            return
        self._stopping.clear()

        handler = self._make_handler()
        try:
            self.httpd = _MobileThreadingHTTPServer((self.host, self.port), handler)
        except OSError as e:
            logger.error(f"スマホ向けHTTPサーバ起動失敗: {self.host}:{self.port} {e}")
            self.httpd = None
            return

        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            name="MobileScoreHTTPServer",
            daemon=True,
        )
        self.thread.start()
        logger.info(f"スマホ向けHTTPサーバ起動: http://{self.host}:{self.port}/")

    def stop(self):
        if self.httpd is None:
            return
        self._stopping.set()
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception as e:
            logger.error(f"スマホ向けHTTPサーバ停止エラー: {e}")
        finally:
            self.httpd = None
            self.thread = None
            logger.info("スマホ向けHTTPサーバ停止")

    def _make_handler(self):
        result_database = self.result_database
        stopping = self._stopping

        class Handler(BaseHTTPRequestHandler):
            server_version = "SDVXHelperMobileHTTP/1.0"

            def log_message(self, format, *args):
                logger.debug("HTTP " + format, *args)

            def do_GET(self):
                if stopping.is_set():
                    self._safe_send_error(HTTPStatus.SERVICE_UNAVAILABLE, "server stopping")
                    return

                parsed = urlparse(self.path)
                path = unquote(parsed.path)
                query = parse_qs(parsed.query)

                try:
                    if path == "/" or path == "/index.html":
                        self._send_response(self._file_response(Path("template") / "mobile_score_viewer.html"))
                    elif path.startswith("/api/"):
                        self._handle_api(path, query)
                    elif path.startswith("/jackets/"):
                        self._send_response(self._file_response(Path("jackets") / Path(path).name))
                    elif path.startswith("/resources/"):
                        self._send_response(self._file_response(Path("resources") / Path(path).name))
                    else:
                        self._send_response(self._error_response(HTTPStatus.NOT_FOUND, "not found"))
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    logger.debug(f"HTTPクライアント切断: {path}")
                except socket.timeout:
                    logger.debug(f"HTTPクライアントタイムアウト: {path}")
                except Exception as e:
                    logger.error(f"スマホ向けHTTPリクエストエラー: {e}")
                    self._safe_send_error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal error")

            def _handle_api(self, path: str, query: dict[str, list[str]]):
                # リザルト登録と共有するロックは応答データの確定まで。通信待ちを含めない。
                lock = getattr(result_database, "_mobile_api_lock", None)
                with lock if lock is not None else nullcontext():
                    response = self._api_response(path, query)
                self._send_response(response)

            def _api_response(self, path: str, query: dict[str, list[str]]) -> _Response:
                if path == "/api/folders":
                    return self._json_response(result_database.get_mobile_folders_data())
                if path.startswith("/api/folders/level/"):
                    level_text = path.rsplit("/", 1)[-1]
                    return self._json_response(result_database.get_mobile_level_folder_data(int(level_text)))
                if path == "/api/folders/vf":
                    return self._json_response(result_database.get_mobile_vf_folder_data())
                if path == "/api/folders/current":
                    return self._json_response(result_database.get_mobile_current_folder_data())
                if path == "/api/folders/saved-images":
                    return self._json_response(result_database.get_mobile_saved_images_data())
                if path == "/api/folders/receipt":
                    return self._json_response(result_database.get_mobile_receipt_data())
                if path == "/api/history":
                    limit = int((query.get("limit") or ["200"])[0])
                    offset = int((query.get("offset") or ["0"])[0])
                    return self._json_response(result_database.get_mobile_history_data(limit, offset))
                if path.startswith("/api/result-images/"):
                    image_id = path.rsplit("/", 1)[-1]
                    image_path = result_database.get_mobile_result_image_path(image_id)
                    if image_path is None:
                        return self._error_response(HTTPStatus.NOT_FOUND, "image not found")
                    else:
                        cache_control = "no-store" if image_id.startswith("session-") else "no-cache"
                        return self._file_response(image_path, cache_control=cache_control)
                if path == "/api/combined-result-image":
                    image_ids = []
                    for value in query.get("ids", []):
                        image_ids.extend([item for item in value.split(",") if item])
                    body = result_database.generate_mobile_combined_result_image(image_ids)
                    if body is None:
                        return self._error_response(HTTPStatus.NOT_FOUND, "image not found")
                    else:
                        return _Response(
                            HTTPStatus.OK,
                            body,
                            "image/jpeg",
                            cache_control="no-store",
                        )
                if path == "/api/receipt-images/v2":
                    return _Response(
                        HTTPStatus.OK,
                        result_database.generate_mobile_v2_receipt_image(),
                        "image/png",
                        cache_control="no-store",
                    )
                if path == "/api/receipt-images/v1":
                    return self._file_response(Path("out") / "summary_full.png", cache_control="no-store")
                if path.startswith("/api/charts/"):
                    chart_id = path.rsplit("/", 1)[-1]
                    data = result_database.get_mobile_chart_detail_data(chart_id)
                    if data is None:
                        return self._error_response(HTTPStatus.NOT_FOUND, "chart not found")
                    else:
                        return self._json_response(data)
                return self._error_response(HTTPStatus.NOT_FOUND, "api not found")

            def _json_response(self, data: dict):
                body = json.dumps(data, ensure_ascii=False).encode("utf-8")
                return _Response(
                    HTTPStatus.OK,
                    body,
                    "application/json; charset=utf-8",
                    cache_control="no-store",
                )

            def _file_response(self, path: Path, *, cache_control: str = "no-cache"):
                if not path.exists() or not path.is_file():
                    return self._error_response(HTTPStatus.NOT_FOUND, "file not found")
                body = path.read_bytes()
                content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
                if path.suffix.lower() == ".html":
                    content_type = "text/html; charset=utf-8"
                return _Response(
                    HTTPStatus.OK,
                    body,
                    content_type,
                    cache_control=cache_control,
                )

            def _error_response(self, status: HTTPStatus, message: str):
                body = json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")
                return _Response(status, body, "application/json; charset=utf-8")

            def _safe_send_error(self, status: HTTPStatus, message: str):
                try:
                    self._send_response(self._error_response(status, message))
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    pass

            def _send_response(self, response: _Response):
                self.send_response(response.status)
                self.send_header("Content-Type", response.content_type)
                if response.cache_control:
                    self.send_header("Cache-Control", response.cache_control)
                self.send_header("Content-Length", str(len(response.body)))
                self.end_headers()
                self.wfile.write(response.body)

        return Handler
