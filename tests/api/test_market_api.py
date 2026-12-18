from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from src.api import market
from src.api.protection import in_flight_recovery, rate_limiter
from src.config.settings import settings
from src.data.errors import (
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderInvalidRequestError,
    ProviderServerError,
    RateLimitError,
    TemporaryProviderError,
    UnsupportedDataError,
)
from src.data.models import CompanyProfile, PriceBar
from src.data.recovery import HistoricalRecoveryReport, ProviderFailureDetail
from src.main import app

client = TestClient(app)


class FakeMarketService:
    def __init__(self, error=None):
        self.data_service = self
        self.error = error
        self.closed = False

    def get_profile(self, symbol: str) -> CompanyProfile:
        if self.error:
            raise self.error

        return CompanyProfile(
            symbol="RELIANCE.BSE",
            name="RELIANCE",
            exchange="BSE",
            country="India",
            sector="Energy",
            industry="Oil & Gas",
            currency="INR",
        )

    def get_price_quality_report(self, symbol: str, start: date, end: date):
        if self.error:
            raise self.error
        return {
            "symbol": "RELIANCE.BSE",
            "exchange": "BSE",
            "start": start,
            "end": end,
            "status": "healthy",
            "observation_count": 1,
            "distinct_dates": 1,
            "expected_sessions": 1,
            "missing_sessions": 0,
            "calendar_available": True,
            "latest_retrieved_at": datetime(2026, 9, 25),
            "latest_data_age_hours": 1.0,
            "findings": [],
        }

    def recover_price_history(self, symbol: str, start: date, end: date):
        if self.error:
            raise self.error
        if hasattr(self, "recovery_report"):
            return self.recovery_report
        return HistoricalRecoveryReport(
            symbol=symbol,
            exchange="BSE",
            start=start,
            end=end,
            status="success",
            expected_sessions=1,
            previously_covered_sessions=0,
            newly_recovered_sessions=1,
            remaining_missing_sessions=0,
            failed_sessions=0,
            calendar_available=True,
            calendar_status="supported",
            recovered_dates=[date(2026, 9, 24)],
            remaining_dates=[],
            failed_dates=[],
            provider_failures=[],
            message="Successfully recovered all 1 missing session(s).",
        )

    def get_price_history(
        self,
        symbol: str,
        start: date,
        end: date,
    ) -> list[PriceBar]:
        if self.error:
            raise self.error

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
                source="test_provider",
                retrieved_at=datetime(2026, 9, 25),
            )
        ]

    def search_company(self, query: str) -> list[CompanyProfile]:
        if self.error:
            raise self.error
        return self.results

    @property
    def results(self):
        return getattr(self, "_results", [])

    @results.setter
    def results(self, value):
        self._results = value

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def reset_protection_state():
    rate_limiter.reset()
    in_flight_recovery.reset()
    yield
    rate_limiter.reset()
    in_flight_recovery.reset()


@pytest.fixture
def install_market_service(monkeypatch):
    """Install a fake market service and return it for assertions."""

    def install(service):
        monkeypatch.setattr(market, "create_market_service", lambda: service)
        return service

    return install


def test_get_market_profile(install_market_service):
    install_market_service(FakeMarketService())

    response = client.get("/api/market/RELIANCE:BSE/profile")

    assert response.status_code == 200
    data = response.json()
    assert data["symbol"] == "RELIANCE.BSE"
    assert data["name"] == "RELIANCE"
    assert data["exchange"] == "BSE"
    assert data["country"] == "India"
    assert data["currency"] == "INR"


