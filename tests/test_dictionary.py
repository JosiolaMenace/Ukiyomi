"""Built-in dictionary (offline mode): import of .zip files in Yomitan's format, deinflection, lookup, kanji,
furigana. The small dictionary is built here: never a real dictionary in the repository."""
from __future__ import annotations

import json
import zipfile

import pytest

from ukiyomi.dictionary import DictionaryImportError, LocalDictionary, LocalDictionaryError
from ukiyomi.dictionary.deinflect import default_deinflector
from ukiyomi.dictionary.furigana import furigana_html, segments
from ukiyomi.dictionary.local import _frequency, variants


def sc(*glosses: str) -> dict:
    """Meanings in Jitendex's "structured-content" format (a list of translations)."""
    return {"type": "structured-content", "content": [{"tag": "ul", "data": {"content": "glossary"},
                                                       "content": [{"tag": "li", "content": g} for g in glosses]}]}


TERMS = [
    ["食べる", "たべる", "", "v1", 100, [sc("to eat")], 1358280, "ichi1 news1"],
    ["読む", "よむ", "", "v5", 100, [sc("to read")], 1594640, "ichi1"],
    ["美しい", "うつくしい", "", "adj-i", 100, [sc("beautiful", "lovely")], 1517150, ""],
    ["行く", "いく", "", "v5", 100, [sc("to go")], 1578850, ""],
    ["いる", "いる", "", "v1", 50, ["to be (animate)"], 1577980, ""],
    ["食", "しょく", "", "", 10, ["food"], 1356640, ""],
    ["日本", "にほん", "", "", 100, ["Japan"], 1582710, "news1"],
    ["日", "ひ", "", "", 10, ["day"], 1584580, ""],
    ["橋", "はし", "", "", 20, ["bridge"], 1489970, ""],
    ["箸", "はし", "", "", 10, ["chopsticks"], 1489980, ""],
]
FRENCH = [["食べる", "たべる", "", "v1", 0, ["manger"], 1358280, ""]]
FREQ = [["食べる", "freq", {"reading": "たべる", "frequency": {"value": 500, "displayValue": "500"}}],
        ["箸", "freq", 3000], ["橋", "freq", 9000]]
KANJI = [["食", "ショク ジキ", "く.う た.べる", "jouyou", ["eat", "food"], {"grade": "2"}]]


def make_zip(path, title, terms=None, meta=None, kanji=None, tags=None, index_extra=None):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("index.json", json.dumps({"title": title, "revision": "1", "format": 3, **(index_extra or {})}))
        if terms is not None:
            z.writestr("term_bank_1.json", json.dumps(terms, ensure_ascii=False))
        if meta is not None:
            z.writestr("term_meta_bank_1.json", json.dumps(meta, ensure_ascii=False))
        if kanji is not None:
            z.writestr("kanji_bank_1.json", json.dumps(kanji, ensure_ascii=False))
        if tags is not None:
            z.writestr("tag_bank_1.json", json.dumps(tags, ensure_ascii=False))
    return path


@pytest.fixture
def local(tmp_path):
    d = LocalDictionary(tmp_path / "dict.sqlite")
    d.store.import_zip(make_zip(tmp_path / "jitendex.zip", "Jitendex.org [2026-01-01]", TERMS,
                                tags=[["news1", "frequent", 0, "news", 1]]))
    d.store.import_zip(make_zip(tmp_path / "fr.zip", "JMdict (French)", FRENCH))
    d.store.import_zip(make_zip(tmp_path / "freq.zip", "BCCWJ", meta=FREQ, index_extra={"frequencyMode": "rank-based"}))
    d.store.import_zip(make_zip(tmp_path / "kanjidic.zip", "KANJIDIC", kanji=KANJI))
    yield d
    d.store.close()


def first(d: LocalDictionary, text: str) -> dict:
    entries = d.term_entries(text)
    assert entries, text
    return entries[0]


