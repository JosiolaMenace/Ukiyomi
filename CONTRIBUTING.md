# Contributing to Ukiyomi

Thanks for your interest! Ukiyomi is a personal project maintained in spare time: bug reports, translations and
small, focused pull requests are the most welcome.

## Reporting a bug

Right-click the lantern next to the clock (on a Mac, click it in the menu bar) › **Copy the diagnostic (for a bug
report)**, and paste it into the issue with the steps that lead to the problem. The diagnostic contains your Windows
or macOS version, Ukiyomi's settings, the state of OCR / Yomitan / Anki and the end of the log, without any text you
read or your user name.

## Running from source

Windows 10 or 11, Python 3.11:

```
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m ukiyomi run
```

Already using the installed Ukiyomi? Quit it, then double-click **`tools\run_from_source.bat`** to try your
changes: it starts `ukiyomi run --dev`, which leaves the installed app's "start with Windows" entry and Start
menu shortcut alone. Quit it and start the installed Ukiyomi again when you are done.

macOS 13 Ventura or later, Python 3.11 or later:

```
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m ukiyomi run
```

On a Mac, macOS asks once for **Screen Recording** (to read the screen) and may ask for **Input Monitoring**
(to know which keys are held), for the app that starts Ukiyomi. `sh packaging/make_mac_launcher.sh` makes
**Ukiyomi.app** in `~/Applications`: a small compiled program (`packaging/mac_launcher.c`) that runs this
folder's `.venv` Python inside the app, so the permissions are asked for "Ukiyomi" alone (started from the
Terminal, Homebrew's Python restarts as its own Python.app, which needs them too). macOS sees each rebuild as a
new app: allow it again after rebuilding (project moved, other Python version). Shortcuts use Qt's names: Alt is Option ⌥, Ctrl is Command ⌘.

Other commands, handy while developing (`python -m ukiyomi --help`):

```
.venv\Scripts\python -m ukiyomi ocr image.png --debug check.png      # OCR an image, draw the boxes
.venv\Scripts\python -m ukiyomi lookup image.png --at 910,1148       # OCR, then a Yomitan lookup at a point
.venv\Scripts\python -m ukiyomi demo image.png --at 910,1148 --out preview
.venv\Scripts\python -m ukiyomi diagnose
.venv\Scripts\python -m ukiyomi dict --import jitendex.zip --lookup 食べさせられなかった   # built-in dictionary
```

## Tests

```
.venv\Scripts\python -m pytest
```

Tests that need OneOCR (Snipping Tool) or Windows' Japanese OCR skip themselves when those are missing; on a Mac (`.venv/bin/python -m pytest`), `tests/test_macos.py` checks the macOS version, Windows-only
tests skip themselves. Please add a test with every fix or feature. `tools/make_demo.py` draws a scene with public-domain
Japanese text (`scene()`): use it for OCR tests instead of screenshots of copyrighted games or books.

## Code map

| Module | Role |
|---|---|
| `app.py` | the application: tray icon, shortcuts, hover lookups, Anki, re-reading |
| `capture.py`, `change.py` | screen capture; detecting that the text on screen changed |
| `engines.py`, `pipeline.py` | OCR engine protocol, choice and fallback; OCR of a capture |
| `layout.py`, `model.py` | characters, furigana, blocks, reading order; what is under a point |
| `overlay.py`, `card.py`, `kanji.py` | the overlay, the dictionary card, the kanji readings |
| `selection.py`, `picker.py` | selecting text to copy; drawing the fixed area |
| `yomitan.py`, `bridge.py` | Yomitan API client; Ukiyomi's own bridge to the browser extension |
| `dictionary/`, `dictionary_ui.py`, `source.py` | built-in dictionary (offline mode): Yomitan .zip import, deinflection, lookup; import window; choice between Yomitan and the built-in dictionary (see `docs/offline.md`) |
| `anki.py`, `anki_model.py` | AnkiConnect client, card fields, sentence, words already known; the note type |
| `audio.py` | word pronunciation from JapanesePod101: ▶ on the card, Audio field of Anki cards |
| `config.py`, `settings_ui.py`, `setup_check.py` | settings, settings window, setup check |
| `i18n.py`, `locale/` | interface translations |
| `icon.py`, `runtime.py`, `diagnose.py` | icon, source vs. installed app, diagnostic |
| `native/` | everything tied to the operating system, see below |

