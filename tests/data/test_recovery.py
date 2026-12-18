from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock

from src.data.errors import TemporaryProviderError
from src.data.market_service import MarketService
from src.data.models import CompanyProfile
from src.data.recovery import (
    execute_recovery,
    group_contiguous_sessions,
    scan_market_coverage,
)
from src.data.trading_calendar import get_expected_trading_dates


class MockRepository:
    def __init__(self, stored_rows=None):
        self.stored_rows = list(stored_rows or [])
        self.instrument_id = "test-instrument-id"

    def get_instrument_id(self, symbol, exchange):
        return self.instrument_id

    def get_price_history_coverage(self, instrument_id):
        if not self.stored_rows:
            return None
        dates = [row["date"] for row in self.stored_rows]
        return min(dates), max(dates)

    def get_stored_price_dates(self, instrument_id, start, end):
        return {row["date"] for row in self.stored_rows if start <= row["date"] <= end}

    def get_price_history(self, instrument_id, start, end):
        rows = [row for row in self.stored_rows if start <= row["date"] <= end]
        return sorted(rows, key=lambda row: row["date"])


class MockDataService:
    def __init__(self, profile=None):
        self.profile = profile or CompanyProfile(
            symbol="RELIANCE.BSE",
            name="Reliance Industries",
            exchange="BSE",
            country="India",
            currency="INR",
        )
        self.ingest_calls = []
        self.last_request_metrics = None

    def get_company_profile(self, symbol: str) -> CompanyProfile:
        return self.profile

    def close(self):
        pass


# -------------------------------------------------------------------------
# 1. Contiguous Missing Sessions Grouping Tests
# -------------------------------------------------------------------------


def test_group_contiguous_sessions_empty():
    assert group_contiguous_sessions([], []) == []
    assert group_contiguous_sessions([], [date(2026, 9, 1)]) == []
    assert group_contiguous_sessions([date(2026, 9, 1)], []) == []


def test_group_contiguous_sessions_consecutive_days():
    expected = [
        date(2026, 9, 1),
        date(2026, 9, 2),
        date(2026, 9, 3),
        date(2026, 9, 4),
    ]
    missing = [date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3)]
    ranges = group_contiguous_sessions(missing, expected)
    assert ranges == [(date(2026, 9, 1), date(2026, 9, 3))]


def test_group_contiguous_sessions_with_internal_covered_session():
    expected = [
        date(2026, 9, 1),  # missing
        date(2026, 9, 2),  # missing
        date(2026, 9, 3),  # covered
        date(2026, 9, 4),  # missing
        date(2026, 9, 5),  # missing
    ]
    missing = [
        date(2026, 9, 1),
        date(2026, 9, 2),
        date(2026, 9, 4),
        date(2026, 9, 5),
    ]
    ranges = group_contiguous_sessions(missing, expected)
    assert ranges == [
        (date(2026, 9, 1), date(2026, 9, 2)),
        (date(2026, 9, 4), date(2026, 9, 5)),
    ]


def test_group_contiguous_sessions_across_weekend():
    # Friday Sep 4, 2026 and Monday Sep 7, 2026 are consecutive expected trading sessions
    expected = [
        date(2026, 9, 4),  # Friday
        date(2026, 9, 7),  # Monday
        date(2026, 9, 8),  # Tuesday
    ]
    missing = [date(2026, 9, 4), date(2026, 9, 7)]
    ranges = group_contiguous_sessions(missing, expected)
    assert ranges == [(date(2026, 9, 4), date(2026, 9, 7))]


# -------------------------------------------------------------------------
# 2. Coverage Scanner Tests
# -------------------------------------------------------------------------


def test_scan_coverage_empty_database():
    repository = MockRepository([])
    scan = scan_market_coverage(
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 4),
    )

    assert scan.calendar_available is True
    assert scan.calendar_status == "supported"
    assert len(scan.expected_sessions) == 4
    assert scan.previously_covered_sessions == []
    assert scan.missing_sessions == scan.expected_sessions
    assert scan.missing_before_earliest == []
    assert scan.internal_gaps == []
    assert scan.missing_after_latest == []
    assert scan.recovery_ranges == [(date(2026, 9, 1), date(2026, 9, 4))]


