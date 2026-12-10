"""Settings window (opened from the notification-area icon, or the menu bar on Mac),
in seven tabs: Reading, Mouse, Dictionary, Card, Shortcuts, Anki, General. In each tab, the settings
that go together are in the same frame (QGroupBox); the mouse-on-overlay one is checked in its title."""
from __future__ import annotations

import copy
from typing import Optional

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QCursor, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QFrame,
                               QGroupBox, QHBoxLayout, QKeySequenceEdit, QLabel, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QScrollArea, QSlider, QTabWidget, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from .config import (AROUND_SIZES, AUTO_DICT, CAPTURE_MODES, CARD_OPACITIES, CARD_SCALES, CARD_SENSES, CARD_THEMES,
                     CARD_WIDTHS, CURSOR_RETURNS, CLICK_REREADS, DICTIONARY_SOURCES, HOVER_DELAYS, LOOKUP_KEYS,
                     NO_DICT, SELECT_KEYS, SHORTER_KEY, TEXT_CHANGES, Settings, decks_query, follow_lookup_key,
                     query_decks)
from .i18n import AUTO_LANGUAGE, LANGUAGE_NAMES, available_languages, tr
from .native import MouseLayer, ScrollWatcher, qt_to_spec
from .platform_ui import IS_MAC, key_label

