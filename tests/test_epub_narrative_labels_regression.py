import pytest

from book_translator.epub_ingestion import (
    _parse_narrative_label,
)


@pytest.mark.parametrize(
    "label,kind,number,title",
    [
        ("Prologue", "prologue", 0, None),
        ("Prologue: The Beginning", "prologue", 0, "The Beginning"),
        ("Prologue The Beginning", "prologue", 0, "The Beginning"),
        ("Glimmers of the Pattern", "prologue", 0, "Glimmers of the Pattern"),
        ("Epilogue", "epilogue", None, None),
        ("Epilogue: An Answer", "epilogue", None, "An Answer"),
        ("Epilogue An Answer", "epilogue", None, "An Answer"),
        ("1 Time To Be Gone", "chapter", 1, "Time To Be Gone"),
    ],
)
def test_narrative_labels(label, kind, number, title):
    result = _parse_narrative_label(label)

    assert result is not None
    assert result.identity[0].value == kind
    assert result.identity[1] == number
    assert result.title == title


@pytest.mark.parametrize(
    "label",
    ["Glossary", "Annotation", "Copyright", "Dedication"],
)
def test_non_narrative_labels(label):
    assert _parse_narrative_label(label) is None
