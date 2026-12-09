"""Opening the settings: a closed Anki or browser does not make it wait, and the window does not block
Ukiyomi (Alt+S works while it is open, except while typing a new shortcut)."""
import inspect
import re
import socket
import time

import pytest

from ukiyomi.config import Settings
from ukiyomi.yomitan import listening


def test_listening_answers_fast_whether_the_port_is_open_or_closed():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    try:
        assert listening(f"http://127.0.0.1:{port}")
    finally:
        server.close()
    t0 = time.perf_counter()
    assert not listening(f"http://127.0.0.1:{port}")            # nobody there any more: refused…
    assert time.perf_counter() - t0 < 1.0                        # … without Windows' ~2 s
    assert not listening("not an address")


class Service:
    """Anki / Yomitan for the test: open or closed, and records the questions asked of it."""

    def __init__(self, up):
        self.up, self.asked = up, []

    def listening(self):
        return self.up

    def invoke(self, action):
        self.asked.append(action)
        return ["Default", "Japanese"]

    def term_entries(self, word):
        self.asked.append(word)
        return [{"definitions": [{"dictionary": "JMdict"}]}]


class Adder:
    def __init__(self, anki, yomitan):
        self.anki, self.yomitan = anki, yomitan
        self.known = type("Known", (), {"query": "deck:*"})()

    def formats(self, refresh=False):
        self.yomitan.asked.append("formats")
        return [{"name": "Ukiyomi"}]


class Hotkeys:
    def __init__(self):
        self.on = set()

    def register(self, hid, spec):
        self.on.add(hid)
        return True

    def unregister(self, hid):
        self.on.discard(hid)


def make_app(up=True):
    from ukiyomi.app import App
    anki, yomitan = Service(up), Service(up)
    app = App.__new__(App)
    app.s, app.seen_dictionaries = Settings(), ["Jitendex"]
    app.yomitan, app.adder = yomitan, Adder(anki, yomitan)
    app.close_overlay = lambda: None
    app.hotkeys, app.anki_known = Hotkeys(), {}
    app._refresh_menu = app.notify = lambda *a, **k: None
    styles = []
    popup = type("Popup", (), {"set_style": lambda self, scale, theme, width=1.0, opacity=1.0:
                               styles.append((scale, theme))})()
    app.overlay = type("Overlay", (), {"popup": popup, "styles": styles})()
    app._register_hotkeys()
    return app, anki, yomitan


@pytest.mark.parametrize("up", [False, True])
def test_settings_lists_without_asking_closed_programs(up):
    app, anki, yomitan = make_app(up)
    formats, decks, dictionaries = app._settings_lists()
    if up:
        assert (formats, decks, dictionaries) == (["Ukiyomi"], ["Japanese"], ["Jitendex", "JMdict"])
    else:
        assert (formats, decks, dictionaries) == ([], [], ["Jitendex"])     # empty lists, as before…
        assert anki.asked == yomitan.asked == []                            # … without asking anything


def test_settings_window_does_not_block_ukiyomi_and_keeps_what_changed_meanwhile(monkeypatch):
    from PySide6.QtWidgets import QApplication
    from ukiyomi import app as app_module
    from ukiyomi.app import HK_READ, HK_REGION
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(app_module, "autostart_enabled", lambda: False)
    monkeypatch.setattr(app_module, "set_autostart", lambda on: None)
    monkeypatch.setattr(Settings, "save", lambda self, path=None: None)
    app, _, _ = make_app()
    app.open_settings()
    dlg = app._settings_dlg
    assert dlg is not None and not dlg.isModal() and dlg.isVisible()
    assert {HK_READ, HK_REGION} <= app.hotkeys.on                         # Alt+S works, window open
    app.open_settings()                                                    # second click: same window
    assert app._settings_dlg is dlg
    app._on_focus_changed(None, dlg.read_key)                             # a new shortcut is typed
    assert not app.hotkeys.on & {HK_READ, HK_REGION}
    app._on_focus_changed(dlg.read_key, dlg.mode)                         # field left: active again
    assert {HK_READ, HK_REGION} <= app.hotkeys.on
    app.s.region = [10, 20, 300, 200]                                     # fixed area chosen meanwhile
    dlg.mode.setCurrentIndex(dlg.mode.findData("screen"))
    dlg.card_scale.setValue(130)
    dlg.card_theme.setCurrentIndex(dlg.card_theme.findData("light"))
    dlg.startup_notice.setChecked(False)
    dlg._accept()
    assert app._settings_dlg is None and app.s.capture_mode == "screen" and app.s.region == [10, 20, 300, 200]
    assert (app.s.card_scale, app.s.card_theme, app.s.startup_notice) == (130, "light", False)
    assert app.overlay.styles[-1] == (1.3, "light")                        # card redrawn immediately
    assert {HK_READ, HK_REGION} <= app.hotkeys.on


def test_settings_window_fields_list_matches_what_it_saves():
    from ukiyomi.settings_ui import SettingsDialog
    src = inspect.getsource(SettingsDialog._collect)
    saved = {name for left in re.findall(r"^\s*(s\.\w+(?:,\s*s\.\w+)*)\s*=", src, re.M)
             for name in re.findall(r"s\.(\w+)", left)}
    assert saved == set(SettingsDialog.FIELDS)


def test_apply_uses_the_settings_and_keeps_the_window_open(monkeypatch):
    """"Apply": try the settings (a read, a card…) and come back to the same window."""
    from PySide6.QtWidgets import QApplication
    from ukiyomi import app as app_module
    QApplication.instance() or QApplication([])
    monkeypatch.setattr(app_module, "autostart_enabled", lambda: False)
    monkeypatch.setattr(app_module, "set_autostart", lambda on: None)
    monkeypatch.setattr(Settings, "save", lambda self, path=None: None)
    app, _, _ = make_app()
    app.open_settings()
    dlg = app._settings_dlg
    assert dlg.apply_button.text() == "Appliquer"
    dlg.card_width.setValue(135)
    dlg.click_reread.setCurrentIndex(dlg.click_reread.findData(2))
    dlg.apply_button.click()
    assert app.s.card_width == 135 and app.s.click_reread_s == 2           # taken at once…
    assert app._settings_dlg is dlg and dlg.isVisible()                    # … the window stays open
    dlg.card_width.setValue(90)
    dlg.reject()                                                           # Cancel after Apply: applied stays
    assert app._settings_dlg is None and app.s.card_width == 135
