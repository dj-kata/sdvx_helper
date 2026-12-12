"""ローカルDBの日次バックアップと設定の移行。"""
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3


def backup_database(filename, today=None):
    path = Path(filename)
    if not path.is_file():
        return
    folder = path.parent / "backups"
    folder.mkdir(exist_ok=True)
    dest = folder / f"sdvx_helper-{today or date.today()}.db"
    if dest.exists():
        return
    tmp = dest.with_suffix(".tmp")
    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(tmp)) as target:
        source.backup(target)
    tmp.replace(dest)
    for old in sorted(folder.glob("sdvx_helper-????-??-??.db"))[:-7]:
        old.unlink()


# 通信先や認証情報は移行せず、移行先の設定を維持する。
def portable_settings(config):
    excluded = {"websocket_password", "portal_token", "discord_rules", "discord_webhook_url",
                "rivals", "obs_control_settings", "websocket_host", "mobile_score_server_host",
                "mobile_score_server_enabled"}
    return {k: v for k, v in vars(config).items() if not k.startswith("_") and k not in excluded}


def read_settings(path, config):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid settings")
    changes = {}
    for key, current in portable_settings(config).items():
        if key not in data:
            continue
        value = data[key]
        if key.endswith("_geometry") or key == "screen_orientation_override":
            if value is not None and not isinstance(value, str):
                raise ValueError(key)
        elif type(value) is not type(current):
            raise ValueError(key)
        changes[key] = value
    if not changes:
        raise ValueError("No matching settings")
    return changes
