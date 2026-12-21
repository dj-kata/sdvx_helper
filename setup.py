"""
SDVX Helper - cx_Freeze build settings.
"""

import sys
import shutil
import os
import platform
from importlib.util import find_spec
from pathlib import Path

from cx_Freeze import Executable, setup
from cx_Freeze.command.build_exe import build_exe as cx_build_exe

from src.jacket_webhook_config import stage_webhook_settings


PROJECT_NAME = "sdvx_helper"
ENTRY_POINT = "sdvx_helper.pyw"
EXE_NAME = "sdvx_helper.exe" if sys.platform == "win32" else "sdvx_helper"
BUILD_DIR = "sdvx_helper"
FREEZE_BUILD_DIR = "build/sdvx_helper_freeze"
ICON_FILE = Path("src/icon.ico")
HMAC_KEY_ENV_NAME = "maya2_key"


def add_if_exists(include_files: list[tuple[str, str]], src: str, dst: str) -> None:
    path = Path(src)
    if path.exists():
        include_files.append((str(path), dst))


def read_dotenv_value(name: str, path: Path = Path(".env")) -> str:
    if not path.exists():
        return ""

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() != name:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        return value
    return ""


def add_portal_secret_if_available(include_files: list[tuple[str, str]]) -> None:
    key = os.environ.get(HMAC_KEY_ENV_NAME, "").strip() or read_dotenv_value(
        HMAC_KEY_ENV_NAME
    )
    if not key:
        print(
            "Warning: maya2_key is not set. "
            "Portal score upload will be disabled in this build."
        )
        return

    secret_path = Path("build/portal_secret.txt")
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    secret_path.write_text(f"{key}\n", encoding="utf-8")
    include_files.append((str(secret_path), "portal_secret.txt"))


include_files: list[tuple[str, str]] = []

# PySide6 needs the Qt plugin tree next to the frozen executable.
try:
    import PySide6

    pyside6_path = Path(PySide6.__file__).parent

    add_if_exists(include_files, str(pyside6_path / "plugins"), "lib/PySide6/plugins")
    add_if_exists(
        include_files,
        str(pyside6_path / "translations"),
        "lib/PySide6/translations",
    )

    qt_conf = Path("build/qt.conf")
    qt_conf.parent.mkdir(parents=True, exist_ok=True)
    qt_conf.write_text(
        "[Paths]\nPrefix = .\nBinaries = .\nPlugins = lib/PySide6/plugins\n",
        encoding="utf-8",
    )
    include_files.append((str(qt_conf), "qt.conf"))
except ImportError:
    print("Warning: PySide6 not found. Build may not work correctly.")


add_if_exists(include_files, "resources", "resources")
add_if_exists(include_files, "template", "template")
add_if_exists(include_files, "version.txt", "version.txt")
add_if_exists(include_files, "LICENSE", "LICENSE")
add_if_exists(include_files, "DeveloperAPI-NOTICE", "DeveloperAPI-NOTICE")
add_if_exists(include_files, "README.md", "README.md")
add_if_exists(include_files, "en_README.md", "en_README.md")
add_if_exists(include_files, str(ICON_FILE), str(ICON_FILE))
add_portal_secret_if_available(include_files)

# The wheel loads Spout.dll from beside its native extension on Windows.
spout_package = []
if sys.platform == "win32" and platform.machine() == "AMD64" and sys.version_info < (3, 14):
    spout_spec = find_spec("SpoutGL")
    if spout_spec is None or not spout_spec.origin:
        raise RuntimeError("SpoutGL が見つかりません。Windows 版 uv の uv sync --locked を実行してください。")
    spout_dll = Path(spout_spec.origin).with_name("Spout.dll")
    if not spout_dll.is_file():
        raise RuntimeError("SpoutGL の Spout.dll が見つかりません。")
    include_files.append((str(spout_dll), "lib/SpoutGL/Spout.dll"))
    spout_package.append("SpoutGL")

build_exe_options = {
    "packages": [
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtNetwork",
        "PySide6.QtWidgets",
        "PIL",
        "bs4",
        "google.cloud.storage",
        "imagehash",
        "keyboard",
        "numpy",
        "obsws_python",
        "requests",
        "websocket",
        "websockets",
        *spout_package,
    ],
    "includes": [
        "src.classes",
        "src.config",
        "src.config_dialog",
        "src.credentials_loader",
        "src.database_sqlite",
        "src.define",
        "src.direct_window_capture",
        "src.funcs",
        "src.game_overlay",
        "src.developer_api_state",
        "src.developer_api_transport",
        "stream_helper_core.websocket",
        "src.html_catalog",
        "src.official_csv_import",
        "src.logger",
        "src.main_window",
        "stream_helper_core.network_info",
        "src.mobile_http_server",
        "stream_helper_core.logging_utils",
        "stream_helper_core.http_response",
        "src.obs_control",
        "src.obs_dialog",
        "src.obs_websocket_manager",
        "src.play_score_reader",
        "src.portal_manager",
        "src.portal_uploaded_scores",
        "src.result",
        "src.result_database",
        "src.receipt_image",
        "src.result_stats_writer",
        "src.rival_data",
        "src.score_viewer",
        "src.screen_layout",
        "src.screen_reader",
        "src.songinfo",
        "src.storage",
        "src.spout_capture",
        "src.summary_generator",
        "src.ui_en",
        "src.ui_jp",
        "src.update",
        "stream_helper_core.github_update",
        "src.volforce",
        "src.websocket_server",
    ],
    "excludes": [
        "matplotlib",
        "pandas",
        "pip",
        "setuptools",
        "test",
        "unittest",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "PySide6.QtOpenGL",
        "PySide6.QtPrintSupport",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtSql",
        "PySide6.QtTest",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
    ],
    "include_files": include_files,
    "include_msvcr": True,
    "zip_include_packages": [],
    "zip_exclude_packages": ["obsws_python", "PySide6"],
    "optimize": 2,
    "build_exe": FREEZE_BUILD_DIR,
}


base = "gui" if sys.platform == "win32" else None


class build_exe(cx_build_exe):
    """Build in a clean staging directory, then copy into sdvx_helper/."""

    def run(self) -> None:
        super().run()
        src = Path(FREEZE_BUILD_DIR)
        if spout_package:
            package = src / "lib" / "SpoutGL"
            if not (package / "Spout.dll").is_file() or not any(package.glob("_spoutgl*.pyd")):
                raise RuntimeError("ビルド出力に SpoutGL の DLL または拡張モジュールがありません。")
        dst = Path(BUILD_DIR)
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst, dirs_exist_ok=True)
        stage_webhook_settings(Path(".env"), Path("build"))


executables = [
    Executable(
        script=ENTRY_POINT,
        base=base,
        target_name=EXE_NAME,
        icon=str(ICON_FILE) if ICON_FILE.exists() else None,
        shortcut_name=PROJECT_NAME,
        shortcut_dir="DesktopFolder",
    )
]


setup(
    name=PROJECT_NAME,
    version="2.0.0",
    description="SOUND VOLTEX play log helper",
    options={"build_exe": build_exe_options},
    executables=executables,
    cmdclass={"build_exe": build_exe},
)
