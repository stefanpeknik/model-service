"""What each kind of pending work means: how it is counted, bounded, run and ended.

`WorkKind` is the stored name of the work; `WORK` maps every name to the object
that answers for it, so no code compares kinds to pick behaviour. Processing runs
on the pipeline runner; publication and the two reports run on the provider
(`ProviderWork`). Publication still decides the outcome; a report only tells an
outcome already decided, so every way of ending it drops the work.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from model_service.contracts.scheduling import (
    ExecutionError,
    ExecutionStatus,
    ProviderCancellation,
    ProviderFailure,
    ProviderSuccess,
)
from model_service.control_plane.scheduler.internal_state import (
    StaleWorkClaimError,
    WorkKind,
)
from model_service.control_plane.scheduler.status import ExecutionErrorCode
from model_service.control_plane.scheduler.transitions.common import (
    clear_work,
    terminal_failure,
)


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime, timedelta

    from model_service.contracts.scheduling import ProviderFinishOutcome
    from model_service.control_plane.scheduler.internal_state import (
        ExecutionRecord,
        RetryPolicy,
        WorkClaim,
    )
    from model_service.control_plane.scheduler.targets import CapacityKey


_DEADLINE_EXCEEDED = ExecutionError(
    code=ExecutionErrorCode.DEADLINE_EXCEEDED,
    message="execution deadline was exceeded",
)
_OUTCOME_UNKNOWN = ExecutionError(
    code=ExecutionErrorCode.PROVIDER_FINISH_OUTCOME_UNKNOWN,
    message="provider finish outcome is unknown after work was interrupted",
)
_PROCESSING_EXHAUSTED = ExecutionError(
    code=ExecutionErrorCode.PROCESSING_ATTEMPTS_EXHAUSTED,
    message="processing did not complete within its retry policy",
)
_FINISH_EXHAUSTED = ExecutionError(
    code=ExecutionErrorCode.PROVIDER_FINISH_ATTEMPTS_EXHAUSTED,
    message="provider finish did not complete within its retry policy",
)


class Work(ABC):
    """One kind of pending work: the answers every kind gives, in its own way."""

    @property
    @abstractmethod
    def report_pending(self) -> bool:
        """Whether this work is a report the provider has not been given yet."""

    @abstractmethod
    def attempts(self, execution: ExecutionRecord) -> int:
        """Attempts made at this work so far."""

    @abstractmethod
    def count_attempt(self, execution: ExecutionRecord) -> ExecutionRecord:
        """The record with one more attempt counted."""

    @abstractmethod
    def policy(self, *, processing: RetryPolicy, finish: RetryPolicy) -> RetryPolicy:
        """The retry policy that bounds the attempts, of the two configured."""

    @abstractmethod
    def leased_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """The status while an attempt holds the lease."""

    @abstractmethod
    def waiting_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """The status while a retry waits."""

    def deadline(self, execution: ExecutionRecord) -> datetime:
        """The time after which this work is no longer attempted: the execution deadline."""
        return execution.deadline_at

    @abstractmethod
    def capacity_keys(self, execution: ExecutionRecord) -> tuple[CapacityKey, ...]:
        """The pools a leased attempt takes a slot in; work with none is claimed first."""

    def fail(
        self,
        execution: ExecutionRecord,
        error: ExecutionError,
        now: datetime,
        *,
        report: bool,
    ) -> ExecutionRecord:
        """End work that cannot go on.

        Work that decides the outcome fails the execution with the error, queueing
        a failure report when asked, so an external job does not stay open; a
        report drops itself and nothing else changes.
        """
        return terminal_failure(execution, error, now, report=report)

    @abstractmethod
    def exhausted(self, execution: ExecutionRecord, now: datetime) -> ExecutionRecord:
        """End work that used up its attempts."""

    def claimed(self, execution: ExecutionRecord) -> ExecutionRecord:
        """Count a new attempt and set the leased status; the claim adds the lease.

        Runs inside the claim transaction, so it must not raise for any record.
        """
        return replace(
            self.count_attempt(execution), status=self.leased_status(execution)
        )

    def retry(
        self, execution: ExecutionRecord, now: datetime, backoff: timedelta
    ) -> ExecutionRecord:
        """Release the lease and schedule another attempt, no later than the deadline.

        Args:
            execution: Current execution record.
            now: Current database time.
            backoff: Delay before the retry.

        Returns:
            The released record with its next attempt scheduled.
        """
        return replace(
            execution,
            status=self.waiting_status(execution),
            next_attempt_at=min(now + backoff, self.deadline(execution)),
            lease_owner=None,
            fencing_token=None,
            lease_expires_at=None,
            updated_at=now,
        )

    def lease_expired(
        self,
        execution: ExecutionRecord,
        now: datetime,
        *,
        processing: RetryPolicy,
        finish: RetryPolicy,
    ) -> ExecutionRecord:
        """Recover an abandoned attempt: retry it, or end the work once attempts ran out.

        Args:
            execution: Current execution record.
            now: Current database time.
            processing: Attempts and backoff for processing.
            finish: Attempts and backoff for provider work.

        Returns:
            The recovered record.
        """
        policy = self.policy(processing=processing, finish=finish)
        attempts = self.attempts(execution)
        if attempts >= policy.max_attempts:
            return self.exhausted(execution, now)
        return self.retry(execution, now, policy.backoff(attempts))

    def deadline_passed(
        self, execution: ExecutionRecord, now: datetime
    ) -> ExecutionRecord:
        """End overdue work; the provider is told while the report deadline is ahead.

        Args:
            execution: Current execution record.
            now: Current database time.

        Returns:
            The record after the deadline.
        """
        report_deadline = execution.terminal_report_deadline_at
        return self.fail(
            execution,
            _DEADLINE_EXCEEDED,
            now,
            report=report_deadline is not None and report_deadline > now,
        )


class Processing(Work):
    """Running the pipeline: counted by processing attempts, holds model capacity."""

    report_pending = False

    def attempts(self, execution: ExecutionRecord) -> int:
        """Processing attempts."""
        return execution.processing_attempts

    def count_attempt(self, execution: ExecutionRecord) -> ExecutionRecord:
        """One more processing attempt."""
        return replace(execution, processing_attempts=execution.processing_attempts + 1)

    def policy(self, *, processing: RetryPolicy, finish: RetryPolicy) -> RetryPolicy:
        """The processing policy."""
        return processing

    def leased_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """Running while an attempt holds the lease."""
        return ExecutionStatus.RUNNING

    def waiting_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """Queued again while the retry waits."""
        return ExecutionStatus.QUEUED

    def capacity_keys(self, execution: ExecutionRecord) -> tuple[CapacityKey, ...]:
        """The pools of the models the pipeline calls."""
        return execution.target.capacity_keys

    def exhausted(self, execution: ExecutionRecord, now: datetime) -> ExecutionRecord:
        """Fail the execution as out of processing attempts and tell the provider."""
        return self.fail(execution, _PROCESSING_EXHAUSTED, now, report=True)


class ProviderWork(Work):
    """Work the provider adapter runs: finish attempts, no model capacity, a mutation mark.

    Once the mark is set the provider may have been reached, so an attempt
    interrupted after it is never repeated.
    """

    @abstractmethod
    def outcome(self, claim: WorkClaim) -> ProviderFinishOutcome:
        """What the attempt tells the provider.

        Raises:
            RuntimeError: The claim lacks the stored result or error it needs.
        """

    @abstractmethod
    def finished_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """The status once the provider call succeeded."""

    def attempts(self, execution: ExecutionRecord) -> int:
        """Finish attempts."""
        return execution.finish_attempts

    def count_attempt(self, execution: ExecutionRecord) -> ExecutionRecord:
        """One more finish attempt."""
        return replace(execution, finish_attempts=execution.finish_attempts + 1)

    def policy(self, *, processing: RetryPolicy, finish: RetryPolicy) -> RetryPolicy:
        """The finish policy."""
        return finish

    def leased_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """Unchanged: only processing moves between queued and running."""
        return execution.status

    def waiting_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """Unchanged."""
        return execution.status

    def capacity_keys(self, execution: ExecutionRecord) -> tuple[CapacityKey, ...]:
        """None."""
        return ()

    def retry(
        self, execution: ExecutionRecord, now: datetime, backoff: timedelta
    ) -> ExecutionRecord:
        """Retry as any work; the next attempt starts without a mark."""
        return replace(
            super().retry(execution, now, backoff), finish_mutation_started=False
        )

    def interrupted(self, execution: ExecutionRecord, now: datetime) -> ExecutionRecord:
        """End work cut off after its mark: the outcome is unknown, so it is not repeated.

        A report is taken as sent.
        """
        return self.fail(execution, _OUTCOME_UNKNOWN, now, report=True)

    def lease_expired(
        self,
        execution: ExecutionRecord,
        now: datetime,
        *,
        processing: RetryPolicy,
        finish: RetryPolicy,
    ) -> ExecutionRecord:
        """Never repeat an attempt interrupted after its mark; otherwise as any work."""
        if execution.finish_mutation_started:
            return self.interrupted(execution, now)
        return super().lease_expired(
            execution, now, processing=processing, finish=finish
        )

    def deadline_passed(
        self, execution: ExecutionRecord, now: datetime
    ) -> ExecutionRecord:
        """End an attempt cut off after its mark as interrupted; otherwise as any work."""
        if execution.finish_mutation_started:
            return self.interrupted(execution, now)
        return super().deadline_passed(execution, now)


class Publication(ProviderWork):
    """Handing the result to the provider; the execution succeeds only once it lands."""

    report_pending = False

    def outcome(self, claim: WorkClaim) -> ProviderFinishOutcome:
        """Success with the stored result.

        Raises:
            RuntimeError: No result is stored.
        """
        if claim.result is None:
            raise RuntimeError("provider finish requires a durable result")
        return ProviderSuccess(claim.result, claim.target.output)

    def finished_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """Succeeded."""
        return ExecutionStatus.SUCCEEDED

    def exhausted(self, execution: ExecutionRecord, now: datetime) -> ExecutionRecord:
        """Fail the execution as out of finish attempts and tell the provider."""
        return self.fail(execution, _FINISH_EXHAUSTED, now, report=True)


@dataclass(frozen=True)
class Report(ProviderWork):
    """Telling the provider an outcome already decided; ending it changes nothing else.

    Attributes:
        tells: What the report tells the provider, from the claim.
    """

    tells: Callable[[WorkClaim], ProviderFinishOutcome]
    report_pending = True

    def outcome(self, claim: WorkClaim) -> ProviderFinishOutcome:
        """What the report tells."""
        return self.tells(claim)

    def finished_status(self, execution: ExecutionRecord) -> ExecutionStatus:
        """Unchanged: the outcome was decided before the report."""
        return execution.status

    def deadline(self, execution: ExecutionRecord) -> datetime:
        """The terminal report deadline when one was given, else the execution deadline."""
        if execution.terminal_report_deadline_at is not None:
            return execution.terminal_report_deadline_at
        return execution.deadline_at

    def fail(
        self,
        execution: ExecutionRecord,
        error: ExecutionError,
        now: datetime,
        *,
        report: bool,
    ) -> ExecutionRecord:
        """Drop the report."""
        return clear_work(execution, now)

    def exhausted(self, execution: ExecutionRecord, now: datetime) -> ExecutionRecord:
        """Drop the report."""
        return clear_work(execution, now)


def _tell_failure(claim: WorkClaim) -> ProviderFinishOutcome:
    """The stored error.

    Raises:
        RuntimeError: No error is stored.
    """
    if claim.error is None:
        raise RuntimeError("provider failure report requires a durable error")
    return ProviderFailure(claim.error)


def _tell_cancellation(claim: WorkClaim) -> ProviderFinishOutcome:
    """The cancellation."""
    return ProviderCancellation()


WORK: Mapping[WorkKind, Work] = {
    WorkKind.PROCESSING: Processing(),
    WorkKind.PROVIDER_FINISH: Publication(),
    WorkKind.PROVIDER_FAILURE_REPORT: Report(_tell_failure),
    WorkKind.PROVIDER_CANCELLATION_REPORT: Report(_tell_cancellation),
}
# Every stored kind means something, or nothing starts.
if WORK.keys() != set(WorkKind):
    raise RuntimeError("a WorkKind has no Work")


def work_of(execution: ExecutionRecord) -> Work:
    """The execution's pending work.

    Raises:
        StaleWorkClaimError: The execution has no work.
    """
    if execution.work_kind is None:
        raise StaleWorkClaimError("execution has no due work")
    return WORK[execution.work_kind]


def provider_work(kind: WorkKind | None) -> ProviderWork | None:
    """The provider work of that kind, or None for processing or no work."""
    work = WORK[kind] if kind is not None else None
    # The one place that narrows to the provider's own questions.
    return work if isinstance(work, ProviderWork) else None
