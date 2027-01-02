"""
SDVX Helper - cx_Freeze build settings.
"""

import sys
import shutil
import platform
from importlib.util import find_spec
from pathlib import Path

from cx_Freeze import Executable, setup
from cx_Freeze.command.build_exe import build_exe as cx_build_exe
from src.play_calibration_resource import (
    BUNDLED_PROFILE_NAME, SOURCE_PROFILE_PATH, verify_bundled_profile,
)

PROJECT_NAME = "sdvx_helper"
ENTRY_POINT = "sdvx_helper.pyw"
EXE_NAME = "sdvx_helper.exe" if sys.platform == "win32" else "sdvx_helper"
BUILD_DIR = "sdvx_helper"
FREEZE_BUILD_DIR = "build/sdvx_helper_freeze"
ICON_FILE = Path("src/icon.ico")
# Optional locally provisioned Python modules must not be frozen even if
# cx_Freeze follows their imports in source-mode fallback code.
LOCAL_SECRET_MODULES = ("src.portal_secret", "src.credentials", "src.credentials_encrypted")
PRIVATE_OUTPUT_NAMES = frozenset({
    ".env", "portal_secret.txt", "portal-client.dat", "jacket_webhooks.env", "config.json", "accounts.json", "accounts", "params_secret.py",
    "sdvx_helper.db", "sdvx_helper.db-wal", "sdvx_helper.db-shm",
    *(module.rsplit(".", 1)[-1] + extension
      for module in LOCAL_SECRET_MODULES for extension in (".py", ".pyc")),
})


def add_if_exists(include_files: list[tuple[str, str]], src: str, dst: str) -> None:
    path = Path(src)
    if path.exists():
        include_files.append((str(path), dst))


def assert_private_files_absent(directory: Path) -> None:
    """Reject contaminated output without reading values or deleting user data."""
    if directory.is_symlink() or directory.is_junction() or directory.is_dir() and any(
        member.is_symlink()
        or member.is_junction()
        or member.name.casefold() in PRIVATE_OUTPUT_NAMES
        or member.name.casefold().startswith(".env.")
        or member.name.casefold() in {"log", "logs", "sdvx-captures"}
        or member.name.casefold().endswith(
            (".log", ".jsonl", ".db", ".db-wal", ".db-shm", ".db-journal",
             ".sqlite", ".sqlite3", ".sqlite-wal", ".sqlite-shm",
             ".sqlite3-wal", ".sqlite3-shm")
        )
        for member in directory.rglob("*")
    ):
        raise RuntimeError(
            f"Private files found under {directory}. Use a fresh output directory; "
            "keep credentials and app data in a separate local runtime directory."
        )


# Include only the pinned, public R26 profile, not its enclosing misc directory.
verify_bundled_profile(SOURCE_PROFILE_PATH)
include_files: list[tuple[str, str]] = [(str(SOURCE_PROFILE_PATH), BUNDLED_PROFILE_NAME)]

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


# v2 stays on main for pre-migration clients, never in a new upgrade ZIP.
for resource in sorted(Path("resources").iterdir()):
    if resource.name.casefold() not in {"musiclistv2.sdvxh", "musiclistv3.sdvxh"}:
        include_files.append((str(resource), resource.as_posix()))
add_if_exists(include_files, "template", "template")
add_if_exists(include_files, "version.txt", "version.txt")
add_if_exists(include_files, "LICENSE", "LICENSE")
add_if_exists(include_files, "DeveloperAPI-NOTICE", "DeveloperAPI-NOTICE")
add_if_exists(include_files, "README.md", "README.md")
add_if_exists(include_files, "en_README.md", "en_README.md")
add_if_exists(include_files, str(ICON_FILE), str(ICON_FILE))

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
        "src.capture_identity",
        "src.chart_detect_diagnostics",
        "src.classes",
        "src.config",
        "src.config_dialog",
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
        "src.live_score_diagnostics",
        "src.main_window",
        "stream_helper_core.network_info",
        "src.mobile_http_server",
        "stream_helper_core.logging_utils",
        "stream_helper_core.http_response",
        "src.obs_control",
        "src.obs_dialog",
        "src.obs_websocket_manager",
        "src.play_score_reader",
        "src.play_calibration_resource",
        "src.portal_manager",
        "src.portal_distribution",
        "src.portal_cleanup",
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
        *LOCAL_SECRET_MODULES,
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
    """Keep the direct build destination but allow a separate make package stage."""

    def run(self) -> None:
        src = Path(self.build_exe)
        dst = Path(BUILD_DIR) if src.resolve() == Path(FREEZE_BUILD_DIR).resolve() else None
        # Previously a build could put a portal key in both trees. Do not
        # copy or erase anything if the caller points us at an old output.
        assert_private_files_absent(src)
        if dst is not None:
            assert_private_files_absent(dst)
        for resource_dir in ("resources", "template"):
            assert_private_files_absent(Path(resource_dir))
        super().run()
        assert_private_files_absent(src)
        verify_bundled_profile(src / BUNDLED_PROFILE_NAME)
        master = Path("resources/musiclistv4.sdvxh")
        from src.musiclist_v4 import bounded, verify
        verify(bounded(master))
        from src.result_badge import read_templates
        read_templates(src / "resources/result_badges.rgb")
        if (any((src / "resources" / name).exists() for name in ("musiclistv2.sdvxh", "musiclistv3.sdvxh"))
                or bounded(src / master) != bounded(master)):
            raise RuntimeError("Unexpected bundled music master")
        if spout_package:
            package = src / "lib" / "SpoutGL"
            if not (package / "Spout.dll").is_file() or not any(package.glob("_spoutgl*.pyd")):
                raise RuntimeError("ビルド出力に SpoutGL の DLL または拡張モジュールがありません。")
        if dst is not None:
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src, dst, dirs_exist_ok=True)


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
