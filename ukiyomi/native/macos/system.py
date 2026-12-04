"""macOS: folders, interface language, keyboard layout, start at login, screen scaling and capture."""
from __future__ import annotations

import locale
import os
import plistlib
import subprocess
from pathlib import Path
from typing import Optional

# Usual places on a Mac. The logs stay next to the settings: bridge.host_dir() puts the Yomitan bridge
# beside LOG_DIR, which must therefore be a folder of Ukiyomi's own.
CONFIG_DIR = Path.home() / "Library" / "Application Support" / "Ukiyomi"
LOG_DIR = CONFIG_DIR / "logs"


def system_language() -> str:
    """First language of the Mac's interface ("fr", "en"…)."""
    try:
        from Foundation import NSLocale
        first = str(NSLocale.preferredLanguages()[0])        # "fr-FR", "zh-Hans-CN"…
    except (ImportError, IndexError):
        first = locale.getlocale()[0] or ""
    return first.replace("_", "-").split("-")[0].lower()


# ---------------------------------------------------------------- keyboard layout
# Mac key codes are places on the keyboard (those of a US QWERTY keyboard, "kVK_ANSI_…")
QWERTY_KEYCODES = {"a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07,
                   "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10,
                   "t": 0x11, "o": 0x1F, "u": 0x20, "i": 0x22, "p": 0x23, "l": 0x25, "j": 0x26, "k": 0x28,
                   "n": 0x2D, "m": 0x2E}


def key_char(keycode: int) -> str:
    """Character typed by this key without modifiers, with the user's current layout ("" if none)."""
    try:
        import Quartz
        event = Quartz.CGEventCreateKeyboardEvent(None, keycode, True)
        _length, text = Quartz.CGEventKeyboardGetUnicodeString(event, 4, None, None)
    except Exception:  # noqa: BLE001 — no window server (tests over SSH…): QWERTY
        return ""
    return (text or "").lower()


def letter_keycodes() -> dict[str, int]:
    """Letter -> key code of the key that types it on the user's layout (A is at Q's place on AZERTY).
    Letters the layout does not type alone keep their QWERTY place."""
    found = dict(QWERTY_KEYCODES)
    for code in QWERTY_KEYCODES.values():
        ch = key_char(code)
        if len(ch) == 1 and "a" <= ch <= "z":
            found[ch] = code
    return found


def physical_key(qwerty_letter: str) -> str:
    """Letter at the place of this letter of a QWERTY keyboard, on the user's keyboard ("a" -> "q" on AZERTY)."""
    ch = key_char(QWERTY_KEYCODES[qwerty_letter])
    return ch if len(ch) == 1 and "a" <= ch <= "z" else qwerty_letter


# ---------------------------------------------------------------- screen scaling and capture
def make_dpi_aware() -> None:
    """Nothing to do on a Mac: physical pixels are computed from each screen's scale (see displays())."""


_player: Optional[subprocess.Popen] = None


