"""Card: the conjugation rules applied to the word read, named briefly (past, negative, volitional…)."""
from ukiyomi.card import INFLECTION_LABELS, card_html, inflection_text
from ukiyomi.dictionary.deinflect import default_deinflector


def entry(original, term, rules):
    return {"headwords": [{"term": term, "reading": "たべる", "sources": [{"originalText": original}]}],
            "definitions": [{"dictionary": "Jitendex.org", "entries": ["to eat"]}],
            "inflectionRuleChainCandidates": [{"source": "algorithm",
                                               "inflectionRules": [{"name": n} for n in rules]}]}


def test_rules_are_named_in_the_interface_language():
    html = card_html([entry("食べなかった", "食べる", ["negative", "-た"])])
    assert "食べなかった ← négatif · passé" in html                         # tests run in French
    assert inflection_text(["volitional"]) == "volitif"
    assert inflection_text(["unknown-rule"]) == "unknown-rule"              # a rule Ukiyomi does not know: as is


def test_every_rule_of_the_deinflector_has_a_label():
    import json
    from pathlib import Path

    import ukiyomi.dictionary as d
    names = {t["name"] for t in json.loads((Path(d.__file__).parent / "ja_transforms.json").read_text("utf-8"))
             ["transforms"]}
    assert names <= set(INFLECTION_LABELS), names - set(INFLECTION_LABELS)
    found = [c for c in default_deinflector().deinflect("食べさせられなかった") if c.text == "食べる"]
    assert any(inflection_text(list(c.rules)) == "causatif · potentiel ou passif · négatif · passé" for c in found)


def test_slang_sound_changes_are_not_called_imperative():
    for text, word, label in (("すげえ", "すごい", "prononciation familière"),
                              ("知らねえ", "知る", "négatif · prononciation familière")):
        found = [inflection_text(list(c.rules)) for c in default_deinflector().deinflect(text) if c.text == word]
        assert label in found, found
