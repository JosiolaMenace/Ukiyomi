"""Offline mode wired into Ukiyomi: "Dictionary source" setting, choice of the source, Anki with the
built-in dictionary, installation check, Dictionary tab of the settings."""
from __future__ import annotations

import sys

import pytest
from test_anki_model import FakeAnki, block_of
from test_dictionary import FREQ, FRENCH, KANJI, TERMS, make_zip

from ukiyomi import anki_model
from ukiyomi.anki import AnkiAdder
from ukiyomi.config import Settings
from ukiyomi.dictionary import LocalDictionary
from ukiyomi.setup_check import BAD, OK, dictionary_row, needs_setup, rows
from ukiyomi.source import builtin, make_source, term_dictionary_names
from ukiyomi.yomitan import YomitanClient


@pytest.fixture
def local(tmp_path):
    d = LocalDictionary(tmp_path / "dict.sqlite")
    d.store.import_zip(make_zip(tmp_path / "j.zip", "Jitendex.org [2026-01-01]", TERMS))
    d.store.import_zip(make_zip(tmp_path / "fr.zip", "JMdict (French)", FRENCH))
    d.store.import_zip(make_zip(tmp_path / "f.zip", "BCCWJ", meta=FREQ))
    d.store.import_zip(make_zip(tmp_path / "k.zip", "KANJIDIC", kanji=KANJI))
    yield d
    d.store.close()


def test_setting_defaults_to_the_built_in_dictionary_and_survives_a_bad_value(tmp_path):
    path = tmp_path / "settings.json"
    assert Settings().dictionary_source == "builtin"                  # by default: offline, without a browser
    Settings(dictionary_source="yomitan").save(path)
    assert Settings.load(path).dictionary_source == "yomitan"
    path.write_text('{"dictionary_source": "autre"}', encoding="utf-8")
    assert Settings.load(path).dictionary_source == "builtin"


def test_make_source_follows_the_setting(tmp_path):
    yt = make_source(Settings(dictionary_source="yomitan"), timeout=2.0)
    assert isinstance(yt, YomitanClient) and yt.timeout == 2.0 and not builtin(yt)
    assert term_dictionary_names(yt) is None
    local = make_source(Settings(dictionary_source="builtin"), path=tmp_path / "d.sqlite")
    assert isinstance(local, LocalDictionary) and builtin(local)


def test_imported_dictionary_names_for_the_card_settings(local):
    assert term_dictionary_names(local) == ["Jitendex.org", "JMdict (French)"]   # without version, words only
    local.store.set_enabled("JMdict (French)", False)
    assert term_dictionary_names(local) == ["Jitendex.org"]


def test_anki_card_with_the_builtin_dictionary(local):
    anki = FakeAnki()
    adder = AnkiAdder(local, anki, format_name="Expression")   # Yomitan template chosen before: irrelevant offline
    assert adder.own_model and adder.formats(refresh=True) == []
    adder.dictionaries = ("", "JMdict (French)")
    b = block_of("食べさせられなかった。")
    res = adder.add(b.text_from(0, 20), b, 0, 10)
    assert res.status == "added" and res.deck == "Ukiyomi"
    note = anki.added[0]
    assert note["modelName"] == anki_model.MODEL_NAME
    f = note["fields"]
    assert (f["Word"], f["Reading"]) == ("食べる", "たべる")
    assert f["Furigana"] == "<ruby>食<rt>た</rt></ruby>べる"
    assert "to eat" in f["Meaning"] and f["Meaning2"] == "manger"
    assert "ショク" in f["Kanji"] and f["Frequency"] == "BCCWJ 500"
    assert f["Sentence"] == "<b>食べさせられなかった</b>。"


def test_anki_says_which_dictionary_misses_the_word(local):
    adder = AnkiAdder(local, FakeAnki())
    res = adder.add("xyz", block_of("xyz。"), 0, 3)
    assert res.status == "error" and "intégré" in res.message


def test_setup_check_shows_imported_dictionaries(local, tmp_path):
    imported = []
    row = dictionary_row(local, lambda: imported.append(1))
    assert row.state == OK and "4" in row.detail and "Jitendex" in row.detail
    assert row.actions[0][0] == "Dictionnaires recommandés"
    row.actions[1][1]()
    assert imported == [1]
    empty = LocalDictionary(tmp_path / "empty.sqlite")
    row = dictionary_row(empty, lambda: None)
    assert row.state == BAD and len(row.actions) == 2   # import, find dictionaries


def test_setup_rows_and_first_run_in_offline_mode(local, tmp_path, monkeypatch):
    import ukiyomi.native as native
    adder = type("Adder", (), {"anki": type("A", (), {"connected": lambda self: False})()})()
    keys = rows(local, adder, Settings(), lambda: None, import_dictionaries=lambda: None)
    assert keys[1].key == "yomitan" and keys[1].title == "Dictionnaires"
    monkeypatch.setattr(native, "ocr_ready", lambda: True)
    assert not needs_setup(local)
    assert needs_setup(LocalDictionary(tmp_path / "empty.sqlite"))


