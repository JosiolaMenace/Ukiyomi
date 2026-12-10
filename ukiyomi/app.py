"""Application: icon in the notification area, reading shortcut, overlay and hover lookups.

Flow:
  Alt+S          -> capture of the screen under the mouse, OCR, overlay shown (invisible until a lookup)
  hover (+ key)  -> the character under the mouse is looked up; the matched word is highlighted, its card shown
  Esc, click, or the text changing on screen -> the overlay goes away
While reading, the mouse can stay on the overlay (mouse layer): the program underneath no longer sees it move.
"""
from __future__ import annotations

import logging
import sys
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QRect, QTimer, Signal, Qt
from PySide6.QtGui import QActionGroup, QCursor, QGuiApplication, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .anki import SENTENCE_REACH, AnkiAdder, AnkiResult
from .capture import Capture, around_rect, capture_screen, choose_capture_rect
from .card import ADD_LINK, ALT_LINK, AUDIO_LINK, KANJI_LINK, OPEN_LINK, card_html, dictionary_names, message_html
from .change import ChangeDetector, grid, still
from .config import (AROUND_SIZES, CAPTURE_MODES, CONFIG_DIR, CURSOR_RETURNS, LOG_DIR, LOOKUP_KEYS, Settings,
                     follow_lookup_key, migrate_config)
from .engines import open_engine
from .jlpt import default_index
from .i18n import N_, install_qt_translation, set_language, tr
from .platform_ui import IS_MAC, key_label
from .kanji import kanji_chars
from .layout import sentence_context
from .selection import Selection, pos_of, preview
from .model import Hit, Page
from .overlay import Overlay
from .pipeline import ocr_image
from .native import (VK, HotkeyThread, MouseLayer, ScrollWatcher, Toaster, allow_foreground, autostart_enabled,
                     cursor_pos, key_down, mask_menu_key, other_key_down, play_audio, refresh_autostart,
                     refresh_bridge, set_autostart, single_instance, window_rect_at)
from .source import builtin, make_source, term_dictionary_names
from .yomitan import YomitanError

log = logging.getLogger("ukiyomi")
HK_READ, HK_CLOSE, HK_REGION, HK_ANKI, HK_SHORTER, HK_LONGER = 1, 2, 3, 4, 5, 6
# Connection states (quick menu): (answers, does not answer, not checked yet)
LINK_LABELS = {
    "yomitan": (N_("✓ Yomitan (browser)"), N_("✗ Yomitan does not answer: browser closed?"), "… Yomitan"),
    "anki": ("✓ Anki", N_("✗ Anki closed: no ＋ or ✓"), "… Anki"),
}
# same menu line in offline mode (built-in dictionary)
BUILTIN_LINK_LABEL = (N_("✓ Built-in dictionary"), N_("✗ No dictionary imported: see Settings"), "… Dictionary")
# two file names in French (curseurs_masques, raccourci_menu.json): kept from the first versions, which made them
CURSOR_MARKER = CONFIG_DIR / "curseurs_masques"   # present while the mouse layer hides the cursors
ANKI_RETRY_S = 30.0   # Anki unreachable: delay before asking it again "already in Anki?"
# Automatic re-read (text changed on screen): wait until the text is still (text written letter
# by letter, fade…), at most SETTLE_MAX_S; after MAX_EMPTY_REREADS reads without text, the overlay closes
SETTLE_STEP_S, SETTLE_MAX_S, MAX_EMPTY_REREADS = 0.25, 3.0, 3
# Mac, wheel on the word: the mouse must have rested this long on the highlighted word (or its card); moving
# then scrolling right away means leaving (the scroll goes to the page and closes the overlay)
WHEEL_DWELL_S = 0.4


def setup_logging() -> None:
    from logging.handlers import RotatingFileHandler
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # 1 MB, then app.log.1: the log no longer grows forever (it keeps weeks of use)
    handlers: list[logging.Handler] = [RotatingFileHandler(LOG_DIR / "app.log", maxBytes=1_000_000, backupCount=1,
                                                           encoding="utf-8")]
    if sys.stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def short_model(name: str) -> str:
    """"Basic (optional reversed card)" -> "Basic"."""
    import re
    return re.sub(r"\s*\([^)]*\)\s*$", "", name or "").strip() or name


def match_length(entries: list[dict]) -> int:
    return entry_length(entries[0]) if entries else 1


def entry_length(entry: dict) -> int:
    """Number of characters of the text read that this entry covers (食べ物: 3, 食べ(る): 2…)."""
    return max(int(entry.get("maxOriginalTextLength") or 1), 1)


# readings of a typical kanji (2 on, 2 kun, 3 meanings), to measure the unfolded card before knowing the real ones
KANJI_PLACEHOLDER = {"onyomi": ["ショク", "ジキ"], "kunyomi": ["く.う", "た.べる"],
                     "definitions": ["eat", "food", "meal"]}


def apply_lookup(overlay: Overlay, hit: Hit, result, anki: Optional[AnkiResult] = None,
                 kanji: Optional[dict[str, dict]] = None, dictionaries: tuple[str, str] = ("", ""),
                 audio: bool = False, kanji_measure: Optional[dict[str, dict]] = None,
                 max_senses: int = 3) -> None:
    """Updates the overlay with a lookup result (list of entries) or an error.
    `kanji`: readings of the word's kanji to show (section opened by a click on a kanji);
    `dictionaries`: main and backup dictionaries chosen in the settings; `audio`: ▶ button;
    `kanji_measure`: the real readings of the word's kanji when already known (section still folded), to measure
    the room the unfolded card will take; otherwise typical readings are used."""
    if isinstance(result, Exception):
        overlay.set_hover(hit.char, [], message_html(str(result), error=True), hit.block.vertical)
    elif not result:
        overlay.set_hover(hit.char, [], None, hit.block.vertical)
    else:
        def card(kanji_section: Optional[dict[str, dict]]) -> str:
            return card_html(result, anki_status=anki.status if anki else None,
                             anki_message=anki.message if anki else "", anki_button_shown=True,
                             anki_forceable=bool(anki and anki.forceable),
                             anki_open_shown=bool(anki and anki.note_ids
                                                  and anki.status in ("present", "added", "duplicate")),
                             kanji_links=True, kanji=kanji_section, alt_links=True, dictionaries=dictionaries,
                             audio_link=audio, max_senses=max_senses)
        # kanji section folded: the unfolded card (placeholder readings, same number of lines) tells how much room
        # it will take after a click on a kanji
        term = ((result[0].get("headwords") or [{}])[0]).get("term", "")
        measure = kanji_measure or {c: KANJI_PLACEHOLDER for c in kanji_chars(term)}
        unfolded = card(measure) if not kanji and kanji_chars(term) else None
        overlay.set_hover(hit.char, hit.block.span(hit.offset, match_length(result)), card(kanji),
                          hit.block.vertical, unfolded=unfolded)


def mss_monitor_at(x: int, y: int) -> tuple[int, dict]:
    from .capture import open_mss
    with open_mss() as s:
        for i, m in enumerate(s.monitors[1:], 1):
            if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]:
                return i, dict(m)
        return 1, dict(s.monitors[1])


def qt_screen_at_physical(x: int, y: int):
    """Qt screen containing the physical point (x, y)."""
    for s in QGuiApplication.screens():
        g, dpr = s.geometry(), s.devicePixelRatio()
        # Windows keeps native monitor origins in Qt's virtual desktop. Only offsets
        # within a screen are scaled. Quartz capture uses scaled origins as well.
        origin_scale = 1 if sys.platform == "win32" else dpr
        left, top = round(g.x() * origin_scale), round(g.y() * origin_scale)
        if left <= x < left + round(g.width() * dpr) and top <= y < top + round(g.height() * dpr):
            return s
    return QGuiApplication.primaryScreen()


def warm_up(engine) -> None:
    """First dry run: the first real OCR no longer has to load the model."""
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (640, 160), "white")
    try:
        font = ImageFont.load_default(size=48)
    except TypeError:
        font = ImageFont.load_default()
    ImageDraw.Draw(img).text((20, 50), "OCR warm-up 0123", fill="black", font=font)
    engine.recognize(img)


def tray_icon() -> QIcon:
    from .icon import app_icon
    return app_icon()  # Ukiyomi's lantern, as on the desktop shortcut (assets/ukiyomi.ico)


# Placeholder word laid out once, hidden, at startup: the first layout of a card loads the Japanese
# fonts (0.2 to 2 s); this way the first real card shows at once.
WARM_UP_ENTRY = {
    "headwords": [{"term": "読む", "reading": "よむ", "sources": [{"originalText": "読んだ"}]}],
    "definitions": [{"dictionary": "Jitendex", "entries": ["to read"]},
                    {"dictionary": "JMdict (French)", "entries": ["lire"]}],
    "inflectionRuleChainCandidates": [{"inflectionRules": [{"name": "past"}]}],
}


class Pool(ThreadPoolExecutor):
    """Worker pool whose unexpected errors go to the log (otherwise the ThreadPoolExecutor keeps them in
    results nobody reads: they would vanish silently)."""

    def submit(self, fn, /, *args, **kwargs):
        def run():
            try:
                return fn(*args, **kwargs)
            except Exception:
                log.exception("unexpected error (thread %s)", self._thread_name_prefix)
                raise
        return super().submit(run)


class Bridge(QObject):
    """Signals from the worker threads, handled in the UI thread."""
    hotkey = Signal(int)
    ocr_done = Signal(object, object)
    ocr_failed = Signal(str)
    lookup_done = Signal(int, object, object)
    screen_checked = Signal(object, bool)
    anki_done = Signal(object, object)
    anki_opened = Signal(object, int, str)   # card, cards shown in Anki, error
    kanji_done = Signal(object, object)      # card, KANJIDIC entries found {kanji: entry or None}
    text_settled = Signal(object)            # automatic re-read: the new text is still
    links = Signal(bool, bool)               # do Yomitan and Anki answer? (checked every 5 s)
    pointer = Signal()                       # mouse on the overlay: the pointer moved or a button was pressed
    warning = Signal(str)                    # error of a worker thread to report (notification)
    notice = Signal(str)                     # information from a worker thread (notification)
    audio_ready = Signal(object, str, str)   # card, result (found, missing…), MP3 file to play (or "")


class Shown:
    """Card currently shown (for adding to Anki)."""

    def __init__(self, key, hit: Hit, text: str, entries: list[dict]) -> None:
        self.key, self.hit, self.text, self.entries = key, hit, text, entries
        self.all_entries = list(entries)                 # Yomitan's order; entries[0] = match shown
        self.anki: Optional[AnkiResult] = None
        self.kanji_open = False                          # kanji readings section unfolded
        self.kanji: Optional[dict[str, dict]] = None     # readings loaded (None: not yet)

    @property
    def word(self) -> tuple[str, str]:
        hw = (self.entries[0].get("headwords") or [{}])[0]
        return hw.get("term", ""), hw.get("reading", "")


