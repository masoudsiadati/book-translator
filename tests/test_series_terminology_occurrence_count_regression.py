import re

import pytest

import book_translator.series_terminology.derivation as d


@pytest.mark.parametrize(
    "term,text",
    [
        ("Rand", "Rand rand XRand Rand_ Rand."),
        ("Dark One", "The Dark One and Dark One"),
        ("a.a", "a.a aXa a.a"),
        ("ana", "banana ana ana_"),
        ("Aes Sedai", "Aes Sedai, Aes Sedai"),
        ("آیزسدای", "آیزسدای و آیزسدای"),
        ("al’Thor", "al’Thor al'Thor"),
        ("missing", "nothing here"),
        ("", ""),
        ("", "word ! another"),
    ],
)
def test_occurrence_count_equivalence(term, text):
    pattern = r"(?<!\w)" + re.escape(term) + r"(?!\w)"
    expected = len(re.findall(pattern, text))

    assert d.count_occurrences(term, text) == expected


def test_absent_term_skips_regex(monkeypatch):
    def unexpected_regex(term):
        pytest.fail("Regex should not run for absent terms")

    monkeypatch.setattr(d, "_pattern", unexpected_regex)

    assert d.count_occurrences("missing", "other text") == 0
