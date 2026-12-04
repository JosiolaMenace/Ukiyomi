"""Everything that talks to the operating system, behind one list of names.

The rest of Ukiyomi (overlay, card, layout, Yomitan, Anki, settings window…) is plain Python and Qt and imports
these names from here only, never from a platform folder:

    from .native import cursor_pos, HotkeyThread

Each platform has its own folder with the same module names (`windows/`, `macos/`). A name is
looked up on first use, in the module that `API` gives for it, so that importing this package costs nothing
and never pulls in another platform's libraries.

To port Ukiyomi to a new system: create `native/<platform>/` with the modules below, provide each name with the
same behaviour as the Windows version (see its docstring), then run the tests. Names listed in OPTIONAL may be
left out: they are then None, and Ukiyomi does without (for example no mouse layer).

"Physical pixels" are the screen's real pixels: on a Mac, Quartz points times the screen's scale (see
macos/__init__.py), so that Retina screens are read at full sharpness.

The interface texts that differ on a Mac (key names ⌥S, "Open Ukiyomi at login", the menu bar…) are chosen in
platform_ui.py and where they are shown (IS_MAC); a system without a mouse layer hides its settings.

Outside this folder, a few things still assume Windows and will need a second look on another system:
- runtime.py: the names of the installed programs (Ukiyomi.exe, ukiyomi-bridge.exe), a Mac app is a bundle;
- packaging/: PyInstaller recipe and Inno Setup installer, Windows only;
- default settings: engine "oneocr" (open_engine() falls back silently to the system's best engine) and the
  "alt+s" style shortcuts.
"""
from __future__ import annotations

import importlib
import sys

PLATFORM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)

# name -> module of the platform folder that provides it
API = {
    # input.py: keys, mouse, global shortcuts, windows
    "VK": "input",                    # key name ("alt", "s", "f5"…) -> key code used by key_down()
    "parse_hotkey": "input",          # "alt+s" -> platform data for a global shortcut; ValueError if invalid
    "qt_to_spec": "input",            # "Ctrl+Alt+S" (Qt key sequence text) -> "ctrl+alt+s", or None
    "key_down": "input",              # is this key held right now (wherever the focus is)?
    "other_key_down": "input",        # is a key other than a modifier held (cancels an Alt+drag selection)?
    "mask_menu_key": "input",         # releasing Alt must not open the menu bar of the app below
    "cursor_pos": "input",            # mouse position in physical pixels
    "window_rect_at": "input",        # frame of the app window under a point, or None
    "exclude_from_capture": "input",  # hide one of our windows from screenshots (our own capture included)
    "allow_foreground": "input",      # let another app (Anki) come to the front after a click on the card
    "bring_to_front": "input",        # a window opened on purpose (settings…): Ukiyomi takes the keyboard
    "keep_passive": "input",          # overlay, card, messages: never take the focus from the app being read
    "single_instance": "input",       # False if Ukiyomi already runs
    "HotkeyThread": "input",          # global shortcuts: register(id, "alt+s"), unregister(id), callback(id)
    # mouse_layer.py: holding the mouse on the overlay while reading (optional)
    "MouseLayer": "mouse_layer",
    # scrolling the page (trackpad, wheel) closes the overlay: ScrollWatcher(callback).start() / .stop() (optional)
    "ScrollWatcher": "input",
    # notify.py: notifications in Ukiyomi's name, and what makes the system know the app
    "Toaster": "notify",              # show(text, error) -> False when it can't (the tray bubble is used then)
    "ensure_identity": "notify",      # start menu entry and app identity; True if just created
    # system.py: folders, language, keyboard layout, start with the system, screen scaling
    "CONFIG_DIR": "system",           # settings folder
    "LOG_DIR": "system",              # log folder
    "system_language": "system",      # interface language of the system: "fr", "en"…
    "physical_key": "system",         # letter at the place of this QWERTY letter on the user's keyboard
    "autostart_enabled": "system",
    "set_autostart": "system",
    "refresh_autostart": "system",    # at launch: rewrite the autostart command if the app moved
    "make_dpi_aware": "system",       # coordinates in physical pixels, whatever the screen scaling
    "open_capture": "system",         # screen capture in physical pixels, used like mss: monitors, grab()
    "screen_readable": "system",      # may Ukiyomi see the windows' content? (Mac: Screen Recording permission)
    "play_audio": "system",           # play an MP3 file without waiting (the word's pronunciation); False if it can't
    # ocr.py: text recognition engines of this system
    "ocr_engines": "ocr",             # {name: engine class}, best first (see engines.py for the protocol)
    "ocr_ready": "ocr",               # is the best engine usable without any setup step?
    "ocr_summary": "ocr",             # one line for the diagnostic, in English
    "ocr_row": "ocr",                 # the text recognition line of the setup check window
    "ocr_fallback_note": "ocr",       # message when the best engine did not start and a less good one reads
    # browsers.py: registering the Yomitan bridge with the browsers ("native messaging")
    "install_bridge": "browsers",     # -> list of browsers done
    "bridge_registered": "browsers",  # -> {browser: description file or None}
    "uninstall_bridge": "browsers",
    "refresh_bridge": "browsers",     # at launch: our bridge starts this Python if the project moved (optional)
}
OPTIONAL = {"MouseLayer", "ScrollWatcher", "refresh_bridge"}
__all__ = ["PLATFORM", *API]


def __getattr__(name: str):
    module = API.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    path = f"{__name__}.{PLATFORM}.{module}"
    try:
        found = importlib.import_module(path)
    except ModuleNotFoundError as e:
        if e.name not in (path, f"{__name__}.{PLATFORM}"):
            raise                      # a real error inside the platform module: never hide it
        found = None
    value = getattr(found, name, None)
    if value is None and name not in OPTIONAL:
        raise NotImplementedError(f"{name} is not available on {PLATFORM} yet (native/{PLATFORM}/{module}.py)")
    globals()[name] = value            # found once, then a plain attribute
    return value