def test_settings_dictionary_tab_manages_the_list(local, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    from ukiyomi.settings_ui import SettingsDialog
    QApplication.instance() or QApplication([])
    dlg = SettingsDialog(Settings(dictionary_source="yomitan"), autostart=False, local=local)
    assert not dlg.builtin_box.isEnabled()                       # Yomitan mode: list grayed out
    dlg.source.setCurrentIndex(dlg.source.findData("builtin"))
    assert dlg.builtin_box.isEnabled()
    titles = [dlg.dict_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(dlg.dict_list.count())]
    assert titles == ["Jitendex.org [2026-01-01]", "JMdict (French)", "BCCWJ", "KANJIDIC"]
    dlg.dict_list.setCurrentRow(1)
    dlg._move_dictionary(-1)                                      # JMdict (French) moves up
    assert [d.title for d in local.dictionaries()][:2] == ["JMdict (French)", "Jitendex.org [2026-01-01]"]
    assert dlg.dict_list.currentRow() == 0
    dlg.dict_list.item(0).setCheckState(Qt.CheckState.Unchecked)  # disabled
    assert not local.dictionaries()[0].enabled
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    dlg.dict_list.setCurrentRow(2)
    dlg._remove_dictionary()                                      # BCCWJ removed
    assert [d.title for d in local.dictionaries()] == ["JMdict (French)", "Jitendex.org [2026-01-01]", "KANJIDIC"]
    assert dlg.dictionaries_changed
    assert dlg.main_dict.findData("Jitendex.org") >= 0          # Card tab: imported dictionaries offered
    dlg._accept()
    s, _ = dlg.result_settings()
    assert s.dictionary_source == "builtin"


def test_run_imports_reports_each_file(tmp_path):
    from ukiyomi.dictionary_ui import run_imports
    d = LocalDictionary(tmp_path / "d.sqlite")
    good = make_zip(tmp_path / "good.zip", "Good", TERMS)
    (tmp_path / "bad.zip").write_bytes(b"nope")
    seen = []
    lines = run_imports(d, [str(good), str(tmp_path / "bad.zip")], lambda name, i, n: seen.append((name, i, n)))
    assert lines[0] == "Good : importé" and lines[1].startswith("bad.zip : pas importé")
    assert seen == [("good.zip", 1, 1)]
    d.store.close()


def test_app_switches_source_and_forgets_results(local, monkeypatch):
    from ukiyomi import source
    from ukiyomi.app import App
    monkeypatch.setattr(source, "_local", local)
    app = App.__new__(App)
    app.s = Settings(dictionary_source="builtin")
    app.adder = AnkiAdder(YomitanClient(), FakeAnki())
    app.adder._formats = [{"name": "x"}]
    app.cache, app.kanji_cache, app.seen_dictionaries = {"日": []}, {"日": None}, ["Old"]
    app._yomitan_down_until, app.links = 99.0, {"yomitan": True, "anki": None}
    app._check_links = lambda: None
    app._apply_source()
    assert app.yomitan is local and app.adder.yomitan is local and app.adder._formats is None
    assert not app.cache and not app.kanji_cache and not app.seen_dictionaries
    assert app._yomitan_down_until == 0.0 and app.links["yomitan"] is None
    assert app._known_dictionaries() == ["Jitendex.org", "JMdict (French)"]


def test_dictionaries_move_out_of_the_settings_folder_once(tmp_path):
    from ukiyomi.dictionary.local import moved_database
    old, new = tmp_path / "Roaming" / "dictionaries.sqlite", tmp_path / "Local" / "dictionaries.sqlite"
    d = LocalDictionary(old)
    d.store.import_zip(make_zip(tmp_path / "j.zip", "Jitendex.org [2026-01-01]", TERMS))
    d.store.close()
    assert moved_database(old, new) == new and new.is_file()
    assert not list(old.parent.iterdir())                         # nothing left behind, write-ahead log included
    moved = LocalDictionary(new)
    assert [i.title for i in moved.dictionaries()] == ["Jitendex.org [2026-01-01]"]
    moved.store.close()
    assert moved_database(old, new) == new                        # done once: nothing more to move


@pytest.mark.skipif(sys.platform != "win32", reason="Windows refuses to move an open file")
def test_dictionaries_in_use_stay_where_they_are(tmp_path):
    from ukiyomi.dictionary.local import moved_database
    old, new = tmp_path / "Roaming" / "dictionaries.sqlite", tmp_path / "Local" / "dictionaries.sqlite"
    d = LocalDictionary(old)
    d.store.import_zip(make_zip(tmp_path / "j.zip", "Jitendex.org [2026-01-01]", TERMS))
    try:
        assert moved_database(old, new) == old and old.is_file() and not new.exists()   # moved at a later start
    finally:
        d.store.close()


def test_settings_offer_the_recommended_dictionaries(local, monkeypatch):
    from PySide6.QtWidgets import QApplication

    import ukiyomi.dictionary_ui as ui
    from ukiyomi.settings_ui import SettingsDialog
    QApplication.instance() or QApplication([])
    asked = []
    monkeypatch.setattr(ui, "recommended_dialog", lambda store, parent: asked.append(store) or "JMdict: importé")
    dlg = SettingsDialog(Settings(), autostart=False, local=local)
    assert dlg.dict_recommended.text() == "Dictionnaires recommandés…"
    dlg.dict_recommended.click()
    assert asked == [local] and dlg.dictionaries_changed and dlg.dict_status.text() == "JMdict: importé"