def test_scan_coverage_complete_coverage():
    expected_dates = get_expected_trading_dates(
        date(2026, 9, 1),
        date(2026, 9, 4),
        "BSE",
    )
    stored_rows = [
        {
            "date": dt,
            "open": Decimal(100),
            "high": Decimal(105),
            "low": Decimal(99),
            "close": Decimal(102),
            "volume": 1000,
            "adjusted_close": Decimal(102),
            "source": "test_provider",
            "retrieved_at": datetime.now(UTC),
        }
        for dt in expected_dates
    ]

    repository = MockRepository(stored_rows)
    scan = scan_market_coverage(
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 4),
    )

    assert scan.calendar_available is True
    assert scan.previously_covered_sessions == expected_dates
    assert scan.missing_sessions == []
    assert scan.recovery_ranges == []


def test_scan_coverage_missing_beginning_internal_and_ending_sessions():
    expected_dates = get_expected_trading_dates(
        date(2026, 9, 1),
        date(2026, 9, 15),
        "BSE",
    )
    # Stored rows only cover indices 3, 4 and 7, 8
    stored_dates = {
        expected_dates[3],
        expected_dates[4],
        expected_dates[7],
        expected_dates[8],
    }
    stored_rows = [
        {
            "date": dt,
            "open": Decimal(100),
            "high": Decimal(105),
            "low": Decimal(99),
            "close": Decimal(102),
            "volume": 1000,
            "adjusted_close": Decimal(102),
            "source": "test_provider",
            "retrieved_at": datetime.now(UTC),
        }
        for dt in stored_dates
    ]

    repository = MockRepository(stored_rows)
    scan = scan_market_coverage(
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 15),
    )

    earliest_stored = min(stored_dates)
    latest_stored = max(stored_dates)

    assert scan.missing_before_earliest == [
        dt for dt in scan.missing_sessions if dt < earliest_stored
    ]
    assert scan.internal_gaps == [
        dt for dt in scan.missing_sessions if earliest_stored < dt < latest_stored
    ]
    assert scan.missing_after_latest == [
        dt for dt in scan.missing_sessions if dt > latest_stored
    ]

    # Contiguous groups: [0..2], [5..6], [9..end]
    assert len(scan.recovery_ranges) == 3


def test_scan_coverage_exchange_holidays_and_special_sessions():
    # NSE has special Muhurat trading session on 2025-10-21
    # and holidays on 2025-10-22
    scan = scan_market_coverage(
        MockRepository([]),
        "RELIANCE",
        "NSE",
        date(2025, 10, 20),
        date(2025, 10, 24),
    )

    assert scan.calendar_available is True
    assert date(2025, 10, 21) in scan.expected_sessions  # special session included
    assert date(2025, 10, 22) not in scan.expected_sessions  # holiday excluded


def test_scan_coverage_unsupported_calendars():
    # Unknown exchange
    scan = scan_market_coverage(
        MockRepository([]),
        "TEST",
        "NON_EXISTENT_EXCHANGE",
        date(2026, 1, 1),
        date(2026, 1, 10),
    )
    assert scan.calendar_available is False
    assert scan.expected_sessions == []
    assert "No verified trading calendar configured" in (scan.calendar_status or "")

    # Out of supported range for NSE (verified only for 2025-2026)
    scan_nse_out_of_bounds = scan_market_coverage(
        MockRepository([]),
        "RELIANCE",
        "NSE",
        date(2024, 1, 1),
        date(2024, 1, 10),
    )
    assert scan_nse_out_of_bounds.calendar_available is False
    assert "NSE equities calendar is verified only for 2025-2026" in (
        scan_nse_out_of_bounds.calendar_status or ""
    )


# -------------------------------------------------------------------------
# 3. Recovery Engine & Persistence Verification Tests
# -------------------------------------------------------------------------


def test_execute_recovery_already_covered():
    expected_dates = get_expected_trading_dates(
        date(2026, 9, 1),
        date(2026, 9, 4),
        "BSE",
    )
    stored_rows = [
        {
            "date": dt,
            "open": Decimal(100),
            "high": Decimal(105),
            "low": Decimal(99),
            "close": Decimal(102),
            "volume": 1000,
            "adjusted_close": Decimal(102),
            "source": "test_provider",
            "retrieved_at": datetime.now(UTC),
        }
        for dt in expected_dates
    ]

    repository = MockRepository(stored_rows)
    data_service = MockDataService()
    mock_ingest = MagicMock()

    report = execute_recovery(
        data_service,
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 4),
        ingest_fn=mock_ingest,
    )

    mock_ingest.assert_not_called()
    assert report.status == "already_covered"
    assert report.expected_sessions == len(expected_dates)
    assert report.previously_covered_sessions == len(expected_dates)
    assert report.newly_recovered_sessions == 0
    assert report.remaining_missing_sessions == 0
    assert report.failed_sessions == 0