def play_audio(path: Path) -> bool:
    """Plays an MP3 file without waiting, with macOS's own afplay; the previous sound stops."""
    global _player
    if _player is not None and _player.poll() is None:
        _player.terminate()
    try:
        _player = subprocess.Popen(["/usr/bin/afplay", str(path)], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
    except OSError:
        return False
    return True


SCREEN_SETTINGS = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
_ASKED = False


def screen_readable() -> bool:
    """Has the app that started Ukiyomi (Ukiyomi.app, the Terminal…) the Screen Recording permission? Without
    it, macOS still answers a capture, but with the wallpaper and the menu bar only: no error, no text."""
    try:
        import Quartz
        return bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:  # noqa: BLE001 — no window server (tests over SSH): let the capture say
        return True


def screen_access_text() -> str:
    from ...i18n import tr
    return tr("Ukiyomi may not see the content of the windows: in System Settings › Privacy & Security › Screen "
              "& System Audio Recording, turn on Ukiyomi (or add it with +), then restart Ukiyomi.")


def ask_screen_access() -> None:
    """Asks macOS for the permission: its own dialog the first time (which adds Ukiyomi to the list in System
    Settings), then the settings page itself, where the switch is."""
    global _ASKED
    import subprocess
    try:
        import Quartz
        if not _ASKED:
            _ASKED = True
            if Quartz.CGRequestScreenCaptureAccess():
                return
    except Exception:  # noqa: BLE001
        pass
    subprocess.Popen(["/usr/bin/open", SCREEN_SETTINGS])


Rect = tuple[int, int, int, int]   # left, top, width, height


def displays() -> list[tuple[Rect, float]]:
    """Active screens, main screen first: (frame in Quartz points, top-left origin; scale). While the screens
    sleep none is active: the connected ones then (less those that mirror another)."""
    import Quartz
    _err, ids, count = Quartz.CGGetActiveDisplayList(32, None, None)
    if not count:
        _err, ids, count = Quartz.CGGetOnlineDisplayList(32, None, None)
        ids = [d for d in ids[:count] if not Quartz.CGDisplayMirrorsDisplay(d)]
        count = len(ids)
    main = Quartz.CGMainDisplayID()
    out = []
    for d in sorted(ids[:count], key=lambda d: d != main):
        b = Quartz.CGDisplayBounds(d)
        mode = Quartz.CGDisplayCopyDisplayMode(d)
        scale = (Quartz.CGDisplayModeGetPixelWidth(mode) / Quartz.CGDisplayModeGetWidth(mode)) if mode else 1.0
        out.append(((round(b.origin.x), round(b.origin.y), round(b.size.width), round(b.size.height)), scale or 1.0))
    return out


def to_physical(x: float, y: float, screens: Optional[list[tuple[Rect, float]]] = None) -> tuple[int, int]:
    """Quartz point -> physical pixel (scale of the screen that contains it). `screens`: a displays() read
    beforehand (the mouse hook converts every move, and asking macOS each time made the cursor lag)."""
    for (l, t, w, h), s in screens if screens is not None else displays():
        if l <= x < l + w and t <= y < t + h:
            return round(x * s), round(y * s)
    return round(x), round(y)


def to_points(x: float, y: float, screens: Optional[list[tuple[Rect, float]]] = None) -> tuple[float, float, float]:
    """Physical pixel -> (Quartz point x, y, scale of its screen); `screens` as in to_physical."""
    for (l, t, w, h), s in screens if screens is not None else displays():
        if l * s <= x < (l + w) * s and t * s <= y < (t + h) * s:
            return x / s, y / s, s
    return float(x), float(y), 1.0


class _Shot:
    """What capture.py reads from an mss screenshot."""

    def __init__(self, bgra: bytes, size: tuple[int, int]) -> None:
        self.bgra, self.size = bgra, size


class ScreenCapture:
    """mss-like screen capture in physical pixels, at the full sharpness of Retina screens (mss itself works
    in points and halves the image). Only `monitors` and `grab()` are used, inside a `with` block."""

    def __enter__(self) -> "ScreenCapture":
        return self

    def __exit__(self, *exc) -> None:
        pass

    @property
    def monitors(self) -> list[dict]:
        mons = [{"left": round(l * s), "top": round(t * s), "width": round(w * s), "height": round(h * s)}
                for (l, t, w, h), s in displays()]
        left, top = min(m["left"] for m in mons), min(m["top"] for m in mons)
        right = max(m["left"] + m["width"] for m in mons)
        bottom = max(m["top"] + m["height"] for m in mons)
        return [{"left": left, "top": top, "width": right - left, "height": bottom - top}, *mons]

    def grab(self, mon: dict) -> _Shot:
        import Quartz
        if not screen_readable():           # a capture would hold no text: say why, rather than read nothing
            raise OSError(screen_access_text())
        x, y, s = to_points(mon["left"], mon["top"])
        rect = Quartz.CGRectMake(x, y, mon["width"] / s, mon["height"] / s)
        options = Quartz.kCGWindowImageBoundsIgnoreFraming | Quartz.kCGWindowImageShouldBeOpaque
        image = Quartz.CGWindowListCreateImage(rect, Quartz.kCGWindowListOptionOnScreenOnly,
                                               Quartz.kCGNullWindowID, options)
        if image is None:
            raise OSError(screen_access_text())
        w, h = Quartz.CGImageGetWidth(image), Quartz.CGImageGetHeight(image)
        if not _is_bgrx(image):
            image = _to_bgrx(image, w, h)       # 10-bit or HDR screen: 8-bit BGRX, as capture.py reads it
        row = Quartz.CGImageGetBytesPerRow(image)
        data = bytes(Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(image)))
        if row != w * 4:
            data = b"".join(data[i * row:i * row + w * 4] for i in range(h))
        return _Shot(data, (w, h))


