"""One sequential, Tehran-time execution slot over the production semantic gate."""

from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from book_translator.config import load_book_config
from book_translator.models import ProviderName, SemanticGateStatus, TranslationJob
from book_translator.nightly_translation import window_close, within_nightly_window
from book_translator.paths import ProjectPaths
from book_translator.provider_execution import TranslationProvider, preflight_provider
from book_translator.provider_execution.executor import ensure_provider_model_allowed
from book_translator.provider_execution.providers import CodexCliTranslationProvider
from book_translator.semantic_gate import (
    SemanticGateError,
    SemanticGatePlan,
    execute_semantic_gate,
    plan_semantic_gate,
)
from book_translator.semantic_gate.workflow import _update_job, validate_gate_history
from book_translator.semantic_qa.providers import SemanticJudgeError, TransportSemanticJudge
from book_translator.semantic_revision.providers import (
    SemanticReviserError,
    TransportSemanticReviser,
)
from book_translator.translation_queue import load_run_summary, resolve_run_book
from book_translator.translation_queue.locking import queue_lock

TEHRAN = ZoneInfo("Asia/Tehran")
TERMINAL = {SemanticGateStatus.PASS, SemanticGateStatus.UNRESOLVED}


class _WindowClosed(Exception):
    """No request was sent."""


@dataclass(frozen=True, slots=True)
class NightlyReport:
    total_jobs: int
    passed: int
    unresolved: int
    inconclusive: int
    unjudged: int
    revise: int
    jobs_processed: int
    judge_calls: int
    reviser_calls: int
    stop_reason: str
    next_eligible_job: str | None


@dataclass(slots=True)
class _Slot:
    clock: Callable[[], datetime]
    deadline: datetime
    judges: int = 0
    revisers: int = 0
    processed: int = 0

    def check(self) -> None:
        instant = self.clock()
        if instant >= self.deadline or not within_nightly_window(instant):
            raise _WindowClosed

    def judge_start(self) -> None:
        self.check()
        self.judges += 1

    def revise_start(self) -> None:
        self.check()
        self.revisers += 1


def _order(jobs: tuple[TranslationJob, ...], plan: SemanticGatePlan) -> list[str]:
    eligible = {item.job.job_id for item in plan.jobs}

    def priority(job: TranslationJob) -> tuple[bool, bool, datetime]:
        failed = bool(
            job.recent_events and job.recent_events[-1].event_type == "semantic_provider_failure"
        )
        return failed, job.semantic_status is not None, job.updated_at

    return [
        job.job_id
        for job in sorted(jobs, key=priority)
        if job.job_id in eligible and job.semantic_status not in TERMINAL
    ]


def _execute(
    plan: SemanticGatePlan, order: list[str], slot: _Slot, transport: TranslationProvider | None
) -> str:
    timeout = 600
    if transport is None:
        book = resolve_run_book(plan.run_id, project_root=plan.project_root)
        config = load_book_config(ProjectPaths(plan.project_root, book).book_config)
        ensure_provider_model_allowed(config, ProviderName.CODEX_CLI, None)
        preflight_provider(ProviderName.CODEX_CLI)
        transport = CodexCliTranslationProvider()
        timeout = config.provider_timeout_seconds

    judge = TransportSemanticJudge(
        transport, timeout_seconds=timeout, before_execute=slot.judge_start
    )
    reviser = TransportSemanticReviser(
        transport, timeout_seconds=timeout, before_execute=slot.revise_start
    )
    items = {item.job.job_id: item for item in plan.jobs}
    for job_id in order:
        try:
            slot.check()
            slot.processed += 1
            execute_semantic_gate(
                replace(plan, jobs=(items[job_id],)),
                judge=judge,
                reviser=reviser,
                now=slot.clock,
                checkpoint_batches=True,
            )
        except _WindowClosed:
            return "window_closed"
        except (SemanticJudgeError, SemanticReviserError):
            # Rotate failures behind untouched jobs even with a one-job cap.
            _update_job(
                plan.run_path,
                plan.project_root,
                job_id,
                {},
                "semantic_provider_failure",
                slot.clock(),
            )
            return "provider_failure"
    return ""


def run_nightly_semantic_gate(
    run_id: str,
    *,
    project_root: Path,
    max_jobs: int = 10,
    dry_run: bool = False,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    transport: TranslationProvider | None = None,
) -> NightlyReport:
    """Use the configured Codex CLI session unless a test supplies a transport."""
    if type(max_jobs) is not int or max_jobs < 1:
        raise ValueError("max_jobs must be a positive integer")

    def local() -> datetime:
        value = clock()
        if value.utcoffset() is None:
            raise ValueError("clock must be timezone-aware")
        return value.astimezone(TEHRAN)

    project_root = project_root.resolve()
    path = load_run_summary(run_id, project_root=project_root).path
    lock = nullcontext() if dry_run else queue_lock(path / ".nightly.lock", timeout_seconds=0)
    with lock:
        plan = plan_semantic_gate(run_id, project_root=project_root)
        state = load_run_summary(run_id, project_root=project_root)
        if state.run.semantic_gate_policy_version != plan.policy.policy_version:
            raise SemanticGateError("unsupported frozen gate policy")
        for job in state.jobs:
            validate_gate_history(plan, job)
        order = _order(state.jobs, plan)
        start = local()
        slot = None
        reason = ""
        if dry_run:
            reason = "dry_run"
        elif not within_nightly_window(start):
            reason = "outside_window"
        elif order:
            slot = _Slot(local, window_close(start))
            reason = _execute(plan, order[:max_jobs], slot, transport)
            state = load_run_summary(run_id, project_root=project_root)
            order = _order(state.jobs, plan)

        statuses = [job.semantic_status for job in state.jobs]
        if not reason:
            if order:
                reason = "max_jobs" if slot and slot.processed == max_jobs else "no_progress"
            elif all(status in TERMINAL for status in statuses):
                reason = "complete"
            else:
                reason = "no_eligible_jobs"
        return NightlyReport(
            total_jobs=len(statuses),
            passed=statuses.count(SemanticGateStatus.PASS),
            unresolved=statuses.count(SemanticGateStatus.UNRESOLVED),
            inconclusive=statuses.count(SemanticGateStatus.INCONCLUSIVE),
            unjudged=statuses.count(None),
            revise=statuses.count(SemanticGateStatus.REVISE),
            jobs_processed=slot.processed if slot else 0,
            judge_calls=slot.judges if slot else 0,
            reviser_calls=slot.revisers if slot else 0,
            stop_reason=reason,
            next_eligible_job=order[0] if order else None,
        )
