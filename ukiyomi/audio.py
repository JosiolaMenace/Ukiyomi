"""Pronunciation of words: recordings from JapanesePod101, Yomitan's default audio source, downloaded
by Ukiyomi itself (with or without Yomitan), for the card's ▶ button and the Audio field of Anki cards.

The internet is needed, and the word (written form and reading) is sent to JapanesePod101, only when ▶ is
clicked or a card is added with the audio option. A word without a recording always gets the same short
"audio not available" message there: it is recognized by its fingerprint (the word then has no audio, as in
Yomitan).
"""
from __future__ import annotations

import collections
import hashlib
import logging
import re
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

from . import web
from .textutil import is_kana

log = logging.getLogger(__name__)

JPOD_URL = "https://assets.languagepod101.com/dictionary/japanese/audiomp3.php"
# fingerprint (MD5) of JapanesePod101's "The audio for this clip is currently not available" message
JPOD_MISSING_MD5 = "7e2c2f954ef6051373ba916f000168dc"
SOURCE_NAME = "JapanesePod101"
MAX_BYTES = 2_000_000   # a word lasts one or two seconds: longer, it is not a word recording
CACHE_SIZE = 200        # words kept in memory (a few KB each): ▶ then Alt+A download only once

FOUND, MISSING, UNREACHABLE = "found", "missing", "unreachable"


def jpod_url(term: str, reading: str) -> str:
    """Address of the recording: written form and reading (食べる / たべる); a word all in kana (テレビ) is
    looked up by its reading only, as Yomitan does."""
    if term and all(is_kana(c) for c in term):
        params = {"kana": term}
    else:
        params = {"kanji": term, "kana": reading or term}
    return JPOD_URL + "?" + urllib.parse.urlencode(params)


def media_filename(term: str, reading: str) -> str:
    """File name in Anki's collection (the same word keeps the same file)."""
    def safe(text: str) -> str:
        return re.sub(r'[\\/:*?"<>|\s\[\]]+', "", text)[:40]
    parts = [safe(term)] + ([safe(reading)] if reading and reading != term else [])
    return "ukiyomi_jpod_" + "_".join(p for p in parts if p) + ".mp3"


def download(term: str, reading: str, timeout: float = 6.0, opener=None) -> tuple[str, Optional[bytes]]:
    """(FOUND, MP3), (MISSING, None) if JapanesePod101 does not have this word, or (UNREACHABLE, None) if it does not answer."""
    if not term:
        return MISSING, None
    req = urllib.request.Request(jpod_url(term, reading), headers={"User-Agent": "Ukiyomi"})
    try:
        with (opener or web.urlopen)(req, timeout=timeout) as r:
            data = r.read(MAX_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError, ValueError) as e:
        log.warning("word audio unavailable (%s): %s", SOURCE_NAME, e)
        return UNREACHABLE, None
    if not data or len(data) > MAX_BYTES or hashlib.md5(data).hexdigest() == JPOD_MISSING_MD5:
        return MISSING, None
    return FOUND, data


_cache: "collections.OrderedDict[tuple[str, str], tuple[str, Optional[bytes]]]" = collections.OrderedDict()
_cache_lock = threading.Lock()


def word_audio(term: str, reading: str, timeout: float = 6.0) -> tuple[str, Optional[bytes]]:
    """Like download(), keeping the sure answers (found, missing): a word heard then added to Anki is
    requested only once. "Does not answer" is not kept: tried again at the next click."""
    key = (term, reading or term)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    status, data = download(term, reading or term, timeout)
    if status != UNREACHABLE:
        with _cache_lock:
            _cache[key] = (status, data)
            while len(_cache) > CACHE_SIZE:
                _cache.popitem(last=False)
    return status, data


def audio_file(term: str, reading: str, data: bytes, folder: Optional[Path] = None) -> Path:
    """Temporary MP3 file for the system to play (Ukiyomi's temporary folder, reused)."""
    folder = folder or Path(tempfile.gettempdir()) / "ukiyomi_audio"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / media_filename(term, reading)
    if not path.exists() or path.stat().st_size != len(data):
        path.write_bytes(data)
    return path