class App:
    layer: Optional[MouseLayer] = None    # mouse on the overlay (Windows only)
    scroll_watch = None                   # scrolling closes the overlay (Mac only, see __init__)
    _scroll_closing = False               # overlay closed by a scroll: the cursor stays where it is
    _reading = False
    _card_press: Optional[str] = None
    _card_last_down = (0.0, 0, 0)
    _anki_down_until = 0.0                # Anki unreachable: no "already in Anki" check before this time

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.qapp = QApplication.instance() or QApplication(sys.argv)
        self.qapp.setQuitOnLastWindowClosed(False)
        install_qt_translation(self.qapp)    # Qt's standard buttons (OK, Cancel, Close…) in the same language
        self.qapp.focusChanged.connect(self._on_focus_changed)   # shortcut field of the settings (see there)
        self.icon = tray_icon()
        self.qapp.setWindowIcon(self.icon)   # the lantern on windows too (settings, warnings…)
        self.toaster = Toaster()             # notifications under Ukiyomi's name (otherwise: "Python" balloons)
        # Mac: scrolling the page (trackpad, wheel) closes the overlay; Windows: None (the mouse layer holds
        # the wheel)
        self.scroll_watch = ScrollWatcher(self._on_scrolled) if ScrollWatcher is not None else None
        self.bridge = Bridge()
        self.bridge.hotkey.connect(self._on_hotkey)
        self.bridge.ocr_done.connect(self._on_ocr_done)
        self.bridge.ocr_failed.connect(self._on_ocr_failed)
        self.bridge.warning.connect(lambda text: self.notify(text, error=True))
        self.bridge.notice.connect(self.notify)
        self.bridge.audio_ready.connect(self._on_audio_ready)
        self.bridge.lookup_done.connect(self._on_lookup_done)
        self.bridge.screen_checked.connect(self._on_screen_checked)
        self.bridge.anki_done.connect(self._on_anki_done)
        self.bridge.anki_opened.connect(self._on_anki_opened)
        self.bridge.kanji_done.connect(self._on_kanji_done)
        self.bridge.text_settled.connect(self._on_text_settled)
        self.bridge.links.connect(self._on_links)
        self.bridge.pointer.connect(self._on_pointer)

        self.ocr_pool = Pool(1, "ocr")
        self.lookup_pool = Pool(1, "yomitan")
        # Anki (AnkiConnect) in its own thread: with Anki closed, each call waits ~2 s (connection refused
        # on Windows); the lookup of the hovered word must never wait behind it
        self.anki_pool = Pool(1, "anki")
        self.audio_pool = Pool(1, "audio")   # ▶ button: downloading the pronunciation
        self.engine = None
        self._engine_fallback = False   # True while a weaker engine reads because the best one did not start
        # source of words: Yomitan (browser) or built-in dictionary, from the settings (see _apply_source)
        self.yomitan = make_source(settings, timeout=2.0)
        self.adder = AnkiAdder(make_source(settings, timeout=15.0), format_name=settings.anki_format,
                                deck=settings.anki_deck, known_query=settings.anki_known_query)
        self.adder.dictionaries = self._dictionaries()
        self.adder.audio = settings.anki_audio
        self.adder.notice = self.bridge.notice.emit   # Anki asks a question during an addition…
        self.seen_dictionaries: list[str] = []   # dictionaries seen in the results (list in the settings)
        self.overlay = Overlay(settings.exclude_from_capture)
        self.overlay.popup.set_style(settings.card_scale / 100, settings.card_theme, settings.card_width / 100,
                                     settings.card_opacity / 100)
        self.overlay.popup.link_clicked.connect(self._on_card_link)
        QTimer.singleShot(0, self._warm_up_card)   # Japanese fonts loaded at startup
        self.shown: Optional[Shown] = None
        self.anki_known: dict[tuple[str, str], AnkiResult] = {}  # words already checked in Anki
        self.kanji_cache: dict[str, Optional[dict]] = {}          # kanji -> KANJIDIC entry (None: unknown)
        self._anki_registered = False
        self._adjust_registered = False   # Shift+Q / Shift+D: active only while a card is shown

        self.page: Optional[Page] = None
        self.cap: Optional[Capture] = None
        self.cap_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._picker = None
        self.active = False
        self.busy = False
        self.cur_key = None
        self.req = 0
        self.cache: OrderedDict[str, list] = OrderedDict()
        self.detector: Optional[ChangeDetector] = None
        self._watch_busy = False
        self._mouse_was_down = True
        self._esc_registered = False
        self._yomitan_down_until = 0.0
        self._yomitan_error: Optional[Exception] = None
        self.lookup_vk = None if settings.lookup_key == "none" else VK[settings.lookup_key]
        self.sel_vk = None if settings.select_key == "none" else VK[settings.select_key]
        self.sel: Optional[Selection] = None   # hover selection in progress (selection key held)
        self._sel_press: Optional[str] = "stale"  # press in progress: "fresh" (usable) or "stale" (ignored)
        self._sel_drawn = None
        self._reading = False       # read started (Alt+S) and not cancelled since (Esc during OCR)
        self._card_press: Optional[str] = None     # mouse on the overlay: card text selected before the press
        self._card_last_down = (0.0, 0, 0)        # time and position of the last press on the card (double click)

        self.poll = QTimer(interval=30, timeout=self._poll)
        self.watch = QTimer(interval=700, timeout=self._watch_screen)
        # overlay closed by a click (next line of a visual novel): the same area read again a moment later
        self.click_reread = QTimer(singleShot=True, timeout=self._reread_after_click)
        self._click_reread_rect: Optional[tuple[int, int, int, int]] = None
        self.links: dict[str, Optional[bool]] = {"yomitan": None, "anki": None}   # None: not checked yet
        self.tray = self._make_tray()
        self.hotkeys = HotkeyThread(self.bridge.hotkey.emit)
        self.hotkeys.start()
        self.layer = None                    # mouse layer: only where the system has one
        if MouseLayer is not None:
            if MouseLayer.recover(CURSOR_MARKER):
                log.info("Windows cursors restored (left hidden by a crash)")
            self.layer = MouseLayer(self.bridge.pointer.emit, CURSOR_MARKER)
            self.layer.start()
            self.beat_timer = QTimer(interval=500, timeout=self.layer.beat)  # heartbeat for the mouse layer
        self.ocr_pool.submit(self._start_engine)   # loads OneOCR in the background at startup
        self.lookup_pool.submit(default_index)     # and the JLPT lists
        self.anki_pool.submit(self._refresh_known, True)  # and the words already in Anki
        # every 10 min: only the new notes (Anki no longer reads the whole collection each time)
        self.known_timer = QTimer(interval=10 * 60 * 1000,
                                  timeout=lambda: self.anki_pool.submit(self._refresh_known, True, True))
        self.known_timer.start()
        self.links_pool = Pool(1, "links")   # Yomitan / Anki open? (≤ 0.15 s each)
        self._links_busy = False
        self.links_timer = QTimer(interval=5000, timeout=self._check_links)
        self.links_timer.start()
        self._check_links()

    # ------------------------------------------------------------ start / stop
    def start(self) -> int:
        failed = self._register_hotkeys()
        if failed:
            self.notify(tr("Shortcut(s) already taken by another program: {keys}. "
                           "Change them in Settings (lantern icon).").format(keys=", ".join(failed)), error=True)
        elif self.s.startup_notice:   # optional silent start (settings); errors are still shown
            how = (tr("{key} + hover").format(key=key_label(self.s.lookup_key)) if self.lookup_vk
                   else tr("hover"))
            self.notify(tr("Ready. {read}: read ({mode}). {how}: look up. {close}: close.").format(
                read=key_label(self.s.hotkey), mode=tr(CAPTURE_MODES[self.s.capture_mode]).lower(), how=how,
                close=self._close_label()))
        log.info("started (shortcuts %s / %s, area: %s)", self.s.hotkey, self.s.region_hotkey,
                 self.s.capture_mode)
        trusted = getattr(self.layer, "trusted", None)
        if trusted is not None and (self.s.wheel_adjust or self.s.mouse_layer):   # Mac: for bug reports
            log.info("Accessibility permission: %s", "granted" if trusted() else "missing")
        from .native import screen_readable
        if not screen_readable():
            # Mac without the "Screen Recording" permission: the capture would contain no text.
            # The setup check says so and offers to grant it (a notification may stay hidden).
            log.warning("screen access denied by macOS: setup check opened")
            QTimer.singleShot(1500, self.open_setup)
        elif not self.s.setup_shown:
            QTimer.singleShot(1500, self._first_run_check)
        rc = self.qapp.exec()
        self.shutdown()
        return rc

    def _register_hotkeys(self) -> list[str]:
        """Registers the global shortcuts; returns those another program already uses."""
        failed = []
        for hid, spec in ((HK_READ, self.s.hotkey), (HK_REGION, self.s.region_hotkey)):
            if not self.hotkeys.register(hid, spec):
                failed.append(key_label(spec))
        return failed

    def _unregister_hotkeys(self) -> None:
        self.hotkeys.unregister(HK_READ)
        self.hotkeys.unregister(HK_REGION)

    def shutdown(self) -> None:
        if self.layer is not None:
            self.layer.stop()
        if self.scroll_watch is not None:
            self.scroll_watch.stop()
        self.hotkeys.stop()
        self.ocr_pool.shutdown(wait=False, cancel_futures=True)
        self.lookup_pool.shutdown(wait=False, cancel_futures=True)
        self.anki_pool.shutdown(wait=False, cancel_futures=True)
        self.audio_pool.shutdown(wait=False, cancel_futures=True)
        self.links_pool.shutdown(wait=False, cancel_futures=True)
        self.tray.hide()

    def notify(self, text: str, error: bool = False) -> None:
        (log.warning if error else log.info)(text)
        toaster = getattr(self, "toaster", None)
        # errors kept in the notification center; ordinary messages removed after 2 min
        if toaster is not None and toaster.show(text, error, expire_s=None if error else 120.0):
            return
        if error:
            self.tray.showMessage("Ukiyomi", text, QSystemTrayIcon.MessageIcon.Warning, 5000)
        else:   # the lantern (in color) in the notification, rather than Windows' "i"
            self.tray.showMessage("Ukiyomi", text, getattr(self, "icon", None) or self.tray.icon(), 5000)

    def _warm_up_card(self) -> None:
        """Lays out a placeholder card without showing it: the first real card no longer waits for the
        Japanese fonts to load."""
        if self.overlay.has_popup:
            return
        t = time.perf_counter()
        self.overlay.popup.set_card(card_html([WARM_UP_ENTRY], anki_button_shown=True, anki_status="present",
                                              anki_message="Ukiyomi", anki_open_shown=True, kanji_links=True,
                                              alt_links=True))
        self.overlay.popup.set_card(None)
        log.info("card prepared (fonts loaded): %.0f ms", (time.perf_counter() - t) * 1000)

    def _make_tray(self) -> QSystemTrayIcon:
        if IS_MAC:   # menu bar: outline of the lantern, in the bar's colors (light / dark)
            from .icon import menu_bar_icon
            tray = QSystemTrayIcon(menu_bar_icon())
        else:
            tray = QSystemTrayIcon(self.icon)
        menu = QMenu()
        self._act_read = menu.addAction("")
        self._act_read.triggered.connect(lambda: QTimer.singleShot(250, self.read_screen))  # menu closed first
        self._act_region = menu.addAction("")
        self._act_region.triggered.connect(lambda: QTimer.singleShot(250, self.pick_region))
        self._mode_actions = {key: [] for key in CAPTURE_MODES}
        self._layer_actions: list = []
        self._return_actions = {key: [] for key in CURSOR_RETURNS}
        if IS_MAC:
            # Mac: a click on the menu bar icon opens its only menu, which therefore includes the quick menu
            menu.addSeparator()
            self._add_link_actions(menu)
            menu.addSeparator()
            self._add_lookup_actions(menu)
            menu.addSeparator()
        modes = menu.addMenu(tr("Captured area"))
        self._add_mode_actions(modes)
        if MouseLayer is not None:
            self._add_layer_action(menu)
        if IS_MAC:
            menu.addSeparator()
        menu.addAction(tr("Setup check…")).triggered.connect(self.open_setup)
        menu.addAction(tr("Copy the diagnostic (for a bug report)")).triggered.connect(self.copy_diagnostic)
        menu.addAction(tr("Settings…")).triggered.connect(self.open_settings)
        menu.addAction(tr("Close the overlay")).triggered.connect(self.close_overlay)
        menu.addSeparator()
        menu.addAction(tr("Quit")).triggered.connect(self.qapp.quit)
        tray.setContextMenu(menu)
        self._menu = menu
        if IS_MAC:
            self._quick = None
            menu.aboutToShow.connect(self._on_menu_opened)
        else:
            self._quick = self._make_quick_menu()
            tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray = tray
        self._refresh_menu()
        return tray

    def _add_mode_actions(self, menu: QMenu, indent: str = "") -> None:
        group = QActionGroup(menu)
        for key, label in CAPTURE_MODES.items():
            act = menu.addAction(indent + tr(label))
            act.setCheckable(True)
            act.setActionGroup(group)
            act.triggered.connect(lambda _=False, k=key: self.set_capture_mode(k))
            self._mode_actions[key].append(act)

    def _add_layer_action(self, menu: QMenu) -> None:
        act = menu.addAction(tr("Mouse on the overlay"))
        act.setCheckable(True)
        act.setToolTip(tr("While reading, the game or program underneath no longer sees the mouse"))
        act.triggered.connect(self.set_mouse_layer)
        self._layer_actions.append(act)

    def _make_quick_menu(self) -> QMenu:
        """Menu of the left click on the icon: the settings changed often, nothing else."""
        menu = QMenu()
        menu.setToolTipsVisible(True)
        self._add_link_actions(menu)
        menu.addSeparator()
        self._add_lookup_actions(menu)
        menu.addSeparator()
        if MouseLayer is not None:   # without a mouse layer (Mac): neither the option nor the cursor return
            self._add_layer_action(menu)
            menu.addSeparator()
            self._menu_title(menu, tr("Mouse return"))
            group = QActionGroup(menu)
            for key, label in CURSOR_RETURNS.items():
                act = menu.addAction("   " + tr(label))
                act.setCheckable(True)
                act.setActionGroup(group)
                act.triggered.connect(lambda _=False, k=key: self.set_cursor_return(k))
                self._return_actions[key].append(act)
            menu.addSeparator()
        self._menu_title(menu, tr("Captured area"))
        self._add_mode_actions(menu, indent="   ")
        return menu

    def _add_link_actions(self, menu: QMenu) -> None:
        """State of Yomitan and Anki (status only, nothing to click)."""
        self._menu_title(menu, tr("Connections"))
        self._link_actions = {name: menu.addAction("") for name in ("yomitan", "anki")}
        for act in self._link_actions.values():
            act.setEnabled(False)

    def _add_lookup_actions(self, menu: QMenu) -> None:
        self._lookup_actions = {}
        self._menu_title(menu, tr("Lookup key"))
        group = QActionGroup(menu)
        for key, label in LOOKUP_KEYS.items():
            act = menu.addAction("   " + tr(label))
            act.setCheckable(True)
            act.setActionGroup(group)
            act.triggered.connect(lambda _=False, k=key: self.set_lookup_key(k))
            self._lookup_actions[key] = act

    def _on_menu_opened(self) -> None:
        """Mac: the icon's menu opens; states updated, connections checked again."""
        self._refresh_menu()
        self._check_links()

    @staticmethod
    def _menu_title(menu: QMenu, text: str) -> None:
        """Section title (bold, not clickable) in the quick menu."""
        act = menu.addAction(text)
        act.setEnabled(False)
        font = act.font()
        font.setBold(True)
        act.setFont(font)

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:   # left click: quick menu
            self._refresh_menu()
            self._quick.popup(QCursor.pos())
            self._check_links()   # state checked again: the menu updates if it changed

    def set_lookup_key(self, key: str) -> None:
        """Key to hold to look up (quick menu). Shorten / lengthen the word follow it, as
        in the settings (Shift+Q becomes Ctrl+Q), unless they would land on another shortcut."""
        old = self.s.lookup_key
        if key == old or (key != "none" and key == self.s.select_key):
            self._refresh_menu()
            return
        shorter = follow_lookup_key(self.s.shorter_hotkey, old, key)
        longer = follow_lookup_key(self.s.longer_hotkey, old, key)
        taken = {self.s.hotkey, self.s.region_hotkey, self.s.anki_hotkey, self.s.close_key}
        if shorter != longer and not {shorter, longer} & taken:
            self._set_adjust_keys(False)   # picked up with the new keys at the next card
            self.s.shorter_hotkey, self.s.longer_hotkey = shorter, longer
        self.s.lookup_key = key
        self.lookup_vk = None if key == "none" else VK[key]
        self.s.save()
        self._refresh_menu()
        log.info("lookup key: %s (shorter / longer word: %s / %s)", key, self.s.shorter_hotkey,
                 self.s.longer_hotkey)

    def set_mouse_layer(self, on: bool) -> None:
        self.s.mouse_layer = bool(on)
        self.s.save()
        self._refresh_menu()
        if on:
            self._ask_layer_permission()

    _layer_denied_told = False

    def _ask_layer_permission(self) -> None:
        """Option turned on: on a Mac, the Accessibility permission is requested (once granted, restart Ukiyomi)."""
        ask = getattr(self.layer, "ask_permission", None)
        if ask is not None and not ask():
            self._layer_denied_told = True
            self.notify(self.layer.permission_text(), error=True)

    def set_cursor_return(self, mode: str) -> None:
        self.s.cursor_return = mode
        self.s.save()
        self._refresh_menu()

    def _refresh_menu(self) -> None:
        self._act_read.setText(tr("Read the screen ({key})").format(key=key_label(self.s.hotkey)))
        self._act_region.setText(tr("Choose the fixed area… ({key})").format(key=key_label(self.s.region_hotkey)))
        for key, acts in self._mode_actions.items():
            for act in acts:
                act.setChecked(key == self.s.capture_mode)
                act.setEnabled(key != "region" or bool(self.s.region))
        for key, act in getattr(self, "_lookup_actions", {}).items():
            act.setChecked(key == self.s.lookup_key)
            used = key != "none" and key == self.s.select_key   # already used to copy text
            act.setEnabled(not used)
            act.setText("   " + tr(LOOKUP_KEYS[key]) + (tr("  (used to copy)") if used else ""))
        for act in self._layer_actions:
            act.setChecked(self.s.mouse_layer)
        for key, acts in self._return_actions.items():
            for act in acts:
                act.setChecked(key == self.s.cursor_return)
                act.setEnabled(self.s.mouse_layer)
        tip = tr("Ukiyomi — {key}: read ({mode})").format(key=key_label(self.s.hotkey),
                                                         mode=tr(CAPTURE_MODES[self.s.capture_mode]).lower())
        links = getattr(self, "links", {})
        for name, label in LINK_LABELS.items():
            if name == "yomitan" and builtin(getattr(self, "yomitan", None)):
                label = BUILTIN_LINK_LABEL
            up = links.get(name)
            act = getattr(self, "_link_actions", {}).get(name)
            if act is not None:
                act.setText("   " + tr(label[0] if up else label[1] if up is False else label[2]))
            if up is False:
                tip += "\n" + tr(label[1]).lstrip("✗ ")
        self.tray.setToolTip(tip)   # the lantern itself always stays lit

    def _check_links(self) -> None:
        """Checks in the background that Yomitan (browser) and Anki answer."""
        if self._links_busy:
            return
        self._links_busy = True

        def task() -> None:
            try:
                self.bridge.links.emit(self.yomitan.listening(), self.adder.anki.listening())
            except Exception:  # noqa: BLE001 — never an error for a simple check
                self.bridge.links.emit(False, False)
        self.links_pool.submit(task)

    def _on_links(self, yomitan: bool, anki: bool) -> None:
        self._links_busy = False
        new = {"yomitan": yomitan, "anki": anki}
        if new != self.links:
            if self.links["yomitan"] is not None:
                log.info("connections: Yomitan %s, Anki %s", "ok" if yomitan else "unreachable",
                         "ok" if anki else "closed")
            self.links = new
            self._refresh_menu()

    def set_capture_mode(self, mode: str) -> None:
        self.s.capture_mode = mode
        self.s.save()
        self._refresh_menu()

    # ------------------------------------------------------------ fixed area
    def pick_region(self) -> None:
        if self._picker is not None:
            return
        from .picker import RegionPicker
        self.close_overlay()
        x, y = cursor_pos()
        _, mon = mss_monitor_at(x, y)
        screen = qt_screen_at_physical(mon["left"] + 1, mon["top"] + 1)
        current = tuple(self.s.region) if self.s.region else None
        self._picker = RegionPicker(screen.geometry(), screen.devicePixelRatio(), (mon["left"], mon["top"]), current)
        self._picker.picked.connect(self._on_region_picked)
        self._picker.show()

    def _on_region_picked(self, rect) -> None:
        self._picker = None
        if rect is None:
            return
        self.s.region = list(rect)
        self.s.capture_mode = "region"
        self.s.save()
        self._refresh_menu()
        log.info("fixed area: %s", rect)
        self.notify(tr("Fixed area saved ({w} × {h}). {key} will now read this area; change the mode from the "
                       "icon (Captured area).").format(w=rect[2], h=rect[3], key=key_label(self.s.hotkey)))
        QTimer.singleShot(200, self.read_screen)

    # ------------------------------------------------------------ settings
    # Settings and setup check windows are non-modal: the rest of Ukiyomi (Alt+S, the card) works while
    # they are open. Global shortcuts are paused only while a new shortcut is being typed.
    _settings_dlg = None
    _setup_dlg = None
    _hotkeys_paused = False

    def _first_run_check(self) -> None:
        """First start: the setup check opens if an essential piece is missing."""
        from .setup_check import needs_setup
        self.s.setup_shown = True
        self.s.save()
        if needs_setup(self.yomitan):
            log.info("incomplete installation: setup check opened")
            self.open_setup()

    def copy_diagnostic(self) -> None:
        """Icon menu: installation report (in English, without the text read) copied, to paste into a
        bug report."""
        from .diagnose import report
        self._set_clipboard(report())
        self.notify(tr("Diagnostic copied: paste it into your bug report (it contains no text you read)."))

    @staticmethod
    def _bring_front(dlg) -> None:
        from .native import bring_to_front
        dlg.show()
        bring_to_front()   # Mac: the window takes the keyboard (raising a window no longer activates Ukiyomi)
        dlg.raise_()
        dlg.activateWindow()

    def open_setup(self) -> None:
        if self._setup_dlg is not None:   # already open: brought to the front
            self._bring_front(self._setup_dlg)
            return
        from .setup_check import SetupDialog, rows
        self.close_overlay()
        dlg = SetupDialog(lambda: rows(self.yomitan, self.adder, self.s, self.open_settings,
                                       import_dictionaries=self._import_from_setup,
                                       recommended=lambda: self._import_from_setup(recommended=True)),
                          anki_connected=self.adder.anki.connected)
        dlg.finished.connect(lambda _result: self._on_setup_closed(dlg))
        self._setup_dlg = dlg
        self._bring_front(dlg)

    def _import_from_setup(self, recommended=False) -> Optional[str]:
        """"Import dictionaries…" button of the setup check (offline mode)."""
        from .dictionary_ui import import_dialog, recommended_dialog
        dialog = recommended_dialog if recommended else import_dialog
        report = dialog(self.yomitan, self._setup_dlg)
        if report is not None:
            self._apply_source()
        return report

    def _on_setup_closed(self, dlg) -> None:
        self._setup_dlg = None
        # the setup check has just read a sample text: if the best engine works again (OneOCR crashed at
        # startup, then started fine in the check), reading goes back to it
        if self._engine_fallback and any(r.key == "ocr" and r.state == "ok" for r in getattr(dlg, "rows", [])):
            log.info("text recognition works in the setup check: OCR engine reopened")
            self.engine = None
            self.ocr_pool.submit(self._start_engine)
        dlg.deleteLater()
        self._check_links()

    def _settings_lists(self) -> tuple[list[str], list[str], list[str]]:
        """Yomitan card formats, Anki decks and dictionaries offered in the settings. Browser or
        Anki closed: seen at once, instead of waiting ~2 s for Windows to give up."""
        yomitan_up, formats, decks = self.yomitan.listening(), [], []
        if yomitan_up:
            try:
                formats = [f.get("name", "") for f in self.adder.formats(refresh=True)]
            except Exception:  # noqa: BLE001 — Yomitan unreachable: empty list
                pass
        if self.adder.anki.listening():
            try:
                decks = [d for d in (self.adder.anki.invoke("deckNames") or []) if d != "Default"]
            except Exception:  # noqa: BLE001 — Anki closed: empty list
                pass
        return formats, decks, self._known_dictionaries(yomitan_up)

    def open_settings(self) -> None:
        if self._settings_dlg is not None:   # already open (Settings… clicked twice): brought to the front
            self._bring_front(self._settings_dlg)
            return
        from .settings_ui import SettingsDialog
        self.close_overlay()
        dlg = SettingsDialog(self.s, autostart_enabled(), *self._settings_lists())
        dlg.finished.connect(lambda result: self._on_settings_closed(dlg, result))
        dlg.applied.connect(lambda: self._apply_settings(dlg))
        self._settings_dlg = dlg
        self._bring_front(dlg)

    def _on_focus_changed(self, _old, now) -> None:
        """Settings open: the global shortcuts (Alt+S…) are paused only while a shortcut field
        has the focus, so the combination can be typed there (Windows would intercept it otherwise)."""
        from PySide6.QtWidgets import QKeySequenceEdit
        if self._settings_dlg is None:
            return
        editing = False
        while now is not None:
            if isinstance(now, QKeySequenceEdit):
                editing = True
                break
            now = now.parentWidget()
        if editing and not self._hotkeys_paused:
            self._unregister_hotkeys()
            self._hotkeys_paused = True
        elif not editing and self._hotkeys_paused:
            self._register_hotkeys()
            self._hotkeys_paused = False

    def _on_settings_closed(self, dlg, result: int) -> None:
        from .settings_ui import SettingsDialog
        self._settings_dlg = None
        if self._hotkeys_paused:
            self._register_hotkeys()
            self._hotkeys_paused = False
        dlg.deleteLater()
        if getattr(dlg, "dictionaries_changed", False):   # import, removal…: done right away, even without "OK"
            self._apply_source()
        if result != SettingsDialog.DialogCode.Accepted:
            return
        self._apply_settings(dlg)

    def _apply_settings(self, dlg) -> None:
        """"OK" or "Apply" in the settings: their values become Ukiyomi's, and are saved."""
        from .settings_ui import SettingsDialog
        if getattr(dlg, "dictionaries_changed", False) and self._settings_dlg is dlg:   # "Apply", window open
            dlg.dictionaries_changed = False
            self._apply_source()
        edited, autostart = dlg.result_settings()
        self.close_overlay()
        old = Settings(**vars(self.s))
        new = Settings(**vars(self.s))   # current settings (fixed area chosen meanwhile…) + those of the window
        for name in SettingsDialog.FIELDS:
            setattr(new, name, getattr(edited, name))
        self.s = new
        self.lookup_vk = None if new.lookup_key == "none" else VK[new.lookup_key]
        self.sel_vk = None if new.select_key == "none" else VK[new.select_key]
        if new.dictionary_source != old.dictionary_source:
            self._apply_source()
        if (new.anki_format, new.anki_deck, new.anki_known_query) != \
                (old.anki_format, old.anki_deck, old.anki_known_query):
            self.anki_known.clear()
        self.adder.format_name, self.adder.deck = new.anki_format, new.anki_deck
        self.adder.audio = new.anki_audio
        self.adder.dictionaries = self._dictionaries()
        self.overlay.popup.set_style(new.card_scale / 100, new.card_theme, new.card_width / 100,
                                     new.card_opacity / 100)
        if new.anki_known_query != old.anki_known_query:
            self.adder.known.query = new.anki_known_query
            self.anki_pool.submit(self._refresh_known, True)
        try:
            if not getattr(self, "dev", False):   # test run from source: the installed Ukiyomi keeps its entry
                set_autostart(autostart)
        except OSError as e:
            text = (tr("Opening at login not changed: {error}") if IS_MAC
                    else tr("Start with Windows not changed: {error}"))
            self.notify(text.format(error=e), error=True)
        if (new.mouse_layer and not old.mouse_layer) or (new.wheel_adjust and not old.wheel_adjust):
            self._ask_layer_permission()   # Mac: these two options need the Accessibility permission
        if (new.hotkey, new.region_hotkey) != (old.hotkey, old.region_hotkey):
            self._unregister_hotkeys()
            failed = self._register_hotkeys()
            if failed:
                self.notify(tr("Shortcut(s) already taken: {keys}. Previous shortcuts restored.").format(
                    keys=", ".join(failed)), error=True)
                self._unregister_hotkeys()
                self.s.hotkey, self.s.region_hotkey = old.hotkey, old.region_hotkey
                self._register_hotkeys()
        self.s.save()
        self._refresh_menu()
        log.info("settings saved: %s", vars(self.s))

    # ------------------------------------------------------------ reading the screen
    def _start_engine(self) -> None:
        """At startup: OCR engine loaded in advance; if it is missing (no Snipping Tool…), say so at once
        rather than at the first Alt+S."""
        try:
            self._ensure_engine()
        except Exception as e:  # noqa: BLE001
            log.exception("OCR engine")
            self.bridge.warning.emit(tr("Text recognition is not available: {error}").format(error=e))

    def _ensure_engine(self):
        if self.engine is None:
            t = time.perf_counter()
            engine, fallback = open_engine(self.s.engine)
            self._engine_fallback = bool(fallback)
            if fallback:   # Windows: no Snipping Tool; Mac: no Live Text (a weaker engine)
                log.warning("best OCR engine unavailable (%s): %s instead", fallback, engine.name)
                from .native import ocr_fallback_note
                note = ocr_fallback_note()     # empty on Windows 10, which has no better engine
                if note:
                    self.bridge.warning.emit(note)
            try:
                warm_up(engine)
                mss_monitor_at(0, 0)   # and the screen capture (first call: ~35 ms of loading)
            except Exception:  # noqa: BLE001 — the warm-up is optional
                log.exception("OCR warm-up")
            self.engine = engine
            log.info("OCR engine ready: %s (%.0f ms, warm-up included)", engine.name,
                     (time.perf_counter() - t) * 1000)
        return self.engine

    def _on_hotkey(self, hid: int) -> None:
        log.info("shortcut received: %s", {HK_READ: "read", HK_CLOSE: "close", HK_REGION: "area", HK_ANKI: "anki",
                                          HK_SHORTER: "shorter word", HK_LONGER: "longer word"}.get(hid, hid))
        self._cancel_selection()  # Alt+A, Alt+S…: Alt was for the shortcut, not for selecting
        if hid == HK_READ:
            self.read_screen()
        elif hid == HK_CLOSE:
            self.close_overlay()
        elif hid == HK_REGION:
            self.pick_region()
        elif hid == HK_ANKI:
            self.add_to_anki()
        elif hid == HK_SHORTER:
            self.adjust_match(-1)
        elif hid == HK_LONGER:
            self.adjust_match(+1)

    _auto_read = False      # read in progress started by the automatic re-read (not by Alt+S)
    _empty_reads = 0        # reads in a row without any text found

    def _close_by_click(self) -> None:
        """A click outside the card closed the overlay; with the option, the same area is read again a moment
        later (visual novels: the click has shown the next line)."""
        rect = getattr(self, "cap_rect", None)
        self.close_overlay()
        if self.s.click_reread_s and rect and rect[2] > 0:
            self._click_reread_rect = tuple(rect)
            self.click_reread.start(self.s.click_reread_s * 1000)

    def _reread_after_click(self) -> None:
        rect, self._click_reread_rect = self._click_reread_rect, None
        if rect is None or self.active or self.busy or not self.s.click_reread_s:
            return
        if self._picker is not None or QApplication.activeWindow() or QApplication.activePopupWidget():
            return   # choosing an area, in the settings, the setup check or the icon's menu: not over them
        log.info("read again %d s after the click", self.s.click_reread_s)
        self._empty_reads = MAX_EMPTY_REREADS - 1   # no text (yet): nothing is shown
        self.read_screen(rect, auto=True)

    def read_screen(self, rect: Optional[tuple[int, int, int, int]] = None, auto: bool = False) -> None:
        """Reads the screen (Alt+S); `rect` and `auto`: automatic re-read of the same area, without a message."""
        if self.busy:
            return
        self.click_reread.stop()   # read by hand meanwhile: no second read
        self.busy = True
        self._reading = True
        self._auto_read = auto
        if not auto:
            self._empty_reads = 0
        x, y = self._pointer_pos()
        if rect is None:
            _, mon = mss_monitor_at(x, y)
            monitor = (mon["left"], mon["top"], mon["width"], mon["height"])
            mode = self.s.capture_mode
            window = window_rect_at(x, y) if mode == "window" else None
            around = around_rect((x, y), AROUND_SIZES[self.s.around_size][1], monitor) if mode == "around" else None
            rect = choose_capture_rect(mode, monitor, window, tuple(self.s.region) if self.s.region else None,
                                       around)
        _, mon = mss_monitor_at(rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)  # screen of the area read
        self.cap_rect = rect
        screen = qt_screen_at_physical(mon["left"] + 1, mon["top"] + 1)
        self.overlay.cover(screen.geometry(), screen.devicePixelRatio(), (mon["left"], mon["top"]))
        if not auto:
            self.overlay.show_banner(tr("Reading the screen…"))
        self.overlay.show()
        if self._scroll_closes():
            self.scroll_watch.start()   # scrolling during or after the read closes the overlay
        self._watch_wheel(True)
        # from Alt+S, the mouse goes onto the overlay: moving during the read changes nothing on the screen read
        self._engage_layer((x, y), (mon["left"], mon["top"], mon["width"], mon["height"]))
        if not self._esc_registered:  # Esc also cancels a read in progress
            self._esc_registered = self.hotkeys.register(HK_CLOSE, self.s.close_key)
        if not self.overlay.excluded:  # the overlay would show in the capture: remove it first
            self.overlay.hide()
            QTimer.singleShot(80, lambda: self.ocr_pool.submit(self._ocr_task, rect))
        else:
            self.ocr_pool.submit(self._ocr_task, rect)

    def _ocr_task(self, rect) -> None:
        try:
            engine = self._ensure_engine()
            cap = capture_screen(region=rect)
            page = ocr_image(cap.image, engine, (cap.left, cap.top))
            log.info("OCR (%s, %dx%d): %d blocks, %d furigana, %.0f ms", self.s.capture_mode, rect[2], rect[3],
                     len(page.blocks), len(page.furigana), page.ocr_ms)
            self.bridge.ocr_done.emit(page, cap)
        except Exception as e:  # noqa: BLE001
            log.exception("OCR failed")
            self.bridge.ocr_failed.emit(str(e))

    def _on_ocr_failed(self, msg: str) -> None:
        self.busy = False
        cancelled, self._reading = not self._reading, False
        self.overlay.show_banner(None)
        if not self.active:
            self.close_overlay()
        if not cancelled:
            self.notify(tr("Could not read the screen: {error}").format(error=msg), error=True)

    def _on_ocr_done(self, page: Page, cap: Capture) -> None:
        self.busy = False
        if not self._reading:  # Esc during the read: nothing to show
            return
        self._reading = False
        self.page, self.cap, self.active = page, cap, True
        self.cur_key = None
        self.req += 1
        self.overlay.set_page(page)
        n = sum(len(b.chars) for b in page.blocks)
        auto, self._auto_read = self._auto_read, False
        self._empty_reads = 0 if n else self._empty_reads + 1
        if auto and not n and self._empty_reads >= MAX_EMPTY_REREADS:
            log.info("automatic re-read: no text left, overlay removed")
            self.close_overlay()
            return
        if auto:
            self.overlay.show_banner(None)   # automatic re-read: no message at each line of dialogue
        elif n:
            how = (tr("{key} + hover").format(key=key_label(self.s.lookup_key)) if self.lookup_vk
                   else tr("Hover"))
            copy = (tr("{key} + drag: copy · ").format(key=key_label(self.s.select_key)) if self.sel_vk else "")
            self.overlay.show_banner(tr("{n} characters read · {how} to look up · {copy}{anki}: Anki · "
                                        "{close} to close").format(
                n=n, how=how, copy=copy, anki=key_label(self.s.anki_hotkey), close=self._close_label()),
                2500)
        else:
            self.overlay.show_banner(tr("No text found"), 1500)
        self.overlay.show()
        if self._layer_on():
            self._draw_pointer(*self.layer.pos)
        if not self._esc_registered:
            self._esc_registered = self.hotkeys.register(HK_CLOSE, self.s.close_key)
        if not self._anki_registered:
            self._anki_registered = self.hotkeys.register(HK_ANKI, self.s.anki_hotkey)
            if not self._anki_registered:
                log.warning("Anki shortcut %s unavailable", self.s.anki_hotkey)
        self._mouse_was_down = True
        self.sel, self._sel_press = None, "stale"  # Alt still held after Alt+S: not a selection
        self.poll.start()
        self.detector = None
        reread = self.s.text_change == "reread"
        if self.s.text_change != "nothing" and self.overlay.excluded and (page.blocks or reread):
            if page.blocks:   # watch the text read
                regions = []
                for b in page.blocks:
                    l, t, r, bt = b.box().bounds()
                    regions.append((l - cap.left, t - cap.top, r - cap.left, bt - cap.top))
                self.detector = ChangeDetector(cap.image, regions)
            else:             # automatic re-read without text: the whole area, to see the text arrive
                self.detector = ChangeDetector(cap.image, grid(cap.image.size), area_fraction=0.05)
            self.watch.setInterval(400 if reread else 700)
            self.watch.start()

    def _close_label(self) -> str:
        """How to close the overlay, for messages: "Esc", or "Esc or scroll" on a Mac."""
        key = key_label(self.s.close_key)
        scroll = self._scroll_closes()
        if scroll and self._layer_on():   # mouse on the overlay: its wheel option decides
            scroll = self.s.layer_wheel_passes
        return tr("{key} or scroll").format(key=key) if scroll else key

    def _scroll_closes(self) -> bool:
        """Mac, "Scrolling the page closes the overlay" setting. With the mouse on the overlay, its option
        "The wheel outside the word goes to the game" decides, as on Windows: scrolling outside the word then goes
        to the game under Ukiyomi's pointer, or does nothing. The scroll watch keeps running: it is used if macOS
        refuses the overlay (no Accessibility) or pauses it."""
        return self.scroll_watch is not None and self.s.scroll_closes

    def _on_scrolled(self) -> None:
        """The page scrolls (trackpad, wheel): the text read is no longer in place, the overlay closes."""
        if self.overlay.isVisible():
            # with "wheel on the word": was the wheel held, and was the pointer on the word (for bug reports)
            log.info("scrolling: overlay removed (wheel on the word: %s, word zone: %s)",
                     "held" if getattr(self.layer, "wheel_only", False) else "not held",
                     getattr(self.layer, "wheel_zone", None))
            self._scroll_closing = True
            QTimer.singleShot(0, self.close_overlay)   # after the current event (the watch stops inside it)

    def close_overlay(self) -> None:
        self.click_reread.stop()   # settings, setup check, choice of an area…: all close the overlay first
        self.active = False
        self._reading = False
        self._release_layer()  # the real cursor reappears where it was frozen
        self.poll.stop()
        self.watch.stop()
        self.detector = None
        self.page = None
        self.cur_key = None
        self.req += 1
        self.overlay.set_page(None)
        self.overlay.show_banner(None)
        self.overlay.hide()
        self._scroll_closing = False
        self._watch_wheel(False)
        if self.scroll_watch is not None:
            self.scroll_watch.stop()
        self.shown = None
        self.sel = None
        if self._esc_registered:
            self.hotkeys.unregister(HK_CLOSE)
            self._esc_registered = False
        if self._anki_registered:
            self.hotkeys.unregister(HK_ANKI)
            self._anki_registered = False
        self._set_adjust_keys(False)

    def _apply_source(self) -> None:
        """Dictionary source changed (or dictionaries imported): new source, results forgotten."""
        self.yomitan = make_source(self.s, timeout=2.0)
        self.adder.yomitan = make_source(self.s, timeout=15.0)
        self.adder.forget_formats()
        self.cache.clear()
        self.kanji_cache.clear()
        self.seen_dictionaries.clear()
        self._yomitan_down_until = 0.0
        self.links["yomitan"] = None
        log.info("dictionary source: %s", self.s.dictionary_source)
        self._check_links()

    def _dictionaries(self) -> tuple[str, str]:
        return self.s.main_dictionary, self.s.backup_dictionary

    def _known_dictionaries(self, ask_yomitan: bool = True) -> list[str]:
        """Yomitan dictionaries for the list in the settings: those seen while looking up words, plus those
        returned for a few common words (Yomitan's API does not give the list directly). Built-in
        dictionary: the imported ones."""
        try:
            imported = term_dictionary_names(self.yomitan)
        except Exception:  # noqa: BLE001 — unreadable database: empty list
            imported = []
        if imported is not None:
            return imported
        names = list(self.seen_dictionaries)
        for word in ("日本", "食べる", "見る", "人", "する") if ask_yomitan else ():
            try:
                found = dictionary_names(self.yomitan.term_entries(word))
            except Exception:  # noqa: BLE001 — Yomitan unreachable: those already seen will do
                break
            names += [n for n in found if n not in names]
        return names

    # ------------------------------------------------------------ mouse on the overlay
    def _layer_on(self) -> bool:
        return self.layer is not None and self.layer.active

    def _pointer_pos(self) -> tuple[int, int]:
        """Mouse position; that of Ukiyomi's pointer when the mouse is on the overlay."""
        return self.layer.pos if self._layer_on() else cursor_pos()

    def _engage_layer(self, start: tuple[int, int], bounds: tuple[int, int, int, int]) -> None:
        """Holds the mouse: the real cursor stays frozen (and hidden), Ukiyomi's pointer takes over."""
        if self.layer is None or not self.s.mouse_layer or self._selftest:
            return
        self._set_wheel_capture(False)   # the overlay already holds the wheel
        # Windows and Mac: a click or the wheel outside the card leaves the overlay; on Mac, this option
        # decides for the wheel on the overlay, not "Scrolling the page closes the overlay" (see _scroll_closes)
        if hasattr(self.layer, "take_left"):
            self.layer.pass_clicks = self.s.close_on_click and self.s.layer_click_passes
            self.layer.pass_wheel = self.s.layer_wheel_passes
            self.layer.set_keep([])
            self.layer.wheel_zone = False
        if self.layer.active:   # re-read: same pointer, on the screen read this time
            self.layer.set_bounds(bounds)
        elif self.layer.engage(start, bounds):
            self.beat_timer.start()
            log.info("mouse on the overlay")
        else:
            log.warning("mouse on the overlay unavailable: the system refused the mouse hook")
            if getattr(self.layer, "denied", False) and not self._layer_denied_told:   # Mac: no Accessibility
                self._layer_denied_told = True
                self.notify(self.layer.permission_text(), error=True)
            return
        self._draw_pointer(*self.layer.pos)

    def _draw_pointer(self, x: int, y: int) -> None:
        """Ukiyomi's pointer drawn on the overlay, only when needed. Mac: the real cursor is the pointer
        when macOS lets it move (Ukiyomi is not the frontmost app); before the first move, it is
        still where the mouse is: nothing to draw, so that only one shows."""
        if getattr(self.layer, "pointer_needed", True):
            self.overlay.show_pointer(x, y)
        else:
            self.overlay.hide_pointer()

    def _release_layer(self) -> None:
        self._card_press = None
        if self.layer is None:
            return
        if self.layer.state.engaged:
            # the real cursor reappears where it was before, or where Ukiyomi's pointer was (setting); closed
            # by a scroll, it stays where it is: the page scrolls under it, it must not jump elsewhere
            stay = self.s.cursor_return == "pointer" or self._scroll_closing
            warp = self.layer.pos if self.layer.active and stay else None
            self.layer.release(warp)
        self.beat_timer.stop()
        self.overlay.hide_pointer()

    def _on_pointer(self) -> None:
        """Ukiyomi's pointer moved or a button was pressed (signal from the mouse hook's thread)."""
        layer = self.layer
        layer.ack()
        if getattr(layer, "take_left", None) is not None and layer.take_left():
            # click outside the card or wheel outside the word: it went to the program underneath, the overlay goes away
            log.info("mouse left the overlay: click or wheel passed on")
            if getattr(layer, "left_by_click", True):
                self._close_by_click()
            else:   # wheel: no new line to wait for
                self.close_overlay()
            return
        if layer.active:
            x, y = layer.pos
            self._draw_pointer(x, y)
            if self._card_press is not None:   # selection in progress on the card
                self.overlay.popup.send_mouse("move", self.overlay.global_point(x, y))
        elif not layer.wheel_only:
            return
        for kind, button, bx, by in layer.take_events():
            if not (layer.active or layer.wheel_only):
                break
            self._on_layer_button(kind, button, bx, by)

    def _on_layer_button(self, kind: str, button, x: int, y: int) -> None:
        """Click held by the overlay: it goes to the card if it lands on it; elsewhere, it closes the overlay (Windows:
        it is not even held, it goes to the program underneath, see PointerState.pass_clicks). Wheel (`button`:
        notches, +120 upwards): lengthens or shortens the word of the card."""
        if not self.active:
            return   # read in progress
        if kind == "wheel":
            self._on_wheel(int(button))
            return
        popup = self.overlay.popup
        gpos = self.overlay.global_point(x, y)
        if kind == "down":
            if self.overlay.on_popup(x, y):
                if button == "left":
                    t0, x0, y0 = self._card_last_down
                    now = time.monotonic()
                    double = ((now - t0) * 1000 < QApplication.styleHints().mouseDoubleClickInterval()
                              and abs(x - x0) <= 4 and abs(y - y0) <= 4)
                    self._card_last_down = (0.0, 0, 0) if double else (now, x, y)
                    self._card_press = popup.selected_text()
                    popup.send_mouse("double" if double else "press", gpos)
            elif self.s.close_on_click and button in ("left", "right"):
                self._close_by_click()
        elif kind == "up" and button == "left" and self._card_press is not None:
            before, self._card_press = self._card_press, None
            popup.send_mouse("release", gpos)   # a link (＋, ↗, kanji…) reacts here
            text = popup.selected_text().strip() if self.active and self.overlay.has_popup else ""
            if text and text != before:   # text selected on the card: copied, as with Alt on screen
                self._set_clipboard(text)
                log.info("card text copied: %d characters", len(text))
                self.overlay.show_banner(tr("Copied: {text}").format(text=preview(text)), 1800)

    # ------------------------------------------------------------ hover
    def _poll(self) -> None:
        if not self.active or self.page is None or self._selftest:
            return
        x, y = self._pointer_pos()
        self._sync_wheel_hold(x, y)
        self._sync_click_keep()
        # on the card (or selecting on it): select, copy or click "＋"
        on_card = self._card_press is not None or self.overlay.on_popup(x, y)
        if self.s.close_on_click and not self._layer_on():  # mouse on the overlay: clicks from the hook
            down = key_down(VK["lbutton"]) or key_down(VK["rbutton"])
            if down and not self._mouse_was_down and not on_card:
                self._close_by_click()
                return
            self._mouse_was_down = down
        if not self._esc_registered and key_down(VK["esc"]):
            self.close_overlay()
            return
        if self._poll_selection(x, y, on_card):
            return
        if on_card:
            return
        if self.lookup_vk is None or key_down(self.lookup_vk):
            hit = self.page.hit(x, y)
            if hit is None:
                self._hover_key = None   # hover delay: it starts from zero when back on the text
                if self.cur_key is not None and not self.overlay.near_hover(x, y, 0.3):
                    self._clear_hover()
                return
            key = (id(hit.block), hit.offset)
            if key != self.cur_key and not self._hover_wait(key):
                self.cur_key = key
                self._lookup(hit)
        elif self.cur_key is not None and not self.overlay.near_hover(x, y):
            self._clear_hover()

    _hover_key = None
    _hover_since = 0.0

    def _hover_wait(self, key) -> bool:
        """Plain hover with a delay (setting): True while the mouse has not rested long enough on this
        character; the card no longer flickers when the mouse crosses the text."""
        delay = self.s.hover_delay_ms if self.lookup_vk is None else 0
        if delay <= 0:
            return False
        now = time.monotonic()
        if key != self._hover_key:
            self._hover_key, self._hover_since = key, now
        return (now - self._hover_since) * 1000 < delay

    # ------------------------------------------------------------ hover selection (copying text)
    def _poll_selection(self, x: int, y: int, on_card: bool) -> bool:
        """Selection key held: the selection goes from the starting character to the one under the mouse;
        on release, the text is copied. True while it is visible (no card meanwhile)."""
        if self.sel_vk is None or self.page is None:
            return False
        if not key_down(self.sel_vk):
            self._sel_press = None
            sel, self.sel = self.sel, None
            if sel is not None and sel.active:
                self._finish_selection(sel)
                return True
            return False
        if self._sel_press is None:
            self._sel_press = "fresh"
        if self._sel_press != "fresh":
            return False  # press started before the overlay (Alt+S) or selection cancelled: ignored until release
        if other_key_down():  # Alt+Tab, Alt+A…: it was not a selection
            self._cancel_selection()
            return False
        pos = pos_of(self.page, self.page.hit(x, y))
        if self.sel is None:
            if pos is not None and not on_card:
                self.sel = Selection(self.page, pos, pos)
            return False
        if self.sel.move(pos):
            mask_menu_key()  # releasing Alt will not open the menu bar of the program underneath
        if not self.sel.active:
            return False
        if self._sel_drawn != self.sel.bounds or not self.overlay.selecting:
            self._sel_drawn = self.sel.bounds
            self.overlay.show_selection(self.sel.chars(), self.sel.vertical)
        return True

    def _cancel_selection(self) -> None:
        sel, self.sel = self.sel, None
        if self._sel_press is not None:
            self._sel_press = "stale"  # the rest of this press is ignored
        self._sel_drawn = None
        if sel is not None and sel.active and self.active:
            if self.shown is not None:
                self._render(self.shown)  # the previous card comes back (Alt+A uses it)
            else:
                self._clear_hover()

    def _finish_selection(self, sel: Selection) -> None:
        self._sel_drawn = None
        text = sel.text()
        self._clear_hover()
        if not text:
            return
        self._set_clipboard(text)
        log.info("text copied: %d characters", len(text))
        chars = sel.chars()
        self.overlay.flash_copied(chars, sel.vertical)
        self.overlay.show_banner(tr("Copied: {text}").format(text=preview(text)), 1800)
        QTimer.singleShot(700, lambda: self._end_flash(chars))

    def _end_flash(self, chars) -> None:
        if self.active and self.overlay.copied and self.overlay.span is chars:
            self.overlay.clear_hover()

    @staticmethod
    def _set_clipboard(text: str) -> None:
        QGuiApplication.clipboard().setText(text)

    def _clear_hover(self) -> None:
        self.cur_key = None
        self.req += 1
        self.shown = None
        self.overlay.clear_hover()
        self._set_adjust_keys(False)

    def _show(self, hit: Hit, text: str, res) -> None:
        """Shows the card and, if needed, checks in the background whether the word is already in Anki."""
        if isinstance(res, list) and res:
            shown = self.shown = Shown(self.cur_key, hit, text, res)
            shown.anki = self.anki_known.get(shown.word)
            if self.s.kanji_always:
                shown.kanji_open = True
                shown.kanji = self._cached_kanji(shown)
            self._render(shown)
            if shown.anki is None and self.s.anki_check_duplicates:
                self.anki_pool.submit(self._probe_task, shown)
            if shown.kanji_open and shown.kanji is None:
                self._load_kanji(shown)
            self._set_adjust_keys(True)
        else:
            self.shown = None
            apply_lookup(self.overlay, hit, res)
            self._set_adjust_keys(False)

    # ------------------------------------------------------------ another match of the hovered text
    _wheel_capturing = False

    def _set_wheel_capture(self, on: bool) -> None:
        """Without the mouse layer: the wheel is held (for the word's length) only while a card is
        shown; the rest of the time it scrolls the page normally."""
        if self.layer is None or on == self._wheel_capturing:
            return
        self._wheel_capturing = on
        self.layer.capture_wheel(on)
        if on:
            self.beat_timer.start()
        elif not self._layer_on():
            self.beat_timer.stop()

    def _set_adjust_keys(self, on: bool) -> None:
        """Shift+Q / Shift+D are taken from Windows only while a card is shown (the wheel too, without the
        mouse layer). Mac: on a highlighted word, the wheel changes its length instead of closing the overlay."""
        # Windows: wheel held while a card is shown. Mac: see _watch_wheel and _sync_wheel_hold.
        self._set_wheel_capture(on and self.s.wheel_adjust and not self._layer_on() and self.scroll_watch is None)
        if on and not self._adjust_registered:
            for hid, spec in ((HK_SHORTER, self.s.shorter_hotkey), (HK_LONGER, self.s.longer_hotkey)):
                if spec and not self.hotkeys.register(hid, spec):   # empty: shortcut off (wheel only)
                    log.warning("shortcut %s unavailable", spec)
            self._adjust_registered = True
        elif not on and self._adjust_registered:
            self.hotkeys.unregister(HK_SHORTER)
            self.hotkeys.unregister(HK_LONGER)
            self._adjust_registered = False

    def _pointer_on_word(self, x: int, y: int) -> bool:
        """Is the mouse on the highlighted word of the card shown (not on a word still pending)?"""
        if self.shown is None:
            return False
        chars = self.overlay.span or ([self.overlay.hover] if self.overlay.hover else [])
        return any(c.area.contains(x, y, min(c.area.w, c.area.h) * 0.15) for c in chars)

    _zone = (None, 0.0)   # card whose word (or the card) is under the mouse, and since when

    def _sync_click_keep(self) -> None:
        """Windows, mouse on the overlay: the card is the area where clicks stay with Ukiyomi; elsewhere, a click
        removes the overlay and goes to the program underneath."""
        if not self._layer_on() or not hasattr(self.layer, "set_keep"):
            return
        zone = self.overlay.popup_zone()
        self.layer.set_keep([zone] if zone else [])

    def _sync_wheel_hold(self, x: int, y: int) -> None:
        """"Wheel on the word" option: tells the overlay where the wheel is for the word; elsewhere it removes the
        overlay and goes to the program underneath. The mouse must be on the highlighted word or on its card; on
        a Mac, resting there for WHEEL_DWELL_S: another word highlighted in passing, or a scroll right after
        moving, means leaving. Mac: each gesture is then decided at its start (native, mouse_layer._scroll_hold)."""
        if self.layer is None or not hasattr(self.layer, "wheel_zone"):
            return
        if self.scroll_watch is None and not self._layer_on():
            return   # Windows without the mouse layer: the wheel is held while a card is shown
        dwell = WHEEL_DWELL_S if self.scroll_watch is not None else 0.0
        on = self.s.wheel_adjust and self.shown is not None and (
            self._pointer_on_word(x, y) or self.overlay.on_popup(x, y))
        now = time.monotonic()
        if not on:
            self._zone = (None, 0.0)
        elif self._zone[0] is not self.shown:      # another word: the wait starts again
            self._zone = (self.shown, now)
        self.layer.wheel_zone = on and now - self._zone[1] >= dwell

    def _watch_wheel(self, on: bool) -> None:
        """Mac: during the overlay, each scroll is seen (wheel only) and decided at its start: for the word
        (area of _sync_wheel_hold) or for the page."""
        watch = getattr(self.layer, "watch_wheel", None)
        if watch is None:
            return
        if on and self.s.wheel_adjust:
            if watch(True):
                self.beat_timer.start()   # heartbeat: without it, the wheel is released (WATCHDOG_S)
                if not self._wheel_ready_logged:
                    self._wheel_ready_logged = True
                    log.info("wheel on the word: ready")
            elif not self._wheel_denied_told:
                # without the Accessibility permission the wheel cannot be held: scrolling on the word reaches
                # the page, which closes the overlay. Said once, not left for the user to guess.
                self._wheel_denied_told = True
                log.warning("wheel on the word unavailable: %s",
                            getattr(self.layer, "denied_reason", "") or "wheel hook refused")
                if getattr(self.layer, "denied", False):
                    # macOS's own dialog: it adds this very app to the Accessibility list (an entry added by
                    # hand with + can be an older Ukiyomi of the same name), then opens the settings
                    self._ask_layer_permission()
        else:
            watch(False)
            self._zone = (None, 0.0)

    _wheel_denied_told = False   # "wheel on the word" refused by macOS: said once per launch
    _wheel_ready_logged = False

    _wheel = 0   # wheel notches in progress (fine wheels: less than 120 per event)

    def _on_wheel(self, delta: int) -> None:
        """Mouse on the overlay, card shown: wheel up = longer word, down = shorter
        (食 → 食べる → 食べ物), without letting go of the mouse."""
        if self.shown is None or not self.s.wheel_adjust:   # setting off: the wheel does nothing
            self._wheel = 0
            return
        self._wheel += delta
        while abs(self._wheel) >= 120:
            step = 1 if self._wheel > 0 else -1
            self._wheel -= 120 * step
            self.adjust_match(step)

    def adjust_match(self, step: int) -> None:
        """Shortens (step < 0) or lengthens (step > 0) the word: moves to the neighbouring match found by Yomitan
        (食べ物 → 食べ(る) → 食). It never goes past the longest word, which is the default choice."""
        shown = self.shown
        if shown is None or not self.active:
            return
        lengths = sorted({entry_length(e) for e in shown.all_entries}, reverse=True)
        i = lengths.index(entry_length(shown.entries[0])) + (1 if step < 0 else -1)
        if not 0 <= i < len(lengths):
            self.overlay.show_banner(tr("No shorter word") if step < 0 else tr("No longer word"), 1200)
            return
        self._select_entry(shown, next(e for e in shown.all_entries if entry_length(e) == lengths[i]))

    def _select_entry(self, shown: Shown, entry: dict) -> None:
        """Shows another entry (another match or another word) for the same place in the text."""
        if entry is shown.entries[0]:
            return
        shown.entries = [entry] + [e for e in shown.all_entries if e is not entry]
        shown.anki = self.anki_known.get(shown.word)
        shown.kanji = self._cached_kanji(shown) if shown.kanji_open else None
        self._render(shown)
        if shown.anki is None and self.s.anki_check_duplicates:
            self.anki_pool.submit(self._probe_task, shown)
        if shown.kanji_open and shown.kanji is None:
            self._load_kanji(shown)

    def _render(self, shown: Shown) -> None:
        """Redraws the card shown (Anki state, kanji section)."""
        apply_lookup(self.overlay, shown.hit, shown.entries, shown.anki,
                     kanji=shown.kanji if shown.kanji_open else None, dictionaries=self._dictionaries(),
                     audio=self.s.card_audio, kanji_measure=None if shown.kanji_open else self._cached_kanji(shown),
                     max_senses=self.s.card_senses)

    # ------------------------------------------------------------ readings of the word's kanji
    def toggle_kanji(self) -> None:
        """Click on a kanji of the word: unfolds or folds the readings of all its kanji."""
        shown = self.shown
        if shown is None or not self.active:
            return
        shown.kanji_open = not shown.kanji_open
        if shown.kanji_open and shown.kanji is None:
            shown.kanji = self._cached_kanji(shown)
            if shown.kanji is None:
                self._load_kanji(shown)
                return  # the section will show when the readings arrive (a few milliseconds)
        self._render(shown)

    def _cached_kanji(self, shown: Shown) -> Optional[dict[str, dict]]:
        chars = kanji_chars(shown.word[0])
        if any(c not in self.kanji_cache for c in chars):
            return None
        return {c: self.kanji_cache[c] for c in chars if self.kanji_cache[c]}

    def _load_kanji(self, shown: Shown) -> None:
        chars = [c for c in kanji_chars(shown.word[0]) if c not in self.kanji_cache]

        def task() -> None:
            found: dict[str, Optional[dict]] = {}
            for c in chars:
                try:
                    entries = self.yomitan.kanji_entries(c)
                except Exception:  # noqa: BLE001 — Yomitan unreachable: retried at the next click
                    continue
                found[c] = entries[0] if entries else None
            self.bridge.kanji_done.emit(shown, found)
        self.lookup_pool.submit(task)

    def _on_kanji_done(self, shown: Shown, found: dict) -> None:
        self.kanji_cache.update(found)
        cached = self._cached_kanji(shown)
        # partial readings if Yomitan dropped out on the way
        shown.kanji = cached if cached is not None else {c: e for c, e in found.items() if e}
        if self.shown is shown and self.active and shown.kanji_open:
            self._render(shown)

    def _probe_task(self, shown: Shown) -> None:
        if shown is not self.shown:  # the mouse is already on another word
            return
        if time.monotonic() < self._anki_down_until:  # Anki closed a moment ago: no new attempt at each word
            return
        result = self.adder.probe(*AnkiAdder.word_of(shown.entries))
        if result.status == "error":  # Anki closed, for example: don't clutter the card
            self._anki_down_until = time.monotonic() + ANKI_RETRY_S
            result = AnkiResult("absent")
        self.bridge.anki_done.emit(shown, result)

    def _refresh_known(self, force: bool = True, partial: bool = False) -> None:
        """(Re)reads the Anki collection to know which words are already there (worker thread); `partial`: only
        the notes added since the last read."""
        n = self.adder.refresh_known(force, partial)
        if n is not None:
            log.info("words already in Anki: %d spellings (%d notes)", n, self.adder.known.notes)

    def _dup_message(self, source: str) -> str:
        return (f"already in Anki ({short_model(source)}) — {key_label(self.s.anki_hotkey)} or ＋ again "
                "to add anyway")

    def _on_card_link(self, link: str) -> None:
        if link == ADD_LINK:
            self.add_to_anki()
        elif link == KANJI_LINK:
            self.toggle_kanji()
        elif link == OPEN_LINK:
            self.open_in_anki()
        elif link == AUDIO_LINK:
            self.play_word_audio()
        elif link.startswith(ALT_LINK) and self.shown is not None:
            try:
                entry = self.shown.entries[int(link[len(ALT_LINK):])]
            except (ValueError, IndexError):
                return
            self._select_entry(self.shown, entry)

    def play_word_audio(self) -> None:
        """▶ button: pronunciation of the word (JapanesePod101), downloaded in a thread, then played by the system."""
        shown = self.shown
        if shown is None or not self.active:
            return
        term, reading, _ = AnkiAdder.word_of(shown.entries)

        def task() -> None:
            from .audio import audio_file, word_audio
            try:
                status, data = word_audio(term, reading)
                path = str(audio_file(term, reading, data)) if data else ""
            except Exception as e:  # noqa: BLE001 — temporary folder not writable…
                log.warning("word audio: %s", e)
                status, path = "error", ""
            self.bridge.audio_ready.emit(shown, status, path)
        self.audio_pool.submit(task)

    def _on_audio_ready(self, shown: Shown, status: str, path: str) -> None:
        from .audio import MISSING, UNREACHABLE
        if path and play_audio(Path(path)):
            return
        if status == MISSING:
            text = tr("No recording of this word on JapanesePod101.")
        elif status == UNREACHABLE:
            text = tr("JapanesePod101 does not answer: check the Internet connection.")
        else:
            text = tr("The pronunciation could not be played.")
        log.info("word audio of %s: %s", shown.word[0], status)
        if self.active and self.shown is shown:
            self.overlay.show_banner(text, 3000)

    def open_in_anki(self) -> None:
        """↗ button: shows in Anki's browser the note(s) that already contain the word."""
        shown = self.shown
        if shown is None or not self.active or not (shown.anki and shown.anki.note_ids):
            return
        note_ids = list(shown.anki.note_ids)
        allow_foreground()  # the card was just clicked: it can let Anki come to the front

        def task() -> None:
            try:
                self.bridge.anki_opened.emit(shown, self.adder.open_in_anki(note_ids), "")
            except Exception as e:  # noqa: BLE001 — Anki closed…
                self.bridge.anki_opened.emit(shown, 0, str(e))
        self.anki_pool.submit(task)

    def _on_anki_opened(self, shown: Shown, cards: int, error: str) -> None:
        if error:
            log.warning("opening in Anki: %s", error)
            if self.active:
                self.overlay.show_banner(error, 5000)
            return
        if not cards:  # note deleted since: read the collection again, then check the word again
            log.info("note not found in Anki: %s", shown.word[0])
            self.anki_known.pop(shown.word, None)
            self.anki_pool.submit(self._refresh_known, True)
            if self.active and self.shown is shown:
                self.overlay.show_banner(tr("This note is no longer in Anki."), 4000)
                shown.anki = None
                self._render(shown)
                self.anki_pool.submit(self._probe_task, shown)
            return
        log.info("opened in Anki: %s (%d card(s))", shown.word[0], cards)
        if self.active:
            self.close_overlay()  # Anki comes to the front: the overlay, always on top, would be in the way

    def add_to_anki(self) -> None:
        shown = self.shown
        if shown is None or not self.active:
            return
        prev = shown.anki
        if prev and prev.status in ("adding", "added"):
            return
        if prev and prev.status == "present" and prev.source:
            # already in the collection: first press = warning, the next one adds it anyway
            shown.anki = AnkiResult("duplicate", source=prev.source, forceable=True,
                                    message=self._dup_message(prev.source), note_ids=prev.note_ids)
            self._render(shown)
            return
        force = bool(prev and prev.status == "duplicate" and prev.forceable)
        shown.anki = AnkiResult("adding", note_ids=list(prev.note_ids) if prev else [])
        self._render(shown)
        length = match_length(shown.entries)

        # another match chosen (Shift+Q / Shift+D, "also"): Yomitan must look up exactly that text
        lookup = shown.text if shown.entries[0] is shown.all_entries[0] else shown.text[:length]
        # sentence the OCR cut into two paragraphs (slightly wide line spacing): glued back together
        block, offset = shown.hit.block, shown.hit.offset
        if self.page is not None and block in self.page.blocks:
            block, offset = sentence_context(self.page.blocks, block, offset, SENTENCE_REACH)

        def task() -> None:
            try:
                result = self.adder.add(lookup, block, offset, length, shown.entries, force=force)
            except Exception as e:  # noqa: BLE001 — unexpected: the card says so instead of staying on "…"
                log.exception("adding to Anki")
                result = AnkiResult("error", str(e))
            self.bridge.anki_done.emit(shown, result)
        self.anki_pool.submit(task)

    def _on_anki_done(self, shown: Shown, result: AnkiResult) -> None:
        if result.status == "duplicate" and result.forceable:
            result.message = self._dup_message(result.source)
        elif result.status == "present":
            result.message = short_model(result.source) if result.source else ""
        if result.status == "added" and shown.anki is not None and shown.anki.status == "adding":
            # forced addition of a word already there: ↗ will show the new note and the old ones
            result.note_ids += [i for i in shown.anki.note_ids if i not in result.note_ids]
        if result.status in ("added", "present") or (result.status == "duplicate" and not result.forceable):
            self.anki_known[shown.word] = AnkiResult(
                "present", source=result.source, message=short_model(result.source) if result.source else "",
                note_ids=list(result.note_ids))
        if result.status == "added":
            log.info("Anki card added: %s (%s)", shown.word[0], result.deck)
        elif result.status == "error":
            log.warning("Anki: %s", result.message)
        if result.status == "absent":
            result = None
        if shown.anki is not None and shown.anki.status == "adding" and result is None:
            return
        shown.anki = result
        if self.shown is shown and self.active:
            self._render(shown)

    def _lookup(self, hit: Hit) -> None:
        text = hit.text(self.s.scan_length)
        self.req += 1
        req = self.req
        if text in self.cache:
            self.cache.move_to_end(text)
            self._show(hit, text, self.cache[text])
            return
        if time.monotonic() < self._yomitan_down_until:
            apply_lookup(self.overlay, hit, self._yomitan_error)
            return

        def task() -> None:
            if req != self.req:  # the mouse is already elsewhere
                return
            try:
                res = self.yomitan.term_entries(text)
            except YomitanError as e:
                res = e
            except Exception as e:  # noqa: BLE001 — unexpected answer: shown, never cached
                log.exception("Yomitan lookup")
                res = e
            self.bridge.lookup_done.emit(req, (hit, text, self._kanji_for_room(res)), res)

        self.lookup_pool.submit(task)

    def _kanji_for_room(self, res) -> dict[str, Optional[dict]]:
        """Lookup thread, built-in dictionary: readings of the found word's kanji, read at once (a few ms from the
        local dictionary) so that the card is placed where it still fits once a click on a kanji unfolds them.
        With Yomitan (the browser), typical readings are used instead: no extra requests at each hover."""
        if not (isinstance(res, list) and res and getattr(self.yomitan, "builtin", False)):
            return {}
        term = ((res[0].get("headwords") or [{}])[0]).get("term", "")
        found: dict[str, Optional[dict]] = {}
        for c in kanji_chars(term):
            if c in self.kanji_cache:
                continue
            try:
                entries = self.yomitan.kanji_entries(c)
            except Exception:  # noqa: BLE001 — no kanji dictionary, unreadable…: typical readings instead
                return {}
            found[c] = entries[0] if entries else None
        return found

    def _on_lookup_done(self, req: int, payload, res) -> None:
        hit, text, kanji = payload
        self.kanji_cache.update(kanji)
        if isinstance(res, YomitanError):
            self._yomitan_down_until = time.monotonic() + 3.0
            self._yomitan_error = res
        elif isinstance(res, Exception):
            pass   # unexpected error: shown on the card, tried again at the next hover
        else:
            self.cache[text] = res
            for name in dictionary_names(res):
                if name not in self.seen_dictionaries:
                    self.seen_dictionaries.append(name)
            while len(self.cache) > 300:
                self.cache.popitem(last=False)
        if req == self.req and self.active:
            self._show(hit, text, res)

    # ------------------------------------------------------------ screen changed
    def _watch_screen(self) -> None:
        if self._watch_busy or self.detector is None or self.busy:
            return
        self._watch_busy = True
        det = self.detector
        l, t, w, h = det.crop_rect   # only the rectangle of the text, not the whole screen read
        region = (self.cap_rect[0] + l, self.cap_rect[1] + t, w, h)

        def task() -> None:
            try:
                changed = det.changed(capture_screen(region=region).image)
            except Exception:  # noqa: BLE001
                changed = False
            self.bridge.screen_checked.emit(det, changed)

        self.ocr_pool.submit(task)

    def _on_screen_checked(self, det, changed: bool) -> None:
        self._watch_busy = False
        if not (changed and self.active and det is self.detector and not self._selftest):
            return
        if self.s.text_change != "reread":
            log.info("text changed on the screen: overlay removed")
            self.close_overlay()
            return
        log.info("text changed on the screen: read again once it is still")
        self._drop_page()
        self._watch_busy = True   # no other watch during the wait
        self.ocr_pool.submit(self._settle_task, det, self.cap_rect)

    def _drop_page(self) -> None:
        """The text read is no longer on screen: no more hover, card or selection on it."""
        self.page = None
        self.cur_key = None
        self.req += 1
        self.shown = None
        self.sel = None
        self.overlay.set_page(None)
        self._set_adjust_keys(False)

    def _settle_task(self, det, rect) -> None:
        """Waits until the area read stops changing (text written letter by letter…), at most SETTLE_MAX_S."""
        deadline = time.monotonic() + SETTLE_MAX_S
        try:
            prev = capture_screen(region=rect).image
            while time.monotonic() < deadline:
                time.sleep(SETTLE_STEP_S)
                cur = capture_screen(region=rect).image
                if still(prev, cur):
                    break
                prev = cur
        except Exception:  # noqa: BLE001 — capture impossible: re-read right away
            log.exception("waiting for the text to be still")
        self.bridge.text_settled.emit(det)

    def _on_text_settled(self, det) -> None:
        self._watch_busy = False
        if self.active and det is self.detector:
            self.read_screen(self.cap_rect, auto=True)

    # ------------------------------------------------------------ autotest (python -m ukiyomi run --selftest)
    _selftest = False

    def selftest(self, image: Optional[str] = None) -> None:
        """Reads the screen, looks up the first Japanese word, checks the capture exclusion, then quits.
        With `image`, shows it full screen first (to have Japanese to read).
        The result is written to the log (%LOCALAPPDATA%\\Ukiyomi\\logs\\app.log)."""
        self._selftest = True
        if image:
            from PySide6.QtWidgets import QLabel
            screen = QGuiApplication.primaryScreen()
            win = QLabel()
            win.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                               | Qt.WindowType.Tool)
            win.setPixmap(QPixmap(image).scaled(screen.geometry().size()))
            win.setGeometry(screen.geometry())
            win.show()
            self._demo_win = win
        self.bridge.ocr_done.connect(self._selftest_ocr)
        self.bridge.lookup_done.connect(self._selftest_lookup)
        QTimer.singleShot(1500, self.read_screen)
        QTimer.singleShot(25000, lambda: (log.error("SELFTEST: timed out"), self.qapp.exit(2)))

    def _selftest_ocr(self, page: Page, cap: Capture) -> None:
        log.info("SELFTEST ocr: %d blocks, %d characters, overlay visible=%s, excluded from captures=%s",
                 len(page.blocks), sum(len(b.chars) for b in page.blocks),
                 self.overlay.isVisible(), self.overlay.excluded)
        from .textutil import has_kanji
        for b in page.blocks:
            for i, c in enumerate(b.chars):
                if has_kanji(c.text):
                    hit = page.hit(c.box.cx, c.box.cy)
                    if hit is not None:
                        self.cur_key = (id(hit.block), hit.offset)
                        self._lookup(hit)
                        if self.overlay.has_popup:  # already cached
                            self._selftest_lookup(self.req, (hit, ""), None)
                        return
        log.info("SELFTEST: no kanji on the screen")
        self.qapp.exit(0)

    def _selftest_lookup(self, req: int, payload, res) -> None:
        if req != self.req:
            return
        hit = payload[0]
        span = "".join(c.text for c in self.overlay.span)
        log.info("SELFTEST lookup: hovered “%s” -> highlighted word “%s”, card shown=%s",
                 hit.char.text, span, self.overlay.has_popup)
        QTimer.singleShot(400, self._selftest_capture_check)

    def _selftest_capture_check(self) -> None:
        r = self.overlay.popup_rect()
        if r is None:
            self.qapp.exit(1)
            return
        geo = self.overlay.geometry()
        dpr = self.overlay._dpr
        region = (int(self.overlay._origin[0] + r.x() * dpr), int(self.overlay._origin[1] + r.y() * dpr),
                  int(r.width() * dpr), int(r.height() * dpr))
        with_overlay = capture_screen(region=region).image
        self.close_overlay()

        def after() -> None:
            import numpy as np
            without = capture_screen(region=region).image
            diff = float(np.abs(np.asarray(with_overlay, np.float32) - np.asarray(without, np.float32)).mean())
            log.info("SELFTEST capture: mean difference with / without the overlay over the card = %.2f "
                     "(≈ 0 if screen captures do not see the card); screen %dx%d", diff,
                     geo.width(), geo.height())
            log.info("SELFTEST done")
            if getattr(self, "_demo_win", None):
                self._demo_win.close()
            self.qapp.exit(0)
        QTimer.singleShot(200, after)


