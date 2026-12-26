import os

import pytest

from book_translator.series_terminology import policy as p


@pytest.fixture(autouse=True)
def clear_policy_cache():
    p._parse_policy_bytes.cache_clear()
    yield
    p._parse_policy_bytes.cache_clear()


def make_policy():
    return p.set_explicit_term(
        p.empty_policy(
            series_id="wheel-of-time",
            source_language="en",
            target_language="fa",
        ),
        source_term="Test Term",
        target_term="واژه آزمایشی",
        classification=next(iter(p.TerminologyType)),
        rationale="Cache regression test",
    )


def test_identical_payload_is_parsed_once(tmp_path):
    path = tmp_path / "policy.yaml"
    p.save_policy(make_policy(), path)

    first = p.load_policy(path)
    second = p.load_policy(path)

    info = p._parse_policy_bytes.cache_info()

    assert first == second
    assert first is not second
    assert first.terms[0] is not second.terms[0]
    assert info.misses == 1
    assert info.hits == 1


def test_changed_content_invalidates_cache(tmp_path):
    path = tmp_path / "policy.yaml"

    original = make_policy()

    p.save_policy(original, path)
    first = p.load_policy(path)

    old_stat = path.stat()

    changed = original.model_copy(
        update={"version": "1.0.1"}
    )

    p.save_policy(changed, path)

    os.utime(
        path,
        ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns),
    )

    second = p.load_policy(path)

    assert first.version == original.version
    assert second.version == "1.0.1"
    assert p._parse_policy_bytes.cache_info().misses == 2


def test_verified_bytes_do_not_require_file(tmp_path):
    expected = make_policy()
    payload = p.serialized_policy(expected).encode("utf-8")

    path = tmp_path / "nonexistent.yaml"

    actual = p.load_policy_bytes(payload, path=path)

    assert actual == expected
    assert not path.exists()


@pytest.mark.parametrize(
    "payload",
    [b"terms: [", b"\xff"],
)
def test_invalid_payload_is_rejected(tmp_path, payload):
    with pytest.raises(p.SeriesTerminologyError):
        p.load_policy_bytes(
            payload,
            path=tmp_path / "invalid.yaml",
        )