def test_get_market_prices(install_market_service):
    install_market_service(FakeMarketService())

    response = client.get(
        "/api/market/RELIANCE:BSE/prices?start=2026-09-01&end=2026-09-24"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["symbol"] == "RELIANCE:BSE"
    assert data["start"] == "2026-09-01"
    assert data["end"] == "2026-09-24"
    assert data["count"] == 1
    assert data["data"][0]["date"] == "2026-09-24"
    assert Decimal(data["data"][0]["close"]) == Decimal(1245)
    assert data["data"][0]["source"] == "test_provider"


def test_get_market_price_quality(install_market_service):
    service = FakeMarketService()
    install_market_service(service)

    response = client.get(
        "/api/market/RELIANCE:BSE/quality?start=2026-09-24&end=2026-09-24"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["symbol"] == "RELIANCE.BSE"
    assert data["status"] == "healthy"
    assert data["observation_count"] == 1
    assert data["missing_sessions"] == 0
    assert data["findings"] == []
    assert service.closed is True


def test_get_market_price_quality_full_intelligence_schema(
    install_market_service,
):
    class IntelligenceMarketService(FakeMarketService):
        def get_price_quality_report(self, symbol: str, start: date, end: date):
            return {
                "symbol": "RELIANCE.BSE",
                "exchange": "BSE",
                "start": start,
                "end": end,
                "status": "warning",
                "observation_count": 2,
                "distinct_dates": 1,
                "expected_sessions": 1,
                "missing_sessions": 0,
                "calendar_available": True,
                "latest_retrieved_at": datetime(2026, 9, 25),
                "latest_data_age_hours": 2.5,
                "findings": [
                    {
                        "severity": "warning",
                        "code": "cross_provider_close_discrepancy",
                        "message": "Close price differs by 2.5% between yahoo and alpha.",
                        "date": date(2026, 9, 24),
                        "source": "yahoo vs alpha",
                    }
                ],
                "quality_score": 82.5,
                "quality_status": "warning",
                "evidence_sufficiency": "moderate",
                "completeness_pct": 100.0,
                "freshness_target_hours": 24,
                "discrepancies": [
                    {
                        "date": date(2026, 9, 24),
                        "metric": "close",
                        "source_a": "yahoo",
                        "value_a": Decimal("100"),
                        "source_b": "alpha",
                        "value_b": Decimal("102.5"),
                        "difference": Decimal("2.5"),
                        "pct_difference": 2.47,
                        "threshold_pct": 1.0,
                        "message": "Close price differs by 2.47%",
                    }
                ],
                "source_reliability": [
                    {
                        "source": "yahoo",
                        "observation_count": 1,
                        "distinct_dates": 1,
                        "coverage_pct": 100.0,
                        "agreement_rate_pct": 0.0,
                        "error_count": 0,
                        "warning_count": 1,
                        "reliability_score": 85.0,
                        "evidence_sufficiency": "low",
                        "latest_retrieved_at": datetime(2026, 9, 25),
                        "latest_data_age_hours": 2.5,
                    }
                ],
                "unsupported_checks": [
                    {
                        "check": "corporate_action_events",
                        "status": "unsupported",
                        "reason": "Corporate action event history (splits and cash dividends) is not tracked in the current storage model.",
                    }
                ],
            }

    service = IntelligenceMarketService()
    install_market_service(service)

    response = client.get(
        "/api/market/RELIANCE:BSE/quality?start=2026-09-24&end=2026-09-24"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["quality_score"] == 82.5
    assert data["quality_status"] == "warning"
    assert data["evidence_sufficiency"] == "moderate"
    assert data["completeness_pct"] == 100.0
    assert len(data["discrepancies"]) == 1
    assert data["discrepancies"][0]["metric"] == "close"
    assert len(data["source_reliability"]) == 1
    assert data["source_reliability"][0]["source"] == "yahoo"
    assert len(data["unsupported_checks"]) == 1
    assert data["unsupported_checks"][0]["check"] == "corporate_action_events"


def test_get_market_price_quality_rejects_invalid_date_range():
    response = client.get(
        "/api/market/RELIANCE:BSE/quality?start=2026-09-25&end=2026-09-24"
    )

    assert response.status_code == 400


def test_get_market_price_quality_rejects_empty_or_oversized_symbol():
    empty_resp = client.get(
        "/api/market/%20%20/quality?start=2026-09-01&end=2026-09-24"
    )
    assert empty_resp.status_code == 422
    assert "Symbol cannot be empty" in empty_resp.json()["detail"]

    long_symbol = "A" * 101
    long_resp = client.get(
        f"/api/market/{long_symbol}/quality?start=2026-09-01&end=2026-09-24"
    )
    assert long_resp.status_code == 422
    assert "at most 100 characters" in long_resp.json()["detail"]


def test_get_market_prices_rejects_invalid_date_range():
    response = client.get(
        "/api/market/RELIANCE:BSE/prices?start=2026-09-24&end=2026-09-01"
    )

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "start date must be before or equal to end date"
    )


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/api/market/RELIANCE:BSE/profile", "profile"),
        ("/api/market/RELIANCE:BSE/quality?start=2026-09-01&end=2026-09-24", "quality"),
        (
            "/api/market/RELIANCE:BSE/prices?start=2026-09-01&end=2026-09-24",
            "prices",
        ),
        ("/api/market/search?q=Apple", "search"),
    ],
)
@pytest.mark.parametrize(
    "error",
    [
        RateLimitError("Rate limit reached"),
        TemporaryProviderError("Provider temporarily unavailable"),
        ProviderServerError("Provider server error"),
        UnsupportedDataError("Requested data is unsupported"),
        ProviderAuthenticationError("Provider authentication failed"),
        ProviderConfigurationError("Provider configuration error"),
        ProviderInvalidRequestError("Invalid provider request"),
    ],
)
def test_market_endpoints_return_502_and_close_service(
    install_market_service, path, method, error
):
    service = FakeMarketService(error=error)
    install_market_service(service)

    response = client.get(path)

    assert response.status_code == 502
    assert response.json()["detail"] == str(error)
    assert service.closed is True


