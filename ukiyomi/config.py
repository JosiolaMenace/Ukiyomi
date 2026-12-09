"""Application settings (settings.json in CONFIG_DIR: %APPDATA%\\Ukiyomi on Windows)."""
from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Optional

from .i18n import N_
from .native import CONFIG_DIR, LOG_DIR, physical_key
from .platform_ui import IS_MAC, modifier_label
from .yomitan import DEFAULT_URL
LEGACY_CONFIG_DIRS = (Path.home() / ".config" / "ukiyomi",   # location until 2026-11-18
                      Path.home() / ".config" / "ocr_jpn")   # folder from before the name Ukiyomi
SETTINGS_FILE = CONFIG_DIR / "settings.json"
OWN_FORMAT, LEGACY_FORMAT = "ukiyomi", "ocr_jpn"         # value of anki_format for our note type


def migrate_config(new: Path = CONFIG_DIR, olds: tuple[Path, ...] = LEGACY_CONFIG_DIRS) -> bool:
    """First start after a move: takes the settings from the old folder (the most recent one)."""
    if new.exists():
        return False
    for old in olds:
        if old.is_dir():
            new.parent.mkdir(parents=True, exist_ok=True)
            try:
                old.rename(new)
            except OSError:
                shutil.copytree(old, new)
            return True
    return False
# Texts shown: in English here, translated at display time with tr() (see i18n.py)
CAPTURE_MODES = {
    "window": N_("Window under the mouse"),
    "around": N_("Around the mouse"),
    "screen": N_("Whole screen"),
    "region": N_("Fixed area"),
}
# "Around the mouse" area: share of the screen (width and height), centered on the mouse
AROUND_SIZES = {"small": (N_("Small (a third of the screen)"), 1 / 3),
                "medium": (N_("Medium (half of the screen)"), 1 / 2),
                "large": (N_("Large (two thirds of the screen)"), 2 / 3)}
# Text changed on screen (new line of dialogue, page turned…) while the overlay is shown
TEXT_CHANGES = {"close": N_("Close the overlay"), "reread": N_("Read the text again automatically"),
                "nothing": N_("Do nothing")}
# a click outside the card closed the overlay (and went to the game: next line of a visual novel): read the
# same area again after this many seconds (0: no)
CLICK_REREADS = (0, 1, 2, 3, 5)
HOVER_DELAYS = (0, 100, 200, 300, 500)   # plain hover: the mouse must stop this long (ms) before the card
# keys held with the mouse: "Shift", "Ctrl", "Alt" (Mac: "⇧ Shift", "⌘ Command"…)
LOOKUP_KEYS = {k: modifier_label(k) for k in ("shift", "ctrl", "alt")} | {"none": N_("None (simple hover)")}
SELECT_KEYS = {k: modifier_label(k) for k in ("alt", "ctrl", "shift")} | {"none": N_("None (no selection)")}
# Mouse on the overlay: where the real cursor reappears when the overlay closes
CURSOR_RETURNS = {"initial": N_("Where it was before reading"), "pointer": N_("Where Ukiyomi's pointer is")}
AUTO_DICT, NO_DICT = "", "none"     # card dictionaries: automatic choice / none (backup line)
CARD_SCALES = range(80, 201)                       # text size of the card, in % of the original size (slider)
CARD_THEMES = {"dark": N_("Dark"), "light": N_("Light")}
CARD_WIDTHS = range(70, 161)                       # width of the card, in % of the original width (slider)
CARD_OPACITIES = range(40, 101)                    # opacity of the card's background, in % (slider)
CARD_SENSES = (1, 2, 3, 5)                          # meanings shown on the card
# where to look words up: the browser's Yomitan extension, or the imported dictionaries (offline)
DICTIONARY_SOURCES = {"yomitan": N_("Yomitan (browser)"), "builtin": N_("Built-in (offline)")}
ALL_DECKS = "deck:*"                # already known words: the whole collection


# shorten / lengthen: 1st and 3rd keys of the middle row (A and D on a QWERTY keyboard)
SHORTER_KEY, LONGER_KEY = physical_key("a"), physical_key("d")


def follow_lookup_key(spec: Optional[str], old: str, new: str) -> Optional[str]:
    """Card shortcut that follows the lookup key (it is already held while hovering): "shift+q"
    becomes "ctrl+q" when going from Shift to Ctrl, and "q" alone in plain hover (no key
    held); coming back from plain hover, "q" becomes "ctrl+q" again. A shortcut chosen otherwise (another
    combination) does not change."""
    if not spec or old == new:
        return spec
    *mods, key = spec.split("+")
    if old == "none":
        follows = not mods or (len(mods) == 1 and mods[0] in ("shift", "ctrl", "alt"))
    else:
        follows = mods == [old]
    if not follows:
        return spec
    return key if new == "none" else f"{new}+{key}"