QT_NAMES = {"win": "Meta", "esc": "Esc", "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "del": "Del", "ins": "Ins"}


def spec_to_qt(spec: str) -> str:
    return "+".join(QT_NAMES.get(p, p.upper() if len(p) == 1 else p.capitalize()) for p in spec.split("+"))


def region_text(region) -> str:
    if not region:
        return tr("none (choose it with the shortcut or from the icon)")
    l, t, w, h = region
    return tr("{w} × {h} pixels, corner at ({l}, {t})").format(w=w, h=h, l=l, t=t)


class DeckTree(QTreeWidget):
    """Anki decks to check, as a tree ("Japanese::Vocab" under "Japanese"). Checking a deck counts its
    subdecks: they are checked and grayed out. No deck checked: the whole collection."""

    def __init__(self, decks: list[str], checked: list[str]) -> None:
        super().__init__()
        self.setHeaderHidden(True)
        self.setMinimumHeight(190)
        self._items: dict[str, QTreeWidgetItem] = {}
        self._busy = False
        for name in sorted(set(decks) | set(checked), key=str.lower):
            self._item(name)
        self.itemChanged.connect(self._on_changed)
        for name in checked:
            self._items[name].setCheckState(0, Qt.CheckState.Checked)
            parent = self._items[name].parent()
            while parent is not None:      # checked deck visible without unfolding the whole tree
                parent.setExpanded(True)
                parent = parent.parent()

    def _item(self, name: str) -> QTreeWidgetItem:
        if name in self._items:
            return self._items[name]
        parent_name, _, short = name.rpartition("::")
        parent = self._item(parent_name) if parent_name else None
        item = QTreeWidgetItem([short])
        item.setData(0, Qt.ItemDataRole.UserRole, name)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(0, Qt.CheckState.Unchecked)
        (parent.addChild(item) if parent is not None else self.addTopLevelItem(item))
        self._items[name] = item
        return item

    def _on_changed(self, item: QTreeWidgetItem, _column: int) -> None:
        if self._busy:
            return
        self._busy = True
        on = item.checkState(0) == Qt.CheckState.Checked
        stack = [item.child(i) for i in range(item.childCount())]
        while stack:
            child = stack.pop()
            child.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            child.setDisabled(on)
            stack += [child.child(i) for i in range(child.childCount())]
        self._busy = False

    def checked_decks(self) -> list[str]:
        """Checked decks, without those already included in a checked parent deck."""
        out = []
        for name, item in self._items.items():
            parent = item.parent()
            if item.checkState(0) == Qt.CheckState.Checked and not (
                    parent is not None and parent.checkState(0) == Qt.CheckState.Checked):
                out.append(name)
        return out


# preview of the card in the settings: a conjugated word with several meanings, over lines of a game
PREVIEW_ENTRY = {"headwords": [{"term": "食べる", "reading": "たべる", "sources": [{"originalText": "食べなかった"}]}],
                 "definitions": [{"dictionary": "Jitendex.org", "entries": [g]} for g in
                                 ("to eat", "to live on (e.g. a salary)", "to bite (of insects)", "to consume",
                                  "to make a living")],
                 "inflectionRuleChainCandidates": [{"source": "algorithm",
                                                    "inflectionRules": [{"name": "negative"}, {"name": "-た"}]}]}
PREVIEW_BACKDROP = ("「ねえ、まだ何も食べなかったの？」", "「うん……お腹すいたなあ」")


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: gray;")
    return label


class ScrollingPage(QScrollArea):
    """A tab taller than small screens: shown whole when there is room, with a scrollbar otherwise."""

    def __init__(self, page: QWidget) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(page)
        page.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        self.setMinimumWidth(page.minimumSizeHint().width() + self.verticalScrollBar().sizeHint().width())
        for w in page.findChildren(QComboBox) + page.findChildren(QSlider):
            w.installEventFilter(self)

    def sizeHint(self):  # noqa: N802
        return self.widget().sizeHint()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Wheel and isinstance(obj, (QComboBox, QSlider)):
            event.ignore()   # the wheel scrolls the page, it does not change a setting on the way
            return True
        return super().eventFilter(obj, event)


class SettingsDialog(QDialog):
    applied = Signal()   # "Apply": the settings of the window are taken, the window stays open
    # Settings changed by this window: only those are taken when it is confirmed (not the chosen fixed area,
    # nor a mode changed from the icon while it was open)
    FIELDS = ("hotkey", "region_hotkey", "anki_hotkey", "shorter_hotkey", "longer_hotkey", "wheel_adjust",
              "anki_format", "anki_deck", "anki_check_duplicates", "anki_known_query", "kanji_always", "anki_audio",
              "main_dictionary", "backup_dictionary", "lookup_key", "select_key", "capture_mode", "around_size",
              "hover_delay_ms", "mouse_layer", "cursor_return", "close_on_click", "scroll_closes", "text_change",
              "click_reread_s",
              "layer_click_passes", "layer_wheel_passes",
              "language", "startup_notice", "card_scale", "card_theme", "card_width", "card_opacity", "card_senses",
              "dictionary_source", "card_audio")

    def __init__(self, settings: Settings, autostart: bool, anki_formats: Optional[list[str]] = None,
                 anki_decks: Optional[list[str]] = None, dictionaries: Optional[list[str]] = None,
                 parent=None, local=None) -> None:
        """`local`: the built-in dictionary (LocalDictionary) whose list the Dictionary tab manages; by
        default, the one in the settings folder."""
        super().__init__(parent)
        self.setWindowTitle(tr("Ukiyomi — Settings"))
        self.setMinimumWidth(620)
        self._s = copy.deepcopy(settings)
        self._local = local
        self.dictionaries_changed = False   # import, removal…: the application re-reads the list and forgets its results
        self.tabs = tabs = QTabWidget()
        tabs.addTab(self._reading_tab(settings), tr("Reading"))
        tabs.addTab(self._mouse_tab(settings), tr("Mouse"))
        tabs.addTab(self._dictionary_tab(settings), tr("Dictionary"))
        tabs.addTab(self._card_tab(settings, dictionaries or []), tr("Card"))
        tabs.addTab(self._keys_tab(settings), tr("Shortcuts"))
        tabs.addTab(self._anki_tab(settings, anki_formats or [], anki_decks or []), "Anki")
        tabs.addTab(self._general_tab(settings, autostart), tr("General"))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Apply
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        self.apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
        self.apply_button.setText(tr("Apply"))
        self.apply_button.setToolTip(tr("Use these settings now and keep this window open, to try them and "
                                        "come back."))
        self.apply_button.clicked.connect(self._apply)
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        layout.addWidget(buttons)
        self._lookup_prev = settings.lookup_key
        self.lookup.currentIndexChanged.connect(self._on_lookup_changed)
        self.mouse_layer.toggled.connect(self._sync_enabled)   # irrelevant without the mouse layer
        self.close_click.toggled.connect(self._sync_enabled)
        self.mode.currentIndexChanged.connect(self._sync_enabled)
        self.anki_format.currentIndexChanged.connect(self._sync_enabled)
        self.source.currentIndexChanged.connect(self._sync_enabled)
        self._sync_enabled()
        screen = QGuiApplication.screenAt(QCursor.pos()) or self.screen()
        room = screen.availableGeometry().height() - 48   # title bar
        self.resize(self.sizeHint().width(), min(self.sizeHint().height(), room))

    # ------------------------------------------------------------ tabs
    def _reading_tab(self, settings: Settings) -> QWidget:
        self.mode = QComboBox()
        for k, label in CAPTURE_MODES.items():
            self.mode.addItem(tr(label), k)
        self.mode.setCurrentIndex(list(CAPTURE_MODES).index(settings.capture_mode))
        self.around = QComboBox()
        for k, (label, _fraction) in AROUND_SIZES.items():
            self.around.addItem(tr(label), k)
        self.around.setCurrentIndex(list(AROUND_SIZES).index(settings.around_size))
        self.around.setToolTip(tr("The smaller the area, the faster the reading; text cut at the edge of the "
                                  "area is not read."))
        self.lookup = QComboBox()
        for k, label in LOOKUP_KEYS.items():
            self.lookup.addItem(tr(label), k)
        self.lookup.setCurrentIndex(list(LOOKUP_KEYS).index(settings.lookup_key))
        self.select = QComboBox()
        for k, label in SELECT_KEYS.items():
            self.select.addItem(tr(label), k)
        self.select.setCurrentIndex(list(SELECT_KEYS).index(settings.select_key))
        self.select.setToolTip(tr("Hold the key at the start of the text, move the mouse to the end (without "
                                  "clicking), release: the text is copied."))
        self.hover_delay = QComboBox()
        for ms in HOVER_DELAYS:
            self.hover_delay.addItem(tr("None") if not ms else f"{ms} ms", ms)
        self.hover_delay.setCurrentIndex(max(self.hover_delay.findData(settings.hover_delay_ms), 0))
        self.hover_delay.setToolTip(tr("The card only appears once the mouse stops on the word: it no longer "
                                       "flickers when the mouse crosses the text."))
        self.text_change = QComboBox()
        for k, label in TEXT_CHANGES.items():
            self.text_change.addItem(tr(label), k)
        self.text_change.setCurrentIndex(list(TEXT_CHANGES).index(settings.text_change))
        self.text_change.setToolTip(tr("“Read again”: at each new line of dialogue (once the text is still), the "
                                       "same area is read again, without {read}.").format(
            read=key_label(settings.hotkey)))

        self.click_reread = QComboBox()
        for sec in CLICK_REREADS:
            self.click_reread.addItem(tr("Nothing") if not sec else tr("Read again after {n} s").format(n=sec), sec)
        self.click_reread.setCurrentIndex(max(self.click_reread.findData(settings.click_reread_s), 0))
        self.click_reread.setToolTip(tr("For visual novels: the click that closes the overlay also shows the next "
                                        "line of the game; a moment later, the same area is read again, without "
                                        "{read}. Nothing is shown if no text is found.").format(
            read=key_label(settings.hotkey)))

        area = QFormLayout()
        area.addRow(tr("Default captured area:"), self.mode)
        area.addRow(tr("Current fixed area:"), QLabel(region_text(settings.region)))
        area.addRow(tr("Size around the mouse:"), self.around)
        area.addRow(tr("When the text changes on screen:"), self.text_change)
        area.addRow(tr("After a click closes the overlay:"), self.click_reread)
        look = QFormLayout()
        look.addRow(tr("Key to hold to look up:"), self.lookup)
        look.addRow(tr("Delay before the card (simple hover):"), self.hover_delay)
        look.addRow(tr("Key to hold to copy:"), self.select)
        return self._page(self._group(tr("Area read"), area), self._group(tr("Look up and copy"), look))

    def _mouse_tab(self, settings: Settings) -> QWidget:
        """Click and wheel on the overlay, then the mouse on the overlay (for games) and everything that depends on it,
        checked or unchecked at once in its frame's title."""
        self.close_click = QCheckBox(tr("A click outside the card closes the overlay"))
        self.close_click.setChecked(settings.close_on_click)
        self.scroll_close = QCheckBox(tr("Scrolling the page (trackpad, wheel) closes the overlay"))
        self.scroll_close.setToolTip(tr("Except on a highlighted word, with the option below. With the mouse on the "
                                        "overlay, its own option about the wheel decides instead."))
        self.scroll_close.setChecked(settings.scroll_closes)
        if ScrollWatcher is None:    # Windows
            self.wheel_adjust = QCheckBox(tr("Wheel on the word: up lengthens it, down shortens it"))
            self.wheel_adjust.setToolTip(tr("Without the mouse on the overlay, the wheel is only taken while a card "
                                            "is shown; the rest of the time, it scrolls the page as usual."))
        else:                        # Mac: below the scrolling that closes the overlay
            self.wheel_adjust = QCheckBox(tr("On a highlighted word, the wheel changes its length"))
            self.wheel_adjust.setToolTip(tr("Rest the mouse a moment on the highlighted word or on its card: the "
                                            "wheel then changes the length of the word instead of closing the "
                                            "overlay. Needs the Accessibility permission for Ukiyomi, asked when "
                                            "you turn this on."))
        self.wheel_adjust.setChecked(settings.wheel_adjust)
        click_wheel = QFormLayout()
        click_wheel.addRow(self.close_click)
        if ScrollWatcher is not None:   # Mac
            click_wheel.addRow(self.scroll_close)
        click_wheel.addRow(self.wheel_adjust)

        # mouse on the overlay: the checkbox is in the frame's title, which grays out everything it contains
        self.mouse_layer = QGroupBox(tr("Mouse on the overlay (for games)"))
        self.mouse_layer.setCheckable(True)
        self.mouse_layer.setChecked(settings.mouse_layer)
        if hasattr(MouseLayer, "ask_permission"):   # Mac: event tap, permission asked when checking
            self.mouse_layer.setToolTip(tr("For games. Needs the Accessibility permission for Ukiyomi, asked when "
                                           "you turn this on."))
        self.cursor_return = QComboBox()
        for k, label in CURSOR_RETURNS.items():
            self.cursor_return.addItem(tr(label), k)
        self.cursor_return.setCurrentIndex(list(CURSOR_RETURNS).index(settings.cursor_return))
        # leave the overlay in a single gesture (Windows and Mac)
        self.layer_click = QCheckBox(tr("A click outside the card also goes to the game"))
        self.layer_click.setToolTip(tr("One click closes the overlay and clicks in the game, under Ukiyomi's "
                                       "pointer. Unchecked: the click only closes the overlay."))
        self.layer_click.setChecked(settings.layer_click_passes)
        self.layer_wheel = QCheckBox(tr("The wheel outside the word goes to the game and closes the overlay"))
        self.layer_wheel.setToolTip(tr("On the highlighted word or on its card, the wheel still changes the length "
                                       "of the word. Unchecked: elsewhere, the wheel does nothing."))
        self.layer_wheel.setChecked(settings.layer_wheel_passes)
        layer = QFormLayout(self.mouse_layer)
        layer.addRow(_hint(tr("While you read, the game or program underneath no longer sees the mouse move.")))
        layer.addRow(tr("After reading, the mouse goes back:"), self.cursor_return)
        if self._layer_passes():
            layer.addRow(self.layer_click)
            layer.addRow(self.layer_wheel)

        groups = [self._group(tr("Click and wheel"), click_wheel)]
        if MouseLayer is not None:   # system without mouse layer: neither the option nor what depends on it
            groups.append(self.mouse_layer)
        return self._page(*groups)

    def _general_tab(self, settings: Settings, autostart: bool) -> QWidget:
        self.autostart = QCheckBox(tr("Open Ukiyomi at login") if IS_MAC
                                   else tr("Start Ukiyomi when signing in to Windows"))
        self.autostart.setChecked(autostart)
        self.startup_notice = QCheckBox(tr("Show the “Ready” notification at startup (errors are always shown)"))
        self.startup_notice.setChecked(settings.startup_notice)
        self.language = QComboBox()
        self.language.addItem(tr("Automatic (macOS language)") if IS_MAC else tr("Automatic (Windows language)"),
                              AUTO_LANGUAGE)
        for code in available_languages():
            self.language.addItem(LANGUAGE_NAMES.get(code, code), code)
        self.language.setCurrentIndex(max(self.language.findData(settings.language), 0))
        start = QFormLayout()
        start.addRow(self.autostart)
        start.addRow(self.startup_notice)
        lang = QFormLayout()
        lang.addRow(tr("Language (at next start):"), self.language)
        return self._page(self._group(tr("Startup"), start), self._group(tr("Interface"), lang))

    def _dictionary_tab(self, settings: Settings) -> QWidget:
        """Source of words (Yomitan / built-in) and, for the built-in dictionary, the imported dictionaries:
        import, removal, activation, order. These list changes apply immediately (not on "OK")."""
        self.source = QComboBox()
        for k, label in DICTIONARY_SOURCES.items():
            self.source.addItem(tr(label), k)
        self.source.setCurrentIndex(max(self.source.findData(settings.dictionary_source), 0))
        self.dict_list = QListWidget()
        self.dict_list.setMinimumHeight(150)
        self.dict_list.itemChanged.connect(self._on_dict_checked)
        self.dict_recommended = QPushButton(tr("Recommended dictionaries…"))
        self.dict_recommended.setToolTip(tr("Choose the language of the definitions and a dictionary (JMdict, "
                                            "KANJIDIC…): Ukiyomi downloads and imports it."))
        self.dict_recommended.clicked.connect(lambda: self._import_dictionaries(recommended=True))
        self.dict_import = QPushButton(tr("Import…"))
        self.dict_import.clicked.connect(lambda: self._import_dictionaries())
        self.dict_remove = QPushButton(tr("Remove"))
        self.dict_remove.clicked.connect(self._remove_dictionary)
        self.dict_up, self.dict_down = QPushButton(tr("Up")), QPushButton(tr("Down"))
        self.dict_up.clicked.connect(lambda: self._move_dictionary(-1))
        self.dict_down.clicked.connect(lambda: self._move_dictionary(1))
        self.dict_list.currentRowChanged.connect(lambda _row: self._sync_dict_buttons())
        self.dict_status = _hint("")
        buttons = QHBoxLayout()
        for b in (self.dict_recommended, self.dict_import, self.dict_remove, self.dict_up, self.dict_down):
            buttons.addWidget(b)
        buttons.addStretch(1)
        self.builtin_box = QGroupBox(tr("Built-in dictionary (offline)"))
        box = QVBoxLayout(self.builtin_box)
        box.addWidget(QLabel(tr("Imported dictionaries (the first ones come first on the card):")))
        box.addWidget(self.dict_list)
        box.addLayout(buttons)
        box.addWidget(self.dict_status)
        box.addWidget(_hint(tr("Import the .zip files of Yomitan dictionaries: Jitendex or JMdict (meanings), "
                               "JMdict French (second language), KANJIDIC (kanji readings), a frequency list "
                               "(BCCWJ, JPDB…), or a recommended dictionary in one click. They are stored on this "
                               "computer.")))
        form = QFormLayout()
        form.addRow(tr("Look words up with:"), self.source)
        form.addRow(_hint(tr("Yomitan: the browser extension, which must stay open. Built-in: the dictionaries "
                             "imported below, without the browser (offline).")))
        self.source.currentIndexChanged.connect(lambda _i: self._sync_dict_buttons())
        self._fill_dictionaries()
        return self._page(self._group(tr("Source of the words"), form), self.builtin_box)

    def local(self):
        if self._local is None:
            from .source import local_dictionary
            self._local = local_dictionary()
        return self._local

    def _fill_dictionaries(self, select: Optional[str] = None) -> None:
        self.dict_list.blockSignals(True)
        self.dict_list.clear()
        try:
            infos = self.local().dictionaries()
        except Exception as e:  # noqa: BLE001 — unreadable database: say so, importing can rebuild it
            infos = []
            self.dict_status.setText(tr("The built-in dictionary cannot be read: {error}").format(error=e))
        kinds = {"terms": tr("words"), "frequency": tr("frequency"), "kanji": tr("kanji"), "tags": tr("tags")}
        for info in infos:
            count = info.terms or info.meta or info.kanji
            item = QListWidgetItem(f"{info.title}   ({kinds[info.kind]}, {count:,})".replace(",", " "))
            item.setData(Qt.ItemDataRole.UserRole, info.title)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if info.enabled else Qt.CheckState.Unchecked)
            self.dict_list.addItem(item)
            if info.title == select:
                self.dict_list.setCurrentItem(item)
        self.dict_list.blockSignals(False)
        if not infos and not self.dict_status.text():
            self.dict_status.setText(tr("No dictionary imported yet."))
        self._sync_dict_buttons()

    def _sync_dict_buttons(self) -> None:
        on = self.source.currentData() == "builtin"
        self.builtin_box.setEnabled(on)
        row, n = self.dict_list.currentRow(), self.dict_list.count()
        self.dict_remove.setEnabled(row >= 0)
        self.dict_up.setEnabled(row > 0)
        self.dict_down.setEnabled(0 <= row < n - 1)

    def _current_title(self) -> Optional[str]:
        item = self.dict_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _import_dictionaries(self, recommended: bool = False) -> None:
        """Import of .zip files, or (`recommended`) download and import of a recommended dictionary."""
        from .dictionary_ui import import_dialog, recommended_dialog
        report = (recommended_dialog if recommended else import_dialog)(self.local(), self)
        if report is None:
            return
        self.dictionaries_changed = True
        self.dict_status.setText(report)
        self._fill_dictionaries()
        self._refresh_card_dictionaries()

    def _remove_dictionary(self) -> None:
        title = self._current_title()
        if not title or QMessageBox.question(
                self, tr("Remove a dictionary"),
                tr("Remove “{title}” from the built-in dictionary? You can import its .zip file again later.").format(
                    title=title)) != QMessageBox.StandardButton.Yes:
            return
        self.local().store.remove(title)
        self.dictionaries_changed = True
        self.dict_status.setText(tr("{title}: removed").format(title=title))
        self._fill_dictionaries()
        self._refresh_card_dictionaries()

    def _move_dictionary(self, step: int) -> None:
        titles = [self.dict_list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.dict_list.count())]
        row = self.dict_list.currentRow()
        if not 0 <= row + step < len(titles):
            return
        titles[row], titles[row + step] = titles[row + step], titles[row]
        self.local().store.reorder(titles)
        self.dictionaries_changed = True
        self._fill_dictionaries(select=titles[row + step])
        self._refresh_card_dictionaries()

    def _on_dict_checked(self, item: QListWidgetItem) -> None:
        self.local().store.set_enabled(item.data(Qt.ItemDataRole.UserRole),
                                       item.checkState() == Qt.CheckState.Checked)
        self.dictionaries_changed = True
        self._refresh_card_dictionaries()

    def _refresh_card_dictionaries(self) -> None:
        """Card tab: the imported dictionaries offered for meanings and the second language."""
        from .source import term_dictionary_names
        try:
            names = term_dictionary_names(self.local()) or []
        except Exception:  # noqa: BLE001
            return
        for combo in (self.main_dict, self.backup_dict):
            current = combo.currentData()
            for n in names:
                if combo.findData(n) < 0:
                    combo.addItem(n, n)
            combo.setCurrentIndex(max(combo.findData(current), 0))

    def _card_tab(self, settings: Settings, dictionaries: list[str]) -> QWidget:
        self.main_dict = QComboBox()
        self.main_dict.addItem(tr("Automatic (the first in Yomitan's order)"), AUTO_DICT)
        self.backup_dict = QComboBox()
        self.backup_dict.addItem(tr("Automatic (a dictionary in the interface language)"), AUTO_DICT)
        self.backup_dict.addItem(tr("No second language line"), NO_DICT)
        names = list(dictionaries)
        for chosen in (settings.main_dictionary, settings.backup_dictionary):
            if chosen not in (AUTO_DICT, NO_DICT) and chosen not in names:
                names.append(chosen)   # chosen earlier, missing from the list (browser closed…)
        for n in names:
            self.main_dict.addItem(n, n)
            self.backup_dict.addItem(n, n)
        self.main_dict.setCurrentIndex(max(self.main_dict.findData(settings.main_dictionary), 0))
        self.backup_dict.setCurrentIndex(max(self.backup_dict.findData(settings.backup_dictionary), 0))
        self.kanji_always = QCheckBox(tr("Always show the readings of the word's kanji\n"
                                         "(otherwise: click a kanji on the card)"))
        self.kanji_always.setChecked(settings.kanji_always)
        self.card_audio = QCheckBox(tr("▶ button to hear the word (JapanesePod101, needs Internet)"))
        self.card_audio.setToolTip(tr("The word is sent to JapanesePod101 only when you click ▶."))
        self.card_audio.setChecked(settings.card_audio)
        self.card_theme = QComboBox()
        for k, label in CARD_THEMES.items():
            self.card_theme.addItem(tr(label), k)
        self.card_theme.setCurrentIndex(max(self.card_theme.findData(settings.card_theme), 0))
        self.card_scale, scale_row = self._slider(CARD_SCALES, settings.card_scale)
        self.card_width, width_row = self._slider(CARD_WIDTHS, settings.card_width)
        self.card_opacity, opacity_row = self._slider(CARD_OPACITIES, settings.card_opacity)
        self.card_opacity.setToolTip(tr("Below 100 %, what is behind the card shows through its background."))
        self.card_senses = QComboBox()
        for n in CARD_SENSES:
            self.card_senses.addItem(str(n), n)
        self.card_senses.setCurrentIndex(max(self.card_senses.findData(settings.card_senses), 0))

        looks = QFormLayout()
        looks.addRow(tr("Text size:"), scale_row)
        looks.addRow(tr("Width:"), width_row)
        looks.addRow(tr("Background opacity:"), opacity_row)
        looks.addRow(tr("Meanings shown:"), self.card_senses)
        looks.addRow(tr("Theme:"), self.card_theme)
        self.card_reset = QPushButton(tr("Default appearance"))
        self.card_reset.setToolTip(tr("Text size, width, opacity, meanings and theme as they were at first."))
        self.card_reset.clicked.connect(self._reset_card_looks)
        reset_row = QHBoxLayout()
        reset_row.addStretch(1)
        reset_row.addWidget(self.card_reset)
        looks.addRow(reset_row)
        looks.addRow(self._card_preview())
        form = QFormLayout()
        form.addRow(tr("Dictionary for the meanings:"), self.main_dict)
        form.addRow(tr("Second language line:"), self.backup_dict)
        missing = ("" if dictionaries else tr("No dictionary imported yet (Dictionary tab).")
                   if settings.dictionary_source == "builtin"
                   else tr("Incomplete list: the browser (Yomitan API) is closed."))
        form.addRow(_hint(tr("The card and the Anki cards created by Ukiyomi use these dictionaries; if the chosen "
                             "dictionary does not know the word, the automatic choice takes over.") + " "
                          + missing))
        form.addRow(self.kanji_always)
        form.addRow(self.card_audio)
        return ScrollingPage(self._page(self._group(tr("Appearance"), looks), self._group(tr("Content"), form)))

    def _keys_tab(self, settings: Settings) -> QWidget:
        K = SHORTER_KEY.upper()
        self.read_key = self._key_edit(settings.hotkey)
        self.region_key = self._key_edit(settings.region_hotkey)
        self.anki_key = self._key_edit(settings.anki_hotkey)
        self.shorter_key = self._key_edit(settings.shorter_hotkey)
        self.longer_key = self._key_edit(settings.longer_hotkey)
        screen = QFormLayout()
        screen.addRow(tr("Read the screen:"), self.read_key)
        screen.addRow(tr("Choose the fixed area:"), self.region_key)
        form = QFormLayout()
        form.addRow(tr("Add the word to Anki:"), self.anki_key)
        form.addRow(tr("Card: shorten the word:"), self.shorter_key)
        form.addRow(tr("Card: lengthen the word:"), self.longer_key)
        keys = dict(shift_k=key_label(f"shift+{K}"), ctrl_k=key_label(f"ctrl+{K}"), ctrl=key_label("ctrl"), k=K)
        if ScrollWatcher is None:    # Windows (the wheel on the word: Mouse tab)
            hint = tr("To change a shortcut: click in the field, then press the key combination you want. "
                      "Shorten / lengthen follow the lookup key (Reading tab): {shift_k} becomes {ctrl_k} "
                      "if you look up with {ctrl}, and {k} alone with simple hover; they are only taken while "
                      "a card is shown, like the wheel. Emptied field (cross): no shortcut, for example if "
                      "these keys are already used in a game (the wheel stays).")
        else:                        # Mac
            hint = tr("To change a shortcut: click in the field, then press the key combination you want. "
                      "Shorten / lengthen follow the lookup key (Reading tab): {shift_k} becomes {ctrl_k} "
                      "if you look up with {ctrl}, and {k} alone with simple hover; they are only taken while "
                      "a card is shown. Emptied field (cross): no shortcut.")
        form.addRow(_hint(hint.format(**keys)))
        return self._page(self._group(tr("Screen"), screen), self._group(tr("Card"), form))

    def _anki_tab(self, settings: Settings, anki_formats: list[str], anki_decks: list[str]) -> QWidget:
        self._anki_open = bool(anki_decks)
        self.anki_format = QComboBox()
        self.anki_format.addItem(tr("Ukiyomi — minimal card with kanji (recommended)"), "ukiyomi")
        names = [n for n in anki_formats if n]
        if settings.anki_format not in names + ["ukiyomi"]:
            names.append(settings.anki_format)
        for n in names:
            self.anki_format.addItem(tr("Yomitan card model “{name}”").format(name=n), n)
        self.anki_format.setCurrentIndex(max(self.anki_format.findData(settings.anki_format), 0))
        self.anki_deck = QComboBox()
        self.anki_deck.setEditable(True)
        self.anki_deck.addItem(tr("(deck of the Yomitan card model)"), "")
        for d in anki_decks:
            self.anki_deck.addItem(d, d)
        i = self.anki_deck.findData(settings.anki_deck)
        if i < 0:
            self.anki_deck.addItem(settings.anki_deck, settings.anki_deck)
            i = self.anki_deck.count() - 1
        self.anki_deck.setCurrentIndex(i)
        known = query_decks(settings.anki_known_query)
        self._custom_query = settings.anki_known_query if known is None else None   # lookup typed by hand
        self.known_decks = DeckTree(anki_decks, known or [])
        self.known_decks.itemChanged.connect(self._on_known_changed)
        self.known_label = _hint("")
        self._on_known_changed()
        self.anki_dupes = QCheckBox(tr("Show on the card whether the word is already in Anki (all note types)"))
        self.anki_dupes.setChecked(settings.anki_check_duplicates)
        self.anki_audio = QCheckBox(tr("Pronunciation of the word on Ukiyomi cards (JapanesePod101, needs Internet)"))
        self.anki_audio.setToolTip(tr("The recording of the word is downloaded from JapanesePod101 (Yomitan's default "
                                      "audio source) into the Audio field of the card. The first time, Ukiyomi adds "
                                      "this field to the Ukiyomi note type: Anki may ask you to confirm, then to do "
                                      "a full sync. Yomitan card models use Yomitan's own audio."))
        self.anki_audio.setChecked(settings.anki_audio)
        adding = QFormLayout()
        adding.addRow(tr("Card model:"), self.anki_format)
        adding.addRow(tr("Deck to add to:"), self.anki_deck)
        adding.addRow(self.anki_audio)
        known = QFormLayout()
        known.addRow(self.anki_dupes)
        known.addRow(QLabel(tr("Words already known: search these decks (subdecks included)")))
        known.addRow(self.known_decks)
        known.addRow(self.known_label)
        return self._page(self._group(tr("Adding words"), adding), self._group(tr("Already in Anki"), known))

    def _known_query(self) -> str:
        decks = self.known_decks.checked_decks()
        if self._custom_query is not None and not decks:
            return self._custom_query          # previous custom lookup: kept as long as nothing is checked
        return decks_query(decks)

    def _on_known_changed(self, *_args) -> None:
        q = self._known_query()
        text = (tr("No deck checked: the whole collection.") if q == "deck:*"
                else tr("Anki search: {query}").format(query=q))
        if self.known_decks.topLevelItemCount() == 0 or not self._anki_open:
            text += " " + tr("Anki is closed: open it to see all your decks.")
        self.known_label.setText(text)

    @staticmethod
    def _slider(values: range, value: int) -> tuple[QSlider, QWidget]:
        """Horizontal slider over `values` (percentages), with its value shown on its right."""
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(values.start, values.stop - 1)
        slider.setSingleStep(5)
        slider.setPageStep(10)
        slider.setValue(value)
        label = QLabel()
        label.setMinimumWidth(48)
        label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def show(v: int) -> None:
            label.setText(f"{v} %")
        slider.valueChanged.connect(show)
        show(value)
        row = QWidget()
        box = QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(slider, 1)
        box.addWidget(label)
        return slider, row

    def _card_preview(self) -> QWidget:
        """Preview of the card, redrawn at each change of its appearance, over a game-like background
        (the opacity shows)."""
        from .overlay import CardPopup

        class Backdrop(QWidget):
            def paintEvent(self, event) -> None:  # noqa: N802
                from PySide6.QtGui import QColor, QLinearGradient, QPainter
                p = QPainter(self)
                g = QLinearGradient(0, 0, self.width(), self.height())
                g.setColorAt(0, QColor(54, 98, 140))
                g.setColorAt(1, QColor(176, 96, 74))
                p.fillRect(self.rect(), g)
                p.setPen(QColor(255, 255, 255, 150))
                font = p.font()
                font.setPixelSize(18)
                p.setFont(font)
                for i, line in enumerate(PREVIEW_BACKDROP * 6):
                    p.drawText(14, 30 + i * 30, line)
                p.end()

        self.preview_area = QScrollArea()
        self.preview_area.setFixedHeight(240)
        self.preview_area.setWidgetResizable(True)   # the background fills the frame; scrollbars if the card is bigger
        self.preview_backdrop = Backdrop()
        self.preview = CardPopup(parent=self.preview_backdrop)
        self.preview_area.setWidget(self.preview_backdrop)
        for slider in (self.card_scale, self.card_width, self.card_opacity):
            slider.valueChanged.connect(lambda _v: self._update_preview())
        for combo in (self.card_senses, self.card_theme):
            combo.currentIndexChanged.connect(lambda _i: self._update_preview())
        self._update_preview()
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 6, 0, 0)
        col.addWidget(QLabel(tr("Preview:")))
        col.addWidget(self.preview_area)
        return box

    def _reset_card_looks(self) -> None:
        """Appearance of the card back to the defaults (as before these settings existed); taken with OK or Apply."""
        d = Settings()
        self.card_scale.setValue(d.card_scale)
        self.card_width.setValue(d.card_width)
        self.card_opacity.setValue(d.card_opacity)
        self.card_senses.setCurrentIndex(max(self.card_senses.findData(d.card_senses), 0))
        self.card_theme.setCurrentIndex(max(self.card_theme.findData(d.card_theme), 0))

    def _update_preview(self) -> None:
        from .card import card_html
        self.preview.set_style(self.card_scale.value() / 100, self.card_theme.currentData(),
                               self.card_width.value() / 100, self.card_opacity.value() / 100)
        self.preview.set_card(card_html([PREVIEW_ENTRY], max_senses=int(self.card_senses.currentData()),
                                        kanji_links=True, anki_button_shown=True))
        margin = 16
        self.preview.move(margin, margin)
        self.preview_backdrop.setMinimumSize(self.preview.width() + 2 * margin, self.preview.height() + 2 * margin)
        self.preview.show()
        self.preview.update()
        self.preview_backdrop.update()

    @staticmethod
    def _group(title: str, form: QFormLayout) -> QGroupBox:
        """Titled frame around settings that go together."""
        group = QGroupBox(title)
        group.setLayout(form)
        return group

    @staticmethod
    def _page(*groups: QWidget) -> QWidget:
        """A tab: frames one below the other, the remaining space at the bottom."""
        page = QWidget()
        box = QVBoxLayout(page)
        for group in groups:
            box.addWidget(group)
        box.addStretch(1)
        return page

    @staticmethod
    def _key_edit(spec: str) -> QKeySequenceEdit:
        edit = QKeySequenceEdit(QKeySequence(spec_to_qt(spec)))
        if hasattr(edit, "setMaximumSequenceLength"):
            edit.setMaximumSequenceLength(1)
        if hasattr(edit, "setClearButtonEnabled"):
            edit.setClearButtonEnabled(True)
        return edit

    @staticmethod
    def _spec(edit: QKeySequenceEdit) -> Optional[str]:
        return qt_to_spec(edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText))

    @staticmethod
    def _layer_passes() -> bool:
        """This system's mouse layer can let a click or the wheel through (Windows and Mac)."""
        return MouseLayer is not None and hasattr(MouseLayer, "take_left")

    def _sync_enabled(self, *_args) -> None:
        """Irrelevant settings grayed out: size outside the "around the mouse" mode, delay with a key, what
        the mouse and wheel do on the overlay without the mouse layer, and "Scrolling the page closes the overlay"
        with it (Mac: its wheel option then decides)."""
        self.around.setEnabled(self.mode.currentData() == "around")
        self.hover_delay.setEnabled(self.lookup.currentData() == "none")
        layer = self.mouse_layer.isChecked()
        self.cursor_return.setEnabled(layer)
        self.layer_click.setEnabled(layer and self.close_click.isChecked())
        self.layer_wheel.setEnabled(layer)
        self.scroll_close.setEnabled(not (layer and self._layer_passes()))
        # audio: Ukiyomi note only (chosen, or always with the built-in dictionary)
        self.anki_audio.setEnabled(self.anki_format.currentData() == "ukiyomi"
                                   or self.source.currentData() == "builtin")

    def _on_lookup_changed(self, _index: int) -> None:
        """Lookup key changed: shorten / lengthen follow it (editable afterwards)."""
        self._sync_enabled()
        new = self.lookup.currentData()
        for edit in (self.shorter_key, self.longer_key):
            spec = self._spec(edit)
            moved = follow_lookup_key(spec, self._lookup_prev, new)
            if moved != spec:
                edit.setKeySequence(QKeySequence(spec_to_qt(moved)))
        self._lookup_prev = new

    def _accept(self) -> None:
        if self._collect():
            self.accept()

    def _apply(self) -> None:
        if self._collect():
            self.applied.emit()

    def _collect(self) -> bool:
        """Settings of the window into result_settings(); False (with a message) if a shortcut is invalid."""
        spec = self._spec
        read, region, anki = spec(self.read_key), spec(self.region_key), spec(self.anki_key)
        # shorten / lengthen may stay empty (disabled); the others are required
        shorter = "" if self.shorter_key.keySequence().isEmpty() else spec(self.shorter_key)
        longer = "" if self.longer_key.keySequence().isEmpty() else spec(self.longer_key)
        if not all((read, region, anki)) or shorter is None or longer is None:
            QMessageBox.warning(self, tr("Invalid shortcut"),
                                tr("Choose a simple combination, for example {a} or {b}.").format(
                                    a=key_label("alt+s"), b=key_label("ctrl+alt+f1")))
            return False
        used = [read, region, anki, self._s.close_key] + [k for k in (shorter, longer) if k]
        if len(set(used)) < len(used):
            QMessageBox.warning(self, tr("Identical shortcuts"), tr("Each shortcut must be different."))
            return False
        lookup, select = self.lookup.currentData(), self.select.currentData()
        if select != "none" and select == lookup:
            QMessageBox.warning(self, tr("Identical keys"),
                                tr("The key to copy must be different from the key to look up."))
            return False
        s = self._s
        s.hotkey, s.region_hotkey, s.anki_hotkey = read, region, anki
        s.shorter_hotkey, s.longer_hotkey = shorter, longer
        s.wheel_adjust = self.wheel_adjust.isChecked()
        s.anki_format = self.anki_format.currentData() or "ukiyomi"
        deck = self.anki_deck.currentText().strip()
        s.anki_deck = "" if not deck or deck.startswith("(") else deck
        s.anki_check_duplicates = self.anki_dupes.isChecked()
        s.anki_audio = self.anki_audio.isChecked()
        s.anki_known_query = self._known_query()
        s.kanji_always = self.kanji_always.isChecked()
        s.main_dictionary = self.main_dict.currentData() or AUTO_DICT
        s.backup_dictionary = self.backup_dict.currentData() or AUTO_DICT
        s.lookup_key, s.select_key = lookup, select
        s.capture_mode = self.mode.currentData()
        s.around_size = self.around.currentData()
        s.hover_delay_ms = int(self.hover_delay.currentData())
        s.mouse_layer = self.mouse_layer.isChecked()
        s.cursor_return = self.cursor_return.currentData()
        s.close_on_click = self.close_click.isChecked()
        s.layer_click_passes = self.layer_click.isChecked()
        s.layer_wheel_passes = self.layer_wheel.isChecked()
        s.scroll_closes = self.scroll_close.isChecked()
        s.text_change = self.text_change.currentData()
        s.click_reread_s = int(self.click_reread.currentData())
        s.language = self.language.currentData() or AUTO_LANGUAGE
        s.startup_notice = self.startup_notice.isChecked()
        s.card_scale = self.card_scale.value()
        s.card_theme = self.card_theme.currentData()
        s.card_width = self.card_width.value()
        s.card_opacity = self.card_opacity.value()
        s.card_senses = int(self.card_senses.currentData())
        s.card_audio = self.card_audio.isChecked()
        s.dictionary_source = self.source.currentData()
        return True

    def result_settings(self) -> tuple[Settings, bool]:
        return self._s, self.autostart.isChecked()