def test_execute_recovery_empty_database_success():
    expected_dates = get_expected_trading_dates(
        date(2026, 9, 1),
        date(2026, 9, 4),
        "BSE",
    )
    repository = MockRepository([])
    data_service = MockDataService()

    def fake_ingest(service, symbol, start, end):
        # Simulate successful persistence of bars into repository
        for dt in expected_dates:
            if start <= dt <= end:
                repository.stored_rows.append(
                    {
                        "date": dt,
                        "open": Decimal(100),
                        "high": Decimal(105),
                        "low": Decimal(99),
                        "close": Decimal(102),
                        "volume": 1000,
                        "adjusted_close": Decimal(102),
                        "source": "yahoo_finance",
                        "retrieved_at": datetime(2026, 9, 25, 12, 0, tzinfo=UTC),
                    }
                )

    report = execute_recovery(
        data_service,
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 4),
        ingest_fn=fake_ingest,
    )

    assert report.status == "success"
    assert report.expected_sessions == 4
    assert report.previously_covered_sessions == 0
    assert report.newly_recovered_sessions == 4
    assert report.remaining_missing_sessions == 0
    assert report.failed_sessions == 0
    assert report.recovered_dates == expected_dates
    assert report.provider_failures == []


def test_execute_recovery_persistence_verification_rejects_unpersisted():
    expected_dates = get_expected_trading_dates(
        date(2026, 9, 1),
        date(2026, 9, 4),
        "BSE",
    )
    repository = MockRepository([])
    data_service = MockDataService()

    # Ingest does NOT persist to repository (simulating write/validation failure)
    def fake_ingest(service, symbol, start, end):
        pass

    report = execute_recovery(
        data_service,
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 4),
        ingest_fn=fake_ingest,
    )

    # Persistence verification must confirm 0 recovered!
    assert report.newly_recovered_sessions == 0
    assert report.recovered_dates == []
    assert report.remaining_missing_sessions == 4
    assert report.remaining_dates == expected_dates


def test_execute_recovery_partial_provider_response():
    expected_dates = get_expected_trading_dates(
        date(2026, 9, 1),
        date(2026, 9, 4),
        "BSE",
    )
    repository = MockRepository([])
    data_service = MockDataService()

    # Provider only returns the first 2 dates out of 4
    def fake_partial_ingest(service, symbol, start, end):
        for dt in expected_dates[:2]:
            repository.stored_rows.append(
                {
                    "date": dt,
                    "open": Decimal(100),
                    "high": Decimal(105),
                    "low": Decimal(99),
                    "close": Decimal(102),
                    "volume": 1000,
                    "adjusted_close": Decimal(102),
                    "source": "alpha_vantage",
                    "retrieved_at": datetime.now(UTC),
                }
            )

    report = execute_recovery(
        data_service,
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 4),
        ingest_fn=fake_partial_ingest,
    )

    assert report.status == "partial"
    assert report.expected_sessions == 4
    assert report.previously_covered_sessions == 0
    assert report.newly_recovered_sessions == 2
    assert report.remaining_missing_sessions == 2
    assert report.failed_sessions == 0
    assert report.recovered_dates == expected_dates[:2]
    assert report.remaining_dates == expected_dates[2:]


def test_execute_recovery_provider_failure():
    expected_dates = get_expected_trading_dates(
        date(2026, 9, 1),
        date(2026, 9, 4),
        "BSE",
    )
    repository = MockRepository([])
    data_service = MockDataService()

    def fake_failing_ingest(service, symbol, start, end):
        raise TemporaryProviderError("Rate limit exceeded")

    report = execute_recovery(
        data_service,
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 4),
        ingest_fn=fake_failing_ingest,
    )

    assert report.status == "failed"
    assert report.expected_sessions == 4
    assert report.newly_recovered_sessions == 0
    assert report.remaining_missing_sessions == 0
    assert report.failed_sessions == 4
    assert report.failed_dates == expected_dates
    assert len(report.provider_failures) == 1
    assert "Rate limit exceeded" in report.provider_failures[0].error


