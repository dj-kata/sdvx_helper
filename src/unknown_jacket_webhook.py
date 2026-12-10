"""未登録ジャケット情報を開発用 Discord Webhook へ送信する。"""
from __future__ import annotations

import io
import json
import os
import sys
import threading
import traceback
from pathlib import Path
from typing import Optional

import imagehash
import requests
from PIL import Image

from src.classes import difficulty
from src.jacket_webhook_config import (
    EDIT_MISSING_HASH_URL_ENV,
    RESULT_UNKNOWN_ADV_URL_ENV,
    RESULT_UNKNOWN_APPEND_URL_ENV,
    RESULT_UNKNOWN_EXH_URL_ENV,
    RESULT_UNKNOWN_NOV_URL_ENV,
    SIDECAR_NAME,
    read_webhook_settings,
)
from src.logger import get_logger

logger = get_logger(__name__)

RESULT_UNKNOWN_ROUTE_BY_DIFF = {
    difficulty.novice: RESULT_UNKNOWN_NOV_URL_ENV,
    difficulty.advanced: RESULT_UNKNOWN_ADV_URL_ENV,
    difficulty.exhaust: RESULT_UNKNOWN_EXH_URL_ENV,
    difficulty.maximum: RESULT_UNKNOWN_APPEND_URL_ENV,
}

RESULT_UNKNOWN_CROP_RECT = (42, 860, 42 + 757, 860 + 335)

_sent_keys: set[tuple[str, str, str]] = set()
_sent_lock = threading.Lock()


def _webhook_url(env_name: str) -> str:
    # Windowsのショートカットなどで作業ディレクトリが異なる場合も、
    # 配布版は実行ファイルの横から設定を読む。
    base = Path(sys.executable).parent if getattr(sys, 'frozen', False) else Path(__file__).resolve().parents[1]
    for filename in ('.env', SIDECAR_NAME):
        try:
            settings = read_webhook_settings(base / filename)
        except (OSError, UnicodeError):
            logger.warning("ジャケット通知設定を読み込めません: %s", filename)
            continue
        if env_name in settings:
            return settings[env_name]
    return os.environ.get(env_name, '').strip()


def jacket_hash_hex(jacket_img: Image.Image | None) -> Optional[str]:
    if jacket_img is None:
        return None
    try:
        return str(imagehash.average_hash(jacket_img))
    except Exception:
        logger.warning(f"ジャケットhash計算失敗:\n{traceback.format_exc()}")
        return None


def crop_unknown_result_attachment(screen: Image.Image | None) -> Image.Image | None:
    if screen is None:
        return None
    try:
        return screen.crop(RESULT_UNKNOWN_CROP_RECT)
    except Exception:
        logger.warning(f"未登録ジャケット添付画像の切り出し失敗:\n{traceback.format_exc()}")
        return None


def has_matching_jacket_hash(
    song_database,
    title: str,
    diff: difficulty,
    jacket_img: Image.Image | None,
    threshold: int = 10,
) -> bool:
    """指定譜面の登録済みhashが、今回のジャケット画像と一致扱いできるか。"""
    if jacket_img is None:
        return False
    try:
        info = song_database.get_song_info(title)
        if not info:
            return False
        hash_hex = info.get_jacket_hash(diff)
        if not hash_hex:
            return False
        current_hash = imagehash.average_hash(jacket_img)
        return abs(imagehash.hex_to_hash(hash_hex) - current_hash) < threshold
    except Exception:
        logger.warning(f"ジャケットhash一致確認失敗:\n{traceback.format_exc()}")
        return False


def _difficulty_label(diff: difficulty | None) -> str:
    if diff is None:
        return 'UNKNOWN'
    return diff.to_db_key() if diff == difficulty.maximum else str(diff)


def _image_to_png_bytes(image: Image.Image | None) -> bytes | None:
    if image is None:
        return None
    try:
        buf = io.BytesIO()
        image.save(buf, format='PNG')
        return buf.getvalue()
    except Exception:
        logger.warning(f"Webhook添付画像エンコード失敗:\n{traceback.format_exc()}")
        return None