def test_market_profile_returns_502_on_runtime_failure(install_market_service):
    service = FakeMarketService(error=RuntimeError("Market data provider unavailable"))
    install_market_service(service)

    response = client.get("/api/market/RELIANCE:BSE/profile")

    assert response.status_code == 502
    assert response.json()["detail"] == "Market data provider unavailable"
    assert service.closed is True


def test_market_prices_returns_502_on_runtime_failure(install_market_service):
    service = FakeMarketService(error=RuntimeError("Market data provider unavailable"))
    install_market_service(service)

    response = client.get(
        "/api/market/RELIANCE:BSE/prices?start=2026-09-01&end=2026-09-24"
    )

    assert response.status_code == 502
    assert response.json()["detail"] == "Market data provider unavailable"
    assert service.closed is True


def test_market_search_rejects_whitespace_query():
    response = client.get("/api/market/search?q=%20%20")

    assert response.status_code == 422


def test_market_search_limits_results_to_20(install_market_service):
    service = FakeMarketService()
    service.results = [
        CompanyProfile(
            symbol=f"TEST{i}",
            name=f"Test Company {i}",
            exchange="TEST",
            country="Test",
            sector=None,
            industry=None,
            currency="USD",
        )
        for i in range(25)
    ]
    install_market_service(service)

    response = client.get("/api/market/search?q=Test")

    assert response.status_code == 200
    assert len(response.json()) == 20
    assert service.closed is True


def test_post_market_recover_success(install_market_service):
    service = FakeMarketService()
    install_market_service(service)

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": "2026-09-01", "end": "2026-09-24"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["symbol"] == "RELIANCE:BSE"
    assert data["exchange"] == "BSE"
    assert data["start"] == "2026-09-01"
    assert data["end"] == "2026-09-24"
    assert data["status"] == "success"
    assert data["expected_sessions"] == 1
    assert data["newly_recovered_sessions"] == 1
    assert data["recovered_dates"] == ["2026-09-24"]
    assert data["calendar_available"] is True
    assert service.closed is True


def test_post_market_recover_validates_date_range(install_market_service):
    service = FakeMarketService()
    install_market_service(service)

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": "2026-09-30", "end": "2026-09-01"},
    )

    assert response.status_code == 400
    assert "start date must be before or equal to end date" in response.json()["detail"]


