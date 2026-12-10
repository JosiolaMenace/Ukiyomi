"""Installation check (first launch, or icon menu): each item with ✓ / ! / ✗,
an explanation and a button to repair or fetch what is missing.

  1. text recognition: system-specific (native/<system>/ocr.py; Windows: OneOCR files
     copied from the Snipping Tool);
  2. Yomitan: API bridge installed, browser open, "Enable Yomitan API" checked; in offline mode,
     the imported dictionaries (with an import button);
  3. Anki (optional): AnkiConnect and Ukiyomi note type;
  4. keys: reminder of the shortcuts, button to the settings.

The logic (rows) is separate from the window (SetupDialog) so it can be tested without a screen.
"""
from __future__ import annotations

import logging
import webbrowser
from dataclasses import dataclass, field
from typing import Callable, Optional

from .i18n import tr

log = logging.getLogger(__name__)
OK, WARN, BAD = "ok", "warn", "bad"
YOMITAN_SITE = "https://yomitan.wiki/"
ANKICONNECT_PAGE = "https://ankiweb.net/shared/info/2055492159"


@dataclass
class Row:
    key: str
    state: str
    title: str
    detail: str
    actions: list[tuple[str, Callable[[], Optional[str]]]] = field(default_factory=list)


def ocr_row() -> Row:
    from .native import ocr_row as native_row
    return native_row()


def yomitan_row(client, key_prefix: str = "") -> Row:
    from .native import bridge_registered as registered
    from .native import install_bridge as install
    if client.listening():
        return Row("yomitan", OK, "Yomitan", tr("The browser is open and Yomitan's API answers."))

    def setup_bridge() -> Optional[str]:
        try:
            install(key_prefix=key_prefix)
        except OSError as e:
            return tr("The bridge could not be installed: {error}").format(error=e)
        return tr("Bridge installed. Restart your browser, then check “Enable Yomitan API” in Yomitan's settings.")

    get = (tr("Get Yomitan"), lambda: open_link(YOMITAN_SITE))
    if any(registered(key_prefix).values()):
        return Row("yomitan", WARN, "Yomitan",
                   tr("The bridge is installed, but Yomitan's API does not answer: open your browser, and in "
                      "Yomitan's settings check “Enable Yomitan API”."),
                   [(tr("Reinstall the bridge"), setup_bridge), get])
    return Row("yomitan", BAD, "Yomitan",
               tr("Ukiyomi looks words up with the Yomitan extension of your browser, through a small bridge "
                  "that is not installed yet (Firefox, Zen, Chrome, Edge, Brave)."),
               [(tr("Install the bridge"), setup_bridge), get])


def dictionary_row(client, import_dictionaries: Optional[Callable[[], Optional[str]]] = None, recommended=None) -> Row:
    """Offline mode: instead of the Yomitan line, the imported dictionaries and an import button."""
    from .dictionary_ui import recommended_dialog
    actions = [(tr("Recommended dictionaries"), recommended or (lambda: recommended_dialog(client)))]
    if import_dictionaries:
        actions.append((tr("Import a ZIP file…"), import_dictionaries))
    try:
        infos = client.dictionaries(enabled_only=True)
    except Exception as e:  # noqa: BLE001 — unreadable database: say so, importing can rebuild it
        return Row("yomitan", BAD, tr("Dictionaries"), tr("The built-in dictionary cannot be read: {error}").format(
            error=e), actions)
    words = [d for d in infos if d.terms]
    if not words:
        return Row("yomitan", BAD, tr("Dictionaries"),
                   tr("Choose a recommended vocabulary dictionary to start looking up words offline."),
                   actions)
    names = ", ".join(d.title for d in infos)
    return Row("yomitan", OK, tr("Dictionaries"),
               tr("{count} imported: {names}. Words are looked up without the browser.").format(
                   count=len(infos), names=names), actions)


