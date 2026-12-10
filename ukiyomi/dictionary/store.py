"""SQLite database of the imported dictionaries (.zip files in Yomitan's format).

A Yomitan .zip contains index.json and JSON "banks": term_bank_*.json (words), term_meta_bank_*.json
(frequencies), kanji_bank_*.json, tag_bank_*.json. They are stored in a database of the settings folder, with
indexes on the written form and the reading. The definitions (often bulky "structured content") are
compressed there.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import zipfile
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS dictionaries (
    id INTEGER PRIMARY KEY, title TEXT UNIQUE NOT NULL, revision TEXT, priority INTEGER NOT NULL,
    frequency_mode TEXT, terms INTEGER DEFAULT 0, meta INTEGER DEFAULT 0, kanji INTEGER DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS terms (
    id INTEGER PRIMARY KEY, dict INTEGER NOT NULL, expression TEXT NOT NULL, reading TEXT NOT NULL,
    definition_tags TEXT, rules TEXT, score INTEGER, glossary BLOB, sequence INTEGER, term_tags TEXT);
CREATE INDEX IF NOT EXISTS terms_expression ON terms(expression);
CREATE INDEX IF NOT EXISTS terms_reading ON terms(reading);
CREATE TABLE IF NOT EXISTS term_meta (
    dict INTEGER NOT NULL, expression TEXT NOT NULL, mode TEXT NOT NULL, data TEXT);
CREATE INDEX IF NOT EXISTS term_meta_expression ON term_meta(expression);
CREATE TABLE IF NOT EXISTS kanji (
    dict INTEGER NOT NULL, character TEXT NOT NULL, onyomi TEXT, kunyomi TEXT, tags TEXT, meanings TEXT,
    stats TEXT);
CREATE INDEX IF NOT EXISTS kanji_character ON kanji(character);
CREATE TABLE IF NOT EXISTS tags (
    dict INTEGER NOT NULL, name TEXT NOT NULL, category TEXT, sort INTEGER, notes TEXT, score INTEGER);
"""
BANK = re.compile(r"^(term_bank|term_meta_bank|kanji_bank|tag_bank)_\d+\.json$")
DATED = re.compile(r"\s*\[v?\d[\d.\-/_]*\]\s*$")   # date or version at the end of a title
BATCH = 5000
MAX_BANK_BYTES = 256 * 1024 * 1024   # largest uncompressed size of a file of the .zip (Jitendex: a few MB)


class DictionaryImportError(ValueError):
    """The file is not a readable Yomitan dictionary (message in English, translated by the caller)."""


@dataclass
class DictionaryInfo:
    id: int
    title: str
    revision: str
    priority: int
    terms: int
    meta: int
    kanji: int
    enabled: bool
    frequency_mode: str = ""

    @property
    def kind(self) -> str:
        """"terms", "frequency", "kanji" (or "tags"): main content of the dictionary."""
        if self.terms:
            return "terms"
        if self.meta:
            return "frequency"
        return "kanji" if self.kanji else "tags"


def pack(value) -> bytes:
    return zlib.compress(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6)


def unpack(blob: Optional[bytes]):
    return json.loads(zlib.decompress(blob).decode("utf-8")) if blob else []


