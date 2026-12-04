# PyInstaller recipe for macOS: builds dist/app/Ukiyomi.app, a complete app (Python, Qt and Ukiyomi inside),
# for Macs with Apple silicon when built on one. Use packaging/make_mac_app.sh, which also makes the icon and
# the .dmg:
#
#     sh packaging/make_mac_app.sh
#
# One program, Contents/MacOS/Ukiyomi: the application, and the Yomitan bridge when the browser starts it with
# "bridge" (packaging/app_main.py passes the arguments on, like python -m ukiyomi).
import os
import re
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
VERSION = re.search(r'^version = "(.+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
ICON = os.environ.get("UKIYOMI_ICNS")   # made by make_mac_app.sh from assets/ukiyomi_512.png

datas = [
    (str(ROOT / "assets" / "ukiyomi.ico"), "assets"),
    (str(ROOT / "data" / "jlpt"), "data/jlpt"),
    (str(ROOT / "ukiyomi" / "locale"), "ukiyomi/locale"),
    (str(ROOT / "ukiyomi" / "dictionary" / "ja_transforms.json"), "ukiyomi/dictionary"),
    (str(ROOT / "LICENSE"), "."),
    (str(ROOT / "THIRD_PARTY.md"), "."),
]
# loaded on demand (native/__init__.py), with the macOS frameworks they use through pyobjc
hidden = collect_submodules("ukiyomi.native.macos") + ["objc", "Foundation", "AppKit", "Quartz", "Vision"]
excludes = ["tkinter", "owocr", "torch", "matplotlib", "pytest", "PyInstaller",
            "PySide6.QtNetwork"]   # Ukiyomi talks to Yomitan and Anki with Python, not with Qt


def useless(dest: str) -> bool:
    """Files Ukiyomi never uses: Qt's network and TLS, Qt translations other than the buttons' ones."""
    d = dest.replace("\\", "/").lower()
    if "qtnetwork" in d or "/plugins/tls/" in d or "/plugins/networkinformation/" in d:
        return True
    return "pyside6/qt/translations/" in d and not d.rsplit("/", 1)[-1].startswith("qtbase_")


app = Analysis([str(ROOT / "packaging" / "app_main.py")], pathex=[str(ROOT)], datas=datas, hiddenimports=hidden,
               excludes=excludes)
app.binaries = [entry for entry in app.binaries if not useless(entry[0])]
app.datas = [entry for entry in app.datas if not useless(entry[0])]

exe = EXE(PYZ(app.pure), app.scripts, [], exclude_binaries=True, name="Ukiyomi", console=False,
          argv_emulation=False)
files = COLLECT(exe, app.binaries, app.datas, name="Ukiyomi")
BUNDLE(files, name="Ukiyomi.app", icon=ICON, bundle_identifier="io.github.josiolamenace.ukiyomi",
       version=VERSION,
       info_plist={
           "CFBundleName": "Ukiyomi",
           "CFBundleDisplayName": "Ukiyomi",
           "CFBundleShortVersionString": VERSION,
           "CFBundleVersion": VERSION,
           "LSMinimumSystemVersion": "13.0",
           "LSUIElement": True,              # no Dock icon: Ukiyomi lives in the menu bar
           "NSHighResolutionCapable": True,
           "NSHumanReadableCopyright": "Ukiyomi, GPL-3.0-or-later",
       })