def _post_unknown_jacket(
    url: str,
    route_name: str,
    diff: difficulty,
    hash_hex: str,
    version: str,
    attachment_img: Image.Image | None,
) -> bool:
    content = (
        f"- hash: `{hash_hex}`\n"
        f"- difficulty: {_difficulty_label(diff)}, sdvx_helper: {version}"
    )
    payload = {
        'content': content,
        'allowed_mentions': {'parse': []},
    }
    image_bytes = _image_to_png_bytes(attachment_img)
    try:
        if image_bytes:
            resp = requests.post(
                url,
                data={'payload_json': json.dumps(payload, ensure_ascii=False)},
                files={'files[0]': (f'unknown_jacket_{hash_hex}.png', image_bytes, 'image/png')},
                timeout=15,
            )
        else:
            resp = requests.post(url, json=payload, timeout=15)
        ok = 200 <= resp.status_code < 300
        if ok:
            logger.info(f"未登録ジャケットWebhook送信完了: {route_name} {hash_hex}")
        else:
            logger.warning(
                f"未登録ジャケットWebhook送信失敗: {route_name} "
                f"HTTP {resp.status_code}"
            )
        return ok
    except requests.RequestException as exc:
        # リクエスト例外の本文にはWebhookトークン付きURLが入ることがある。
        logger.warning("未登録ジャケットWebhook送信エラー: %s %s", route_name, type(exc).__name__)
        return False


def _post_unknown_jacket_and_release_on_failure(
    url: str,
    route_name: str,
    diff: difficulty,
    hash_hex: str,
    version: str,
    attachment_img: Image.Image | None,
    key: tuple[str, str, str],
) -> None:
    ok = _post_unknown_jacket(
        url,
        route_name,
        diff,
        hash_hex,
        version,
        attachment_img,
    )
    if not ok:
        with _sent_lock:
            _sent_keys.discard(key)


def post_unknown_result_jacket(
    diff: difficulty | None,
    jacket_img: Image.Image | None,
    screen: Image.Image | None,
    version: str,
) -> bool:
    """リザルト画面で曲名認識できなかったジャケットを送信する。"""
    if diff is None:
        logger.info("未登録ジャケットWebhookスキップ: 難易度なし")
        return False

    env_name = RESULT_UNKNOWN_ROUTE_BY_DIFF.get(diff)
    if not env_name:
        logger.info(f"未登録ジャケットWebhookスキップ: 未対応難易度 diff={diff}")
        return False
    url = _webhook_url(env_name)
    if not url:
        logger.info(f"未登録ジャケットWebhookスキップ: {env_name} 未設定")
        return False

    hash_hex = jacket_hash_hex(jacket_img)
    if not hash_hex:
        logger.info("未登録ジャケットWebhookスキップ: ジャケット画像/hashなし")
        return False

    route_name = env_name.removesuffix('_WEBHOOK_URL')
    key = (route_name, _difficulty_label(diff), hash_hex)
    with _sent_lock:
        if key in _sent_keys:
            logger.info(f"未登録ジャケットWebhookスキップ: 送信済み {route_name} {hash_hex}")
            return False
        _sent_keys.add(key)

    attachment = crop_unknown_result_attachment(screen) or jacket_img
    threading.Thread(
        target=_post_unknown_jacket_and_release_on_failure,
        args=(url, route_name, diff, hash_hex, version, attachment, key),
        daemon=True,
        name='UnknownJacketWebhookThread',
    ).start()
    return True


def post_missing_hash_from_edit(
    diff: difficulty | None,
    jacket_img: Image.Image | None,
    version: str,
) -> bool:
    """スコアビューワ編集登録でDBにhashが無い譜面のジャケットを送信する。"""
    if diff is None:
        logger.info("編集登録ジャケットWebhookスキップ: 難易度なし")
        return False

    url = _webhook_url(EDIT_MISSING_HASH_URL_ENV)
    if not url:
        logger.info(f"編集登録ジャケットWebhookスキップ: {EDIT_MISSING_HASH_URL_ENV} 未設定")
        return False

    hash_hex = jacket_hash_hex(jacket_img)
    if not hash_hex:
        logger.info("編集登録ジャケットWebhookスキップ: ジャケット画像/hashなし")
        return False

    route_name = EDIT_MISSING_HASH_URL_ENV.removesuffix('_WEBHOOK_URL')
    key = (route_name, _difficulty_label(diff), hash_hex)
    with _sent_lock:
        if key in _sent_keys:
            logger.info(f"編集登録ジャケットWebhookスキップ: 送信済み {hash_hex}")
            return False
        _sent_keys.add(key)

    threading.Thread(
        target=_post_unknown_jacket_and_release_on_failure,
        args=(url, route_name, diff, hash_hex, version, jacket_img, key),
        daemon=True,
        name='MissingJacketHashWebhookThread',
    ).start()
    return True
