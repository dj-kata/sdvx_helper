"""Queued VOICEVOX synthesis and audio playback."""

import json
import queue
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from src.classes import clear_lamp
from src.logger import get_logger
from src.voice_audio import play_wav
from src.voice_settings import VOICE_DEFAULTS

logger = get_logger(__name__)

STARTUP_MESSAGE = 'SDVXヘルパーを起動しました'
SHUTDOWN_MESSAGE = 'SDVXヘルパーを終了しました'
RESULT_SAVED_MESSAGE = 'リザルトを保存しました'
OBS_CONTROL_WARNING = 'OBSに接続できません。OBSの起動とOBS制御設定を確認してください'
SPOUT_WARNING = 'Spoutの映像を受信できません。OBSの起動とSpout送信設定を確認してください'

LAMP_ANNOUNCEMENTS = {
    clear_lamp.clear: '初クリア',
    clear_lamp.exc: '初エクセッシブクリア',
    clear_lamp.maxxive: '初マキシブ',
    clear_lamp.uc: '初アルティメットチェーン',
    clear_lamp.puc: '初パーフェクトアルティメットチェーン',
}


def personal_best_announcements(result, pre_score, pre_exscore, pre_lamp):
    """Announce improvements to saveable SDVX bests, not initial scores."""
    messages = []
    if (result.lamp in LAMP_ANNOUNCEMENTS
            and (pre_lamp is None or result.lamp > pre_lamp)):
        messages.append(LAMP_ANNOUNCEMENTS[result.lamp])
    if pre_score and result.score is not None and result.score > pre_score:
        messages.append('スコア更新')
    if pre_exscore and result.exscore is not None and result.exscore > pre_exscore:
        messages.append('EXスコア更新')
    return messages


def synthesize(text, url, speaker):
    """Use the engine's audio_query and synthesis endpoints to obtain WAV bytes."""
    query_url = f'{url}/audio_query?{urlencode({"text": text, "speaker": speaker})}'
    with urlopen(Request(query_url, data=b'', method='POST'), timeout=2) as response:
        query = json.load(response)
    request = Request(
        f'{url}/synthesis?{urlencode({"speaker": speaker})}',
        data=json.dumps(query).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST',
    )
    with urlopen(request, timeout=5) as response:
        return response.read()


def start_voice_preview(url, speaker, device_id='', volume=100, pan=0):
    """Preview current controls without changing the stored settings."""
    text = 'SDVXヘルパーの音声案内をテストしています'

    def run():
        try:
            play_wav(synthesize(text, url, speaker), device_id, volume, pan)
        except Exception:
            logger.exception('VOICEVOXテスト再生に失敗しました（エンジンの起動と設定を確認してください）')
            threading.current_thread().failed = True

    worker = threading.Thread(target=run, name='voice-preview', daemon=True)
    worker.failed = False
    worker.start()
    return worker


class VoiceGuidance:
    def __init__(self, config):
        self._lock = threading.RLock()
        self._queue = queue.Queue(maxsize=32)
        self._generation = 0
        self._closing = False
        self._exit_cancel = threading.Event()
        self._playing = False
        self._active_obs_errors = set()
        self._connection_thread = None
        self.set_config(config)
        self._worker = threading.Thread(target=self._run, name='voice-guidance', daemon=True)
        self._worker.start()

    def set_config(self, config):
        with self._lock:
            self._settings = {key: getattr(config, key, default) for key, default in VOICE_DEFAULTS.items()}
            if not self._settings['enable_voice_guidance'] or not self._settings['voice_errors']:
                self._active_obs_errors.clear()
            self._generation += 1
            self._connection_available = None
            self._next_connection_check = 0

    def poll_connection(self):
        """Return the last probe result and schedule at most one background probe."""
        with self._lock:
            if self._closing or not self._settings['enable_voice_guidance']:
                return None
            if (time.monotonic() >= self._next_connection_check
                    and (self._connection_thread is None or not self._connection_thread.is_alive())):
                self._next_connection_check = time.monotonic() + 5
                self._connection_thread = threading.Thread(
                    target=self._check_connection,
                    args=(self._generation, self._settings['voicevox_url'].rstrip('/')),
                    name='voicevox-connection', daemon=True,
                )
                self._connection_thread.start()
            return self._connection_available

    def _check_connection(self, generation, url):
        try:
            with urlopen(f'{url}/version', timeout=2) as response:
                version = json.load(response)
            available = isinstance(version, str) and bool(version)
        except Exception:
            available = False
        with self._lock:
            if generation == self._generation and not self._closing:
                self._connection_available = available

    def announce(self, category, text):
        with self._lock:
            if (self._closing or not self._settings['enable_voice_guidance']
                    or not self._settings['voice_' + category]):
                return
            try:
                self._queue.put_nowait((self._generation, text, self._settings.copy()))
            except queue.Full:
                logger.warning('音声案内キューが満杯のため案内を省略しました')

    def obs_status(self, *, obs_required, obs_connected,
                   spout_enabled, spout_connected):
        with self._lock:
            if not self._settings['enable_voice_guidance'] or not self._settings['voice_errors']:
                self._active_obs_errors.clear()
                return
            errors = set()
            if obs_required and not obs_connected:
                errors.add('obs_control')
                if 'obs_control' not in self._active_obs_errors:
                    self.announce('errors', OBS_CONTROL_WARNING)
            if spout_enabled and not spout_connected:
                errors.add('spout')
                if 'spout' not in self._active_obs_errors:
                    self.announce('errors', SPOUT_WARNING)
            self._active_obs_errors = errors

    def personal_best(self, result, pre_score, pre_exscore, pre_lamp):
        for text in personal_best_announcements(result, pre_score, pre_exscore, pre_lamp):
            self.announce('personal_best', text)

    def shutdown(self):
        """Drop pending play messages and finish with the optional exit announcement."""
        with self._lock:
            if self._closing:
                return
            self._generation += 1
            while True:
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                except queue.Empty:
                    break
            if self._connection_available is not False:
                self.announce('shutdown', SHUTDOWN_MESSAGE)
            self._closing = True

    def is_finished(self):
        return not self._worker.is_alive()

    def cancel_shutdown(self):
        """Abandon a slow synthesis response and stop any in-flight audio."""
        with self._lock:
            if not self._exit_cancel.is_set():
                self._generation += 1
                self._exit_cancel.set()
            return not self._playing

    def _run(self):
        cache = {}
        while True:
            try:
                generation, text, settings = self._queue.get(timeout=0.1)
            except queue.Empty:
                with self._lock:
                    if self._closing and self._queue.empty():
                        return
                continue
            try:
                with self._lock:
                    if generation != self._generation:
                        continue
                key = (settings['voicevox_url'].rstrip('/'), settings['voicevox_speaker_id'], text)
                if key not in cache:
                    wav = synthesize(text, key[0], key[1])
                    if len(cache) >= 64:
                        cache.clear()
                    cache[key] = wav
                with self._lock:
                    if generation != self._generation:
                        continue
                    self._playing = True
                try:
                    play_wav(cache[key], settings['voice_output_device'],
                             settings['voice_volume'], settings['voice_pan'], stop_event=self._exit_cancel)
                finally:
                    with self._lock:
                        self._playing = False
            except Exception:
                logger.exception('VOICEVOX音声案内に失敗しました（エンジンの起動と設定を確認してください）')
            finally:
                self._queue.task_done()
