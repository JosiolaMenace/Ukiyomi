import io

import pytest

from ukiyomi import dictionary_ui as ui


def test_download_streams_selected_dictionary(monkeypatch, tmp_path):
    payload = b"zip" * 100000
    response = io.BytesIO(payload)
    response.headers = {"Content-Length": str(len(payload))}
    urls, updates = [], []

    def open_url(url, timeout):
        urls.append(url)
        return response

    monkeypatch.setattr(ui.web, "urlopen", open_url)
    name = "JMdict_french.zip"
    ui.download_dictionary(name, tmp_path, lambda *args: updates.append(args))
    assert urls == [ui.DICTIONARY_BASE + name]
    assert (tmp_path / name).read_bytes() == payload
    assert updates[-1][1:] == (len(payload), len(payload))


def test_incomplete_download_never_reaches_import(monkeypatch, tmp_path):
    response = io.BytesIO(b"short")
    response.headers = {"Content-Length": "10"}
    monkeypatch.setattr(ui.web, "urlopen", lambda *args, **kwargs: response)
    with pytest.raises(OSError):
        ui.download_dictionary("JMdict_french.zip", tmp_path, lambda *args: None)


@pytest.mark.parametrize("reply, expected", [(6, True), (5, False), (None, False), ({}, False)])
def test_ankiconnect_checks_protocol_even_if_port_is_open(monkeypatch, reply, expected):
    from ukiyomi.anki import AnkiClient
    client = AnkiClient()
    monkeypatch.setattr(client, "listening", lambda: True)
    def respond(action, timeout):
        assert action == "version"
        return reply
    monkeypatch.setattr(client, "invoke_slow", respond)
    assert client.connected() is expected


def test_recommended_dialog_prioritizes_install_and_uses_selected_archive(monkeypatch):
    from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QPushButton, QToolButton
    app = QApplication.instance() or QApplication([])
    opened = []
    monkeypatch.setattr(ui.webbrowser, "open", opened.append)
    monkeypatch.setattr(ui, "progress_dialog", lambda local, paths, parent, filename: filename)

    def select(dialog):
        language, dictionary = dialog.findChildren(QComboBox)
        assert dictionary.currentData() == "JMdict_french.zip JMdict_english.zip"   # French knows few words
        assert dictionary.findData("JMdict_french.zip") >= 0
        assert dictionary.findData("KANJIDIC_french.zip") >= 0
        language.setCurrentText("Deutsch")
        assert dictionary.findData("KANJIDIC_french.zip") == -1
        language.setCurrentText("English")
        dictionary.setCurrentIndex(dictionary.findData("JMdict_english_with_examples.zip"))
        assert next(b for b in dialog.findChildren(QPushButton) if b.isDefault()).text() == "Télécharger et importer"
        menu = dialog.findChild(QToolButton).menu()
        assert not menu.isVisible()
        menu.actions()[0].trigger()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(QDialog, "exec", select)
    assert ui.recommended_dialog(None) == ["JMdict_english_with_examples.zip"]
    assert opened == [ui.DICTIONARY_BASE + "JMdict_english_with_examples.zip"]


# ------------------------------------------------------------------ progress window: download, cancel
def dictionary_zip(path, title, word, banks=1):
    import json
    import zipfile
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("index.json", json.dumps({"title": title, "revision": "1", "format": 3}))
        for i in range(banks):
            z.writestr(f"term_bank_{i + 1}.json", json.dumps([[word, "", "n", "", 0, [title], i, ""]]))
    return str(path)


def press_cancel():
    from PySide6.QtWidgets import QApplication, QProgressDialog, QPushButton
    box = next(w for w in QApplication.topLevelWidgets() if isinstance(w, QProgressDialog) and w.isVisible())
    box.findChild(QPushButton).click()


@pytest.fixture
def local(tmp_path):
    from PySide6.QtWidgets import QApplication
    from ukiyomi.dictionary import LocalDictionary
    QApplication.instance() or QApplication([])
    return LocalDictionary(tmp_path / "dict.sqlite")


def test_both_dictionaries_are_downloaded_then_imported_in_order(local, monkeypatch):
    from pathlib import Path
    monkeypatch.setattr(ui, "download_dictionary", lambda name, folder, progress: dictionary_zip(
        Path(folder) / name, name[:-4] + " [2026-12-09]", "猫"))
    report = ui.progress_dialog(local, [], None, ["JMdict_french.zip", "JMdict_english.zip"])
    assert report.count("importé") == 2
    assert [d.title[:-13] for d in local.dictionaries()] == ["JMdict_french", "JMdict_english"]


def test_a_failed_download_says_what_to_do(local, monkeypatch):
    def offline(*args):
        raise OSError("getaddrinfo failed")
    monkeypatch.setattr(ui, "download_dictionary", offline)
    report = ui.progress_dialog(local, [], None, ["JMdict_english.zip"])
    assert "connexion Internet" in report and "getaddrinfo failed" in report and local.dictionaries() == []


def test_cancelling_a_stuck_download_does_not_wait_for_the_network(local, monkeypatch):
    import threading

    from PySide6.QtCore import QTimer
    network, finished = threading.Event(), threading.Event()

    def stuck(name, folder, progress):
        network.wait(20)
        try:
            progress("", 1, 2)
        finally:
            finished.set()
    monkeypatch.setattr(ui, "download_dictionary", stuck)
    QTimer.singleShot(50, press_cancel)
    assert ui.progress_dialog(local, [], None, ["JMdict_english.zip"]) == "Annulé."
    assert not finished.is_set()                                  # back at once, the network still silent
    network.set()
    assert finished.wait(5) and local.dictionaries() == []


def test_cancelling_an_import_undoes_it(local, tmp_path, monkeypatch):
    import threading

    from PySide6.QtCore import QTimer
    path = dictionary_zip(tmp_path / "a.zip", "A", "猫", banks=3)
    real, pressed = local.store.import_zip, threading.Event()

    def slow(p, progress):
        def step(i, n):
            assert pressed.wait(5)
            progress(i, n)
        return real(p, progress=step)
    monkeypatch.setattr(local.store, "import_zip", slow)

    def press():
        press_cancel()
        QTimer.singleShot(50, pressed.set)                        # once the window has taken the click
    QTimer.singleShot(50, press)
    assert ui.progress_dialog(local, [path], None) == "Annulé."
    assert local.dictionaries() == []


def test_https_certificates_are_checked_by_the_system(monkeypatch):
    import ssl

    import truststore

    from ukiyomi import web
    asked = []
    monkeypatch.setattr(web.urllib.request, "urlopen", lambda url, timeout, context: asked.append(context))
    web.urlopen("https://example.org", timeout=5)
    context = asked[0]
    assert isinstance(context, truststore.SSLContext)
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
