from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

from src.data.errors import TemporaryProviderError
from src.data.market_service import MarketService
from src.data.models import CompanyProfile, PriceBar
from src.data.trading_calendar import get_expected_trading_dates


class FakeDataService:
    def __init__(self):
        self.price_history_calls = 0
        self.profile_calls = 0

    def get_company_profile(self, symbol: str) -> CompanyProfile:
        self.profile_calls += 1
        return CompanyProfile(
            symbol="RELIANCE.BSE",
            name="RELIANCE",
            exchange="BSE",
            country="India",
            currency="INR",
        )

    def get_price_history(self, symbol, start, end):
        self.price_history_calls += 1

        return [
            PriceBar(
                symbol="RELIANCE:BSE",
                date=date(2026, 9, 24),
                open=Decimal(1238),
                high=Decimal(1250),
                low=Decimal(1230),
                close=Decimal(1245),
                volume=100000,
                adjusted_close=Decimal(1245),
                source="fake_provider",
                retrieved_at=datetime(2026, 9, 25),
            )
        ]

    def close(self):
        pass


class FakeRepository:
    def __init__(self, stored_rows=None):
        self.stored_rows = stored_rows or []
        self.instrument_id = "test-instrument"
        self.missing_dates_exchange_calls = []

    def get_instrument_id(self, symbol, exchange):
        return self.instrument_id

    def get_price_history_coverage(self, instrument_id):
        if not self.stored_rows:
            return None

        dates = [row["date"] for row in self.stored_rows]

        return min(dates), max(dates)

    def get_latest_price_retrieved_at(self, instrument_id, price_date):
        timestamps = [
            row["retrieved_at"]
            for row in self.stored_rows
            if row["date"] == price_date and row.get("retrieved_at") is not None
        ]
        return max(timestamps) if timestamps else None

    def get_price_history(self, instrument_id, start, end):
        rows = [row for row in self.stored_rows if start <= row["date"] <= end]

        return sorted(
            rows,
            key=lambda row: row["date"],
        )

    def get_missing_expected_price_dates(
        self,
        instrument_id,
        start,
        end,
        exchange=None,
    ):
        self.missing_dates_exchange_calls.append(exchange)

        stored_dates = {
            row["date"] for row in self.stored_rows if start <= row["date"] <= end
        }

        expected_dates = get_expected_trading_dates(
            start,
            end,
            exchange,
        )

        return [value for value in expected_dates if value not in stored_dates]


def test_market_service_returns_stored_data_without_provider_fetch():
    stored_rows = [
        {
            "date": date(2026, 9, 24),
            "open": Decimal(1238),
            "high": Decimal(1250),
            "low": Decimal(1230),
            "close": Decimal(1245),
            "volume": 100000,
            "adjusted_close": Decimal(1245),
            "source": "alpha_vantage",
            "retrieved_at": datetime.now(UTC),
        }
    ]

    data_service = FakeDataService()
    repository = FakeRepository(stored_rows)

    service = MarketService(data_service, repository)

    result = service.get_price_history(
        "RELIANCE:BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
    )

    assert len(result) == 1
    assert result[0].close == Decimal(1245)
    assert result[0].source == "alpha_vantage"
    assert repository.missing_dates_exchange_calls == ["BSE"]

    # Critical database-first behavior:
    # existing database data should prevent a provider call.
    assert data_service.price_history_calls == 0


def test_market_service_fetches_when_database_has_no_data():
    data_service = FakeDataService()
    repository = FakeRepository([])

    service = MarketService(data_service, repository)

    stored_row = {
        "date": date(2026, 9, 24),
        "open": Decimal(1238),
        "high": Decimal(1250),
        "low": Decimal(1230),
        "close": Decimal(1245),
        "volume": 100000,
        "adjusted_close": Decimal(1245),
        "source": "fake_provider",
        "retrieved_at": datetime(2026, 9, 25),
    }

    def fake_ingest(*args, **kwargs):
        repository.stored_rows = [stored_row]
        return 1

    with patch(
        "src.data.market_service.ingest_price_history",
        side_effect=fake_ingest,
    ):
        result = service.get_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 1),
            date(2026, 9, 24),
        )

    assert len(result) == 1
    assert result[0].close == Decimal(1245)
    assert result[0].source == "fake_provider"