# ---------------------------------------------------------------- demo mode (no screen)
def render_demo(image_path: str, points: list[tuple[float, float]], out_prefix: str,
                settings: Optional[Settings] = None, show_boxes: bool = False) -> list[str]:
    """OCR of an image, then rendering of the overlay for each hovered point, saved as PNG.

    Used to check the display without touching the mouse or the keyboard.
    """
    from PIL import Image
    settings = settings or Settings()
    QApplication.instance() or QApplication([])
    img = Image.open(image_path).convert("RGB")
    page = ocr_image(img, open_engine(settings.engine)[0])   # the best engine of this system (Mac: Live Text)
    ov = Overlay(exclude_capture=False)
    ov.cover(QRect(0, 0, img.width, img.height), 1.0, (0, 0))
    ov.set_page(page)
    ov.show_boxes = show_boxes
    yt = make_source(settings)
    base = QImage(image_path).convertToFormat(QImage.Format.Format_ARGB32)
    outputs = []
    for i, (x, y) in enumerate(points):
        hit = page.hit(x, y)
        if hit is None:
            ov.clear_hover()
        else:
            try:
                res = yt.term_entries(hit.text(settings.scan_length))
            except YomitanError as e:
                res = e
            apply_lookup(ov, hit, res)
        frame = base.copy()
        p = QPainter(frame)
        ov.render_all(p)
        p.end()
        out = f"{out_prefix}_{i + 1}.png"
        frame.save(out)
        outputs.append(out)
    return outputs