def head(entry: dict) -> tuple[str, str, str]:
    hw = entry["headwords"][0]
    return hw["term"], hw["reading"], hw["sources"][0]["originalText"]


# ------------------------------------------------------------------ deinflection
@pytest.mark.parametrize("text, base", [
    ("食べさせられなかった", "食べる"), ("読んでいる", "読む"), ("美しくない", "美しい"), ("行っちゃった", "行く"),
    ("読みます", "読む"), ("食べれば", "食べる"), ("美しかった", "美しい"),
])
def test_deinflector_reaches_the_dictionary_form(text, base):
    assert base in {c.text for c in default_deinflector().deinflect(text)}


def test_deinflector_rule_chain_reads_from_dictionary_form():
    found = [c for c in default_deinflector().deinflect("食べさせられなかった") if c.text == "食べる"]
    assert any(c.rules == ("causative", "potential or passive", "negative", "-た") for c in found), [c.rules for c in found]


def test_deinflector_conditions_follow_parts_of_speech():
    d = default_deinflector()
    v1, v5 = d.pos_flags(["v1"]), d.pos_flags(["v5"])
    assert v1 and v5 and not (v1 & v5)
    assert d.pos_flags(["n"]) == 0


# ------------------------------------------------------------------ import
def test_import_lists_dictionaries_in_priority_order(local):
    infos = local.dictionaries()
    assert [d.title for d in infos] == ["Jitendex.org [2026-01-01]", "JMdict (French)", "BCCWJ", "KANJIDIC"]
    assert [d.kind for d in infos] == ["terms", "terms", "frequency", "kanji"]
    assert infos[0].terms == len(TERMS)


def test_reimport_replaces_and_keeps_its_place(local, tmp_path):
    local.store.import_zip(make_zip(tmp_path / "jitendex2.zip", "Jitendex.org [2026-01-01]", TERMS[:2]))
    infos = local.dictionaries()
    assert infos[0].title == "Jitendex.org [2026-01-01]" and infos[0].terms == 2


def test_remove_and_reorder(local):
    assert local.store.remove("JMdict (French)")
    assert not local.store.remove("JMdict (French)")
    local.store.reorder(["KANJIDIC", "BCCWJ", "Jitendex.org [2026-01-01]"])
    assert [d.title for d in local.dictionaries()] == ["KANJIDIC", "BCCWJ", "Jitendex.org [2026-01-01]"]


def test_import_rejects_files_that_are_not_dictionaries(tmp_path):
    d = LocalDictionary(tmp_path / "dict.sqlite")
    (tmp_path / "nope.zip").write_bytes(b"not a zip")
    with pytest.raises(DictionaryImportError):
        d.store.import_zip(tmp_path / "nope.zip")
    with zipfile.ZipFile(tmp_path / "empty.zip", "w") as z:
        z.writestr("readme.txt", "hello")
    with pytest.raises(DictionaryImportError):
        d.store.import_zip(tmp_path / "empty.zip")
    with pytest.raises(DictionaryImportError):   # index.json without any bank
        d.store.import_zip(make_zip(tmp_path / "bare.zip", "Bare"))
    assert d.dictionaries() == []


def test_import_reports_progress(tmp_path):
    d = LocalDictionary(tmp_path / "dict.sqlite")
    seen = []
    d.store.import_zip(make_zip(tmp_path / "a.zip", "A", TERMS, meta=FREQ), progress=lambda i, n: seen.append((i, n)))
    assert seen == [(1, 2), (2, 2)]


def test_import_reads_format_1_term_banks(tmp_path):
    d = LocalDictionary(tmp_path / "dict.sqlite")
    with zipfile.ZipFile(tmp_path / "old.zip", "w") as z:
        z.writestr("index.json", json.dumps({"title": "Old", "version": 1}))
        z.writestr("term_bank_1.json", json.dumps([["猫", "ねこ", "n", "", 0, "cat", "pussy"]], ensure_ascii=False))
    d.store.import_zip(tmp_path / "old.zip")
    e = first(d, "猫")
    assert e["definitions"][0]["entries"] == ["cat", "pussy"]


