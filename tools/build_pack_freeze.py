"""Windows CI only: build the isolated, calibration-free collector base."""
from importlib.util import find_spec
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

# Stage source files explicitly: neither the regular app nor the owner checkout
# (including any private profiles, databases and logs) is a resource directory.
MODULES = {
    "src": ("select_addon", "select_ahash16", "spout_capture", "logger"),
    "tools": ("build_pack_calibration", "demo_select_propose", "pack_archive",
              "pack_manual", "pack_input", "pack_collector", "pack_export", "pack_simulation", "select_capture", "select_collection",
              "select_collection_capture", "select_collection_e", "select_collection_manual",
              "select_collection_quality", "select_collection_route", "select_collection_simulate",
              "select_collection_transition", "select_propose", "select_propose_image",
              "select_propose_match"),
}


def freeze():
    from cx_Freeze import Executable, setup
    import PySide6

    spout = Path(find_spec("SpoutGL").origin).with_name("Spout.dll")
    platforms = Path(PySide6.__file__).parent / "plugins" / "platforms"
    options = {
        "packages": ["numpy", "PIL", "imagehash", "SpoutGL", "PySide6.QtCore", "PySide6.QtGui"],
        "includes": [f"{pkg}.{mod}" for pkg, files in MODULES.items() for mod in files]
                    + ["stream_helper_core.logging_utils", "winsound"],
        "excludes": ["pip", "setuptools", "matplotlib", "pandas", "tkinter", "pytest",
                     "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets"],
        "include_files": [(str(spout), "lib/SpoutGL/Spout.dll"),
                          (str(platforms), "lib/PySide6/plugins/platforms"),
                          ("qt.conf", "qt.conf")],
        "include_msvcr": True,
    }
    setup(name="PackCollector", version="1.0.0", packages=[],
          options={"build_exe": options},
          executables=[Executable("tools/pack_collector.py", target_name="PackCollector.exe")])


def build(app):
    if sys.platform != "win32" or app.exists():
        raise ValueError("Windows and an unused destination required")
    with TemporaryDirectory() as staging:
        root = Path(staging)
        for package, files in MODULES.items():
            (root / package).mkdir()
            (root / package / "__init__.py").touch()
            for file in files:
                src = Path(package) / (file + ".py")
                shutil.copyfile(src, root / src)
        (root / "qt.conf").write_text("[Paths]\nPrefix = .\nPlugins = lib/PySide6/plugins\n",
                                      encoding="ascii")
        # Run setup in a clean tree, without the application's setup.py or pyproject.
        shutil.copyfile(__file__, root / "freeze.py")
        subprocess.run([sys.executable, "freeze.py", "build_exe", "--build-exe", str(app)],
                       cwd=root, check=True)
    from tools.pack_input import NAME, TEMPLATE
    (app / NAME).write_bytes(TEMPLATE)
    for path in ("LICENSE", "tools/pack_guide.txt"):
        shutil.copyfile(path, app / Path(path).name)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    (app / "commit.txt").write_text(commit + "\n", encoding="ascii", newline="\n")
    print("Collector source:", commit)


if __name__ == "__main__":
    if sys.argv[1] == "build_exe":
        freeze()
    else:
        build(Path(sys.argv[1]).absolute())
