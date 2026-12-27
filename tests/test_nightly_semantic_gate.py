"""Synthetic overnight scheduling, interruption and evidence recovery."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

from book_translator import nightly_semantic_gate as nightly
from book_translator.cli import app
from book_translator.semantic_gate import SemanticGateError, SemanticGatePlan
from book_translator.translation_queue.locking import QueueLockTimeout, queue_lock
from tests.test_semantic_gate import (
    ALL_PASS,
    BOTH_P2_INCONCLUSIVE,
    BOTH_P2_REVISE,
    GOOD_REVISION,
    P2_INCONCLUSIVE,
    P2_PASS,
    ScriptedTransport,
    _job,
    _run,
    _run_bytes,
    _verdicts,
)
from tests.test_translation_worker import _run_path

START = datetime(2026, 12, 1, 4, 59, tzinfo=ZoneInfo("Asia/Tehran"))


@pytest.mark.parametrize(
    ("hour", "minute", "allowed"),
    [(21, 59, False), (22, 0, True), (0, 0, True), (4, 59, True), (5, 0, False)],
)
def test_window(tmp_path: Path, hour: int, minute: int, allowed: bool) -> None:
    run = _run(tmp_path)
    result = nightly.run_nightly_semantic_gate(
        run,
        project_root=tmp_path,
        clock=lambda: START.replace(hour=hour, minute=minute).astimezone(UTC),
        transport=ScriptedTransport((ALL_PASS,)),
    )
    assert result.judge_calls == int(allowed)
    assert result.stop_reason == ("complete" if allowed else "outside_window")


@pytest.mark.parametrize(
    ("first", "limit", "remaining"),
    [(BOTH_P2_INCONCLUSIVE, 1, 0), (BOTH_P2_REVISE, 1, 1), (BOTH_P2_REVISE, 2, 0)],
)
def test_pause_resume(tmp_path: Path, first: str, limit: int, remaining: int) -> None:
    run = _run(tmp_path)
    fake = ScriptedTransport((first, P2_PASS), (GOOD_REVISION,))

    def clock() -> datetime:
        calls = len(fake.judge_calls) + len(fake.reviser_calls)
        return START + timedelta(minutes=int(calls >= limit))

    paused = nightly.run_nightly_semantic_gate(
        run, project_root=tmp_path, clock=clock, transport=fake
    )
    assert paused.stop_reason == "window_closed"
    assert paused.judge_calls + paused.reviser_calls == limit
    assert _job(tmp_path, run).semantic_revision_count == limit - 1
    resumed = nightly.run_nightly_semantic_gate(
        run, project_root=tmp_path, clock=lambda: START + timedelta(days=1), transport=fake
    )
    assert (resumed.passed, resumed.judge_calls, resumed.reviser_calls) == (1, 1, remaining)
    complete = nightly.run_nightly_semantic_gate(run, project_root=tmp_path, clock=lambda: START)
    assert complete.jobs_processed == complete.judge_calls == complete.reviser_calls == 0


def test_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(tmp_path)
    plan = nightly.plan_semantic_gate

    def small(run_id: str, *, project_root: Path) -> SemanticGatePlan:
        original = plan(run_id, project_root=project_root)
        return replace(original, policy=replace(original.policy, batch_size=1))

    monkeypatch.setattr(nightly, "plan_semantic_gate", small)
    fake = ScriptedTransport((_verdicts(("P0001", "PASS", [])), P2_PASS))
    result = nightly.run_nightly_semantic_gate(
        run,
        project_root=tmp_path,
        clock=lambda: START + timedelta(minutes=len(fake.judge_calls)),
        transport=fake,
    )
    assert result.passed == 0 and _job(tmp_path, run).semantic_evidence_count == 1
    result = nightly.run_nightly_semantic_gate(
        run, project_root=tmp_path, clock=lambda: START, transport=fake
    )
    assert result.passed == result.judge_calls == 1


def test_lock_dry_limit_failure(tmp_path: Path) -> None:
    run = _run(tmp_path, chapters=3)
    before = _run_bytes(tmp_path, run)
    fake = ScriptedTransport(("bad", BOTH_P2_INCONCLUSIVE, P2_INCONCLUSIVE, ALL_PASS))

    def invoke(dry: bool = False) -> nightly.NightlyReport:
        return nightly.run_nightly_semantic_gate(
            run, project_root=tmp_path, max_jobs=1, clock=lambda: START, transport=fake, dry_run=dry
        )

    assert invoke(True).judge_calls == 0 and before == _run_bytes(tmp_path, run)
    with queue_lock(_run_path(tmp_path, run) / ".nightly.lock"), pytest.raises(QueueLockTimeout):
        invoke()
    failed = invoke()
    assert failed.stop_reason == "provider_failure"
    assert failed.next_eligible_job != _job(tmp_path, run).job_id
    assert invoke().unresolved == 1
    last = invoke()
    assert (last.jobs_processed, last.passed, last.unresolved, last.unjudged) == (1, 1, 1, 1)
    assert last.stop_reason == "max_jobs"
    assert invoke().stop_reason == "complete"
    assert invoke().jobs_processed == 0
    with pytest.raises(ValueError):
        nightly.run_nightly_semantic_gate(run, project_root=tmp_path, max_jobs=0)


def test_midnight_and_terminal_integrity(tmp_path: Path) -> None:
    run = _run(tmp_path)
    fake = ScriptedTransport((BOTH_P2_INCONCLUSIVE, P2_PASS))
    evening = START.replace(hour=23)
    report = nightly.run_nightly_semantic_gate(
        run,
        project_root=tmp_path,
        clock=lambda: evening + timedelta(minutes=len(fake.judge_calls)),
        transport=fake,
    )
    assert report.passed == 1 and report.judge_calls == 2
    path = _job(tmp_path, run).latest_semantic_file
    assert path is not None
    with (tmp_path / path).open("ab") as stream:
        stream.write(b"\n")
    with pytest.raises(SemanticGateError, match="hash mismatch"):
        nightly.run_nightly_semantic_gate(run, project_root=tmp_path, dry_run=True)


def test_cli_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(tmp_path)
    monkeypatch.chdir(tmp_path)
    before = _run_bytes(tmp_path, run)
    args = ["run-nightly-semantic-gate", run, "--dry-run"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0 and "judge_calls: 0" in result.stdout
    assert CliRunner().invoke(app, [*args, "--max-jobs", "0"]).exit_code == 2
    assert before == _run_bytes(tmp_path, run)


def test_refused_revision_spends_only_one_attempt_before_pause(tmp_path: Path) -> None:
    run = _run(tmp_path)
    fake = ScriptedTransport((BOTH_P2_REVISE, P2_PASS), ("missing marker", GOOD_REVISION))
    result = nightly.run_nightly_semantic_gate(
        run,
        project_root=tmp_path,
        clock=lambda: START + timedelta(minutes=len(fake.reviser_calls)),
        transport=fake,
    )
    assert result.stop_reason == "window_closed"
    assert result.reviser_calls == 1 and result.unresolved == 0
    resumed = nightly.run_nightly_semantic_gate(
        run, project_root=tmp_path, clock=lambda: START + timedelta(days=1), transport=fake
    )
    assert resumed.reviser_calls == resumed.passed == 1


def test_production_path_requires_codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(tmp_path)
    checked: list[str] = []
    fake = ScriptedTransport((ALL_PASS,))
    monkeypatch.setattr(nightly, "preflight_provider", checked.append)
    monkeypatch.setattr(nightly, "CodexCliTranslationProvider", lambda: fake)
    with pytest.raises(ValueError, match="codex-cli"):
        nightly.run_nightly_semantic_gate(run, project_root=tmp_path, clock=lambda: START)
    assert not checked and not fake.judge_calls
    with (tmp_path / "config/book.yaml").open("a", encoding="utf-8") as stream:
        stream.write("translation_provider_models:\n  codex-cli: []\n")
    result = nightly.run_nightly_semantic_gate(run, project_root=tmp_path, clock=lambda: START)
    assert result.passed == 1 and checked == ["codex-cli"]


def test_reviser_transport_failure_is_retryable(tmp_path: Path) -> None:
    run = _run(tmp_path)
    # No scripted revision response causes the synthetic transport to raise.
    fake = ScriptedTransport((BOTH_P2_REVISE,))
    failed = nightly.run_nightly_semantic_gate(
        run, project_root=tmp_path, clock=lambda: START, transport=fake
    )
    assert failed.stop_reason == "provider_failure"
    assert failed.reviser_calls == failed.revise == 1
    assert _job(tmp_path, run).semantic_revision_count == 0
    resumed = nightly.run_nightly_semantic_gate(
        run,
        project_root=tmp_path,
        clock=lambda: START + timedelta(days=1),
        transport=ScriptedTransport((P2_PASS,), (GOOD_REVISION,)),
    )
    assert resumed.reviser_calls == resumed.judge_calls == resumed.passed == 1


def test_operator_revision_history_preserves_valid_pass(tmp_path: Path) -> None:
    from tests.test_semantic_gate import _gate
    from tests.test_targeted_revision import _revise

    run = _run(tmp_path)
    _gate(tmp_path, run, ScriptedTransport((ALL_PASS,)))
    _revise(tmp_path, run, ScriptedTransport((P2_PASS,), ("missing marker",)))
    _revise(tmp_path, run, ScriptedTransport((P2_PASS,), (GOOD_REVISION,)))
    result = nightly.run_nightly_semantic_gate(run, project_root=tmp_path, clock=lambda: START)
    assert result.passed == 1 and result.jobs_processed == 0