def test_post_market_recover_validates_iso_dates(install_market_service):
    service = FakeMarketService()
    install_market_service(service)

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": "invalid-date", "end": "2026-09-24"},
    )

    assert response.status_code == 422


def test_post_market_recover_rejects_empty_symbol(install_market_service):
    service = FakeMarketService()
    install_market_service(service)

    response = client.post(
        "/api/market/%20%20/recover",
        json={"start": "2026-09-01", "end": "2026-09-24"},
    )

    assert response.status_code == 422
    assert "Symbol cannot be empty" in response.json()["detail"]


def test_post_market_recover_rejects_overly_long_symbol(install_market_service):
    service = FakeMarketService()
    install_market_service(service)

    long_symbol = "A" * 101
    response = client.post(
        f"/api/market/{long_symbol}/recover",
        json={"start": "2026-09-01", "end": "2026-09-24"},
    )

    assert response.status_code == 422
    assert "Symbol must be at most 100 characters" in response.json()["detail"]


def test_post_market_recover_handles_company_not_found(install_market_service):
    service = FakeMarketService(
        error=LookupError("Company not found for symbol: UNKNOWN")
    )
    install_market_service(service)

    response = client.post(
        "/api/market/UNKNOWN/recover",
        json={"start": "2026-09-01", "end": "2026-09-24"},
    )

    assert response.status_code == 404
    assert service.closed is True


def test_post_market_recover_handles_provider_runtime_failure(install_market_service):
    service = FakeMarketService(error=RuntimeError("Provider gateway failed"))
    install_market_service(service)

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": "2026-09-01", "end": "2026-09-24"},
    )

    assert response.status_code == 502
    assert service.closed is True


def test_post_market_recovery_alias_endpoint(install_market_service):
    service = FakeMarketService()
    install_market_service(service)

    response = client.post(
        "/api/market/RELIANCE:BSE/recovery",
        json={"start": "2026-09-01", "end": "2026-09-24"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert service.closed is True


def test_post_market_recover_partial_report(install_market_service):
    service = FakeMarketService()
    service.recovery_report = HistoricalRecoveryReport(
        symbol="RELIANCE:BSE",
        exchange="BSE",
        start=date(2026, 9, 1),
        end=date(2026, 9, 4),
        status="partial",
        expected_sessions=4,
        previously_covered_sessions=0,
        newly_recovered_sessions=2,
        remaining_missing_sessions=1,
        failed_sessions=1,
        calendar_available=True,
        calendar_status="supported",
        recovered_dates=[date(2026, 9, 1), date(2026, 9, 2)],
        remaining_dates=[date(2026, 9, 3)],
        failed_dates=[date(2026, 9, 4)],
        provider_failures=[
            ProviderFailureDetail(
                provider="alpha_vantage",
                start=date(2026, 9, 4),
                end=date(2026, 9, 4),
                error="Rate limit exceeded",
            )
        ],
        message="Partially recovered.",
    )
    install_market_service(service)

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": "2026-09-01", "end": "2026-09-04"},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "partial"
    assert data["newly_recovered_sessions"] == 2
    assert data["remaining_missing_sessions"] == 1
    assert data["failed_sessions"] == 1
    assert len(data["provider_failures"]) == 1
    assert data["provider_failures"][0]["provider"] == "alpha_vantage"


def test_get_prices_does_not_call_recovery(install_market_service, monkeypatch):
    service = FakeMarketService()
    recovery_called = False

    def spy_recover(*args, **kwargs):
        nonlocal recovery_called
        recovery_called = True
        return service.recover_price_history(*args, **kwargs)

    monkeypatch.setattr(service, "recover_price_history", spy_recover)
    install_market_service(service)

    response = client.get(
        "/api/market/RELIANCE:BSE/prices?start=2026-09-01&end=2026-09-24"
    )

    assert response.status_code == 200
    assert recovery_called is False


def test_post_market_recover_rejects_future_start_date(install_market_service):
    from datetime import UTC, datetime, timedelta

    service = FakeMarketService()
    install_market_service(service)

    future_start = (datetime.now(UTC).date() + timedelta(days=5)).isoformat()
    future_end = (datetime.now(UTC).date() + timedelta(days=10)).isoformat()

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": future_start, "end": future_end},
    )

    assert response.status_code == 400
    assert "start date cannot be in the future" in response.json()["detail"]


def test_post_market_recover_rejects_future_end_date(install_market_service):
    from datetime import UTC, datetime, timedelta

    service = FakeMarketService()
    install_market_service(service)

    past_start = (datetime.now(UTC).date() - timedelta(days=10)).isoformat()
    future_end = (datetime.now(UTC).date() + timedelta(days=2)).isoformat()

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": past_start, "end": future_end},
    )

    assert response.status_code == 400
    assert "end date cannot be in the future" in response.json()["detail"]