def run(selftest: bool = False, image: Optional[str] = None, dev: bool = False) -> int:
    """`dev`: test run from source (tools/run_from_source.bat): the "start with Windows" entry and the Start
    menu shortcut stay with the installed Ukiyomi."""
    setup_logging()
    try:   # before any use of CONFIG_DIR (Start menu shortcut, hidden cursors)
        if migrate_config():
            log.info("settings moved from the old .config folder, now in %s", CONFIG_DIR)
    except OSError as e:
        log.warning("old settings not moved: %s", e)
    if not selftest and not single_instance():
        log.info("already running: this copy stops")
        from PySide6.QtWidgets import QMessageBox
        from .icon import app_icon
        qapp = QApplication.instance() or QApplication(sys.argv)
        qapp.setWindowIcon(app_icon())
        QMessageBox.information(None, "Ukiyomi",
                                tr("Ukiyomi is already running: its icon (a lantern) is in the menu bar.") if IS_MAC
                                else tr("Ukiyomi is already running: its icon (a lantern) is next to the clock."))
        return 0
    if not selftest and not dev:
        try:
            refresh_autostart()  # start with Windows: path updated if the folder was renamed
        except OSError as e:
            log.warning("start with Windows not updated: %s", e)
        try:   # Mac: folder moved or cloned again, otherwise the browser would start the bridge of the old folder
            if refresh_bridge is not None and refresh_bridge():
                log.info("Yomitan bridge: launcher updated for this folder (in use from the browser's next "
                         "start)")
        except OSError as e:
            log.warning("Yomitan bridge not updated: %s", e)
    fresh = False
    try:   # Start menu shortcut: name and lantern of the notifications (updated if the folder moved)
        from .icon import ICO_FILE
        from .runtime import app_command, app_dir
        from .native import ensure_identity
        target, arguments = app_command("run")
        fresh = not dev and ensure_identity(app_dir(), target, CONFIG_DIR / "raccourci_menu.json", arguments=arguments,
                                icon=ICO_FILE)
        if fresh:
            log.info("Ukiyomi shortcut created in the Start menu")
    except OSError as e:
        log.warning("Start menu shortcut not created (notifications in the name of Python): %s", e)
    settings = Settings.load()
    log.info("interface language: %s", set_language(settings.language))
    app = App(settings)
    app.dev = dev
    if fresh:
        app.toaster = Toaster(fresh=True)   # Windows discovers it within a few seconds: balloons meanwhile
    if selftest:
        app.selftest(image)
    return app.start()
