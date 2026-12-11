"""Settling an attempt's outcome: success, retry or failure."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, assert_never

from model_service.contracts.scheduling import ExecutionError, ExecutionStatus
from model_service.control_plane.scheduler.internal_state import (
    ExecutionRecord,
    ProcessingFailed,
    ProcessingRejected,
    ProcessingSucceeded,
    ProviderFinishFailed,
    ProviderFinishSucceeded,
    StaleWorkClaimError,
    WorkKind,
)
from model_service.control_plane.scheduler.status import ExecutionErrorCode
from model_service.control_plane.scheduler.transitions.common import (
    SettlementAccepted,
    SettlementDecision,
    SettlementRejected,
    SettlementRejection,
    require_kind,
)
from model_service.control_plane.scheduler.transitions.work import (
    provider_work,
    work_of,
)


if TYPE_CHECKING:
    from datetime import datetime

    from model_service.contracts.result import RunResult
    from model_service.control_plane.scheduler.internal_state import (
        RetryPolicy,
        Settlement,
    )
    from model_service.control_plane.scheduler.transitions.expiry import (
        ExpiryTransitions,
    )
    from model_service.control_plane.scheduler.transitions.work import (
        ProviderWork,
        Work,
    )


class AttemptOutcomeTransitions:
    """Settling an attempt's outcome: success, retry or failure."""

    def __init__(
        self,
        processing_policy: RetryPolicy,
        finish_policy: RetryPolicy,
        expiry: ExpiryTransitions,
    ) -> None:
        """Keep the retry policies and the expiry rules a settlement past its deadline applies.

        Args:
            processing_policy: Attempts and backoff for processing.
            finish_policy: Attempts and backoff for provider finish and reports.
            expiry: Deadline and lease-recovery rules.
        """
        self._processing_policy = processing_policy
        self._finish_policy = finish_policy
        self._expiry = expiry

    def decide_settlement(
        self,
        execution: ExecutionRecord,
        fencing_token: str,
        settlement: Settlement,
        now: datetime,
    ) -> SettlementDecision:
        """Check token, deadline, and lease before applying an outcome.

        A deadline update is kept even when the settlement is rejected, so the caller
        persists it before reporting the rejection.

        Args:
            execution: Current execution record.
            fencing_token: Token of the settling attempt.
            settlement: Outcome of the attempt.
            now: Current database time.

        Returns:
            The state update and the rejection reason, if any.

        Raises:
            StaleWorkClaimError: The outcome does not fit the claimed work kind, or the execution has no work.
            AssertionError: The settlement type is unknown.
        """
        if execution.fencing_token != fencing_token:
            return SettlementRejected(SettlementRejection.STALE_CLAIM)
        if work_of(execution).deadline(execution) <= now:
            return SettlementRejected(
                SettlementRejection.DEADLINE_EXCEEDED,
                self._expiry.deadline(execution, now),
            )
        if execution.lease_expires_at is None or execution.lease_expires_at <= now:
            return SettlementRejected(SettlementRejection.STALE_CLAIM)
        return SettlementAccepted(self.settle(execution, settlement, now))

    def mark_finish_mutation_started(
        self,
        execution: ExecutionRecord,
        fencing_token: str,
        now: datetime,
    ) -> ExecutionRecord:
        """Validate a live provider claim and mark that an external write is about to begin.

        After the mark, an interrupted publication becomes outcome-unknown instead of being retried.

        Args:
            execution: Current execution record.
            fencing_token: Token of the provider attempt.
            now: Current database time.

        Returns:
            The record with finish_mutation_started set.

        Raises:
            StaleWorkClaimError: The claim is not provider work, its token or lease is no longer current, or its deadline passed.
        """
        work = _provider_work(execution)
        if (
            execution.fencing_token != fencing_token
            or execution.lease_expires_at is None
            or execution.lease_expires_at <= now
            or work.deadline(execution) <= now
        ):
            raise StaleWorkClaimError("provider finish claim is no longer current")
        return replace(execution, finish_mutation_started=True, updated_at=now)

    def settle(
        self,
        execution: ExecutionRecord,
        settlement: Settlement,
        now: datetime,
    ) -> ExecutionRecord:
        """Advance processing or provider work according to its outcome and retry policy.

        Backpressure rejections do not count as attempts. A publication that failed or
        whose outcome is unknown queues a failure report, since an external job must not
        stay open.

        Args:
            execution: Current execution record.
            settlement: Outcome of the attempt.
            now: Current database time.

        Returns:
            The record after the outcome.

        Raises:
            StaleWorkClaimError: The outcome does not fit the work kind.
        """
        match settlement:
            case ProcessingSucceeded():
                require_kind(execution, WorkKind.PROCESSING)
                return replace(
                    execution,
                    status=ExecutionStatus.RUNNING,
                    result=settlement.result,
                    work_kind=WorkKind.PROVIDER_FINISH,
                    next_attempt_at=now,
                    lease_owner=None,
                    fencing_token=None,
                    lease_expires_at=None,
                    updated_at=now,
                )
            case ProcessingRejected():
                require_kind(execution, WorkKind.PROCESSING)
                rejection_count = execution.processing_rejections + 1
                backoff = self._processing_policy.backoff(rejection_count)
                if settlement.retry_after is not None:
                    backoff = max(backoff, settlement.retry_after)
                return replace(
                    execution,
                    status=ExecutionStatus.QUEUED,
                    processing_attempts=execution.processing_attempts - 1,
                    processing_rejections=rejection_count,
                    next_attempt_at=min(now + backoff, execution.deadline_at),
                    lease_owner=None,
                    fencing_token=None,
                    lease_expires_at=None,
                    updated_at=now,
                )
            case ProcessingFailed():
                require_kind(execution, WorkKind.PROCESSING)
                return self._failed(
                    work_of(execution),
                    execution,
                    settlement.retryable,
                    settlement.error,
                    now,
                )
            case ProviderFinishSucceeded():
                return replace(
                    execution,
                    status=_provider_work(execution).finished_status(execution),
                    result=_published(execution.result, settlement.result),
                    work_kind=None,
                    next_attempt_at=None,
                    lease_owner=None,
                    fencing_token=None,
                    lease_expires_at=None,
                    updated_at=now,
                )
            case ProviderFinishFailed():
                return self._failed(
                    _provider_work(execution),
                    execution,
                    settlement.retryable and not settlement.outcome_unknown,
                    settlement.error,
                    now,
                )
            case _:
                assert_never(settlement)

    def _failed(
        self,
        work: Work,
        execution: ExecutionRecord,
        retryable: bool,
        error: ExecutionError,
        now: datetime,
    ) -> ExecutionRecord:
        """Retry a failed attempt while its policy allows, else end the work and tell the provider.

        Args:
            work: The execution's work.
            execution: Current execution record.
            retryable: Whether another attempt may run.
            error: Why the attempt failed.
            now: Current database time.

        Returns:
            The record after the failure.
        """
        policy = work.policy(
            processing=self._processing_policy, finish=self._finish_policy
        )
        attempts = work.attempts(execution)
        if retryable and attempts < policy.max_attempts:
            return work.retry(execution, now, policy.backoff(attempts))
        return work.fail(execution, error, now, report=True)

    def unreadable(self, execution: ExecutionRecord, now: datetime) -> ExecutionRecord:
        """End an execution whose provider context cannot be decrypted; nothing can report it.

        One that already ended, and only had a report due, keeps its outcome.

        Args:
            execution: Current execution record.
            now: Current database time.

        Returns:
            The failed record with no pending work, or the ended record with its work cleared.

        Raises:
            StaleWorkClaimError: The execution has no work.
        """
        return work_of(execution).fail(
            execution,
            ExecutionError(
                code=ExecutionErrorCode.PROTECTED_CONTEXT_UNREADABLE,
                message="the execution's stored provider context cannot be read",
            ),
            now,
            report=False,
        )


def _provider_work(execution: ExecutionRecord) -> ProviderWork:
    """The execution's provider work, for the mark and provider settlements.

    Raises:
        StaleWorkClaimError: The execution has no provider work.
    """
    work = provider_work(execution.work_kind)
    if work is None:
        raise StaleWorkClaimError("claim is not provider work")
    return work


def _published(
    stored: RunResult | None, published: RunResult | None
) -> RunResult | None:
    """The result after a provider's finish, which may have moved the outputs.

    Args:
        stored: The result processing returned.
        published: The provider's replacement, or None if it kept the result.

    Returns:
        The replacement's outputs with what processing ran, which only
        processing knows.
    """
    if published is None:
        return stored
    if stored is None:
        return published
    return replace(published, models=stored.models)