def test_market_service_triggers_ingestion_when_internal_gap_exists():
    stored_rows = [
        {
            "date": date(2026, 9, 14),
            "open": Decimal(100),
            "high": Decimal(110),
            "low": Decimal(95),
            "close": Decimal(105),
            "volume": 1000,
            "adjusted_close": Decimal(105),
            "source": "fake_provider",
            "retrieved_at": datetime(2026, 9, 25),
        },
        {
            "date": date(2026, 9, 16),
            "open": Decimal(106),
            "high": Decimal(112),
            "low": Decimal(103),
            "close": Decimal(110),
            "volume": 1200,
            "adjusted_close": Decimal(110),
            "source": "fake_provider",
            "retrieved_at": datetime(2026, 9, 25),
        },
    ]

    data_service = FakeDataService()
    repository = FakeRepository(stored_rows)

    service = MarketService(data_service, repository)

    def fake_ingest(*args, **kwargs):
        repository.stored_rows.append(
            {
                "date": date(2026, 9, 15),
                "open": Decimal(105),
                "high": Decimal(111),
                "low": Decimal(102),
                "close": Decimal(108),
                "volume": 1100,
                "adjusted_close": Decimal(108),
                "source": "fake_provider",
                "retrieved_at": datetime(2026, 9, 25),
            }
        )
        return 1

    with patch(
        "src.data.market_service.ingest_price_history",
        side_effect=fake_ingest,
    ) as mock_ingest:
        result = service.get_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 14),
            date(2026, 9, 16),
        )

    mock_ingest.assert_called_once()

    assert len(result) == 3
    assert [bar.date for bar in result] == [
        date(2026, 9, 14),
        date(2026, 9, 15),
        date(2026, 9, 16),
    ]


def test_market_service_refreshes_stale_cached_data():
    stored_rows = [
        {
            "date": date(2026, 9, 24),
            "open": Decimal(1238),
            "high": Decimal(1250),
            "low": Decimal(1230),
            "close": Decimal(1245),
            "volume": 100000,
            "adjusted_close": Decimal(1245),
            "source": "alpha_vantage",
            "retrieved_at": datetime(2026, 9, 25, tzinfo=UTC),
        }
    ]

    data_service = FakeDataService()
    repository = FakeRepository(stored_rows)
    service = MarketService(data_service, repository)

    def fake_ingest(*args, **kwargs):
        repository.stored_rows[0]["close"] = Decimal(1260)
        repository.stored_rows[0]["retrieved_at"] = datetime.now(UTC)
        return 1

    with patch(
        "src.data.market_service.ingest_price_history",
        side_effect=fake_ingest,
    ) as mock_ingest:
        result = service.get_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 24),
            date(2026, 9, 24),
        )

    mock_ingest.assert_called_once()
    assert result[0].close == Decimal(1260)


def test_market_service_returns_cached_data_when_stale_refresh_fails():
    stored_rows = [
        {
            "date": date(2026, 9, 24),
            "open": Decimal(1238),
            "high": Decimal(1250),
            "low": Decimal(1230),
            "close": Decimal(1245),
            "volume": 100000,
            "adjusted_close": Decimal(1245),
            "source": "alpha_vantage",
            "retrieved_at": datetime(2026, 9, 25, tzinfo=UTC),
        }
    ]

    data_service = FakeDataService()
    repository = FakeRepository(stored_rows)
    service = MarketService(data_service, repository)

    def provider_refresh_failure(*args, **kwargs):
        try:
            raise TemporaryProviderError("Provider unavailable")
        except TemporaryProviderError as provider_error:
            raise RuntimeError(
                "All providers failed for price_history"
            ) from provider_error

    with patch(
        "src.data.market_service.ingest_price_history",
        side_effect=provider_refresh_failure,
    ) as mock_ingest:
        result = service.get_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 24),
            date(2026, 9, 24),
        )

    mock_ingest.assert_called_once()
    assert len(result) == 1
    assert result[0].close == Decimal(1245)


def test_market_service_refreshes_cache_with_missing_retrieval_timestamp():
    stored_rows = [
        {
            "date": date(2026, 9, 24),
            "open": Decimal(1238),
            "high": Decimal(1250),
            "low": Decimal(1230),
            "close": Decimal(1245),
            "volume": 100000,
            "adjusted_close": Decimal(1245),
            "source": "alpha_vantage",
            "retrieved_at": None,
        }
    ]

    data_service = FakeDataService()
    repository = FakeRepository(stored_rows)
    service = MarketService(data_service, repository)

    def fake_ingest(*args, **kwargs):
        repository.stored_rows[0]["retrieved_at"] = datetime.now(UTC)
        repository.stored_rows[0]["close"] = Decimal(1270)
        return 1

    with patch(
        "src.data.market_service.ingest_price_history",
        side_effect=fake_ingest,
    ) as mock_ingest:
        result = service.get_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 24),
            date(2026, 9, 24),
        )

    mock_ingest.assert_called_once()
    assert result[0].close == Decimal(1270)