def _is_bgrx(image) -> bool:
    """8 bits per channel, blue first (32-bit little endian, alpha or padding last in memory)."""
    import Quartz
    order = Quartz.CGImageGetBitmapInfo(image) & Quartz.kCGBitmapByteOrderMask
    alpha = Quartz.CGImageGetAlphaInfo(image)
    return (Quartz.CGImageGetBitsPerPixel(image) == 32 and Quartz.CGImageGetBitsPerComponent(image) == 8
            and order == Quartz.kCGBitmapByteOrder32Little
            and alpha in (Quartz.kCGImageAlphaPremultipliedFirst, Quartz.kCGImageAlphaNoneSkipFirst,
                          Quartz.kCGImageAlphaFirst))


def _to_bgrx(image, w: int, h: int):
    import Quartz
    ctx = Quartz.CGBitmapContextCreate(None, w, h, 8, w * 4, Quartz.CGColorSpaceCreateDeviceRGB(),
                                       Quartz.kCGImageAlphaNoneSkipFirst | Quartz.kCGBitmapByteOrder32Little)
    Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0, 0, w, h), image)
    return Quartz.CGBitmapContextCreateImage(ctx)


def open_capture() -> ScreenCapture:
    return ScreenCapture()


# ---------------------------------------------------------------- start at login
LABEL = "ukiyomi"   # name of the launchd job
LAUNCH_AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def launcher_app() -> Optional[Path]:
    """Ukiyomi.app made for this project by packaging/make_mac_launcher.sh: the one that started Ukiyomi
    (UKIYOMI_APP), else one in ~/Applications or /Applications that runs this folder."""
    from ...runtime import SOURCE_ROOT
    named = os.environ.get("UKIYOMI_APP")
    for app in ([Path(named)] if named else []) + [Path.home() / "Applications" / "Ukiyomi.app",
                                                    Path("/Applications/Ukiyomi.app")]:
        try:
            folder = (app / "Contents" / "Resources" / "project_folder.txt").read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            continue
        if Path(folder) == SOURCE_ROOT:
            return app
    return None


def autostart_plist() -> dict:
    """launchd job started at login. Through Ukiyomi.app when there is one (the downloaded app, or the launcher
    of the sources), so that macOS keeps the permissions given to "Ukiyomi" (Screen Recording…); else Python
    itself (python -m ukiyomi run)."""
    from ...runtime import FROZEN, app_bundle, app_command
    app = app_bundle() if FROZEN else launcher_app()
    if app is not None:
        command = ["/usr/bin/open", str(app)]
    else:
        target, args = app_command("run")
        command = [str(target), *args.split()]
    return {"Label": LABEL, "ProgramArguments": command, "RunAtLoad": True, "ProcessType": "Interactive"}


def autostart_enabled(path: Optional[Path] = None) -> bool:
    return (path or LAUNCH_AGENT).exists()


def set_autostart(on: bool, path: Optional[Path] = None) -> None:
    """Writes or removes the login item (a LaunchAgent, read at the next login: nothing starts now)."""
    path = path or LAUNCH_AGENT
    if on:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(plistlib.dumps(autostart_plist()))
    else:
        path.unlink(missing_ok=True)


def refresh_autostart(path: Optional[Path] = None) -> bool:
    """At launch: if Ukiyomi starts at login, rewrite the command with the current path of the project (folder
    renamed or moved). Returns True if it is on."""
    path = path or LAUNCH_AGENT
    if not path.exists():
        return False
    try:
        if plistlib.loads(path.read_bytes()) == autostart_plist():
            return True
    except (OSError, ValueError, plistlib.InvalidFileException):
        pass
    set_autostart(True, path)
    return True