def anki_row(adder) -> Row:
    from .anki import AnkiError
    try:
        names = adder._find_model() if adder.anki.connected() else None
    except (AnkiError, TypeError, ValueError):
        names = None
    if names is None:
        def copy_code():
            from PySide6.QtWidgets import QApplication
            QApplication.clipboard().setText("2055492159")
            return tr("Code copied. Restart Anki after installation.")

        return Row("anki", WARN, tr("Anki (optional)"),
                   tr("Anki does not answer. If AnkiConnect is already installed, just open Anki. Otherwise, in Anki, "
                      "open Tools → Add-ons → Get Add-ons, paste 2055492159 and restart Anki."),
                   [(tr("Copy add-on code"), copy_code), (tr("Get AnkiConnect"), lambda: open_link(ANKICONNECT_PAGE))])
    if adder.model_name in names:
        return Row("anki", OK, tr("Anki (optional)"),
                   tr("Anki and AnkiConnect answer; the “{model}” note type is ready.").format(model=adder.model_name))

    def create() -> Optional[str]:
        try:
            adder.ensure_model()
        except AnkiError as e:
            return str(e)
        return None

    return Row("anki", WARN, tr("Anki (optional)"),
               tr("Anki answers; the “Ukiyomi” note type will be created at the first card, or now."),
               [(tr("Create the note type"), create)])


def waits_for_anki(rows: list[Row]) -> bool:
    """True if the Anki line says that Anki does not answer (closed, or without AnkiConnect)."""
    return any(r.key == "anki" and r.state == WARN and any(label == tr("Copy add-on code") for label, _ in r.actions)
               for r in rows)


def keys_row(settings, open_settings: Callable[[], None]) -> Row:
    from .platform_ui import key_label
    look = (tr("{key} + hover").format(key=key_label(settings.lookup_key)) if settings.lookup_key != "none"
            else tr("hover"))
    text = tr("Read the screen: {read} · Look up: {look} · Add to Anki: {anki} · Close: {close}").format(
        read=key_label(settings.hotkey), look=look, anki=key_label(settings.anki_hotkey),
        close=key_label(settings.close_key))

    def change() -> Optional[str]:
        open_settings()
        return None

    return Row("keys", OK, tr("Keys"), text, [(tr("Change…"), change)])


def rows(client, adder, settings, open_settings, key_prefix: str = "",
         import_dictionaries: Optional[Callable[[], Optional[str]]] = None, recommended=None) -> list[Row]:
    """`client`: the source of words (Yomitan, or the built-in dictionary in offline mode)."""
    words = dictionary_row(client, import_dictionaries, recommended) if getattr(client, "builtin", False) \
        else yomitan_row(client, key_prefix)
    return [ocr_row(), words, anki_row(adder), keys_row(settings, open_settings)]


def needs_setup(client, key_prefix: str = "") -> bool:
    """True if an essential piece is missing (OCR files, Yomitan bridge or, offline, an imported
    dictionary): the window then opens at first launch. A browser that is simply closed does not count."""
    from .native import ocr_ready
    if not ocr_ready():
        return True
    if getattr(client, "builtin", False):
        return not client.listening()
    from .native import bridge_registered as registered
    return not client.listening() and not any(registered(key_prefix).values())


def open_link(url: str) -> Optional[str]:
    webbrowser.open(url)
    return None


# ---------------------------------------------------------------- window
STATE_MARKS = {OK: ("✓", "#2E7D32"), WARN: ("!", "#B26A00"), BAD: ("✗", "#C62828")}