def test_execute_recovery_mixed_ranges_success_and_failure():
    # 2 minimal ranges:
    # Sep 1-2 is missing (Range 1)
    # Sep 3 is covered
    # Sep 4 is missing (Range 2)
    expected_dates = [
        date(2026, 9, 1),
        date(2026, 9, 2),
        date(2026, 9, 3),
        date(2026, 9, 4),
    ]
    stored_rows = [
        {
            "date": date(2026, 9, 3),
            "open": Decimal(100),
            "high": Decimal(105),
            "low": Decimal(99),
            "close": Decimal(102),
            "volume": 1000,
            "adjusted_close": Decimal(102),
            "source": "alpha_vantage",
            "retrieved_at": datetime.now(UTC),
        }
    ]
    repository = MockRepository(stored_rows)
    data_service = MockDataService()

    # Range 1 succeeds, Range 2 fails
    def fake_mixed_ingest(service, symbol, start, end):
        if start == date(2026, 9, 1):
            repository.stored_rows.append(
                {
                    "date": date(2026, 9, 1),
                    "open": Decimal(100),
                    "high": Decimal(105),
                    "low": Decimal(99),
                    "close": Decimal(102),
                    "volume": 1000,
                    "adjusted_close": Decimal(102),
                    "source": "alpha_vantage",
                    "retrieved_at": datetime.now(UTC),
                }
            )
            repository.stored_rows.append(
                {
                    "date": date(2026, 9, 2),
                    "open": Decimal(101),
                    "high": Decimal(106),
                    "low": Decimal(100),
                    "close": Decimal(103),
                    "volume": 1000,
                    "adjusted_close": Decimal(103),
                    "source": "alpha_vantage",
                    "retrieved_at": datetime.now(UTC),
                }
            )
        elif start == date(2026, 9, 4):
            raise TemporaryProviderError("Network timeout on range 2")

    report = execute_recovery(
        data_service,
        repository,
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 4),
        ingest_fn=fake_mixed_ingest,
    )

    assert report.status == "partial"
    assert report.expected_sessions == len(expected_dates)
    assert report.previously_covered_sessions == 1
    assert report.newly_recovered_sessions == 2
    assert report.recovered_dates == [date(2026, 9, 1), date(2026, 9, 2)]
    assert report.failed_sessions == 1
    assert report.failed_dates == [date(2026, 9, 4)]
    assert len(report.provider_failures) == 1


def test_execute_recovery_unsupported_calendar():
    repository = MockRepository([])
    data_service = MockDataService()

    report = execute_recovery(
        data_service,
        repository,
        "TEST",
        "INVALID_EXCHANGE",
        date(2026, 1, 1),
        date(2026, 1, 10),
    )

    assert report.status == "unsupported_calendar"
    assert report.calendar_available is False
    assert report.expected_sessions == 0
    assert report.newly_recovered_sessions == 0


def test_market_service_recover_price_history_integration():
    expected_dates = get_expected_trading_dates(
        date(2026, 9, 1),
        date(2026, 9, 4),
        "BSE",
    )
    repository = MockRepository([])
    data_service = MockDataService()
    service = MarketService(data_service, repository)

    def fake_ingest(ds, symbol, start, end):
        for dt in expected_dates:
            repository.stored_rows.append(
                {
                    "date": dt,
                    "open": Decimal(100),
                    "high": Decimal(105),
                    "low": Decimal(99),
                    "close": Decimal(102),
                    "volume": 1000,
                    "adjusted_close": Decimal(102),
                    "source": "yahoo_finance",
                    "retrieved_at": datetime.now(UTC),
                }
            )

    from unittest.mock import patch

    with patch("src.data.recovery.ingest_price_history", side_effect=fake_ingest):
        report = service.recover_price_history(
            "RELIANCE.BSE",
            date(2026, 9, 1),
            date(2026, 9, 4),
        )

    assert report.status == "success"
    assert report.newly_recovered_sessions == 4

    # Alias check
    with patch("src.data.recovery.ingest_price_history", side_effect=fake_ingest):
        alias_report = service.recover_history(
            "RELIANCE.BSE",
            date(2026, 9, 1),
            date(2026, 9, 4),
        )

    assert alias_report.status == "already_covered"
