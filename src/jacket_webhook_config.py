"""未登録ジャケット通知の設定をソース実行と配布ビルドで共用する。"""

from pathlib import Path

RESULT_UNKNOWN_NOV_URL_ENV = 'SDVX_HELPER_UNKNOWN_JACKET_RESULT_NOV_WEBHOOK_URL'
RESULT_UNKNOWN_ADV_URL_ENV = 'SDVX_HELPER_UNKNOWN_JACKET_RESULT_ADV_WEBHOOK_URL'
RESULT_UNKNOWN_EXH_URL_ENV = 'SDVX_HELPER_UNKNOWN_JACKET_RESULT_EXH_WEBHOOK_URL'
RESULT_UNKNOWN_APPEND_URL_ENV = 'SDVX_HELPER_UNKNOWN_JACKET_RESULT_APPEND_WEBHOOK_URL'
EDIT_MISSING_HASH_URL_ENV = 'SDVX_HELPER_MISSING_JACKET_HASH_EDIT_WEBHOOK_URL'

WEBHOOK_KEYS = (
    RESULT_UNKNOWN_NOV_URL_ENV,
    RESULT_UNKNOWN_ADV_URL_ENV,
    RESULT_UNKNOWN_EXH_URL_ENV,
    RESULT_UNKNOWN_APPEND_URL_ENV,
    EDIT_MISSING_HASH_URL_ENV,
)
SIDECAR_NAME = 'jacket_webhooks.env'


def read_webhook_settings(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding='utf-8-sig').splitlines()
    except FileNotFoundError:
        return {}

    settings = {}
    for raw in lines:
        key, sep, value = raw.strip().removeprefix('export ').partition('=')
        key = key.strip()
        if sep and key in WEBHOOK_KEYS:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1].strip()
            settings[key] = value
    return settings


def stage_webhook_settings(source: Path, build_dir: Path) -> None:
    """設定を配布アーカイブの外に置き、ローカル配布先にだけ同期できるようにする。"""
    settings = read_webhook_settings(source)
    build_dir.mkdir(parents=True, exist_ok=True)
    (build_dir / SIDECAR_NAME).write_text(
        ''.join(f'{key}={value}\n' for key, value in settings.items()),
        encoding='utf-8',
    )


if __name__ == '__main__':
    stage_webhook_settings(Path('.env'), Path('build'))