class Store:
    """Database access: one connection per thread (the card and Anki look up in parallel)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._local = threading.local()
        self._write_lock = threading.Lock()

    def connect(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)   # explicit transactions
            conn.execute("PRAGMA journal_mode = WAL")   # lookups go on during an import
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self._local.conn = conn
        return conn

    def exists(self) -> bool:
        return self.path.is_file()

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    # ------------------------------------------------------------ list of dictionaries
    def dictionaries(self, enabled_only: bool = False) -> list[DictionaryInfo]:
        if not self.exists():
            return []
        rows = self.connect().execute(
            "SELECT id, title, revision, priority, terms, meta, kanji, enabled, frequency_mode FROM dictionaries"
            + (" WHERE enabled = 1" if enabled_only else "") + " ORDER BY priority, id").fetchall()
        return [DictionaryInfo(r[0], r[1], r[2] or "", r[3], r[4], r[5], r[6], bool(r[7]), r[8] or "")
                for r in rows]

    @contextmanager
    def _transaction(self):
        with self._write_lock:
            conn = self.connect()
            conn.execute("BEGIN")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def remove(self, title: str) -> bool:
        if not self.exists():
            return False
        with self._transaction() as conn:
            found = conn.execute("SELECT 1 FROM dictionaries WHERE title = ?", (title,)).fetchone()
            _delete(conn, title)
        if found:
            self.connect().execute("VACUUM")   # gives the disk space back
        return bool(found)

    def set_enabled(self, title: str, enabled: bool) -> None:
        with self._transaction() as conn:
            conn.execute("UPDATE dictionaries SET enabled = ? WHERE title = ?", (int(enabled), title))

    def reorder(self, titles: list[str]) -> None:
        """New priority order (the first: meanings shown first, like Yomitan's order of
        dictionaries)."""
        with self._transaction() as conn:
            for i, title in enumerate(titles):
                conn.execute("UPDATE dictionaries SET priority = ? WHERE title = ?", (i, title))

    # ------------------------------------------------------------ import
    def import_zip(self, path: Path, progress: Optional[Callable[[int, int], None]] = None) -> DictionaryInfo:
        """Imports a Yomitan .zip; an already imported dictionary with the same title, the date aside
        ("JMdict [2026-12-09]" and "JMdict [2027-01-15]"), is replaced (and keeps its place in the order).
        `progress(done, total)`: progress, in files of the .zip."""
        try:
            zf = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile) as e:
            raise DictionaryImportError(f"Not a zip file: {e}") from e
        with zf:
            index = _read_index(zf)
            title = str(index.get("title") or "").strip()
            if not title:
                raise DictionaryImportError("index.json has no title")
            banks = sorted((n for n in zf.namelist() if BANK.match(n.rsplit("/", 1)[-1])), key=_bank_order)
            if not banks:
                raise DictionaryImportError("No term, frequency or kanji data in this zip file")
            too_big = next((n for n in banks if zf.getinfo(n).file_size > MAX_BANK_BYTES), None)
            if too_big:   # a Yomitan bank is a few MB: beyond that, a booby-trapped or damaged file (memory)
                raise DictionaryImportError(f"{too_big}: too large for a dictionary file")
            with self._transaction() as conn:
                old = [(t, p) for t, p in conn.execute("SELECT title, priority FROM dictionaries").fetchall()
                       if undated(t) == undated(title)]
                for old_title, _ in old:
                    _delete(conn, old_title)
                priority = min(p for _, p in old) if old else (conn.execute(
                    "SELECT COALESCE(MAX(priority) + 1, 0) FROM dictionaries").fetchone()[0])
                did = conn.execute(
                    "INSERT INTO dictionaries (title, revision, priority, frequency_mode) VALUES (?, ?, ?, ?)",
                    (title, str(index.get("revision") or ""), priority,
                     str(index.get("frequencyMode") or ""))).lastrowid
                counts = {"terms": 0, "meta": 0, "kanji": 0}
                for i, name in enumerate(banks):
                    try:
                        rows = json.loads(zf.read(name).decode("utf-8-sig"))
                    except (ValueError, UnicodeDecodeError) as e:
                        raise DictionaryImportError(f"{name}: {e}") from e
                    if not isinstance(rows, list):
                        raise DictionaryImportError(f"{name}: not a list")
                    kind = BANK.match(name.rsplit("/", 1)[-1]).group(1)
                    counts_key, n = _insert(conn, did, kind, rows)
                    if counts_key:
                        counts[counts_key] += n
                    if progress:
                        progress(i + 1, len(banks))
                conn.execute("UPDATE dictionaries SET terms = ?, meta = ?, kanji = ? WHERE id = ?",
                             (counts["terms"], counts["meta"], counts["kanji"], did))
        return next(d for d in self.dictionaries() if d.title == title)

    # ------------------------------------------------------------ lookup
    def find_terms(self, texts: Iterable[str]) -> list[tuple]:
        """Entries whose written form or reading equals one of the texts (enabled dictionaries only):
        (id, dict, expression, reading, definition_tags, rules, score, glossary, sequence, term_tags)."""
        texts = list(dict.fromkeys(t for t in texts if t))
        if not texts or not self.exists():
            return []
        conn, out, seen = self.connect(), [], set()
        for k in range(0, len(texts), 400):
            chunk = texts[k:k + 400]
            marks = ",".join("?" * len(chunk))
            for column in ("expression", "reading"):
                for row in conn.execute(
                        "SELECT t.id, t.dict, t.expression, t.reading, t.definition_tags, t.rules, t.score, "
                        f"t.glossary, t.sequence, t.term_tags FROM terms t JOIN dictionaries d ON d.id = t.dict "
                        f"WHERE d.enabled = 1 AND t.{column} IN ({marks})", chunk):
                    if row[0] not in seen:
                        seen.add(row[0])
                        out.append(row)
        return out

    def find_meta(self, expressions: Iterable[str]) -> list[tuple]:
        """(dict, expression, mode, data) of the enabled frequency dictionaries."""
        exprs = list(dict.fromkeys(e for e in expressions if e))
        if not exprs or not self.exists():
            return []
        marks = ",".join("?" * len(exprs))
        return self.connect().execute(
            "SELECT m.dict, m.expression, m.mode, m.data FROM term_meta m JOIN dictionaries d ON d.id = m.dict "
            f"WHERE d.enabled = 1 AND m.expression IN ({marks}) ORDER BY d.priority, d.id", exprs).fetchall()

    def find_kanji(self, character: str) -> list[tuple]:
        if not self.exists():
            return []
        return self.connect().execute(
            "SELECT k.character, k.onyomi, k.kunyomi, k.tags, k.meanings, k.stats, d.title FROM kanji k "
            "JOIN dictionaries d ON d.id = k.dict WHERE d.enabled = 1 AND k.character = ? "
            "ORDER BY d.priority, d.id", (character,)).fetchall()


def _read_index(zf: zipfile.ZipFile) -> dict:
    name = next((n for n in zf.namelist() if n.rsplit("/", 1)[-1] == "index.json"), None)
    if name is None:
        raise DictionaryImportError("index.json is missing: this is not a Yomitan dictionary")
    if zf.getinfo(name).file_size > MAX_BANK_BYTES:
        raise DictionaryImportError("index.json: too large")
    try:
        index = json.loads(zf.read(name).decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        raise DictionaryImportError(f"index.json: {e}") from e
    if not isinstance(index, dict):
        raise DictionaryImportError("index.json: not an object")
    version = index.get("format") or index.get("version") or 0
    if version not in (1, 2, 3, "1", "2", "3"):
        raise DictionaryImportError("Unsupported dictionary format")
    return index


def undated(title: str) -> str:
    """Title without the date or version number at its end: "JMdict [2026-12-09]" → "JMdict". Other brackets
    are part of the name ("Names [English]")."""
    return DATED.sub("", title) or title


def _bank_order(name: str) -> tuple[str, int]:
    base = name.rsplit("/", 1)[-1]
    kind, _, num = base[:-5].rpartition("_")
    return kind, int(num) if num.isdigit() else 0


def _delete(conn: sqlite3.Connection, title: str) -> None:
    row = conn.execute("SELECT id FROM dictionaries WHERE title = ?", (title,)).fetchone()
    if row:
        for table in ("terms", "term_meta", "kanji", "tags"):
            conn.execute(f"DELETE FROM {table} WHERE dict = ?", (row[0],))
        conn.execute("DELETE FROM dictionaries WHERE id = ?", (row[0],))


def _text(value) -> str:
    return value if isinstance(value, str) else ("" if value is None else str(value))


def _insert(conn: sqlite3.Connection, did: int, kind: str, rows: list) -> tuple[str, int]:
    """Stores a bank; returns (counter to increase, number of rows)."""
    if kind == "term_bank":
        data = []
        for r in rows:
            if not isinstance(r, list) or len(r) < 6:
                continue
            if len(r) >= 8:     # format 3: [written form, reading, tags, rules, score, meanings, sequence, term tags]
                expr, reading, dtags, rules, score, gloss, seq, ttags = r[:8]
            else:               # format 1: [written form, reading, tags, rules, score, meanings…]
                expr, reading, dtags, rules, score, gloss, seq, ttags = r[0], r[1], r[2], r[3], r[4], r[5:], None, ""
            expr = _text(expr)
            data.append((did, expr, _text(reading) or expr, _text(dtags), _text(rules),
                         int(score) if isinstance(score, (int, float)) else 0, pack(gloss if isinstance(gloss, list) else [gloss]),
                         int(seq) if isinstance(seq, (int, float)) else None, _text(ttags)))
        _many(conn, "INSERT INTO terms (dict, expression, reading, definition_tags, rules, score, glossary, sequence, "
                    "term_tags) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", data)
        return "terms", len(data)
    if kind == "term_meta_bank":
        data = [(did, _text(r[0]), _text(r[1]), json.dumps(r[2], ensure_ascii=False))
                for r in rows if isinstance(r, list) and len(r) >= 3]
        _many(conn, "INSERT INTO term_meta (dict, expression, mode, data) VALUES (?, ?, ?, ?)", data)
        return "meta", len(data)
    if kind == "kanji_bank":
        data = []
        for r in rows:
            if not isinstance(r, list) or len(r) < 5:
                continue
            meanings = r[4] if isinstance(r[4], list) else r[4:]
            stats = r[5] if len(r) > 5 and isinstance(r[5], dict) else {}
            data.append((did, _text(r[0]), _text(r[1]), _text(r[2]), _text(r[3]),
                         json.dumps([_text(m) for m in meanings], ensure_ascii=False),
                         json.dumps(stats, ensure_ascii=False)))
        _many(conn, "INSERT INTO kanji (dict, character, onyomi, kunyomi, tags, meanings, stats) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", data)
        return "kanji", len(data)
    data = [(did, _text(r[0]), _text(r[1]), int(r[2]) if isinstance(r[2], (int, float)) else 0, _text(r[3]),
             int(r[4]) if isinstance(r[4], (int, float)) else 0) for r in rows if isinstance(r, list) and len(r) >= 5]
    _many(conn, "INSERT INTO tags (dict, name, category, sort, notes, score) VALUES (?, ?, ?, ?, ?, ?)", data)
    return "", len(data)


def _many(conn: sqlite3.Connection, sql: str, data: list) -> None:
    for k in range(0, len(data), BATCH):
        conn.executemany(sql, data[k:k + BATCH])