def SetupDialog(make_rows: Callable[[], list[Row]], parent=None, anki_connected=None):
    """Check window; `make_rows` is called again on each "Check again" and after a repair.
    The checks run in a background thread (reading a sample text, asking Anki and the browser can take
    seconds): the window stays responsive and shows "Checking…" meanwhile."""
    import threading

    from PySide6.QtCore import QObject, Qt, QTimer, Signal
    from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QGridLayout, QLabel, QPushButton, QVBoxLayout,
                                   QWidget)

    class Relay(QObject):   # from the checking thread to the window
        rows = Signal(object, int)
        anki_up = Signal()

    def background(work, name: str) -> None:
        threading.Thread(target=work, daemon=True, name=name).start()

    class Dialog(QDialog):
        def __init__(self) -> None:
            super().__init__(parent)
            self.setWindowTitle(tr("Ukiyomi — Setup check"))
            self.setMinimumWidth(620)
            self.rows: list[Row] = []
            self.checking = False
            self._generation = 0
            self._relay = Relay(self)
            self._relay.rows.connect(self._fill)
            self._relay.anki_up.connect(self.refresh)
            self.body = QWidget()
            self.grid = QGridLayout(self.body)
            self.grid.setColumnStretch(1, 1)
            self.grid.setVerticalSpacing(14)
            intro = QLabel(tr("Ukiyomi needs these pieces. Each one can be repaired from here."))
            intro.setWordWrap(True)
            self.status = QLabel()
            self.status.setObjectName("status")
            buttons = QDialogButtonBox()
            self.again = buttons.addButton(tr("Check again"), QDialogButtonBox.ButtonRole.ActionRole)
            self.again.clicked.connect(self.refresh)
            buttons.addButton(tr("Finish setup"), QDialogButtonBox.ButtonRole.AcceptRole).clicked.connect(self.accept)
            layout = QVBoxLayout(self)
            layout.addWidget(intro)
            layout.addWidget(self.body)
            layout.addStretch(1)
            layout.addWidget(self.status)
            layout.addWidget(buttons)
            self.message: dict[str, str] = {}
            self.refresh()
            self.poll = QTimer(self)
            self._anki_asking = False
            if anki_connected:
                self.poll.timeout.connect(self.check_anki)
                self.poll.start(3000)

        def check_anki(self):
            """AnkiConnect just installed: the line turns green by itself once Anki answers (asked in the
            background, Anki may take a moment)."""
            if self.checking or self._anki_asking or not self.isActiveWindow() or not waits_for_anki(self.rows):
                return
            self._anki_asking = True

            def work() -> None:
                try:
                    up = anki_connected()
                except Exception:  # noqa: BLE001 — Anki unreachable: asked again later
                    up = False
                self._anki_asking = False
                if up:
                    try:
                        self._relay.anki_up.emit()
                    except RuntimeError:   # window closed meanwhile
                        pass
            background(work, "setup-anki")

        def refresh(self) -> None:
            self._generation += 1
            generation = self._generation
            self.checking = True
            self.again.setEnabled(False)
            self.status.setText(tr("Checking…"))

            def work() -> None:
                try:
                    rows = make_rows()
                except Exception as e:  # noqa: BLE001 — a check that fails is shown, never a crash
                    log.exception("setup check")
                    rows = [Row("error", BAD, tr("Setup check"), str(e))]
                try:
                    self._relay.rows.emit(rows, generation)
                except RuntimeError:   # window closed meanwhile
                    pass
            background(work, "setup-check")

        def _fill(self, rows: list[Row], generation: int) -> None:
            if generation != self._generation:   # an older check, replaced by a newer one
                return
            self.checking = False
            self.again.setEnabled(True)
            self.status.setText("")
            while self.grid.count():
                w = self.grid.takeAt(0).widget()
                if w is not None:
                    w.setParent(None)   # removed right away (otherwise still found until it is destroyed)
                    w.deleteLater()
            if waits_for_anki(self.rows) and not waits_for_anki(rows):
                self.message.pop("anki", None)   # "Code copied. Restart Anki…": done
            self.rows = rows
            for i, row in enumerate(self.rows):
                mark, color = STATE_MARKS[row.state]
                icon = QLabel(mark)
                icon.setStyleSheet(f"color: {color}; font-size: 20px; font-weight: bold;")
                icon.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
                extra = self.message.get(row.key)
                text = QLabel(f"<b>{row.title}</b><br>{row.detail}" + (f"<br><i>{extra}</i>" if extra else ""))
                text.setWordWrap(True)
                text.setObjectName(f"row_{row.key}")
                self.grid.addWidget(icon, i, 0)
                self.grid.addWidget(text, i, 1)
                box = QWidget()
                col = QVBoxLayout(box)
                col.setContentsMargins(0, 0, 0, 0)
                for label, action in row.actions:
                    b = QPushButton(label)
                    if label == tr("Import a ZIP file…"):
                        b.setFlat(True)
                        b.setAutoDefault(False)
                    b.clicked.connect(lambda _=False, k=row.key, a=action: self._run(k, a))
                    col.addWidget(b)
                col.addStretch(1)
                self.grid.addWidget(box, i, 2)

        def _run(self, key: str, action) -> None:
            note = action()   # in the interface's thread: a repair may open a window
            if note:
                self.message[key] = note
            else:
                self.message.pop(key, None)
            self.refresh()

    return Dialog()