# ------------------------------------------------------------------ lookup
@pytest.mark.parametrize("text, expected", [
    ("食べさせられなかったよ", ("食べる", "たべる", "食べさせられなかった")),
    ("読んでいる本", ("読む", "よむ", "読んでいる")),   # Yomitan's "-いる" rule
    ("美しくないね", ("美しい", "うつくしい", "美しくない")),
    ("行っちゃった", ("行く", "いく", "行っちゃった")),
    ("日本語", ("日本", "にほん", "日本")),
])
def test_longest_match_with_deinflection(local, text, expected):
    assert head(first(local, text)) == expected


def test_entry_has_the_shape_the_card_reads(local):
    from ukiyomi.card import card_html, split_dictionaries
    from ukiyomi.yomitan import frequency_rank, inflection_rules, summarize, word_tags
    e = first(local, "食べさせられなかった")
    assert e["maxOriginalTextLength"] == len("食べさせられなかった")
    assert inflection_rules(e) == ["causative", "potential or passive", "negative", "-た"]
    assert word_tags(e) == ["ichi1", "news1"]
    assert frequency_rank(e) == (500, "BCCWJ")
    assert e["definitions"][0]["sequences"] == [1358280]
    main, second = split_dictionaries(e, backup_dict="JMdict (French)")
    assert main[0].glosses == ["to eat"] and second[0].glosses == ["manger"]
    assert summarize(e)["glosses"] == ["to eat"]
    html = card_html([e])
    assert "食べる" in html and "to eat" in html and "BCCWJ 500" in html


def test_shorter_matches_follow_for_the_adjust_keys(local):
    lengths = [e["maxOriginalTextLength"] for e in local.term_entries("日本")]
    assert lengths[0] == 2 and 1 in lengths   # 日本, then 日


def test_kana_lookup_matches_readings_in_score_order(local):
    # like Yomitan by default: dictionary score (橋 20, 箸 10), not frequency (箸 more frequent here)
    entries = local.term_entries("はし")
    assert [head(e)[0] for e in entries[:2]] == ["橋", "箸"]


def test_katakana_text_finds_hiragana_words(local):
    assert head(first(local, "イル"))[0] == "いる"


def test_inflected_form_needs_matching_word_class(local):
    # 食べ → 食べる (v1, -masu form) yes; never the noun 食 "deinflected"
    entries = local.term_entries("食べ")
    assert head(entries[0])[0] == "食べる"
    assert all(not (head(e)[0] == "食" and e["inflectionRuleChainCandidates"][0]["inflectionRules"]) for e in entries)


def test_nothing_found_and_no_dictionary(local, tmp_path):
    assert local.term_entries("xyz") == []
    empty = LocalDictionary(tmp_path / "none.sqlite")
    assert not empty.listening()
    with pytest.raises(LocalDictionaryError):
        empty.term_entries("食べる")


def test_disabled_dictionary_is_skipped(local):
    local.store.set_enabled("JMdict (French)", False)
    assert [d["dictionary"] for d in first(local, "食べる")["definitions"]] == ["Jitendex.org [2026-01-01]"]


def test_variants_and_frequency_values():
    assert variants("ｶﾀｶﾅ") == {"ｶﾀｶﾅ": 0, "カタカナ": 1, "かたかな": 2}
    assert _frequency(12) == ({"frequency": 12, "reading": ""}, None)
    assert _frequency("1234 (5)") == ({"frequency": 1234, "reading": ""}, "1234 (5)")
    assert _frequency({"value": 7, "displayValue": "7★"}) == ({"frequency": 7, "reading": ""}, "7★")
    assert _frequency({"reading": "はし", "frequency": 3}) == ({"frequency": 3, "reading": "はし"}, None)