def test_market_service_propagates_unrelated_refresh_runtime_error():
    stored_rows = [
        {
            "date": date(2026, 9, 24),
            "open": Decimal(1238),
            "high": Decimal(1250),
            "low": Decimal(1230),
            "close": Decimal(1245),
            "volume": 100000,
            "adjusted_close": Decimal(1245),
            "source": "alpha_vantage",
            "retrieved_at": datetime(2026, 9, 25, tzinfo=UTC),
        }
    ]

    service = MarketService(
        FakeDataService(),
        FakeRepository(stored_rows),
    )

    with (
        patch(
            "src.data.market_service.ingest_price_history",
            side_effect=RuntimeError("Unexpected application failure"),
        ),
        pytest.raises(RuntimeError, match="Unexpected application failure"),
    ):
        service.get_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 24),
            date(2026, 9, 24),
        )


def test_market_service_propagates_database_read_error():
    stored_rows = [
        {
            "date": date(2026, 9, 24),
            "open": Decimal(1238),
            "high": Decimal(1250),
            "low": Decimal(1230),
            "close": Decimal(1245),
            "volume": 100000,
            "adjusted_close": Decimal(1245),
            "source": "alpha_vantage",
            "retrieved_at": datetime.now(UTC),
        }
    ]

    repository = FakeRepository(stored_rows)
    service = MarketService(FakeDataService(), repository)

    with (
        patch.object(
            repository,
            "get_price_history",
            side_effect=RuntimeError("Database read failed"),
        ),
        pytest.raises(RuntimeError, match="Database read failed"),
    ):
        service.get_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 24),
            date(2026, 9, 24),
        )


def test_market_service_refreshes_future_dated_cache_timestamp():
    stored_rows = [
        {
            "date": date(2026, 9, 24),
            "open": Decimal(1238),
            "high": Decimal(1250),
            "low": Decimal(1230),
            "close": Decimal(1245),
            "volume": 100000,
            "adjusted_close": Decimal(1245),
            "source": "alpha_vantage",
            "retrieved_at": datetime.now(UTC) + timedelta(days=2),
        }
    ]

    repository = FakeRepository(stored_rows)
    service = MarketService(FakeDataService(), repository)

    def fake_ingest(*args, **kwargs):
        repository.stored_rows[0]["close"] = Decimal(1290)
        repository.stored_rows[0]["retrieved_at"] = datetime.now(UTC)
        return 1

    with patch(
        "src.data.market_service.ingest_price_history",
        side_effect=fake_ingest,
    ) as mock_ingest:
        result = service.get_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 24),
            date(2026, 9, 24),
        )

    mock_ingest.assert_called_once()
    assert result[0].close == Decimal(1290)


def test_market_service_recover_price_history():
    stored_rows = []
    repository = FakeRepository(stored_rows)
    data_service = FakeDataService()
    service = MarketService(data_service, repository)

    def fake_ingest(ds, symbol, start, end):
        repository.stored_rows.append(
            {
                "date": date(2026, 9, 24),
                "open": Decimal(1238),
                "high": Decimal(1250),
                "low": Decimal(1230),
                "close": Decimal(1245),
                "volume": 100000,
                "adjusted_close": Decimal(1245),
                "source": "fake_provider",
                "retrieved_at": datetime.now(UTC),
            }
        )
        return 1

    with patch("src.data.recovery.ingest_price_history", side_effect=fake_ingest):
        report = service.recover_price_history(
            "RELIANCE:BSE",
            date(2026, 9, 24),
            date(2026, 9, 24),
        )

    assert report.status == "success"
    assert report.newly_recovered_sessions == 1
    assert report.recovered_dates == [date(2026, 9, 24)]

    # Test alias recover_history
    alias_report = service.recover_history(
        "RELIANCE:BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
    )
    assert alias_report.status == "already_covered"


def test_get_price_quality_report_is_read_only_and_does_not_ingest():
    """Quality reporting must only inspect stored rows, never calling price ingestion or mutating DB."""
    repository = FakeRepository()
    data_service = FakeDataService()
    service = MarketService(data_service, repository)

    initial_price_history_calls = data_service.price_history_calls
    initial_rows_count = len(repository.stored_rows)

    with patch("src.data.market_service.ingest_price_history") as mock_ingest:
        report = service.get_price_quality_report(
            "RELIANCE:BSE",
            date(2026, 9, 24),
            date(2026, 9, 24),
        )
        assert mock_ingest.call_count == 0

    assert data_service.price_history_calls == initial_price_history_calls
    assert len(repository.stored_rows) == initial_rows_count
    assert report["observation_count"] == 0
    assert report["status"] == "no_data"
