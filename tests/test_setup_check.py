"""Installation check: ✓ / ! / ✗ states, repairs, opening at first launch."""
import pytest

import sys

from ukiyomi.config import Settings
from ukiyomi.native.windows import ocr as engines     # Windows OCR: OneOCR files, fallback OCR
from ukiyomi.setup_check import BAD, OK, WARN, SetupDialog, anki_row, keys_row, needs_setup, ocr_row, yomitan_row

IS_WINDOWS = sys.platform == "win32"

PREFIX = "Software\\ukiyomi_tests_setup\\"     # separate registry keys: never those of the real browsers


class Client:
    def __init__(self, up):
        self.up = up

    def listening(self):
        return self.up


class Anki:
    def __init__(self, up):
        self.up = up

    def listening(self):
        return self.up

    connected = listening


class Adder:
    def __init__(self, up, models=()):
        self.anki, self.models, self.model_name, self.ensured = Anki(up), list(models), "Ukiyomi", 0

    def _find_model(self):
        return self.models

    def ensure_model(self):
        self.ensured += 1
        self.models.append("Ukiyomi")


@pytest.fixture
def no_ocr_files(tmp_path, monkeypatch):
    monkeypatch.setattr(engines, "ONEOCR_DIR", tmp_path / "oneocr")
    return tmp_path / "oneocr"


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows only (Snipping Tool files)")
def test_oneocr_success_skips_fallback_and_repair(monkeypatch):
    monkeypatch.setattr(engines, "snipping_tool_reads_text", lambda: True)
    def working(engine):
        assert engine is engines.OneOcrEngine
        return ""
    monkeypatch.setattr(engines, "probe", working)
    row = ocr_row()
    assert row.state == OK and not row.actions


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows only")
@pytest.mark.parametrize("has_snipping_ocr", [False, True])
def test_setup_offers_repair_when_windows_ocr_is_needed(monkeypatch, has_snipping_ocr):
    monkeypatch.setattr(engines, "snipping_tool_reads_text", lambda: has_snipping_ocr)
    installed = False
    def probe(engine):
        if engine is engines.OneOcrEngine:
            assert has_snipping_ocr
            return "unavailable"
        return "" if installed else "missing"
    monkeypatch.setattr(engines, "probe", probe)
    monkeypatch.setattr(engines, "windows_ocr_available", lambda: installed)
    row = ocr_row()
    assert row.state == BAD and engines.install_japanese_ocr in dict(row.actions).values()
    installed = True
    row = ocr_row()
    assert row.state == (WARN if has_snipping_ocr else OK)
    assert engines.install_japanese_ocr not in dict(row.actions).values()


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows only")
def test_setup_probe_copies_snipping_tool_files(tmp_path, no_ocr_files, monkeypatch):
    from types import SimpleNamespace
    import sys
    source = tmp_path / "SnippingTool"
    source.mkdir()
    for name in engines.ONEOCR_FILES:
        (source / name).write_bytes(name.encode())
    monkeypatch.setattr(engines, "snipping_tool_reads_text", lambda: True)
    monkeypatch.setattr(engines.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=str(tmp_path)))
    monkeypatch.setitem(sys.modules, "oneocr", SimpleNamespace(OcrEngine=object))
    def probe(engine):
        engine()
        return ""
    monkeypatch.setattr(engines, "probe", probe)
    assert ocr_row().state == OK
    for name in engines.ONEOCR_FILES:
        assert (no_ocr_files / name).read_bytes() == name.encode()


def test_probe_reports_recognition_failure():
    class Broken:
        def recognize(self, image):
            raise OSError("model error")
    assert engines.probe(Broken) == "model error"


def test_probe_rejects_an_engine_that_returns_no_text():
    class Empty:
        def recognize(self, image):
            return []
    assert engines.probe(Empty)


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows only")
def test_yomitan_states_and_bridge_installation(tmp_path, monkeypatch):
    import ukiyomi.bridge as bridge
    monkeypatch.setattr(bridge, "host_dir", lambda: tmp_path)
    try:
        assert yomitan_row(Client(True), PREFIX).state == OK
        row = yomitan_row(Client(False), PREFIX)
        assert row.state == BAD and row.actions[0][0] == "Installer le pont"
        assert "Relancez le navigateur" in row.actions[0][1]()               # bridge installed (test keys)
        row = yomitan_row(Client(False), PREFIX)
        assert row.state == WARN and "Enable Yomitan API" in row.detail     # installed, browser closed
    finally:
        import winreg

        def drop(key):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                    while True:
                        try:
                            name = winreg.EnumKey(k, 0)
                        except OSError:
                            break
                        drop(key + "\\" + name)
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:
                pass
        drop(PREFIX.rstrip("\\"))


def test_anki_is_optional_and_the_note_type_can_be_created():
    assert anki_row(Adder(False)).state == WARN
    adder = Adder(True)
    row = anki_row(adder)
    assert row.state == WARN and row.actions[0][0] == "Créer le type de note"
    assert row.actions[0][1]() is None and adder.ensured == 1
    assert anki_row(adder).state == OK


