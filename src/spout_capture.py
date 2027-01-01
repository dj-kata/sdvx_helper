"""Spout texture receiver adapted from dj-kata/inf_daken_counter_obsw."""

from __future__ import annotations

import ctypes
import sys
import threading
import time

import numpy as np

from src.logger import get_logger

logger = get_logger(__name__)

RETRY_INTERVAL = 2.0
FRAME_TIMEOUT = 5.0
FALLBACK_FRAME_INTERVAL = 0.1
GL_TEXTURE_2D = 0x0DE1
GL_RGBA = 0x1908
GL_UNSIGNED_BYTE = 0x1401
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_MAG_FILTER = 0x2800
GL_LINEAR = 0x2601


class SpoutCapture:
    """Receive RGB frames on a worker thread without blocking the Qt loop."""

    def __init__(self):
        self._thread = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._sender_name = ""
        self._last_status = None
        self._connected = False
        self._latest_frame = None
        self._generation = self._sequence = 0
        self._sample_at = None
        self._sample_sender_new = False
        self._surface = None

    @staticmethod
    def dependency_error():
        if not sys.platform.startswith("win"):
            return "Spout入力はWindows専用です"
        try:
            import SpoutGL  # noqa: F401
        except Exception as exc:
            return f"SpoutGLを読み込めません: {exc}"
        return None

    def start(self, sender_name: str):
        sender_name = str(sender_name or "Spout_OBS_Filter").strip() or "Spout_OBS_Filter"
        if (self._thread and self._thread.is_alive() and not self._stop_event.is_set()
                and sender_name == self._sender_name):
            return False
        if not self.stop():
            self._emit_status("error", "Spout受信スレッドを停止できませんでした")
            return False
        self._sender_name = sender_name
        with self._lock:
            self._last_status = None
            self._connected = False
            self._latest_frame = None
            self._sample_sender_new = False
        error = self.dependency_error()
        if error:
            self._emit_status("error", error)
            return False
        try:
            from PySide6.QtGui import QOffscreenSurface

            self._surface = QOffscreenSurface()
            self._surface.create()
            if not self._surface.isValid():
                raise RuntimeError("OpenGLオフスクリーンサーフェスを作成できません")
        except Exception as exc:
            self._surface = None
            self._emit_status("error", f"Spout受信初期化エラー: {exc}")
            return False
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="sdvx-spout",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self):
        thread = self._thread
        self._stop_event.set()
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        stopped = thread is None or not thread.is_alive()
        if stopped:
            self._thread = None
            self._surface = None
            with self._lock:
                self._connected = False
                self._latest_frame = None
                self._sample_sender_new = False
        return stopped

    def get_latest_frame(self):
        with self._lock:
            return self._latest_frame

    def latest_sample(self):
        """Return the same cached frame with capture identity, without another read."""
        with self._lock:
            return self._latest_frame, (self._generation, self._sequence), self._sample_at

    def latest_sample_evidence(self):
        """Atomically report cached pixels, acquisition identity/time and evidence.

        The legacy latest_sample() contract still counts *all* readbacks.
        sender_new is true only for a readback whose receiveTexture succeeded
        with the sender's isFrameNew notification, and is invalidated on
        disconnect/texture reconfiguration.  An unchanged image can be new;
        periodic GPU rereads alone never prove a new sender frame.
        """
        with self._lock:
            return (self._latest_frame, (self._generation, self._sequence),
                    self._sample_at, self._sample_sender_new, self._connected)

    @property
    def is_connected(self):
        with self._lock:
            return self._connected

    def current_status(self):
        with self._lock:
            return self._last_status

    def _emit_status(self, kind: str, message: str):
        current = (kind, message)
        with self._lock:
            if current == self._last_status:
                return
            self._last_status = current
        if kind == "error":
            logger.error(message)
        else:
            logger.info(message)

    def _run(self):
        while not self._stop_event.is_set():
            try:
                self._receive()
            except Exception as exc:
                if not self._stop_event.is_set():
                    self._emit_status(
                        "error", f"Spout受信エラー: {exc}（{RETRY_INTERVAL:g}秒後に再試行）"
                    )
                    logger.debug("Spout受信エラー詳細", exc_info=True)
            finally:
                with self._lock:
                    self._connected = False
                    self._latest_frame = None
                    self._sample_sender_new = False
            if self._stop_event.wait(RETRY_INTERVAL):
                break

    def _receive(self):
        """Run one receiver session; release GL resources before retrying."""
        context = None
        texture = ctypes.c_uint()
        gl = None
        try:
            import SpoutGL
            from PySide6.QtGui import QOpenGLContext

            surface = self._surface
            if surface is None or not surface.isValid():
                raise RuntimeError("OpenGLオフスクリーンサーフェスが無効です")

            context = QOpenGLContext()
            context.setFormat(surface.format())
            if not context.create() or not context.makeCurrent(surface):
                raise RuntimeError("OpenGLコンテキストを作成できません")

            gl = ctypes.WinDLL("opengl32")
            gl.glGenTextures.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
            gl.glGenTextures.restype = None
            gl.glDeleteTextures.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
            gl.glDeleteTextures.restype = None
            gl.glBindTexture.argtypes = [ctypes.c_uint, ctypes.c_uint]
            gl.glBindTexture.restype = None
            gl.glTexParameteri.argtypes = [ctypes.c_uint, ctypes.c_uint, ctypes.c_int]
            gl.glTexParameteri.restype = None
            gl.glTexImage2D.argtypes = [
                ctypes.c_uint,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_void_p,
            ]
            gl.glTexImage2D.restype = None
            gl.glGetTexImage.argtypes = [
                ctypes.c_uint,
                ctypes.c_int,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_void_p,
            ]
            gl.glGetTexImage.restype = None

            gl.glGenTextures(1, ctypes.byref(texture))
            if not texture.value:
                raise RuntimeError("OpenGLテクスチャを作成できません")
            gl.glBindTexture(GL_TEXTURE_2D, texture.value)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR)
            gl.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR)
            gl.glTexImage2D(
                GL_TEXTURE_2D,
                0,
                GL_RGBA,
                1,
                1,
                0,
                GL_RGBA,
                GL_UNSIGNED_BYTE,
                None,
            )

            with SpoutGL.SpoutReceiver() as receiver:
                receiver.setReceiverName(self._sender_name)
                pixels = None
                texture_size = None
                connected = False
                next_sender_check = 0.0
                last_receive_at = time.monotonic()
                last_read_at = None
                fallback_reported = False
                self._emit_status("waiting", f"Spout送信待ち: {self._sender_name}")

                while not self._stop_event.is_set():
                    result = receiver.receiveTexture(texture.value, GL_TEXTURE_2D, False, 0)
                    is_connected = bool(receiver.isConnected())
                    width = int(receiver.getSenderWidth())
                    height = int(receiver.getSenderHeight())

                    if is_connected != connected:
                        connected = is_connected
                        with self._lock:
                            self._connected = connected
                            self._sample_sender_new = False
                            if connected:
                                self._generation += 1
                            else:
                                self._latest_frame = None
                        if connected:
                            last_receive_at = time.monotonic()
                            last_read_at = None
                            self._emit_status(
                                "connected",
                                f"Spout接続: {self._sender_name}",
                            )
                        else:
                            self._emit_status("waiting", f"Spout送信待ち: {self._sender_name}")
                            pixels = None
                            texture_size = None

                    if not connected:
                        now = time.monotonic()
                        if now >= next_sender_check:
                            next_sender_check = now + 1.0
                            senders = [str(name) for name in receiver.getSenderList()]
                            if senders:
                                detected = ", ".join(senders[:5])
                                self._emit_status(
                                    "waiting",
                                    f"Spout送信待ち: {self._sender_name}（検出: {detected}）",
                                )
                        self._stop_event.wait(0.05)
                        continue

                    now = time.monotonic()
                    is_updated = bool(receiver.isUpdated())
                    is_frame_new = bool(receiver.isFrameNew())
                    if result and width > 0 and height > 0:
                        last_receive_at = now
                    else:
                        # Legacy consumers may retain the last image; automatic
                        # input must not be authorized after a failed receive.
                        with self._lock:
                            self._sample_sender_new = False
                        if now - last_receive_at >= FRAME_TIMEOUT:
                            raise TimeoutError(
                                f"接続中に{FRAME_TIMEOUT:g}秒間テクスチャを受信できませんでした "
                                f"(receiveTexture={bool(result)}, isFrameNew={is_frame_new}, "
                                f"isUpdated={is_updated}, size={width}x{height})"
                            )

                    size = (width, height)
                    if width <= 0 or height <= 0:
                        self._stop_event.wait(0.01)
                        continue

                    if is_updated or texture_size != size:
                        # A cached publication from the old texture is not
                        # current selection evidence while changing its size.
                        with self._lock:
                            self._sample_sender_new = False
                        gl.glBindTexture(GL_TEXTURE_2D, texture.value)
                        gl.glTexImage2D(
                            GL_TEXTURE_2D,
                            0,
                            GL_RGBA,
                            width,
                            height,
                            0,
                            GL_RGBA,
                            GL_UNSIGNED_BYTE,
                            None,
                        )
                        pixels = np.empty((height, width, 4), dtype=np.uint8)
                        texture_size = size
                        continue

                    fallback_due = (
                        last_read_at is None
                        or now - last_read_at >= FALLBACK_FRAME_INTERVAL
                    )
                    if result and pixels is not None and (is_frame_new or fallback_due):
                        if not is_frame_new and not fallback_reported:
                            logger.warning(
                                "isFrameNewが検出できないため定期読み取りへ切り替えます"
                            )
                            fallback_reported = True
                        gl.glBindTexture(GL_TEXTURE_2D, texture.value)
                        gl.glGetTexImage(
                            GL_TEXTURE_2D,
                            0,
                            GL_RGBA,
                            GL_UNSIGNED_BYTE,
                            pixels.ctypes.data_as(ctypes.c_void_p),
                        )
                        # Preserve the sender's size and orientation for ScreenReader.
                        rgb = np.ascontiguousarray(pixels[:, :, :3])
                        with self._lock:
                            self._latest_frame = rgb
                            self._sequence += 1
                            self._sample_at = now
                            self._sample_sender_new = is_frame_new
                        last_read_at = now

                    receiver.waitFrameSync(self._sender_name, 16)
        finally:
            if gl is not None and texture.value:
                try:
                    gl.glDeleteTextures(1, ctypes.byref(texture))
                except Exception:
                    pass
            if context is not None:
                try:
                    context.doneCurrent()
                except Exception:
                    pass