def test_post_market_recover_allows_today_date(install_market_service):
    from datetime import UTC, datetime

    service = FakeMarketService()
    install_market_service(service)

    today = datetime.now(UTC).date().isoformat()

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": today, "end": today},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"


def test_post_market_recover_rejects_range_exceeding_max_span(install_market_service):
    from datetime import UTC, datetime, timedelta

    service = FakeMarketService()
    install_market_service(service)

    end_date = datetime.now(UTC).date()
    # Exceeding settings.recovery_max_range_days (1826) by 1 day
    start_date = end_date - timedelta(days=settings.recovery_max_range_days + 1)

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": start_date.isoformat(), "end": end_date.isoformat()},
    )

    assert response.status_code == 400
    assert "exceeds the maximum allowed limit" in response.json()["detail"]


def test_post_market_recover_allows_boundary_max_span(install_market_service):
    from datetime import UTC, datetime, timedelta

    service = FakeMarketService()
    install_market_service(service)

    end_date = datetime.now(UTC).date()
    # Exactly settings.recovery_max_range_days (1826)
    start_date = end_date - timedelta(days=settings.recovery_max_range_days)

    response = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": start_date.isoformat(), "end": end_date.isoformat()},
    )

    assert response.status_code == 200


def test_post_market_recover_rate_limiting_enforcement_and_retry_after(
    install_market_service,
):
    service = FakeMarketService()
    install_market_service(service)

    # Exhaust the rate limit (settings.recovery_rate_limit_requests is 10)
    for _ in range(settings.recovery_rate_limit_requests):
        resp = client.post(
            "/api/market/RELIANCE:BSE/recover",
            json={"start": "2026-09-01", "end": "2026-09-04"},
        )
        assert resp.status_code == 200

    # 11th request must be rejected with 429 and Retry-After header
    blocked_resp = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": "2026-09-01", "end": "2026-09-04"},
    )
    assert blocked_resp.status_code == 429
    assert "Rate limit exceeded" in blocked_resp.json()["detail"]
    assert "Retry-After" in blocked_resp.headers
    assert int(blocked_resp.headers["Retry-After"]) > 0


def test_post_market_recover_rate_limiting_per_ip_isolation(install_market_service):
    service = FakeMarketService()
    install_market_service(service)

    # Exhaust limit for IP-A
    for _ in range(settings.recovery_rate_limit_requests):
        resp = client.post(
            "/api/market/RELIANCE:BSE/recover",
            json={"start": "2026-09-01", "end": "2026-09-04"},
            headers={"x-forwarded-for": "192.168.1.100"},
        )
        assert resp.status_code == 200

    # IP-B with different IP must succeed and NOT be blocked
    resp_b = client.post(
        "/api/market/RELIANCE:BSE/recover",
        json={"start": "2026-09-01", "end": "2026-09-04"},
        headers={"x-forwarded-for": "192.168.1.200"},
    )
    assert resp_b.status_code == 200
