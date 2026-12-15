"""Test WAV decoding, stereo balance, and Qt playback without real output."""

from io import BytesIO
import os
from threading import Event
import unittest
from unittest.mock import Mock, patch
import wave
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication
from PySide6.QtMultimedia import QAudioFormat, QtAudio

from src import voice_audio as audio


def wav_data(width=2):
    output = BytesIO()
    with wave.open(output, 'wb') as target:
        target.setnchannels(1)
        target.setsampwidth(width)
        target.setframerate(24000)
        target.writeframes(b'\0' * width * 240)
    return output.getvalue()


class FakeSink(QObject):
    @property
    def stateChanged(self):
        # Playback must work without connecting the enum signal which fails
        # argument conversion on the reported Windows/PySide configuration.
        raise AssertionError('stateChanged must not be connected')

    def __init__(self, error):
        super().__init__()
        self._state = QtAudio.State.StoppedState
        self._error = error
        self.stopped = False
        self.played = b''

    def start(self, buffer):
        self.played = bytes(buffer.readAll())
        self._state = QtAudio.State.ActiveState
        QTimer.singleShot(1, self.finish)

    def finish(self):
        self._state = (QtAudio.State.IdleState if self._error == QtAudio.Error.NoError
                       else QtAudio.State.StoppedState)

    def state(self):
        return self._state

    def error(self):
        return self._error

    def setVolume(self, volume):
        self.volume = volume

    def stop(self):
        self.stopped = True


class VoiceAudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_device_ids_and_descriptions_and_default_selection(self):
        device = Mock()
        device.id.return_value = b'headphones'
        device.description.return_value = 'Headphones'
        device.isNull.return_value = False
        with patch.object(audio.QMediaDevices, 'audioOutputs', return_value=[device]), \
                patch.object(audio.QMediaDevices, 'defaultAudioOutput', return_value=device):
            identifier = b'headphones'.hex()
            self.assertEqual(audio.audio_output_devices(), [(identifier, 'Headphones')])
            self.assertIs(audio.resolve_audio_device(identifier), device)
            self.assertIs(audio.resolve_audio_device(''), device)
            with self.assertRaisesRegex(RuntimeError, '見つかりません'):
                audio.resolve_audio_device('missing')

    def test_no_default_output_reports_failure(self):
        device = Mock()
        device.isNull.return_value = True
        with patch.object(audio.QMediaDevices, 'defaultAudioOutput', return_value=device):
            with self.assertRaisesRegex(RuntimeError, 'ありません'):
                audio.resolve_audio_device('')

    def test_wav_header_is_removed_and_pcm_format_is_preserved(self):
        pcm, fmt = audio.wav_pcm(wav_data())
        self.assertEqual(pcm, b'\0' * 480)
        self.assertEqual(fmt.sampleRate(), 24000)
        self.assertEqual(fmt.channelCount(), 1)
        self.assertEqual(fmt.sampleFormat(), QAudioFormat.SampleFormat.Int16)
        with self.assertRaises(ValueError):
            audio.wav_pcm(wav_data(width=3))

    def test_completion_without_state_signal_still_stops_and_returns(self):
        self.check_playback(QtAudio.Error.NoError)

    def test_sink_failure_is_propagated_to_voice_worker(self):
        self.check_playback(QtAudio.Error.IOError)

    def check_playback(self, error):
        device = Mock()
        device.isFormatSupported.return_value = True
        sinks = []

        def create_sink(selected, fmt):
            self.assertIs(selected, device)
            sink = FakeSink(error)
            sinks.append(sink)
            return sink

        with patch.object(audio, 'resolve_audio_device', return_value=device) as resolve, \
                patch.object(audio, 'QAudioSink', side_effect=create_sink):
            if error == QtAudio.Error.NoError:
                audio.play_wav(wav_data(), 'chosen-id', 35)
            else:
                with self.assertRaisesRegex(RuntimeError, '音声再生に失敗'):
                    audio.play_wav(wav_data(), 'chosen-id')
            resolve.assert_called_once_with('chosen-id')
        self.assertEqual(sinks[0].played, b'\0' * 480)
        self.assertTrue(sinks[0].stopped)
        self.assertEqual(sinks[0].volume, 0.35 if error == QtAudio.Error.NoError else 1)

    def test_mono_pan_routes_left_and_right_and_preserves_center(self):
        pcm, fmt = audio.wav_pcm(wav_data())
        pcm = np.array([1000, -1000, 32767, -32768], dtype='<i2').tobytes()
        unchanged, center = audio.apply_pan(pcm, fmt, 0)
        self.assertEqual(unchanged, pcm)
        self.assertEqual(center.channelCount(), 1)
        for pan, expected in (
            (-100, [[1000, 0], [-1000, 0], [32767, 0], [-32768, 0]]),
            (100, [[0, 1000], [0, -1000], [0, 32767], [0, -32768]]),
            (50, [[500, 1000], [-500, -1000], [16384, 32767], [-16384, -32768]]),
        ):
            result, panned = audio.apply_pan(pcm, fmt, pan)
            self.assertEqual(np.frombuffer(result, dtype='<i2').reshape(-1, 2).tolist(), expected)
            self.assertEqual(panned.channelCount(), 2)
            self.assertEqual(panned.sampleRate(), 24000)
        self.assertEqual(fmt.channelCount(), 1)

    def test_stereo_and_unsigned_pan_keep_silence_correct(self):
        _, fmt = audio.wav_pcm(wav_data())
        fmt.setChannelCount(2)
        pcm = np.array([[100, -200], [-300, 400]], dtype='<i2').tobytes()
        result, _ = audio.apply_pan(pcm, fmt, -100)
        self.assertEqual(np.frombuffer(result, dtype='<i2').tolist(), [100, 0, -300, 0])
        fmt.setSampleFormat(QAudioFormat.SampleFormat.UInt8)
        result, _ = audio.apply_pan(bytes([128, 128, 255, 0]), fmt, 100)
        self.assertEqual(list(result), [128, 128, 128, 0])

    def test_cancel_before_audio_device_open(self):
        stop = Event()
        stop.set()
        with patch.object(audio, 'resolve_audio_device') as resolve:
            audio.play_wav(wav_data(), stop_event=stop)
            resolve.assert_not_called()

    def test_unsupported_format_does_not_start_sink(self):
        device = Mock()
        device.isFormatSupported.return_value = False
        with patch.object(audio, 'resolve_audio_device', return_value=device), \
                patch.object(audio, 'QAudioSink') as sink:
            with self.assertRaisesRegex(RuntimeError, '形式に対応していません'):
                audio.play_wav(wav_data(), 'chosen-id')
            sink.assert_not_called()


if __name__ == '__main__':
    unittest.main()
