"""スマホ向けスコア閲覧HTTPサーバ。"""

from __future__ import annotations

import socket
import threading
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from stream_helper_core.http_response import HTTPResponseHandler

from src.logger import get_logger

logger = get_logger(__name__)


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
            return False
        finally:
            self.httpd = None
            self.thread = None
            logger.info("スマホ向けHTTPサーバ停止")

    def _make_handler(self):
        result_database = self.result_database
        stopping = self._stopping

        class Handler(HTTPResponseHandler):
            server_version = "SDVXHelperMobileHTTP/1.0"

            def log_message(self, format, *args):
                logger.debug("HTTP " + format, *args)

            def do_GET(self):
                if stopping.is_set():
                    self.try_send_json_error(HTTPStatus.SERVICE_UNAVAILABLE, "server stopping")
                    return

                parsed = urlparse(self.path)
                path = unquote(parsed.path)
                query = parse_qs(parsed.query)

                try:
                    if path == "/" or path == "/index.html":
                        self.send_file(Path("template") / "mobile_score_viewer.html")
                    elif path.startswith("/api/"):
                        self._handle_api(path, query)
                    elif path.startswith("/jackets/"):
                        self.send_file(Path("jackets") / Path(path).name)
                    elif path.startswith("/resources/"):
                        self.send_file(Path("resources") / Path(path).name)
                    else:
                        self.send_json_error(HTTPStatus.NOT_FOUND, "not found")
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                    logger.debug(f"HTTPクライアント切断: {path}")
                except socket.timeout:
                    logger.debug(f"HTTPクライアントタイムアウト: {path}")
                except Exception as e:
                    logger.error(f"スマホ向けHTTPリクエストエラー: {e}")
                    self.try_send_json_error(HTTPStatus.INTERNAL_SERVER_ERROR, "internal error")

            def _handle_api(self, path: str, query: dict[str, list[str]]):
                lock = getattr(result_database, "_mobile_api_lock", None)
                if lock is None:
                    return self._handle_api_unlocked(path, query)
                with lock:
                    return self._handle_api_unlocked(path, query)

            def _handle_api_unlocked(self, path: str, query: dict[str, list[str]]):
                if path == "/api/folders":
                    self.send_json(result_database.get_mobile_folders_data())
                    return
                if path.startswith("/api/folders/level/"):
                    level_text = path.rsplit("/", 1)[-1]
                    self.send_json(result_database.get_mobile_level_folder_data(int(level_text)))
                    return
                if path == "/api/folders/vf":
                    self.send_json(result_database.get_mobile_vf_folder_data())
                    return
                if path == "/api/folders/current":
                    self.send_json(result_database.get_mobile_current_folder_data())
                    return
                if path == "/api/folders/saved-images":
                    self.send_json(result_database.get_mobile_saved_images_data())
                    return
                if path == "/api/folders/receipt":
                    self.send_json(result_database.get_mobile_receipt_data())
                    return
                if path == "/api/history":
                    limit = int((query.get("limit") or ["200"])[0])
                    offset = int((query.get("offset") or ["0"])[0])
                    self.send_json(result_database.get_mobile_history_data(limit, offset))
                    return
                if path.startswith("/api/result-images/"):
                    image_id = path.rsplit("/", 1)[-1]
                    image_path = result_database.get_mobile_result_image_path(image_id)
                    if image_path is None:
                        self.send_json_error(HTTPStatus.NOT_FOUND, "image not found")
                    else:
                        cache_control = "no-store" if image_id.startswith("session-") else "no-cache"
                        self.send_file(image_path, cache_control=cache_control)
                    return
                if path == "/api/combined-result-image":
                    image_ids = []
                    for value in query.get("ids", []):
                        image_ids.extend([item for item in value.split(",") if item])
                    body = result_database.generate_mobile_combined_result_image(image_ids)
                    if body is None:
                        self.send_json_error(HTTPStatus.NOT_FOUND, "image not found")
                    else:
                        self.send_body(
                            HTTPStatus.OK,
                            body,
                            "image/jpeg",
                            cache_control="no-store",
                        )
                    return
                if path == "/api/receipt-images/v2":
                    self.send_body(
                        HTTPStatus.OK,
                        result_database.generate_mobile_v2_receipt_image(),
                        "image/png",
                        cache_control="no-store",
                    )
                    return
                if path == "/api/receipt-images/v1":
                    self.send_file(Path("out") / "summary_full.png", cache_control="no-store")
                    return
                if path.startswith("/api/charts/"):
                    chart_id = path.rsplit("/", 1)[-1]
                    data = result_database.get_mobile_chart_detail_data(chart_id)
                    if data is None:
                        self.send_json_error(HTTPStatus.NOT_FOUND, "chart not found")
                    else:
                        self.send_json(data)
                    return
                self.send_json_error(HTTPStatus.NOT_FOUND, "api not found")

        return Handler
