"""Application : icône dans la zone de notification, raccourci de lecture, calque et survol avec touche.

Déroulement :
  Alt+S        -> capture de l'écran sous la souris, OCR, affichage du calque (invisible tant qu'on ne cherche pas)
  Maj + survol -> le caractère sous la souris est envoyé à Yomitan ; le mot reconnu est surligné et la fiche s'affiche
  Échap, clic, ou changement du texte à l'écran -> le calque se retire
Pendant la lecture, la souris reste sur le calque (mouse_layer.py) : le logiciel dessous ne la voit plus bouger.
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
# État des connexions (menu rapide) : (répond, ne répond pas, pas encore vérifié)
LINK_LABELS = {
    "yomitan": (N_("✓ Yomitan (browser)"), N_("✗ Yomitan does not answer: browser closed?"), "… Yomitan"),
    "anki": ("✓ Anki", N_("✗ Anki closed: no ＋ or ✓"), "… Anki"),
}
# même ligne du menu en mode hors ligne (dictionnaire intégré)
BUILTIN_LINK_LABEL = (N_("✓ Built-in dictionary"), N_("✗ No dictionary imported: see Settings"), "… Dictionary")
CURSOR_MARKER = CONFIG_DIR / "curseurs_masques"   # présent tant que le calque souris masque les curseurs
ANKI_RETRY_S = 30.0   # Anki injoignable : délai avant de lui reposer la question « déjà dans Anki ? »
# Relecture automatique (texte changé à l'écran) : on attend que le texte soit immobile (texte qui s'écrit
# lettre à lettre, fondu…), au plus SETTLE_MAX_S ; après MAX_EMPTY_REREADS relectures sans texte, le calque se ferme
SETTLE_STEP_S, SETTLE_MAX_S, MAX_EMPTY_REREADS = 0.25, 3.0, 3
# Mac, molette sur le mot : la souris doit être posée depuis ce temps sur le mot surligné (ou sa fiche) ; bouger
# puis défiler aussitôt, c'est sortir (le défilement va à la page et ferme le calque)
WHEEL_DWELL_S = 0.4


def setup_logging() -> None:
    from logging.handlers import RotatingFileHandler
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # 1 Mo, puis app.log.1 : le journal ne grossit plus sans fin (il garde des semaines d'usage)
    handlers: list[logging.Handler] = [RotatingFileHandler(LOG_DIR / "app.log", maxBytes=1_000_000, backupCount=1,
                                                           encoding="utf-8")]
    if sys.stderr:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def short_model(name: str) -> str:
    """« Basic (optional reversed card) » -> « Basic »."""
    import re
    return re.sub(r"\s*\([^)]*\)\s*$", "", name or "").strip() or name


def match_length(entries: list[dict]) -> int:
    return entry_length(entries[0]) if entries else 1


def entry_length(entry: dict) -> int:
    """Nombre de caractères du texte lu que couvre cette entrée (食べ物 : 3, 食べ(る) : 2…)."""
    return max(int(entry.get("maxOriginalTextLength") or 1), 1)


# lectures d'un kanji typique (2 on, 2 kun, 3 sens), pour mesurer la fiche dépliée avant de connaître les vraies
KANJI_PLACEHOLDER = {"onyomi": ["ショク", "ジキ"], "kunyomi": ["く.う", "た.べる"],
                     "definitions": ["eat", "food", "meal"]}


def apply_lookup(overlay: Overlay, hit: Hit, result, anki: Optional[AnkiResult] = None,
                 kanji: Optional[dict[str, dict]] = None, dictionaries: tuple[str, str] = ("", ""),
                 audio: bool = False) -> None:
    """Met à jour le calque avec un résultat Yomitan (liste d'entrées) ou une erreur.
    `kanji` : lectures des kanji du mot à afficher (section ouverte d'un clic sur un kanji) ;
    `dictionaries` : dictionnaires principal et de secours choisis dans les réglages ; `audio` : bouton ▶."""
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
                             audio_link=audio)
        # section des kanji repliée : la fiche dépliée (lectures factices, même nombre de lignes) sert à prévoir
        # la place qu'elle prendra après un clic sur un kanji
        term = ((result[0].get("headwords") or [{}])[0]).get("term", "")
        unfolded = card({c: KANJI_PLACEHOLDER for c in kanji_chars(term)}) if not kanji and kanji_chars(term) else None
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
    """Écran Qt contenant le point physique (x, y)."""
    for s in QGuiApplication.screens():
        g, dpr = s.geometry(), s.devicePixelRatio()
        if g.x() * dpr <= x < (g.x() + g.width()) * dpr and g.y() * dpr <= y < (g.y() + g.height()) * dpr:
            return s
    return QGuiApplication.primaryScreen()


def warm_up(engine) -> None:
    """Premier passage à vide : le premier OCR réel n'a plus à charger le modèle."""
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
    return app_icon()  # la lanterne d'Ukiyomi, comme le raccourci du bureau (assets/ukiyomi.ico)


# Mot fictif affiché une fois, caché, au démarrage : la première mise en page d'une fiche charge les polices
# japonaises (0,2 à 2 s) ; ainsi la première vraie fiche s'affiche aussitôt.
WARM_UP_ENTRY = {
    "headwords": [{"term": "読む", "reading": "よむ", "sources": [{"originalText": "読んだ"}]}],
    "definitions": [{"dictionary": "Jitendex", "entries": ["to read"]},
                    {"dictionary": "JMdict (French)", "entries": ["lire"]}],
    "inflectionRuleChainCandidates": [{"inflectionRules": [{"name": "past"}]}],
}


class Pool(ThreadPoolExecutor):
    """Fil de travail dont les erreurs imprévues vont au journal (le ThreadPoolExecutor les garde sinon dans des
    résultats que personne ne lit : elles disparaîtraient en silence)."""

    def submit(self, fn, /, *args, **kwargs):
        def run():
            try:
                return fn(*args, **kwargs)
            except Exception:
                log.exception("erreur imprévue (fil %s)", self._thread_name_prefix)
                raise
        return super().submit(run)


class Bridge(QObject):
    """Signaux reçus des fils de travail, traités dans le fil de l'interface."""
    hotkey = Signal(int)
    ocr_done = Signal(object, object)
    ocr_failed = Signal(str)
    lookup_done = Signal(int, object, object)
    screen_checked = Signal(object, bool)
    anki_done = Signal(object, object)
    anki_opened = Signal(object, int, str)   # fiche, cartes montrées dans Anki, erreur
    kanji_done = Signal(object, object)      # fiche, entrées KANJIDIC trouvées {kanji: entrée ou None}
    text_settled = Signal(object)            # relecture automatique : le nouveau texte est immobile
    links = Signal(bool, bool)               # Yomitan et Anki répondent-ils ? (vérifié toutes les 5 s)
    pointer = Signal()                       # souris sur le calque : le pointeur a bougé ou un bouton a été appuyé
    warning = Signal(str)                    # erreur d'un fil de travail à signaler (notification)
    notice = Signal(str)                     # information d'un fil de travail (notification)
    audio_ready = Signal(object, str, str)   # fiche, résultat (found, missing…), fichier MP3 à jouer (ou "")


class Shown:
    """Fiche actuellement affichée (pour l'ajout à Anki)."""

    def __init__(self, key, hit: Hit, text: str, entries: list[dict]) -> None:
        self.key, self.hit, self.text, self.entries = key, hit, text, entries
        self.all_entries = list(entries)                 # ordre de Yomitan ; entries[0] = découpe affichée
        self.anki: Optional[AnkiResult] = None
        self.kanji_open = False                          # section des lectures des kanji dépliée
        self.kanji: Optional[dict[str, dict]] = None     # lectures chargées (None : pas encore)

    @property
    def word(self) -> tuple[str, str]:
        hw = (self.entries[0].get("headwords") or [{}])[0]
        return hw.get("term", ""), hw.get("reading", "")


class App:
    layer: Optional[MouseLayer] = None    # souris sur le calque (Windows seulement)
    scroll_watch = None                   # défiler ferme le calque (Mac seulement, voir __init__)
    _scroll_closing = False               # calque fermé par un défilement : le curseur reste où il est
    _reading = False
    _card_press: Optional[str] = None
    _card_last_down = (0.0, 0, 0)
    _anki_down_until = 0.0                # Anki injoignable : pas de vérification « déjà dans Anki » avant cette heure

    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.qapp = QApplication.instance() or QApplication(sys.argv)
        self.qapp.setQuitOnLastWindowClosed(False)
        install_qt_translation(self.qapp)    # boutons standard de Qt (OK, Annuler, Fermer…) dans la même langue
        self.qapp.focusChanged.connect(self._on_focus_changed)   # champ de raccourci des réglages (voir là)
        self.icon = tray_icon()
        self.qapp.setWindowIcon(self.icon)   # la lanterne aussi sur les fenêtres (réglages, avertissements…)
        self.toaster = Toaster()             # notifications au nom d'Ukiyomi (sinon : bulles « Python »)
        # Mac : faire défiler la page (trackpad, molette) ferme le calque ; Windows : None (le calque souris retient
        # la molette)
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
        # Anki (AnkiConnect) dans son propre fil : Anki fermé, chaque appel attend ~2 s (refus de connexion
        # sous Windows) ; la recherche du mot survolé ne doit jamais attendre derrière
        self.anki_pool = Pool(1, "anki")
        self.audio_pool = Pool(1, "audio")   # bouton ▶ : téléchargement de la prononciation
        self.engine = None
        # source des mots : Yomitan (navigateur) ou dictionnaire intégré, selon les réglages (voir _apply_source)
        self.yomitan = make_source(settings, timeout=2.0)
        self.adder = AnkiAdder(make_source(settings, timeout=15.0), format_name=settings.anki_format,
                                deck=settings.anki_deck, known_query=settings.anki_known_query)
        self.adder.dictionaries = self._dictionaries()
        self.adder.audio = settings.anki_audio
        self.adder.notice = self.bridge.notice.emit   # Anki pose une question pendant un ajout…
        self.seen_dictionaries: list[str] = []   # dictionnaires vus dans les résultats (liste des réglages)
        self.overlay = Overlay(settings.exclude_from_capture)
        self.overlay.popup.set_style(settings.card_scale / 100, settings.card_theme)
        self.overlay.popup.link_clicked.connect(self._on_card_link)
        QTimer.singleShot(0, self._warm_up_card)   # polices japonaises chargées dès le démarrage
        self.shown: Optional[Shown] = None
        self.anki_known: dict[tuple[str, str], AnkiResult] = {}  # mots déjà vérifiés dans Anki
        self.kanji_cache: dict[str, Optional[dict]] = {}          # kanji -> entrée KANJIDIC (None : inconnu)
        self._anki_registered = False
        self._adjust_registered = False   # Maj+Q / Maj+D : actifs seulement quand une fiche est affichée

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
        self.sel: Optional[Selection] = None   # sélection au survol en cours (touche de sélection maintenue)
        self._sel_press: Optional[str] = "stale"  # appui en cours : « fresh » (utilisable) ou « stale » (ignoré)
        self._sel_drawn = None
        self._reading = False       # lecture lancée (Alt+S) et pas annulée entre-temps (Échap pendant l'OCR)
        self._card_press: Optional[str] = None     # souris sur le calque : texte de la fiche sélectionné avant l'appui
        self._card_last_down = (0.0, 0, 0)        # heure et position du dernier appui sur la fiche (double clic)

        self.poll = QTimer(interval=30, timeout=self._poll)
        self.watch = QTimer(interval=700, timeout=self._watch_screen)
        self.links: dict[str, Optional[bool]] = {"yomitan": None, "anki": None}   # None : pas encore vérifié
        self.tray = self._make_tray()
        self.hotkeys = HotkeyThread(self.bridge.hotkey.emit)
        self.hotkeys.start()
        self.layer = None                    # calque souris : seulement là où le système en a un
        if MouseLayer is not None:
            if MouseLayer.recover(CURSOR_MARKER):
                log.info("curseurs de Windows remis (restés masqués après un arrêt brutal)")
            self.layer = MouseLayer(self.bridge.pointer.emit, CURSOR_MARKER)
            self.layer.start()
            self.beat_timer = QTimer(interval=500, timeout=self.layer.beat)  # signe de vie pour le calque souris
        self.ocr_pool.submit(self._start_engine)   # charge OneOCR en arrière-plan dès le démarrage
        self.lookup_pool.submit(default_index)     # et les listes JLPT
        self.anki_pool.submit(self._refresh_known, True)  # et les mots déjà présents dans Anki
        # toutes les 10 min : seulement les notes nouvelles (Anki ne relit plus toute la collection à chaque fois)
        self.known_timer = QTimer(interval=10 * 60 * 1000,
                                  timeout=lambda: self.anki_pool.submit(self._refresh_known, True, True))
        self.known_timer.start()
        self.links_pool = Pool(1, "connexions")   # Yomitan / Anki ouverts ? (≤ 0,15 s chacun)
        self._links_busy = False
        self.links_timer = QTimer(interval=5000, timeout=self._check_links)
        self.links_timer.start()
        self._check_links()

    # ------------------------------------------------------------ démarrage / arrêt
    def start(self) -> int:
        failed = self._register_hotkeys()
        if failed:
            self.notify(tr("Shortcut(s) already taken by another program: {keys}. "
                           "Change them in Settings (lantern icon).").format(keys=", ".join(failed)), error=True)
        elif self.s.startup_notice:   # démarrage silencieux au choix (réglages) ; les erreurs, elles, s'affichent
            how = (tr("{key} + hover").format(key=key_label(self.s.lookup_key)) if self.lookup_vk
                   else tr("hover"))
            self.notify(tr("Ready. {read}: read ({mode}). {how}: look up. {close}: close.").format(
                read=key_label(self.s.hotkey), mode=tr(CAPTURE_MODES[self.s.capture_mode]).lower(), how=how,
                close=self._close_label()))
        log.info("démarré (raccourcis %s / %s, zone : %s)", self.s.hotkey, self.s.region_hotkey,
                 self.s.capture_mode)
        from .native import screen_readable
        if not screen_readable():
            # Mac sans l'autorisation « Enregistrement de l'écran » : la capture ne contiendrait aucun texte.
            # La fenêtre de vérification le dit et propose de l'accorder (une notification peut rester cachée).
            log.warning("accès à l'écran refusé par macOS : vérification ouverte")
            QTimer.singleShot(1500, self.open_setup)
        elif not self.s.setup_shown:
            QTimer.singleShot(1500, self._first_run_check)
        rc = self.qapp.exec()
        self.shutdown()
        return rc

    def _register_hotkeys(self) -> list[str]:
        """Enregistre les raccourcis globaux ; renvoie ceux qu'un autre programme occupe déjà."""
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
        # erreurs gardées dans le centre de notifications ; messages ordinaires retirés après 2 min
        if toaster is not None and toaster.show(text, error, expire_s=None if error else 120.0):
            return
        if error:
            self.tray.showMessage("Ukiyomi", text, QSystemTrayIcon.MessageIcon.Warning, 5000)
        else:   # la lanterne (en couleur) dans la notification, plutôt que le « i » de Windows
            self.tray.showMessage("Ukiyomi", text, getattr(self, "icon", None) or self.tray.icon(), 5000)

    def _warm_up_card(self) -> None:
        """Met en page une fiche fictive, sans l'afficher : la première vraie fiche n'attend plus le
        chargement des polices japonaises."""
        if self.overlay.has_popup:
            return
        t = time.perf_counter()
        self.overlay.popup.set_card(card_html([WARM_UP_ENTRY], anki_button_shown=True, anki_status="present",
                                              anki_message="Ukiyomi", anki_open_shown=True, kanji_links=True,
                                              alt_links=True))
        self.overlay.popup.set_card(None)
        log.info("fiche préparée (polices chargées) : %.0f ms", (time.perf_counter() - t) * 1000)

    def _make_tray(self) -> QSystemTrayIcon:
        if IS_MAC:   # barre des menus : silhouette de la lanterne, aux couleurs de la barre (clair / sombre)
            from .icon import menu_bar_icon
            tray = QSystemTrayIcon(menu_bar_icon())
        else:
            tray = QSystemTrayIcon(self.icon)
        menu = QMenu()
        self._act_read = menu.addAction("")
        self._act_read.triggered.connect(lambda: QTimer.singleShot(250, self.read_screen))  # menu refermé d'abord
        self._act_region = menu.addAction("")
        self._act_region.triggered.connect(lambda: QTimer.singleShot(250, self.pick_region))
        self._mode_actions = {key: [] for key in CAPTURE_MODES}
        self._layer_actions: list = []
        self._return_actions = {key: [] for key in CURSOR_RETURNS}
        if IS_MAC:
            # Mac : un clic sur l'icône de la barre des menus ouvre son seul menu, qui reprend donc le menu rapide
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
        """Menu du clic gauche sur l'icône : les réglages qu'on change souvent, rien d'autre."""
        menu = QMenu()
        menu.setToolTipsVisible(True)
        self._add_link_actions(menu)
        menu.addSeparator()
        self._add_lookup_actions(menu)
        menu.addSeparator()
        if MouseLayer is not None:   # sans calque souris (Mac) : ni l'option, ni le retour du curseur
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
        """État de Yomitan et d'Anki (simple état, rien à cliquer)."""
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
        """Mac : le menu de l'icône s'ouvre ; états à jour, connexions revérifiées."""
        self._refresh_menu()
        self._check_links()

    @staticmethod
    def _menu_title(menu: QMenu, text: str) -> None:
        """Titre de section (en gras, non cliquable) dans le menu rapide."""
        act = menu.addAction(text)
        act.setEnabled(False)
        font = act.font()
        font.setBold(True)
        act.setFont(font)

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:   # clic gauche : menu rapide
            self._refresh_menu()
            self._quick.popup(QCursor.pos())
            self._check_links()   # état revérifié : le menu se met à jour s'il a changé

    def set_lookup_key(self, key: str) -> None:
        """Touche à maintenir pour chercher (menu rapide). Raccourcir / rallonger le mot la suivent, comme
        dans les réglages (Maj+Q devient Ctrl+Q), sauf s'ils tombaient sur un autre raccourci."""
        old = self.s.lookup_key
        if key == old or (key != "none" and key == self.s.select_key):
            self._refresh_menu()
            return
        shorter = follow_lookup_key(self.s.shorter_hotkey, old, key)
        longer = follow_lookup_key(self.s.longer_hotkey, old, key)
        taken = {self.s.hotkey, self.s.region_hotkey, self.s.anki_hotkey, self.s.close_key}
        if shorter != longer and not {shorter, longer} & taken:
            self._set_adjust_keys(False)   # repris avec les nouvelles touches à la prochaine fiche
            self.s.shorter_hotkey, self.s.longer_hotkey = shorter, longer
        self.s.lookup_key = key
        self.lookup_vk = None if key == "none" else VK[key]
        self.s.save()
        self._refresh_menu()
        log.info("touche pour chercher : %s (raccourcir / rallonger : %s / %s)", key, self.s.shorter_hotkey,
                 self.s.longer_hotkey)

    def set_mouse_layer(self, on: bool) -> None:
        self.s.mouse_layer = bool(on)
        self.s.save()
        self._refresh_menu()
        if on:
            self._ask_layer_permission()

    _layer_denied_told = False

    def _ask_layer_permission(self) -> None:
        """Option allumée : Mac, autorisation Accessibilité demandée (une fois accordée, relancer Ukiyomi)."""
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
            used = key != "none" and key == self.s.select_key   # déjà prise pour copier du texte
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
        self.tray.setToolTip(tip)   # la lanterne, elle, reste toujours allumée

    def _check_links(self) -> None:
        """Vérifie en arrière-plan que Yomitan (navigateur) et Anki répondent."""
        if self._links_busy:
            return
        self._links_busy = True

        def task() -> None:
            try:
                self.bridge.links.emit(self.yomitan.listening(), self.adder.anki.listening())
            except Exception:  # noqa: BLE001 — jamais d'erreur pour une simple vérification
                self.bridge.links.emit(False, False)
        self.links_pool.submit(task)

    def _on_links(self, yomitan: bool, anki: bool) -> None:
        self._links_busy = False
        new = {"yomitan": yomitan, "anki": anki}
        if new != self.links:
            if self.links["yomitan"] is not None:
                log.info("connexions : Yomitan %s, Anki %s", "ok" if yomitan else "injoignable",
                         "ok" if anki else "fermé")
            self.links = new
            self._refresh_menu()

    def set_capture_mode(self, mode: str) -> None:
        self.s.capture_mode = mode
        self.s.save()
        self._refresh_menu()

    # ------------------------------------------------------------ zone fixe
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
        log.info("zone fixe : %s", rect)
        self.notify(tr("Fixed area saved ({w} × {h}). {key} will now read this area; change the mode from the "
                       "icon (Captured area).").format(w=rect[2], h=rect[3], key=key_label(self.s.hotkey)))
        QTimer.singleShot(200, self.read_screen)

    # ------------------------------------------------------------ réglages
    # Fenêtres de réglages et de vérification non modales : le reste d'Ukiyomi (Alt+S, la fiche) marche pendant
    # qu'elles sont ouvertes. Les raccourcis globaux ne sont suspendus que le temps de taper un nouveau raccourci.
    _settings_dlg = None
    _setup_dlg = None
    _hotkeys_paused = False

    def _first_run_check(self) -> None:
        """Premier lancement : la vérification de l'installation s'ouvre s'il manque une pièce indispensable."""
        from .setup_check import needs_setup
        self.s.setup_shown = True
        self.s.save()
        if needs_setup(self.yomitan):
            log.info("installation incomplète : vérification ouverte")
            self.open_setup()

    def copy_diagnostic(self) -> None:
        """Menu de l'icône : rapport d'installation (en anglais, sans le texte lu) copié, à coller dans un
        signalement de bug."""
        from .diagnose import report
        self._set_clipboard(report())
        self.notify(tr("Diagnostic copied: paste it into your bug report (it contains no text you read)."))

    @staticmethod
    def _bring_front(dlg) -> None:
        from .native import bring_to_front
        dlg.show()
        bring_to_front()   # Mac : la fenêtre prend le clavier (relever une fenêtre n'active plus Ukiyomi)
        dlg.raise_()
        dlg.activateWindow()

    def open_setup(self) -> None:
        if self._setup_dlg is not None:   # déjà ouverte : ramenée devant
            self._bring_front(self._setup_dlg)
            return
        from .setup_check import SetupDialog, rows
        self.close_overlay()
        dlg = SetupDialog(lambda: rows(self.yomitan, self.adder, self.s, self.open_settings,
                                       import_dictionaries=self._import_from_setup))
        dlg.finished.connect(lambda _result: self._on_setup_closed(dlg))
        self._setup_dlg = dlg
        self._bring_front(dlg)

    def _import_from_setup(self) -> Optional[str]:
        """Bouton « Importer des dictionnaires… » de la vérification (mode hors ligne)."""
        from .dictionary_ui import import_dialog
        report = import_dialog(self.yomitan, self._setup_dlg)
        if report is not None:
            self._apply_source()
        return report

    def _on_setup_closed(self, dlg) -> None:
        self._setup_dlg = None
        dlg.deleteLater()
        self._check_links()

    def _settings_lists(self) -> tuple[list[str], list[str], list[str]]:
        """Modèles de carte de Yomitan, paquets Anki et dictionnaires proposés dans les réglages. Navigateur ou
        Anki fermé : on le voit tout de suite, au lieu d'attendre ~2 s que Windows abandonne."""
        yomitan_up, formats, decks = self.yomitan.listening(), [], []
        if yomitan_up:
            try:
                formats = [f.get("name", "") for f in self.adder.formats(refresh=True)]
            except Exception:  # noqa: BLE001 — Yomitan injoignable : liste vide
                pass
        if self.adder.anki.listening():
            try:
                decks = [d for d in (self.adder.anki.invoke("deckNames") or []) if d != "Default"]
            except Exception:  # noqa: BLE001 — Anki fermé : liste vide
                pass
        return formats, decks, self._known_dictionaries(yomitan_up)

    def open_settings(self) -> None:
        if self._settings_dlg is not None:   # déjà ouverte (Réglages… cliqué deux fois) : ramenée devant
            self._bring_front(self._settings_dlg)
            return
        from .settings_ui import SettingsDialog
        self.close_overlay()
        dlg = SettingsDialog(self.s, autostart_enabled(), *self._settings_lists())
        dlg.finished.connect(lambda result: self._on_settings_closed(dlg, result))
        self._settings_dlg = dlg
        self._bring_front(dlg)

    def _on_focus_changed(self, _old, now) -> None:
        """Réglages ouverts : les raccourcis globaux (Alt+S…) ne sont suspendus que pendant qu'un champ de
        raccourci a le focus, pour qu'on puisse y taper la combinaison (Windows l'intercepterait sinon)."""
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
        if getattr(dlg, "dictionaries_changed", False):   # import, retrait… : faits tout de suite, même sans « OK »
            self._apply_source()
        if result != SettingsDialog.DialogCode.Accepted:
            return
        edited, autostart = dlg.result_settings()
        self.close_overlay()
        old = Settings(**vars(self.s))
        new = Settings(**vars(self.s))   # réglages actuels (zone fixe choisie entre-temps…) + ceux de la fenêtre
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
        self.overlay.popup.set_style(new.card_scale / 100, new.card_theme)
        if new.anki_known_query != old.anki_known_query:
            self.adder.known.query = new.anki_known_query
            self.anki_pool.submit(self._refresh_known, True)
        try:
            if not getattr(self, "dev", False):   # essai depuis les sources : l'Ukiyomi installé garde son entrée
                set_autostart(autostart)
        except OSError as e:
            text = (tr("Opening at login not changed: {error}") if IS_MAC
                    else tr("Start with Windows not changed: {error}"))
            self.notify(text.format(error=e), error=True)
        if (new.mouse_layer and not old.mouse_layer) or (new.wheel_adjust and not old.wheel_adjust):
            self._ask_layer_permission()   # Mac : ces deux options passent par l'autorisation Accessibilité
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
        log.info("réglages enregistrés : %s", vars(self.s))

    # ------------------------------------------------------------ lecture de l'écran
    def _start_engine(self) -> None:
        """Au démarrage : moteur OCR chargé d'avance ; s'il manque (Outil Capture absent…), on le dit tout de suite
        plutôt qu'au premier Alt+S."""
        try:
            self._ensure_engine()
        except Exception as e:  # noqa: BLE001
            log.exception("moteur OCR")
            self.bridge.warning.emit(tr("Text recognition is not available: {error}").format(error=e))

    def _ensure_engine(self):
        if self.engine is None:
            t = time.perf_counter()
            engine, fallback = open_engine(self.s.engine)
            if fallback:   # Windows : pas d'Outil Capture ; Mac : pas de Texte en direct (moteur moins bon)
                log.warning("meilleur moteur OCR indisponible (%s) : %s à la place", fallback, engine.name)
                from .native import ocr_fallback_note
                self.bridge.warning.emit(ocr_fallback_note())
            try:
                warm_up(engine)
                mss_monitor_at(0, 0)   # et la capture d'écran (premier appel : ~35 ms de chargement)
            except Exception:  # noqa: BLE001 — l'échauffement est facultatif
                log.exception("échauffement OCR")
            self.engine = engine
            log.info("moteur OCR prêt : %s (%.0f ms, échauffement compris)", engine.name,
                     (time.perf_counter() - t) * 1000)
        return self.engine

    def _on_hotkey(self, hid: int) -> None:
        log.info("raccourci reçu : %s", {HK_READ: "lire", HK_CLOSE: "fermer", HK_REGION: "zone", HK_ANKI: "anki",
                                          HK_SHORTER: "mot plus court", HK_LONGER: "mot plus long"}.get(hid, hid))
        self._cancel_selection()  # Alt+A, Alt+S… : Alt servait au raccourci, pas à sélectionner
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

    _auto_read = False      # lecture en cours lancée par la relecture automatique (pas par Alt+S)
    _empty_reads = 0        # lectures de suite sans texte trouvé

    def read_screen(self, rect: Optional[tuple[int, int, int, int]] = None, auto: bool = False) -> None:
        """Lit l'écran (Alt+S) ; `rect` et `auto` : relecture automatique de la même zone, sans message."""
        if self.busy:
            return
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
        _, mon = mss_monitor_at(rect[0] + rect[2] // 2, rect[1] + rect[3] // 2)  # écran de la zone lue
        self.cap_rect = rect
        screen = qt_screen_at_physical(mon["left"] + 1, mon["top"] + 1)
        self.overlay.cover(screen.geometry(), screen.devicePixelRatio(), (mon["left"], mon["top"]))
        if not auto:
            self.overlay.show_banner(tr("Reading the screen…"))
        self.overlay.show()
        if self._scroll_closes():
            self.scroll_watch.start()   # défiler pendant ou après la lecture ferme le calque
        self._watch_wheel(True)
        # dès Alt+S, la souris passe sur le calque : bouger pendant la lecture ne change rien à l'écran lu
        self._engage_layer((x, y), (mon["left"], mon["top"], mon["width"], mon["height"]))
        if not self._esc_registered:  # Échap annule aussi une lecture en cours
            self._esc_registered = self.hotkeys.register(HK_CLOSE, self.s.close_key)
        if not self.overlay.excluded:  # le calque apparaîtrait dans la capture : on le retire d'abord
            self.overlay.hide()
            QTimer.singleShot(80, lambda: self.ocr_pool.submit(self._ocr_task, rect))
        else:
            self.ocr_pool.submit(self._ocr_task, rect)

    def _ocr_task(self, rect) -> None:
        try:
            engine = self._ensure_engine()
            cap = capture_screen(region=rect)
            page = ocr_image(cap.image, engine, (cap.left, cap.top))
            log.info("OCR (%s, %dx%d) : %d blocs, %d furigana, %.0f ms", self.s.capture_mode, rect[2], rect[3],
                     len(page.blocks), len(page.furigana), page.ocr_ms)
            self.bridge.ocr_done.emit(page, cap)
        except Exception as e:  # noqa: BLE001
            log.exception("échec de l'OCR")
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
        if not self._reading:  # Échap pendant la lecture : rien à afficher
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
            log.info("relecture automatique : plus de texte, calque retiré")
            self.close_overlay()
            return
        if auto:
            self.overlay.show_banner(None)   # relecture automatique : pas de message à chaque réplique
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
                log.warning("raccourci Anki %s indisponible", self.s.anki_hotkey)
        self._mouse_was_down = True
        self.sel, self._sel_press = None, "stale"  # Alt encore enfoncé après Alt+S : pas une sélection
        self.poll.start()
        self.detector = None
        reread = self.s.text_change == "reread"
        if self.s.text_change != "nothing" and self.overlay.excluded and (page.blocks or reread):
            if page.blocks:   # on surveille le texte lu
                regions = []
                for b in page.blocks:
                    l, t, r, bt = b.box().bounds()
                    regions.append((l - cap.left, t - cap.top, r - cap.left, bt - cap.top))
                self.detector = ChangeDetector(cap.image, regions)
            else:             # relecture automatique sans texte : toute la zone, pour voir arriver le texte
                self.detector = ChangeDetector(cap.image, grid(cap.image.size), area_fraction=0.05)
            self.watch.setInterval(400 if reread else 700)
            self.watch.start()

    def _close_label(self) -> str:
        """Comment fermer le calque, pour les messages : « Échap », ou « Échap ou défilement » sur Mac."""
        key = key_label(self.s.close_key)
        scroll = self._scroll_closes()
        if scroll and self._layer_on():   # souris sur le calque : son option sur la molette décide
            scroll = self.s.layer_wheel_passes
        return tr("{key} or scroll").format(key=key) if scroll else key

    def _scroll_closes(self) -> bool:
        """Mac, réglage « Faire défiler la page ferme le calque ». Avec la souris sur le calque, c'est son option
        « La molette hors du mot va au jeu » qui décide, comme sous Windows : défiler hors du mot va alors au jeu
        sous le pointeur d'Ukiyomi, ou ne fait rien. Le guet du défilement reste en marche : il sert si macOS
        refuse le calque (pas d'Accessibilité) ou le met en pause."""
        return self.scroll_watch is not None and self.s.scroll_closes

    def _on_scrolled(self) -> None:
        """La page défile (trackpad, molette) : le texte lu n'est plus à sa place, le calque se ferme."""
        if self.overlay.isVisible():
            log.info("défilement : calque retiré")
            self._scroll_closing = True
            QTimer.singleShot(0, self.close_overlay)   # après l'évènement en cours (le guet s'arrête dedans)

    def close_overlay(self) -> None:
        self.active = False
        self._reading = False
        self._release_layer()  # le vrai curseur réapparaît là où il était figé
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
        """Source du dictionnaire changée (ou dictionnaires importés) : nouvelle source, résultats oubliés."""
        self.yomitan = make_source(self.s, timeout=2.0)
        self.adder.yomitan = make_source(self.s, timeout=15.0)
        self.adder.forget_formats()
        self.cache.clear()
        self.kanji_cache.clear()
        self.seen_dictionaries.clear()
        self._yomitan_down_until = 0.0
        self.links["yomitan"] = None
        log.info("source du dictionnaire : %s", self.s.dictionary_source)
        self._check_links()

    def _dictionaries(self) -> tuple[str, str]:
        return self.s.main_dictionary, self.s.backup_dictionary

    def _known_dictionaries(self, ask_yomitan: bool = True) -> list[str]:
        """Dictionnaires de Yomitan pour la liste des réglages : ceux vus en cherchant des mots, plus ceux
        que renvoient quelques mots courants (l'API de Yomitan ne donne pas la liste directement). Dictionnaire
        intégré : ceux qui sont importés."""
        try:
            imported = term_dictionary_names(self.yomitan)
        except Exception:  # noqa: BLE001 — base illisible : liste vide
            imported = []
        if imported is not None:
            return imported
        names = list(self.seen_dictionaries)
        for word in ("日本", "食べる", "見る", "人", "する") if ask_yomitan else ():
            try:
                found = dictionary_names(self.yomitan.term_entries(word))
            except Exception:  # noqa: BLE001 — Yomitan injoignable : ceux déjà vus suffiront
                break
            names += [n for n in found if n not in names]
        return names

    # ------------------------------------------------------------ souris sur le calque
    def _layer_on(self) -> bool:
        return self.layer is not None and self.layer.active

    def _pointer_pos(self) -> tuple[int, int]:
        """Position de la souris ; celle du pointeur d'Ukiyomi quand la souris est sur le calque."""
        return self.layer.pos if self._layer_on() else cursor_pos()

    def _engage_layer(self, start: tuple[int, int], bounds: tuple[int, int, int, int]) -> None:
        """Retient la souris : le vrai curseur reste figé (et masqué), le pointeur d'Ukiyomi prend le relais."""
        if self.layer is None or not self.s.mouse_layer or self._selftest:
            return
        self._set_wheel_capture(False)   # le calque retient déjà la molette
        # Windows et Mac : un clic ou la molette hors de la fiche sort du calque ; sur Mac, c'est cette option qui
        # décide de la molette sur le calque, pas « Faire défiler la page ferme le calque » (voir _scroll_closes)
        if hasattr(self.layer, "take_left"):
            self.layer.pass_clicks = self.s.close_on_click and self.s.layer_click_passes
            self.layer.pass_wheel = self.s.layer_wheel_passes
            self.layer.set_keep([])
            self.layer.wheel_zone = False
        if self.layer.active:   # relecture : même pointeur, sur l'écran lu cette fois
            self.layer.set_bounds(bounds)
        elif self.layer.engage(start, bounds):
            self.beat_timer.start()
            log.info("souris sur le calque")
        else:
            log.warning("souris sur le calque indisponible : le système a refusé le crochet souris")
            if getattr(self.layer, "denied", False) and not self._layer_denied_told:   # Mac : pas d'Accessibilité
                self._layer_denied_told = True
                self.notify(self.layer.permission_text(), error=True)
            return
        self._draw_pointer(*self.layer.pos)

    def _draw_pointer(self, x: int, y: int) -> None:
        """Pointeur d'Ukiyomi dessiné sur le calque, seulement s'il le faut. Mac : le vrai curseur sert de pointeur
        quand macOS le laisse bouger (Ukiyomi n'est pas l'app au premier plan) ; avant le premier mouvement, il est
        encore là où est la souris : rien à dessiner, pour n'en voir qu'un."""
        if getattr(self.layer, "pointer_needed", True):
            self.overlay.show_pointer(x, y)
        else:
            self.overlay.hide_pointer()

    def _release_layer(self) -> None:
        self._card_press = None
        if self.layer is None:
            return
        if self.layer.state.engaged:
            # le vrai curseur réapparaît à sa place d'avant, ou là où était le pointeur d'Ukiyomi (réglage) ; fermé
            # par un défilement, il reste où il est : la page défile sous lui, il ne doit pas sauter ailleurs
            stay = self.s.cursor_return == "pointer" or self._scroll_closing
            warp = self.layer.pos if self.layer.active and stay else None
            self.layer.release(warp)
        self.beat_timer.stop()
        self.overlay.hide_pointer()

    def _on_pointer(self) -> None:
        """Le pointeur d'Ukiyomi a bougé ou un bouton a été appuyé (signal du fil du crochet souris)."""
        layer = self.layer
        layer.ack()
        if getattr(layer, "take_left", None) is not None and layer.take_left():
            # clic hors de la fiche ou molette hors du mot : il est allé au logiciel dessous, le calque se retire
            log.info("souris sortie du calque : clic ou molette transmis")
            self.close_overlay()
            return
        if layer.active:
            x, y = layer.pos
            self._draw_pointer(x, y)
            if self._card_press is not None:   # sélection en cours sur la fiche
                self.overlay.popup.send_mouse("move", self.overlay.global_point(x, y))
        elif not layer.wheel_only:
            return
        for kind, button, bx, by in layer.take_events():
            if not (layer.active or layer.wheel_only):
                break
            self._on_layer_button(kind, button, bx, by)

    def _on_layer_button(self, kind: str, button, x: int, y: int) -> None:
        """Clic retenu par le calque : il va à la fiche s'il tombe dessus ; ailleurs, il ferme le calque (Windows :
        il n'est même pas retenu, il va au logiciel dessous, voir PointerState.pass_clicks). Molette (`button` : crans, +120 vers le haut) : rallonge ou
        raccourcit le mot de la fiche."""
        if not self.active:
            return   # lecture en cours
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
                self.close_overlay()
        elif kind == "up" and button == "left" and self._card_press is not None:
            before, self._card_press = self._card_press, None
            popup.send_mouse("release", gpos)   # un lien (＋, ↗, kanji…) réagit ici
            text = popup.selected_text().strip() if self.active and self.overlay.has_popup else ""
            if text and text != before:   # texte sélectionné sur la fiche : copié, comme avec Alt à l'écran
                self._set_clipboard(text)
                log.info("texte de la fiche copié : %d caractères", len(text))
                self.overlay.show_banner(tr("Copied: {text}").format(text=preview(text)), 1800)

    # ------------------------------------------------------------ survol
    def _poll(self) -> None:
        if not self.active or self.page is None or self._selftest:
            return
        x, y = self._pointer_pos()
        self._sync_wheel_hold(x, y)
        self._sync_click_keep()
        # sur la fiche (ou en train d'y sélectionner) : on sélectionne, copie ou clique « ＋ »
        on_card = self._card_press is not None or self.overlay.on_popup(x, y)
        if self.s.close_on_click and not self._layer_on():  # souris sur le calque : clics venus du crochet
            down = key_down(VK["lbutton"]) or key_down(VK["rbutton"])
            if down and not self._mouse_was_down and not on_card:
                self.close_overlay()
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
                self._hover_key = None   # délai de survol : il repart de zéro au retour sur le texte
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
        """Simple survol avec délai (réglage) : vrai tant que la souris n'est pas restée assez longtemps sur ce
        caractère ; la fiche ne clignote plus quand la souris traverse le texte."""
        delay = self.s.hover_delay_ms if self.lookup_vk is None else 0
        if delay <= 0:
            return False
        now = time.monotonic()
        if key != self._hover_key:
            self._hover_key, self._hover_since = key, now
        return (now - self._hover_since) * 1000 < delay

    # ------------------------------------------------------------ sélection au survol (copier le texte)
    def _poll_selection(self, x: int, y: int, on_card: bool) -> bool:
        """Touche de sélection maintenue : la sélection va du caractère de départ à celui sous la souris ;
        au relâchement, le texte est copié. Vrai tant qu'elle est visible (pas de fiche pendant ce temps)."""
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
            return False  # appui commencé avant le calque (Alt+S) ou sélection annulée : ignoré jusqu'au relâchement
        if other_key_down():  # Alt+Tab, Alt+A… : ce n'était pas une sélection
            self._cancel_selection()
            return False
        pos = pos_of(self.page, self.page.hit(x, y))
        if self.sel is None:
            if pos is not None and not on_card:
                self.sel = Selection(self.page, pos, pos)
            return False
        if self.sel.move(pos):
            mask_menu_key()  # relâcher Alt n'ouvrira pas la barre de menus du logiciel en dessous
        if not self.sel.active:
            return False
        if self._sel_drawn != self.sel.bounds or not self.overlay.selecting:
            self._sel_drawn = self.sel.bounds
            self.overlay.show_selection(self.sel.chars(), self.sel.vertical)
        return True

    def _cancel_selection(self) -> None:
        sel, self.sel = self.sel, None
        if self._sel_press is not None:
            self._sel_press = "stale"  # le reste de cet appui est ignoré
        self._sel_drawn = None
        if sel is not None and sel.active and self.active:
            if self.shown is not None:
                self._render(self.shown)  # la fiche d'avant revient (Alt+A l'utilise)
            else:
                self._clear_hover()

    def _finish_selection(self, sel: Selection) -> None:
        self._sel_drawn = None
        text = sel.text()
        self._clear_hover()
        if not text:
            return
        self._set_clipboard(text)
        log.info("texte copié : %d caractères", len(text))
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
        """Affiche la fiche et, si besoin, vérifie en arrière-plan si le mot est déjà dans Anki."""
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

    # ------------------------------------------------------------ autre découpe du texte survolé
    _wheel_capturing = False

    def _set_wheel_capture(self, on: bool) -> None:
        """Sans calque souris : la molette n'est retenue (pour la longueur du mot) que pendant qu'une fiche est
        affichée ; le reste du temps elle fait défiler la page normalement."""
        if self.layer is None or on == self._wheel_capturing:
            return
        self._wheel_capturing = on
        self.layer.capture_wheel(on)
        if on:
            self.beat_timer.start()
        elif not self._layer_on():
            self.beat_timer.stop()

    def _set_adjust_keys(self, on: bool) -> None:
        """Maj+Q / Maj+D ne sont pris à Windows que pendant qu'une fiche est affichée (la molette aussi, sans
        calque souris). Mac : sur un mot surligné, la molette change sa longueur au lieu de fermer le calque."""
        # Windows : molette retenue tant qu'une fiche est affichée. Mac : voir _watch_wheel et _sync_wheel_hold.
        self._set_wheel_capture(on and self.s.wheel_adjust and not self._layer_on() and self.scroll_watch is None)
        if on and not self._adjust_registered:
            for hid, spec in ((HK_SHORTER, self.s.shorter_hotkey), (HK_LONGER, self.s.longer_hotkey)):
                if spec and not self.hotkeys.register(hid, spec):   # vide : raccourci désactivé (molette seule)
                    log.warning("raccourci %s indisponible", spec)
            self._adjust_registered = True
        elif not on and self._adjust_registered:
            self.hotkeys.unregister(HK_SHORTER)
            self.hotkeys.unregister(HK_LONGER)
            self._adjust_registered = False

    def _pointer_on_word(self, x: int, y: int) -> bool:
        """La souris est-elle sur le mot surligné de la fiche affichée (pas sur un mot encore en attente) ?"""
        if self.shown is None:
            return False
        chars = self.overlay.span or ([self.overlay.hover] if self.overlay.hover else [])
        return any(c.area.contains(x, y, min(c.area.w, c.area.h) * 0.15) for c in chars)

    _zone = (None, 0.0)   # fiche dont la souris est sur le mot (ou la fiche), et depuis quand

    def _sync_click_keep(self) -> None:
        """Windows, souris sur le calque : la fiche est la zone où les clics restent à Ukiyomi ; ailleurs, un clic
        retire le calque et va au logiciel dessous."""
        if not self._layer_on() or not hasattr(self.layer, "set_keep"):
            return
        zone = self.overlay.popup_zone()
        self.layer.set_keep([zone] if zone else [])

    def _sync_wheel_hold(self, x: int, y: int) -> None:
        """Option « molette sur le mot » : dit au calque où la molette sert au mot, ailleurs elle retire le calque et
        va au logiciel dessous. Il faut la souris sur le mot surligné ou sur sa fiche ; sur Mac, posée depuis
        WHEEL_DWELL_S : un autre mot surligné en passant, ou un défilement juste après avoir bougé, c'est sortir.
        Mac : chaque geste est ensuite décidé à son début (native, mouse_layer._scroll_hold)."""
        if self.layer is None or not hasattr(self.layer, "wheel_zone"):
            return
        if self.scroll_watch is None and not self._layer_on():
            return   # Windows sans calque souris : la molette est retenue tant qu'une fiche est affichée
        dwell = WHEEL_DWELL_S if self.scroll_watch is not None else 0.0
        on = self.s.wheel_adjust and self.shown is not None and (
            self._pointer_on_word(x, y) or self.overlay.on_popup(x, y))
        now = time.monotonic()
        if not on:
            self._zone = (None, 0.0)
        elif self._zone[0] is not self.shown:      # autre mot : l'attente recommence
            self._zone = (self.shown, now)
        self.layer.wheel_zone = on and now - self._zone[1] >= dwell

    def _watch_wheel(self, on: bool) -> None:
        """Mac : pendant le calque, chaque défilement est vu (molette seule) et décidé à son début : pour le mot
        (zone de _sync_wheel_hold) ou pour la page."""
        watch = getattr(self.layer, "watch_wheel", None)
        if watch is None:
            return
        if on and self.s.wheel_adjust:
            if watch(True):
                self.beat_timer.start()   # signe de vie : sans lui, la molette est rendue (WATCHDOG_S)
        else:
            watch(False)
            self._zone = (None, 0.0)

    _wheel = 0   # crans de molette en cours (molettes fines : moins de 120 par évènement)

    def _on_wheel(self, delta: int) -> None:
        """Souris sur le calque, fiche affichée : molette vers le haut = mot plus long, vers le bas = plus court
        (食 → 食べる → 食べ物), sans lâcher la souris."""
        if self.shown is None or not self.s.wheel_adjust:   # réglage coupé : la molette ne fait rien
            self._wheel = 0
            return
        self._wheel += delta
        while abs(self._wheel) >= 120:
            step = 1 if self._wheel > 0 else -1
            self._wheel -= 120 * step
            self.adjust_match(step)

    def adjust_match(self, step: int) -> None:
        """Raccourcit (step < 0) ou rallonge (step > 0) le mot : passe à la découpe voisine trouvée par Yomitan
        (食べ物 → 食べ(る) → 食). On ne dépasse pas le mot le plus long, qui est celui choisi par défaut."""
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
        """Affiche une autre entrée (autre découpe ou autre mot) pour le même endroit du texte."""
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
        """Redessine la fiche affichée (état Anki, section des kanji)."""
        apply_lookup(self.overlay, shown.hit, shown.entries, shown.anki,
                     kanji=shown.kanji if shown.kanji_open else None, dictionaries=self._dictionaries(),
                     audio=self.s.card_audio)

    # ------------------------------------------------------------ lectures des kanji du mot
    def toggle_kanji(self) -> None:
        """Clic sur un kanji du mot : déplie ou replie les lectures de tous ses kanji."""
        shown = self.shown
        if shown is None or not self.active:
            return
        shown.kanji_open = not shown.kanji_open
        if shown.kanji_open and shown.kanji is None:
            shown.kanji = self._cached_kanji(shown)
            if shown.kanji is None:
                self._load_kanji(shown)
                return  # la section s'affichera à l'arrivée des lectures (quelques millisecondes)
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
                except Exception:  # noqa: BLE001 — Yomitan injoignable : on réessaiera au prochain clic
                    continue
                found[c] = entries[0] if entries else None
            self.bridge.kanji_done.emit(shown, found)
        self.lookup_pool.submit(task)

    def _on_kanji_done(self, shown: Shown, found: dict) -> None:
        self.kanji_cache.update(found)
        cached = self._cached_kanji(shown)
        # lectures partielles si Yomitan a décroché en route
        shown.kanji = cached if cached is not None else {c: e for c, e in found.items() if e}
        if self.shown is shown and self.active and shown.kanji_open:
            self._render(shown)

    def _probe_task(self, shown: Shown) -> None:
        if shown is not self.shown:  # la souris est déjà sur un autre mot
            return
        if time.monotonic() < self._anki_down_until:  # Anki fermé il y a peu : pas de nouvel essai à chaque mot
            return
        result = self.adder.probe(*AnkiAdder.word_of(shown.entries))
        if result.status == "error":  # Anki fermé, par exemple : on n'encombre pas la fiche
            self._anki_down_until = time.monotonic() + ANKI_RETRY_S
            result = AnkiResult("absent")
        self.bridge.anki_done.emit(shown, result)

    def _refresh_known(self, force: bool = True, partial: bool = False) -> None:
        """(Re)lit la collection Anki pour savoir quels mots y sont déjà (fil de travail) ; `partial` : seulement
        les notes apparues depuis la dernière lecture."""
        n = self.adder.refresh_known(force, partial)
        if n is not None:
            log.info("mots déjà présents dans Anki : %d écritures (%d notes)", n, self.adder.known.notes)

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
        """Bouton ▶ : prononciation du mot (JapanesePod101), téléchargée dans un fil puis jouée par le système."""
        shown = self.shown
        if shown is None or not self.active:
            return
        term, reading, _ = AnkiAdder.word_of(shown.entries)

        def task() -> None:
            from .audio import audio_file, word_audio
            try:
                status, data = word_audio(term, reading)
                path = str(audio_file(term, reading, data)) if data else ""
            except Exception as e:  # noqa: BLE001 — dossier temporaire inaccessible…
                log.warning("audio du mot : %s", e)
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
        log.info("audio du mot %s : %s", shown.word[0], status)
        if self.active and self.shown is shown:
            self.overlay.show_banner(text, 3000)

    def open_in_anki(self) -> None:
        """Bouton ↗ : montre dans le navigateur d'Anki la ou les notes qui contiennent déjà le mot."""
        shown = self.shown
        if shown is None or not self.active or not (shown.anki and shown.anki.note_ids):
            return
        note_ids = list(shown.anki.note_ids)
        allow_foreground()  # la fiche vient d'être cliquée : elle peut laisser Anki passer devant

        def task() -> None:
            try:
                self.bridge.anki_opened.emit(shown, self.adder.open_in_anki(note_ids), "")
            except Exception as e:  # noqa: BLE001 — Anki fermé…
                self.bridge.anki_opened.emit(shown, 0, str(e))
        self.anki_pool.submit(task)

    def _on_anki_opened(self, shown: Shown, cards: int, error: str) -> None:
        if error:
            log.warning("ouverture dans Anki : %s", error)
            if self.active:
                self.overlay.show_banner(error, 5000)
            return
        if not cards:  # note supprimée depuis : on relit la collection puis on revérifie le mot
            log.info("note introuvable dans Anki : %s", shown.word[0])
            self.anki_known.pop(shown.word, None)
            self.anki_pool.submit(self._refresh_known, True)
            if self.active and self.shown is shown:
                self.overlay.show_banner(tr("This note is no longer in Anki."), 4000)
                shown.anki = None
                self._render(shown)
                self.anki_pool.submit(self._probe_task, shown)
            return
        log.info("ouvert dans Anki : %s (%d carte(s))", shown.word[0], cards)
        if self.active:
            self.close_overlay()  # Anki passe devant : le calque, toujours au premier plan, le gênerait

    def add_to_anki(self) -> None:
        shown = self.shown
        if shown is None or not self.active:
            return
        prev = shown.anki
        if prev and prev.status in ("adding", "added"):
            return
        if prev and prev.status == "present" and prev.source:
            # déjà dans la collection : premier appui = avertissement, le suivant ajoute quand même
            shown.anki = AnkiResult("duplicate", source=prev.source, forceable=True,
                                    message=self._dup_message(prev.source), note_ids=prev.note_ids)
            self._render(shown)
            return
        force = bool(prev and prev.status == "duplicate" and prev.forceable)
        shown.anki = AnkiResult("adding", note_ids=list(prev.note_ids) if prev else [])
        self._render(shown)
        length = match_length(shown.entries)

        # autre découpe choisie (Maj+Q / Maj+D, « also ») : Yomitan doit chercher exactement ce texte-là
        lookup = shown.text if shown.entries[0] is shown.all_entries[0] else shown.text[:length]
        # phrase que l'OCR a coupée en deux paragraphes (interligne un peu large) : on la recolle
        block, offset = shown.hit.block, shown.hit.offset
        if self.page is not None and block in self.page.blocks:
            block, offset = sentence_context(self.page.blocks, block, offset, SENTENCE_REACH)

        def task() -> None:
            try:
                result = self.adder.add(lookup, block, offset, length, shown.entries, force=force)
            except Exception as e:  # noqa: BLE001 — imprévu : la fiche le dit au lieu de rester sur « … »
                log.exception("ajout à Anki")
                result = AnkiResult("error", str(e))
            self.bridge.anki_done.emit(shown, result)
        self.anki_pool.submit(task)

    def _on_anki_done(self, shown: Shown, result: AnkiResult) -> None:
        if result.status == "duplicate" and result.forceable:
            result.message = self._dup_message(result.source)
        elif result.status == "present":
            result.message = short_model(result.source) if result.source else ""
        if result.status == "added" and shown.anki is not None and shown.anki.status == "adding":
            # ajout forcé d'un mot déjà présent : ↗ montrera la nouvelle note et les anciennes
            result.note_ids += [i for i in shown.anki.note_ids if i not in result.note_ids]
        if result.status in ("added", "present") or (result.status == "duplicate" and not result.forceable):
            self.anki_known[shown.word] = AnkiResult(
                "present", source=result.source, message=short_model(result.source) if result.source else "",
                note_ids=list(result.note_ids))
        if result.status == "added":
            log.info("carte Anki ajoutée : %s (%s)", shown.word[0], result.deck)
        elif result.status == "error":
            log.warning("Anki : %s", result.message)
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
            if req != self.req:  # la souris est déjà ailleurs
                return
            try:
                res = self.yomitan.term_entries(text)
            except YomitanError as e:
                res = e
            except Exception as e:  # noqa: BLE001 — réponse inattendue : affichée, jamais gardée en cache
                log.exception("recherche Yomitan")
                res = e
            self.bridge.lookup_done.emit(req, (hit, text), res)

        self.lookup_pool.submit(task)

    def _on_lookup_done(self, req: int, payload, res) -> None:
        hit, text = payload
        if isinstance(res, YomitanError):
            self._yomitan_down_until = time.monotonic() + 3.0
            self._yomitan_error = res
        elif isinstance(res, Exception):
            pass   # erreur imprévue : montrée sur la fiche, réessayée au prochain survol
        else:
            self.cache[text] = res
            for name in dictionary_names(res):
                if name not in self.seen_dictionaries:
                    self.seen_dictionaries.append(name)
            while len(self.cache) > 300:
                self.cache.popitem(last=False)
        if req == self.req and self.active:
            self._show(hit, text, res)

    # ------------------------------------------------------------ écran modifié
    def _watch_screen(self) -> None:
        if self._watch_busy or self.detector is None or self.busy:
            return
        self._watch_busy = True
        det = self.detector
        l, t, w, h = det.crop_rect   # seulement le rectangle du texte, pas tout l'écran lu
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
            log.info("texte modifié à l'écran : calque retiré")
            self.close_overlay()
            return
        log.info("texte modifié à l'écran : relecture dès qu'il est immobile")
        self._drop_page()
        self._watch_busy = True   # pas d'autre guet pendant l'attente
        self.ocr_pool.submit(self._settle_task, det, self.cap_rect)

    def _drop_page(self) -> None:
        """Le texte lu n'est plus à l'écran : plus de survol, de fiche ni de sélection dessus."""
        self.page = None
        self.cur_key = None
        self.req += 1
        self.shown = None
        self.sel = None
        self.overlay.set_page(None)
        self._set_adjust_keys(False)

    def _settle_task(self, det, rect) -> None:
        """Attend que la zone lue ne bouge plus (texte qui s'écrit lettre à lettre…), au plus SETTLE_MAX_S."""
        deadline = time.monotonic() + SETTLE_MAX_S
        try:
            prev = capture_screen(region=rect).image
            while time.monotonic() < deadline:
                time.sleep(SETTLE_STEP_S)
                cur = capture_screen(region=rect).image
                if still(prev, cur):
                    break
                prev = cur
        except Exception:  # noqa: BLE001 — capture impossible : on relit tout de suite
            log.exception("attente du texte immobile")
        self.bridge.text_settled.emit(det)

    def _on_text_settled(self, det) -> None:
        self._watch_busy = False
        if self.active and det is self.detector:
            self.read_screen(self.cap_rect, auto=True)

    # ------------------------------------------------------------ autotest (python -m ukiyomi run --selftest)
    _selftest = False

    def selftest(self, image: Optional[str] = None) -> None:
        """Lit l'écran, cherche le premier mot japonais, vérifie l'exclusion des captures, puis quitte.
        Avec `image`, l'affiche d'abord en plein écran (pour avoir du japonais à lire).
        Le résultat est écrit dans le journal (%LOCALAPPDATA%\\Ukiyomi\\logs\\app.log)."""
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
        QTimer.singleShot(25000, lambda: (log.error("AUTOTEST : délai dépassé"), self.qapp.exit(2)))

    def _selftest_ocr(self, page: Page, cap: Capture) -> None:
        log.info("AUTOTEST ocr : %d blocs, %d caractères, calque visible=%s, exclu des captures=%s",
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
                        if self.overlay.has_popup:  # déjà en cache
                            self._selftest_lookup(self.req, (hit, ""), None)
                        return
        log.info("AUTOTEST : aucun kanji à l'écran")
        self.qapp.exit(0)

    def _selftest_lookup(self, req: int, payload, res) -> None:
        if req != self.req:
            return
        hit = payload[0]
        span = "".join(c.text for c in self.overlay.span)
        log.info("AUTOTEST recherche : survol « %s » -> mot surligné « %s », fiche affichée=%s",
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
            log.info("AUTOTEST capture : écart moyen avec/sans calque sur la zone de la fiche = %.2f "
                     "(≈ 0 si la fiche est bien invisible pour les captures) ; écran %dx%d", diff,
                     geo.width(), geo.height())
            log.info("AUTOTEST terminé")
            if getattr(self, "_demo_win", None):
                self._demo_win.close()
            self.qapp.exit(0)
        QTimer.singleShot(200, after)


# ---------------------------------------------------------------- mode démonstration (sans écran)
def render_demo(image_path: str, points: list[tuple[float, float]], out_prefix: str,
                settings: Optional[Settings] = None, show_boxes: bool = False) -> list[str]:
    """OCR d'une image puis rendu du calque pour chaque point survolé, enregistré en PNG.

    Sert à vérifier l'affichage sans toucher à la souris ni au clavier.
    """
    from PIL import Image
    settings = settings or Settings()
    QApplication.instance() or QApplication([])
    img = Image.open(image_path).convert("RGB")
    page = ocr_image(img, open_engine(settings.engine)[0])   # le meilleur moteur de ce système (Mac : Live Text)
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
    """`dev` : essai depuis les sources (tools/run_from_source.bat) : le démarrage avec Windows et le raccourci du
    menu Démarrer restent à l'Ukiyomi installé."""
    setup_logging()
    try:   # avant tout usage de CONFIG_DIR (raccourci du menu Démarrer, curseurs masqués)
        if migrate_config():
            log.info("réglages repris de l'ancien dossier .config, désormais dans %s", CONFIG_DIR)
    except OSError as e:
        log.warning("anciens réglages non repris : %s", e)
    if not selftest and not single_instance():
        log.info("déjà lancé : arrêt de cette copie")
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
            refresh_autostart()  # démarrage avec Windows : chemin à jour si le dossier a été renommé
        except OSError as e:
            log.warning("démarrage avec Windows non mis à jour : %s", e)
        try:   # Mac : dossier déplacé ou recloné, sinon le navigateur lancerait le pont de l'ancien dossier
            if refresh_bridge is not None and refresh_bridge():
                log.info("pont Yomitan : lanceur mis à jour pour ce dossier (actif au prochain lancement du "
                         "navigateur)")
        except OSError as e:
            log.warning("pont Yomitan non mis à jour : %s", e)
    fresh = False
    try:   # raccourci du menu Démarrer : nom et lanterne des notifications (à jour si le dossier a bougé)
        from .icon import ICO_FILE
        from .runtime import app_command, app_dir
        from .native import ensure_identity
        target, arguments = app_command("run")
        fresh = not dev and ensure_identity(app_dir(), target, CONFIG_DIR / "raccourci_menu.json", arguments=arguments,
                                icon=ICO_FILE)
        if fresh:
            log.info("raccourci Ukiyomi créé dans le menu Démarrer")
    except OSError as e:
        log.warning("raccourci du menu Démarrer non créé (notifications au nom de Python) : %s", e)
    settings = Settings.load()
    log.info("langue de l'interface : %s", set_language(settings.language))
    app = App(settings)
    app.dev = dev
    if fresh:
        app.toaster = Toaster(fresh=True)   # Windows le découvre en quelques secondes : bulles en attendant
    if selftest:
        app.selftest(image)
    return app.start()
