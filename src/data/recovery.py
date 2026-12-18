from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from src.data.ingestion import ingest_price_history
from src.data.trading_calendar import (
    UnsupportedTradingCalendarError,
    get_expected_trading_dates,
)

if TYPE_CHECKING:
    from src.data.service import DataService
    from src.storage.repositories.market import MarketRepository

logger = logging.getLogger(__name__)


@dataclass
class ProviderFailureDetail:
    """Diagnostic details for a failed provider recovery attempt."""

    start: date
    end: date
    error: str
    provider: str | None = None

@dataclass
class CoverageScanResult:
    """Outcome of full-range historical trading session coverage scanning."""

    symbol: str
    exchange: str | None
    start: date
    end: date
    calendar_available: bool
    calendar_status: str | None
    expected_sessions: list[date] = field(default_factory=list)
    previously_covered_sessions: list[date] = field(default_factory=list)
    missing_sessions: list[date] = field(default_factory=list)
    missing_before_earliest: list[date] = field(default_factory=list)
    internal_gaps: list[date] = field(default_factory=list)
    missing_after_latest: list[date] = field(default_factory=list)
    recovery_ranges: list[tuple[date, date]] = field(default_factory=list)


@dataclass
class HistoricalRecoveryReport:
    """Result of historical data recovery with persistence verification."""

    symbol: str
    exchange: str | None
    start: date
    end: date
    status: Literal[
        "success",
        "partial",
        "failed",
        "already_covered",
        "unsupported_calendar",
    ]
    expected_sessions: int
    previously_covered_sessions: int
    newly_recovered_sessions: int
    remaining_missing_sessions: int
    failed_sessions: int
    calendar_available: bool
    calendar_status: str | None = None
    recovered_dates: list[date] = field(default_factory=list)
    remaining_dates: list[date] = field(default_factory=list)
    failed_dates: list[date] = field(default_factory=list)
    provider_failures: list[ProviderFailureDetail] = field(default_factory=list)
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert the report to a dictionary compatible with API serialization."""
        return {
            "symbol": self.symbol,
            "exchange": self.exchange,
            "start": self.start,
            "end": self.end,
            "status": self.status,
            "expected_sessions": self.expected_sessions,
            "previously_covered_sessions": self.previously_covered_sessions,
            "newly_recovered_sessions": self.newly_recovered_sessions,
            "remaining_missing_sessions": self.remaining_missing_sessions,
            "failed_sessions": self.failed_sessions,
            "calendar_available": self.calendar_available,
            "calendar_status": self.calendar_status,
            "recovered_dates": self.recovered_dates,
            "remaining_dates": self.remaining_dates,
            "failed_dates": self.failed_dates,
            "provider_failures": [
                {
                    "provider": failure.provider,
                    "start": failure.start,
                    "end": failure.end,
                    "error": failure.error,
                }
                for failure in self.provider_failures
            ],
            "message": self.message,
        }


def group_contiguous_sessions(
    missing_dates: list[date],
    expected_dates: list[date],
) -> list[tuple[date, date]]:
    """Group contiguous missing trading sessions into minimal recovery ranges."""
    if not missing_dates or not expected_dates:
        return []

    expected_indices = {dt: idx for idx, dt in enumerate(expected_dates)}
    sorted_missing = sorted(set(missing_dates))

    ranges: list[tuple[date, date]] = []
    current_group: list[date] = []

    for current in sorted_missing:
        current_idx = expected_indices.get(current)
        if current_idx is None:
            continue

        if not current_group:
            current_group = [current]
            continue

        prev_idx = expected_indices[current_group[-1]]
        if current_idx == prev_idx + 1:
            current_group.append(current)
        else:
            ranges.append((current_group[0], current_group[-1]))
            current_group = [current]

    if current_group:
        ranges.append((current_group[0], current_group[-1]))

    return ranges


def scan_market_coverage(
    repository: MarketRepository,
    symbol: str,
    exchange: str | None,
    start: date,
    end: date,
) -> CoverageScanResult:
    """Scan trading session coverage across the entire requested range.

    Identifies missing sessions before earliest observation, internal gaps,
    and missing sessions after latest observation without approximating
    unsupported calendars.
    """
    try:
        expected_dates = get_expected_trading_dates(
            start,
            end,
            exchange,
            allow_weekday_approximation=False,
        )
        calendar_available = True
        calendar_status = "supported"
    except UnsupportedTradingCalendarError as exc:
        return CoverageScanResult(
            symbol=symbol,
            exchange=exchange,
            start=start,
            end=end,
            calendar_available=False,
            calendar_status=str(exc),
        )

    instrument_id = repository.get_instrument_id(symbol, exchange)

    stored_dates: set[date] = set()
    coverage: tuple[date, date] | None = None

    if instrument_id is not None:
        if hasattr(repository, "get_stored_price_dates"):
            stored_dates = repository.get_stored_price_dates(
                instrument_id,
                start,
                end,
            )
        else:
            rows = repository.get_price_history(instrument_id, start, end)
            stored_dates = {row["date"] for row in rows}

        coverage = repository.get_price_history_coverage(instrument_id)

    previously_covered = [dt for dt in expected_dates if dt in stored_dates]
    missing_sessions = [dt for dt in expected_dates if dt not in stored_dates]

    missing_before_earliest: list[date] = []
    internal_gaps: list[date] = []
    missing_after_latest: list[date] = []

    if coverage is not None:
        earliest_stored, latest_stored = coverage
        for dt in missing_sessions:
            if dt < earliest_stored:
                missing_before_earliest.append(dt)
            elif earliest_stored < dt < latest_stored:
                internal_gaps.append(dt)
            elif dt > latest_stored:
                missing_after_latest.append(dt)

    recovery_ranges = group_contiguous_sessions(missing_sessions, expected_dates)

    return CoverageScanResult(
        symbol=symbol,
        exchange=exchange,
        start=start,
        end=end,
        calendar_available=calendar_available,
        calendar_status=calendar_status,
        expected_sessions=expected_dates,
        previously_covered_sessions=previously_covered,
        missing_sessions=missing_sessions,
        missing_before_earliest=missing_before_earliest,
        internal_gaps=internal_gaps,
        missing_after_latest=missing_after_latest,
        recovery_ranges=recovery_ranges,
    )


def execute_recovery(
    data_service: DataService,
    repository: MarketRepository,
    symbol: str,
    exchange: str | None,
    start: date,
    end: date,
    ingest_fn: Callable[..., Any] | None = None,
    query_symbol: str | None = None,
) -> HistoricalRecoveryReport:
    """Execute historical recovery with persistence verification."""
    reported_symbol = query_symbol or symbol
    scan = scan_market_coverage(repository, symbol, exchange, start, end)

    if not scan.calendar_available:
        return HistoricalRecoveryReport(
            symbol=reported_symbol,
            exchange=exchange,
            start=start,
            end=end,
            status="unsupported_calendar",
            expected_sessions=0,
            previously_covered_sessions=len(scan.previously_covered_sessions),
            newly_recovered_sessions=0,
            remaining_missing_sessions=0,
            failed_sessions=0,
            calendar_available=False,
            calendar_status=scan.calendar_status,
            message=f"Trading calendar is unsupported: {scan.calendar_status}",
        )

    expected_count = len(scan.expected_sessions)
    previously_covered_count = len(scan.previously_covered_sessions)

    if not scan.missing_sessions:
        return HistoricalRecoveryReport(
            symbol=reported_symbol,
            exchange=exchange,
            start=start,
            end=end,
            status="already_covered",
            expected_sessions=expected_count,
            previously_covered_sessions=previously_covered_count,
            newly_recovered_sessions=0,
            remaining_missing_sessions=0,
            failed_sessions=0,
            calendar_available=True,
            calendar_status=scan.calendar_status,
            message="Historical data for this date range is already fully covered.",
        )

    initial_missing_set = set(scan.missing_sessions)
    newly_recovered_dates: list[date] = []
    failed_dates: list[date] = []
    remaining_dates: list[date] = []
    provider_failures: list[ProviderFailureDetail] = []

    ingest = ingest_fn or ingest_price_history
    fetch_symbol = query_symbol or symbol

    for range_start, range_end in scan.recovery_ranges:
        range_missing_sessions = [
            dt for dt in scan.missing_sessions if range_start <= dt <= range_end
        ]

        range_error: Exception | None = None
        try:
            ingest(data_service, fetch_symbol, range_start, range_end)
        except Exception as exc:
            range_error = exc
            provider_name = None
            metrics = getattr(data_service, "last_request_metrics", None)
            if metrics:
                provider_name = getattr(metrics, "provider", None)

            provider_failures.append(
                ProviderFailureDetail(
                    provider=provider_name,
                    start=range_start,
                    end=range_end,
                    error=str(exc),
                )
            )
            logger.warning(
                "Historical recovery range failed: symbol=%s start=%s end=%s error=%s",
                fetch_symbol,
                range_start,
                range_end,
                str(exc),
            )

        # Persistence verification: re-read stored records from the database.
        instrument_id = repository.get_instrument_id(symbol, exchange)
        if instrument_id is None and query_symbol and query_symbol != symbol:
            instrument_id = repository.get_instrument_id(query_symbol, exchange)

        persisted_dates_in_range: set[date] = set()
        if instrument_id is not None:
            if hasattr(repository, "get_stored_price_dates"):
                persisted_dates_in_range = repository.get_stored_price_dates(
                    instrument_id,
                    range_start,
                    range_end,
                )
            else:
                persisted_rows = repository.get_price_history(
                    instrument_id,
                    range_start,
                    range_end,
                )
                persisted_dates_in_range = {row["date"] for row in persisted_rows}

        for session_date in range_missing_sessions:
            if session_date in persisted_dates_in_range:
                # Counted as recovered only when persisted data confirms existence.
                newly_recovered_dates.append(session_date)
            elif range_error is not None:
                # Range recovery attempt failed with a provider/system error.
                failed_dates.append(session_date)
            else:
                # Provider responded without error but did not return data for this date.
                remaining_dates.append(session_date)

    newly_recovered_dates = sorted(set(newly_recovered_dates))
    remaining_dates = sorted(set(remaining_dates))
    failed_dates = sorted(set(failed_dates))

    total_missing = len(initial_missing_set)
    recovered_count = len(newly_recovered_dates)
    failed_count = len(failed_dates)
    remaining_count = len(remaining_dates)

    if recovered_count == total_missing:
        status: Literal["success", "partial", "failed"] = "success"
        message = f"Successfully recovered all {recovered_count} missing session(s)."
    elif recovered_count > 0:
        status = "partial"
        message = (
            f"Partially recovered {recovered_count} of {total_missing} session(s). "
            f"{remaining_count} remaining, {failed_count} failed."
        )
    elif failed_count > 0:
        status = "failed"
        message = f"Recovery failed for all {failed_count} missing session(s) due to provider errors."
    else:
        status = "partial"
        message = f"No sessions recovered. {remaining_count} session(s) not provided by provider."

    return HistoricalRecoveryReport(
        symbol=reported_symbol,
        exchange=exchange,
        start=start,
        end=end,
        status=status,
        expected_sessions=expected_count,
        previously_covered_sessions=previously_covered_count,
        newly_recovered_sessions=recovered_count,
        remaining_missing_sessions=remaining_count,
        failed_sessions=failed_count,
        calendar_available=True,
        calendar_status=scan.calendar_status,
        recovered_dates=newly_recovered_dates,
        remaining_dates=remaining_dates,
        failed_dates=failed_dates,
        provider_failures=provider_failures,
        message=message,
    )