# ------------------------------------------------------------------ kanji, Anki
def test_kanji_entries(local):
    k = local.kanji_entries("食")[0]
    assert k["onyomi"] == ["ショク", "ジキ"] and k["kunyomi"] == ["く.う", "た.べる"]
    assert k["definitions"] == ["eat", "food"]
    assert local.kanji_entries("猫") == []


def test_anki_fields_and_formats(local):
    assert local.anki_card_formats() == []
    res = local.anki_fields("食べさせられた", ["furigana", "expression", "glossary"])
    assert res["fields"][0] == {"furigana": "<ruby>食<rt>た</rt></ruby>べる", "expression": "食べる", "glossary": ""}


@pytest.mark.parametrize("term, reading, expected", [
    ("食べる", "たべる", [("食", "た"), ("べる", "")]),
    ("取り扱い", "とりあつかい", [("取", "と"), ("り", ""), ("扱", "あつか"), ("い", "")]),
    ("日本語", "にほんご", [("日本語", "にほんご")]),
    ("いる", "いる", [("いる", "")]),
    ("お茶", "おちゃ", [("お", ""), ("茶", "ちゃ")]),
    ("食べる", "のむ", [("食べる", "のむ")]),     # reading that does not fit: a single segment
])
def test_furigana_segments(term, reading, expected):
    assert segments(term, reading) == expected


def test_furigana_formats():
    assert furigana_html("取り扱い", "とりあつかい") == "<ruby>取<rt>と</rt></ruby>り<ruby>扱<rt>あつか</rt></ruby>い"
    assert furigana_html("取り扱い", "とりあつかい", plain=True) == "取[と]り 扱[あつか]い"


def test_works_from_another_thread(local):
    import threading
    out = []
    t = threading.Thread(target=lambda: out.append(head(first(local, "読む"))[0]))
    t.start()
    t.join()
    assert out == ["読む"]


def test_import_refuses_oversized_files_and_keeps_going_after_a_bad_one(tmp_path, monkeypatch):
    """A booby-trapped .zip (huge file once uncompressed) is refused before being read into memory; a damaged
    file does not prevent importing the next ones."""
    from ukiyomi.dictionary import store as store_mod
    from ukiyomi.dictionary_ui import run_imports
    d = LocalDictionary(tmp_path / "dict.sqlite")
    big = make_zip(tmp_path / "big.zip", "Big", TERMS)
    monkeypatch.setattr(store_mod, "MAX_BANK_BYTES", 10)
    with pytest.raises(DictionaryImportError, match="too large"):
        d.store.import_zip(big)
    monkeypatch.undo()
    odd = make_zip(tmp_path / "odd.zip", "Odd", TERMS, index_extra={"format": "3"})   # format number as text
    assert d.store.import_zip(odd).title == "Odd"
    broken = make_zip(tmp_path / "broken.zip", "Broken", TERMS, index_extra={"format": {"x": 1}})
    good = make_zip(tmp_path / "good.zip", "Good", TERMS)
    lines = run_imports(d, [str(broken), str(good)], lambda *a: None)
    assert "broken.zip" in lines[0] and lines[1].startswith("Good")
    d.store.close()


def test_a_newer_edition_replaces_the_older_one_in_its_place(tmp_path):
    d = LocalDictionary(tmp_path / "dict.sqlite")
    for i, title in enumerate(("JMdict [2026-12-09]", "JMdict (French) [2026-12-09]", "Names [English]",
                               "Names [French]", "KANJIDIC [2026-343]", "JMdict [2027-01-15]", "KANJIDIC [2027-015]")):
        d.store.import_zip(make_zip(tmp_path / f"{i}.zip", title, TERMS))
    assert [x.title for x in d.dictionaries()] == ["JMdict [2027-01-15]", "JMdict (French) [2026-12-09]",
                                                   "Names [English]", "Names [French]", "KANJIDIC [2027-015]"]