### Code tied to the operating system

Everything that calls the system (keys, mouse, global shortcuts, notifications, OCR engines, registering the
bridge with browsers, folders, autostart) lives in `ukiyomi/native/<platform>/`: `windows/` and `macos/`. The rest of
the code imports these names from `ukiyomi.native` only; `native/__init__.py` lists them all with one line each.
A test fails if a shared module imports `ctypes`, `winreg`, `winrt` or the like.

To port Ukiyomi to another system, add `native/<platform>/` with the same module names (`input.py`,
`mouse_layer.py`, `notify.py`, `system.py`, `ocr.py`, `browsers.py`) and give each name the behaviour described in
the Windows version. `MouseLayer` is optional; its pointer logic is shared (`ukiyomi/pointer.py`), and the Mac version holds the
mouse with a Quartz event tap (Accessibility permission, off by default). On a Mac, text is read by Live Text
(VisionKit, vertical text included), with the Vision framework as a fallback; `tests/test_macos.py` covers that
folder.

Code, comments, log messages and the command line are in English; only the interface is translated (see below).

## Translations

Interface texts are written in English in the code, wrapped in `tr("…")` (or `N_("…")` for constants, translated
where they are displayed). Translations live in `ukiyomi/locale/<language>.po`, a standard gettext file that
[Poedit](https://poedit.net/) or any text editor can open.

- **New language**: copy `ukiyomi/locale/fr.po` to `de.po` (for example), translate every `msgstr`, and add the
  language's own name to `LANGUAGE_NAMES` in `ukiyomi/i18n.py`. No other code change is needed.
- **After changing texts in the code**: run `.venv\Scripts\python tools/update_po.py`, then fill in the new empty
  `msgstr`. A test fails while a text has no translation, or when its `{fields}` differ from the English.

On the dictionary card, the names of the conjugations (past, negative…) and the messages are translated too; the
meanings stay in the language of the dictionaries.

## Building the installer and the Mac app

```
.venv\Scripts\python -m pip install -e ".[build]" -c packaging\constraints.txt
winget install JRSoftware.InnoSetup
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

This builds `dist\app\Ukiyomi\` (`Ukiyomi.exe`, and `ukiyomi-bridge.exe` started by the browser), a portable
`.zip` and `Ukiyomi-<version>-setup.exe`. The recipes are `packaging/ukiyomi.spec` (PyInstaller) and
`packaging/ukiyomi.iss` (Inno Setup). Keep the version in `pyproject.toml`, `ukiyomi/__init__.py` and
`packaging/version_info.txt` in sync.

`packaging/constraints.txt` holds the exact library versions of the released builds, so that a build can be made
again identically; update it on purpose, and try the new build, before tagging a version. The license texts of
everything bundled are gathered at build time by `packaging/bundle_licenses.py` into the app's `licenses` folder;
`THIRD_PARTY.md` describes them.

On a version tag (`v1.0.0`…), `.github/workflows/release.yml` runs the tests, builds the installer and the
portable `.zip` on GitHub's Windows runner and attaches them to a draft release, to check and publish by hand.

To try a build as on a new PC, `powershell -ExecutionPolicy Bypass -File packaging\sandbox.ps1` opens Windows
Sandbox (Windows Pro, feature to turn on once) with `dist\` on its desktop, read-only. The sandbox has no Snipping
Tool, so it also tests the Windows OCR fallback.

### The Mac app

```
.venv/bin/python -m pip install -e ".[build]" -c packaging/constraints.txt
sh packaging/make_mac_app.sh
```

This builds `dist/app/Ukiyomi.app` (Python, Qt and Ukiyomi inside; one program, also the Yomitan bridge when the
browser starts it with `bridge`) and `dist/Ukiyomi-<version>-macOS-apple-silicon.dmg` (`-intel` when built on an
Intel Mac). The recipe is `packaging/ukiyomi_mac.spec`. The app is signed ad hoc, not with an Apple Developer ID:
on another Mac, Gatekeeper asks once to confirm the opening (**Open Anyway**), and each build is a new app for the
permissions. On a version tag, `.github/workflows/release.yml` builds the `.dmg` on GitHub's Apple silicon runner
and adds it to the draft release.

## License

By contributing, you agree that your contribution is licensed under the GNU General Public License v3.0 or later,
like the rest of Ukiyomi.
