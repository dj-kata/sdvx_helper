"""Default settings and event names for VOICEVOX guidance."""

VOICE_DEFAULTS = {
    'enable_voice_guidance': False,
    'voice_startup': True,
    'voice_personal_best': True,
    'voice_result_saved': True,
    'voice_errors': True,
    'voice_shutdown': True,
    'voicevox_url': 'http://127.0.0.1:50021',
    'voicevox_speaker_id': 1,
    'voice_output_device': '',
    'voice_volume': 100,
    'voice_pan': 0,
}

VOICE_EVENTS = ('startup', 'personal_best', 'result_saved', 'errors', 'shutdown')