def test_keys_row_and_first_run_rule(no_ocr_files, monkeypatch):
    opened = []
    row = keys_row(Settings(lookup_key="none"), lambda: opened.append(1))
    read = "⌥S" if sys.platform == "darwin" else "Alt+S"
    assert f"Lire l'écran : {read}" in row.detail and "Chercher : survol" in row.detail
    row.actions[0][1]()
    assert opened == [1]
    if not IS_WINDOWS:
        assert not needs_setup(Client(True), PREFIX)          # macOS: nothing to install for the OCR
        return
    monkeypatch.setattr(engines, "snipping_tool_reads_text", lambda: True)
    monkeypatch.setattr(engines, "probe", lambda _: pytest.fail("unexpected startup probe"))
    assert needs_setup(Client(True), PREFIX)                                 # OCR files missing
    no_ocr_files.mkdir()
    for f in engines.ONEOCR_FILES:
        (no_ocr_files / f).write_bytes(b"x")
    assert not needs_setup(Client(True), PREFIX)                             # everything is there
    assert needs_setup(Client(False), PREFIX)                                # neither API nor bridge installed


def test_dialog_shows_rows_and_runs_repairs(qtbot=None):
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton
    app = QApplication.instance() or QApplication([])
    from ukiyomi.setup_check import Row
    state = {"done": False}

    def fix():
        state["done"] = True
        return "réparé"

    def make():
        return [Row("x", OK if state["done"] else BAD, "Élément", "détail", [("Réparer", fix)])]

    def settle(dlg):   # the checks run in a background thread: wait for their result
        import time
        end = time.monotonic() + 5
        while dlg.checking and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert not dlg.checking

    dlg = SetupDialog(make)
    assert dlg.findChild(QLabel, "status").text() == "Vérification…"     # shown at once, filled when ready
    settle(dlg)
    button = next(b for b in dlg.findChildren(QPushButton) if b.text() == "Réparer")
    button.click()
    settle(dlg)
    label = dlg.findChild(QLabel, "row_x")
    assert state["done"] and "réparé" in label.text() and dlg.rows[0].state == OK
    assert dlg.windowTitle() == "Ukiyomi — Vérification de l'installation"


def test_a_slow_check_does_not_freeze_the_window():
    import threading
    import time
    from PySide6.QtWidgets import QApplication, QLabel
    app = QApplication.instance() or QApplication([])
    from ukiyomi.setup_check import Row
    release = threading.Event()

    def slow():
        release.wait(5)                       # Anki or a test read taking its time
        return [Row("x", OK, "Élément", "prêt")]

    start = time.monotonic()
    dlg = SetupDialog(slow)
    app.processEvents()
    assert time.monotonic() - start < 1 and dlg.checking     # the window is there, the check still running
    release.set()
    end = time.monotonic() + 5
    while dlg.checking and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert dlg.findChild(QLabel, "row_x") is not None


def test_a_failing_check_is_shown_instead_of_crashing():
    import time
    from PySide6.QtWidgets import QApplication, QLabel
    app = QApplication.instance() or QApplication([])

    def broken():
        raise OSError("disk on fire")

    dlg = SetupDialog(broken)
    end = time.monotonic() + 5
    while dlg.checking and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    assert dlg.rows[0].state == BAD and "disk on fire" in dlg.findChild(QLabel, "row_error").text()


def test_the_copied_code_note_goes_away_once_anki_answers():
    import time

    from PySide6.QtWidgets import QApplication, QLabel
    qapp = QApplication.instance() or QApplication([])
    adder = Adder(False, ["Ukiyomi"])
    assert "ouvrez simplement Anki" in anki_row(adder).detail      # Anki may just be closed
    dlg = SetupDialog(lambda: [anki_row(adder)])

    def settle():
        end = time.monotonic() + 5
        while dlg.checking and time.monotonic() < end:
            qapp.processEvents()
            time.sleep(0.01)
        return dlg.findChild(QLabel, "row_anki").text()
    settle()
    dlg._run("anki", dlg.rows[0].actions[0][1])
    assert "Code copié" in settle()
    adder.anki.up = True
    dlg.refresh()
    assert "Code copié" not in settle() and dlg.rows[0].state == OK


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows only")
def test_japanese_ocr_installation_never_waits_for_a_powershell_that_cannot_start(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(engines, "POWERSHELL", str(tmp_path / "missing.exe"))
    assert "PowerShell" in engines.install_japanese_ocr()


def test_probe_tries_an_engine_that_crashes_while_starting_once_more():
    starts = []

    class Flaky:
        def __init__(self):
            starts.append(1)
            if len(starts) == 1:
                raise engines.EngineStartError("access violation")

        def recognize(self, image):
            from types import SimpleNamespace
            return [SimpleNamespace(text="こんにちは 12345")]
    assert engines.probe(Flaky) == "" and len(starts) == 2
