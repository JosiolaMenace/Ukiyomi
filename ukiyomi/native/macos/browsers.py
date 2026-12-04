"""macOS: registering the Yomitan bridge with the browsers ("native messaging"). On a Mac there is no registry:
each browser reads the description files in its own NativeMessagingHosts folder."""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Optional

from ... import bridge
from ...bridge import HOST_NAME, manifest

SUPPORT = Path("Library") / "Application Support"
# browser -> (its folder in ~/Library/Application Support, family of the description file)
BROWSERS = {
    "firefox": ("Mozilla", "firefox"),   # Firefox, and the forks that kept its folder
    # Zen: Firefox's folder above, unless a version moves it to its own; both are written, the unused one is
    # never read
    "zen": ("Zen", "firefox"),
    "chrome": ("Google/Chrome", "chrome"),
    "edge": ("Microsoft Edge", "chrome"),
    "brave": ("BraveSoftware/Brave-Browser", "chrome"),
    "chromium": ("Chromium", "chrome"),
}
LAUNCHER = "yomitan_bridge.sh"


def hosts_dir(browser: str, home: Optional[Path] = None) -> Path:
    return (home or Path.home()) / SUPPORT / BROWSERS[browser][0] / "NativeMessagingHosts"


def launcher_text(python: Path, arguments: str = "-u -m ukiyomi bridge") -> str:
    """Script started by the browser (from the sources: Ukiyomi's Python, in bridge mode). The path is quoted
    for the shell: a folder name with a space, a quote or a $ stays one path and is never run."""
    return f"#!/bin/sh\nexec {shlex.quote(str(python))} {arguments}\n"


def install_bridge(browsers=tuple(BROWSERS), folder: Optional[Path] = None, key_prefix: str = "",
                   python: Optional[Path] = None, home: Optional[Path] = None) -> list[str]:
    """Installs the bridge for these browsers (replaces another install of yomitan-api). Only for the browsers
    that have been used on this Mac (their folder exists), or all of them if none has. Returns the browsers done.
    `key_prefix` is the Windows version's (registry), unused here; `home`: for the tests."""
    from ...runtime import FROZEN, bridge_command
    folder = folder or bridge.host_dir()
    folder.mkdir(parents=True, exist_ok=True)
    if FROZEN and python is None:            # installed app: the browser starts ukiyomi-bridge
        launcher = bridge_command()[0]
    else:
        launcher = folder / LAUNCHER
        target, arguments = (python, "-u -m ukiyomi bridge") if python else bridge_command()
        launcher.write_text(launcher_text(target, arguments), encoding="utf-8")
        launcher.chmod(0o755)
    used = [b for b in browsers if hosts_dir(b, home).parent.is_dir()]
    done = []
    for browser in used or browsers:
        target_dir = hosts_dir(browser, home)
        target_dir.mkdir(parents=True, exist_ok=True)
        family = BROWSERS[browser][1]
        (target_dir / f"{HOST_NAME}.json").write_text(json.dumps(manifest(family, launcher), indent=2),
                                                      encoding="utf-8")
        done.append(browser)
    return done


def refresh_bridge(folder: Optional[Path] = None, python: Optional[Path] = None) -> bool:
    """At launch: if the bridge is installed but its launcher starts another Python (project folder moved or
    cloned elsewhere, .venv rebuilt), point it at this one. Otherwise the browser keeps starting the old
    folder's bridge, an older version, while the setup check sees Yomitan answer and says all is well. Only the
    launcher changes: the browsers' description files already point at it. Returns True if it was rewritten
    (the bridge running now is replaced when the browser restarts)."""
    from ...runtime import FROZEN, bridge_command
    if FROZEN and python is None:
        return False
    launcher = (folder or bridge.host_dir()) / LAUNCHER
    try:
        old = launcher.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False                         # no bridge installed: the setup check offers it
    target, arguments = (python, "-u -m ukiyomi bridge") if python else bridge_command()
    new = launcher_text(target, arguments)
    if old == new:
        return False
    launcher.write_text(new, encoding="utf-8")
    launcher.chmod(0o755)
    return True


def bridge_registered(key_prefix: str = "", home: Optional[Path] = None) -> dict[str, Optional[Path]]:
    """Browser -> description file of the registered bridge (ours or yomitan-api's), or None."""
    out: dict[str, Optional[Path]] = {}
    for browser in BROWSERS:
        path = hosts_dir(browser, home) / f"{HOST_NAME}.json"
        out[browser] = path if path.exists() else None
    return out


def uninstall_bridge(folder: Optional[Path] = None, key_prefix: str = "", home: Optional[Path] = None) -> list[str]:
    """Removes Ukiyomi's bridge (uninstall): only the description files that start its own launcher, so as not
    to break another install of yomitan-api. Returns the browsers concerned."""
    folder = (folder or bridge.host_dir()).resolve()
    removed = []
    for browser in BROWSERS:
        path = hosts_dir(browser, home) / f"{HOST_NAME}.json"
        try:
            launcher = Path(json.loads(path.read_text(encoding="utf-8"))["path"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if launcher.resolve().parent == folder:
            path.unlink(missing_ok=True)
            removed.append(browser)
    (folder / LAUNCHER).unlink(missing_ok=True)
    return removed
