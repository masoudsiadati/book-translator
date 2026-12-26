import pytest

from book_translator.epub_ingestion import _parse_narrative_label


@pytest.mark.parametrize(
    "label,number,title",
    [
        ("Chapter One When Last Sounds", 1, "When Last Sounds"),
        ("Chapter Two The Dark One's Touch", 2, "The Dark One's Touch"),
        ("Chapter Nineteen Vows", 19, "Vows"),
        ("Chapter Twenty The Golden Crane", 20, "The Golden Crane"),
        ("Chapter Twenty-One Within the Stone", 21, "Within the Stone"),
        ("Chapter Thirty-Eight Remember the Old Saying", 38, "Remember the Old Saying"),
        ("Chapter Forty-Two: Example", 42, "Example"),
        ("Chapter Ninety-Nine", 99, None),
        ("CHAPTER THREE", 3, None),
        ("Chapter 1: Example", 1, "Example"),
    ],
)
def test_word_chapter_labels(label, number, title):
    result = _parse_narrative_label(label)

    assert result is not None
    assert result.identity[0].value == "chapter"
    assert result.identity[1] == number
    assert result.title == title


@pytest.mark.parametrize(
    "label",
    [
        "Glossary",
        "Annotation",
        "Chapter Overview",
        "Chapter OneHundred",
    ],
)
def test_non_chapter_labels(label):
    assert _parse_narrative_label(label) is None