def _deck_term(deck: str) -> str:
    if re.fullmatch(r'[^\s"*()\\_]+', deck):
        return f"deck:{deck}"
    return '"deck:' + re.sub(r'([\\"*_])', r"\\\1", deck) + '"'


def decks_query(decks: list[str]) -> str:
    """Anki search for already known words from the checked decks (subdecks included);
    no deck: the whole collection."""
    return " OR ".join(_deck_term(d) for d in decks) if decks else ALL_DECKS


_DECK_TERM = re.compile(r'deck:([^\s"*()]+)|"deck:((?:[^"\\]|\\.)+)"|deck:"((?:[^"\\]|\\.)+)"')


def query_decks(query: str) -> Optional[list[str]]:
    """Decks of a search made of "deck:…" joined by OR ([]: the whole collection); None for a
    more complex search, typed by hand (kept as is)."""
    q = (query or "").strip()
    if q in ("", ALL_DECKS):
        return []
    decks = []
    for part in re.split(r"\s+OR\s+", q, flags=re.I):
        m = _DECK_TERM.fullmatch(part.strip())
        if not m:
            return None
        name = next(g for g in m.groups() if g is not None)
        decks.append(re.sub(r"\\(.)", r"\1", name))
    return decks


@dataclass
class Settings:
    hotkey: str = "alt+s"               # read the screen (and read again if the overlay is already shown)
    region_hotkey: str = "alt+shift+s"  # choose the fixed area to read
    anki_hotkey: str = "alt+a"          # add the word shown to Anki (active only while the overlay is shown)
    # shorten / lengthen the card's word (active only while a card is shown; empty: no
    # shortcut). By default, by the place of the keys under the left hand: Q / D on AZERTY, A / D on QWERTY;
    # alone in plain hover (default), otherwise with the lookup key (Shift+Q…: see follow_lookup_key).
    shorter_hotkey: str = field(default_factory=lambda: SHORTER_KEY)
    longer_hotkey: str = field(default_factory=lambda: LONGER_KEY)
    # the wheel on the word (card shown) lengthens / shortens it; Mac: an option, off by default
    # (Accessibility permission; otherwise scrolling closes the overlay, even on a word)
    wheel_adjust: bool = not IS_MAC
    anki_format: str = "ukiyomi"        # "ukiyomi" (minimal note type) or name of a Yomitan card format
    anki_deck: str = "Ukiyomi"          # Anki deck, created if needed (empty = that of Yomitan's 1st card format)
    anki_check_duplicates: bool = True  # show on the card whether the word is already in Anki
    anki_audio: bool = False            # Ukiyomi note: pronunciation of the word (JapanesePod101, internet) in Audio
    anki_known_query: str = "deck:*"    # where to look for already known words (Anki search; "deck:Japanese*"…)
    kanji_always: bool = False          # kanji readings always unfolded (otherwise: click on a kanji of the word)
    lookup_key: str = "none"            # key to hold to look up: shift, ctrl, alt or none (plain hover)
    select_key: str = "alt"             # key to hold while moving to select and copy text
    close_key: str = "esc"              # close the overlay
    capture_mode: str = "window"        # window, around, screen or region
    region: Optional[list[int]] = None  # fixed area [left, top, width, height] in physical pixels
    around_size: str = "medium"         # area around the mouse: small, medium or large (see AROUND_SIZES)
    # while reading, the mouse stays on the overlay (the program underneath no longer sees it): for games,
    # off by default (Mac: Accessibility permission, and scrolling closes the overlay without it)
    mouse_layer: bool = False
    cursor_return: str = "initial"      # overlay closed: cursor back where it was (initial) or on the pointer (pointer)
    main_dictionary: str = ""           # dictionary of the card's meanings (name without version; empty: Yomitan's 1st)
    backup_dictionary: str = NO_DICT    # backup line ("none": none; empty: a dictionary in the interface's language)
    close_on_click: bool = True         # a click outside the card closes the overlay
    # Windows, mouse on the overlay: this click also goes to the game, under the pointer; the wheel outside the
    # highlighted word (or its card) goes to the game and closes the overlay. Unchecked: the click only closes, the wheel does nothing.
    layer_click_passes: bool = True
    layer_wheel_passes: bool = True
    scroll_closes: bool = True          # Mac: scrolling the page (trackpad, wheel) closes the overlay
    text_change: str = "close"          # text changed on screen: close, reread or nothing (see TEXT_CHANGES)
    click_reread_s: int = 0             # overlay closed by a click: read the same area again after N s (0: no)
    hover_delay_ms: int = 200           # plain hover (no key): the mouse stops before the card
    scan_length: int = 20               # characters sent for lookup from the hovered character
    engine: str = "oneocr"
    exclude_from_capture: bool = True   # overlay invisible to screen captures (ours included)
    yomitan_url: str = DEFAULT_URL
    dictionary_source: str = "builtin"  # builtin (imported dictionaries, offline) or yomitan (browser extension)
    language: str = "en"                # interface language ("en", "fr"…; empty: the system's)
    setup_shown: bool = False           # setup check already offered at first start
    startup_notice: bool = True         # "Ready" notification at startup (errors are always reported)
    card_scale: int = 100               # text size of the card (%, see CARD_SCALES)
    card_theme: str = "dark"            # dark or light card (see CARD_THEMES)
    card_width: int = 100               # width of the card (%, see CARD_WIDTHS)
    card_opacity: int = 100             # opacity of its background (%, see CARD_OPACITIES): the game shows through
    card_senses: int = 3                # meanings shown on the card (see CARD_SENSES)
    card_audio: bool = False            # ▶ button on the card: listen to the word (JapanesePod101, on click only)

    @classmethod
    def load(cls, path: Path = SETTINGS_FILE) -> "Settings":
        s = cls()
        if path == SETTINGS_FILE:
            try:
                migrate_config()
            except OSError:
                pass
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return s
        if not isinstance(data, dict):   # damaged or hand-edited file: default settings
            return s
        names = {f.name for f in fields(cls)}
        for k, v in data.items():
            # value of the wrong type (hand-edited file…): the default value, rather than a crash
            if k in names and (getattr(s, k) is None or type(v) is type(getattr(s, k))):
                setattr(s, k, v)
        if s.region is not None and not (isinstance(s.region, list) and len(s.region) == 4
                                         and all(type(n) is int for n in s.region)):
            s.region = None
        if s.capture_mode not in CAPTURE_MODES:
            s.capture_mode = "window"
        if s.around_size not in AROUND_SIZES:
            s.around_size = "medium"
        if "text_change" not in data and data.get("close_when_text_changes") is False:   # old setting
            s.text_change = "nothing"
        if s.text_change not in TEXT_CHANGES:
            s.text_change = "close"
        if s.click_reread_s not in CLICK_REREADS:
            s.click_reread_s = 0
        if not isinstance(s.hover_delay_ms, int) or not 0 <= s.hover_delay_ms <= 2000:
            s.hover_delay_ms = cls.hover_delay_ms
        if s.lookup_key not in LOOKUP_KEYS:
            s.lookup_key = cls.lookup_key
        for name, key in (("shorter_hotkey", SHORTER_KEY), ("longer_hotkey", LONGER_KEY)):
            if name not in data:     # default (the key alone): with the chosen lookup key, if there is one
                setattr(s, name, follow_lookup_key(key, "none", s.lookup_key))
            elif s.lookup_key == "none" and getattr(s, name) == "shift+" + key:   # old default, in plain hover
                setattr(s, name, key)
        if s.card_scale not in CARD_SCALES:
            s.card_scale = 100
        if s.dictionary_source not in DICTIONARY_SOURCES:
            s.dictionary_source = cls.dictionary_source
        if s.card_theme not in CARD_THEMES:
            s.card_theme = "dark"
        for name, allowed in (("card_width", CARD_WIDTHS), ("card_opacity", CARD_OPACITIES),
                              ("card_senses", CARD_SENSES)):
            if getattr(s, name) not in allowed:
                setattr(s, name, getattr(cls, name))
        if s.cursor_return not in CURSOR_RETURNS:
            s.cursor_return = "initial"
        if s.select_key not in SELECT_KEYS or (s.select_key == s.lookup_key and s.select_key != "none"):
            s.select_key = "alt" if s.lookup_key != "alt" else "none"
        if not s.anki_format or s.anki_format == LEGACY_FORMAT:  # empty: the old "first Yomitan card format"
            s.anki_format = OWN_FORMAT
        return s

    def save(self, path: Path = SETTINGS_FILE) -> None:
        """Written in one go (temporary file, then replacement): a power cut while writing never leaves
        a half-written file, which would bring back the default settings."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


