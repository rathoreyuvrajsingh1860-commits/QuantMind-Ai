from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest

from src.data.base import DataCapability
from src.data.errors import (
    ProviderAuthenticationError,
    ProviderInvalidRequestError,
    ProviderServerError,
    RateLimitError,
    TemporaryProviderError,
    UnsupportedDataError,
)
from src.data.models import (
    CompanyProfile,
    FundamentalMetric,
    FundamentalObservation,
    FundamentalPeriod,
    FundamentalsReport,
)
from src.data.service import (
    DataService,
    _rank_company_search_results,
    create_financial_data_provider,
)


def test_company_search_ranks_exact_ticker_first():
    companies = [
        CompanyProfile(
            symbol="AAPLUSTRAD.BSE",
            name="AA Plus Tradelink Ltd",
            exchange="India/Bombay",
            country="India",
            currency="INR",
        ),
        CompanyProfile(
            symbol="AAPL",
            name="Apple Inc",
            exchange="United States",
            country="United States",
            currency="USD",
        ),
    ]

    results = _rank_company_search_results("AAPL", companies)

    assert results[0].symbol == "AAPL"


def test_company_search_ranks_exact_company_name_first():
    companies = [
        CompanyProfile(
            symbol="AGPL",
            name="Apple Green Holding Inc",
            exchange="United States",
            country="United States",
            currency="USD",
        ),
        CompanyProfile(
            symbol="AAPL",
            name="Apple Inc",
            exchange="United States",
            country="United States",
            currency="USD",
        ),
    ]

    results = _rank_company_search_results("Apple", companies)

    assert results[0].symbol == "AAPL"


def test_company_search_ranks_reliance_industries_first():
    companies = [
        CompanyProfile(
            symbol="RLBS",
            name="Reliance Bancshares Inc",
            exchange="United States",
            country="United States",
            currency="USD",
        ),
        CompanyProfile(
            symbol="RELIANCE",
            name="Reliance Industries Ltd.",
            exchange="NSE",
            country="India",
            currency="INR",
        ),
    ]

    results = _rank_company_search_results("Reliance", companies)

    assert results[0].symbol == "RELIANCE"


def test_create_alpha_vantage_provider():
    def mock_provider():
        return "alpha-provider"

    with (
        patch(
            "src.data.service.settings.financial_data_provider",
            "alpha_vantage",
        ),
        patch(
            "src.data.service.settings.financial_data_provider_fallbacks",
            "",
        ),
        patch.dict(
            "src.data.service.PROVIDER_REGISTRY",
            {"alpha_vantage": mock_provider},
            clear=True,
        ),
    ):
        result = create_financial_data_provider()

    assert result == "alpha-provider"


@__import__("unittest").mock.patch(
    "src.data.service.settings.financial_data_provider_fallbacks", ""
)
def test_create_twelve_data_provider():
    def mock_provider():
        return "twelve-provider"

    with (
        patch(
            "src.data.service.settings.financial_data_provider",
            "twelve_data",
        ),
        patch.dict(
            "src.data.service.PROVIDER_REGISTRY",
            {"twelve_data": mock_provider},
            clear=True,
        ),
    ):
        result = create_financial_data_provider()

    assert result == "twelve-provider"


def test_unknown_provider_raises_error():
    with (
        patch(
            "src.data.service.settings.financial_data_provider",
            "unknown_provider",
        ),
        pytest.raises(
            ValueError,
            match="Unsupported financial data provider",
        ),
    ):
        create_financial_data_provider()


def test_data_service_delegates_to_provider():
    class FakeProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_SEARCH,
                DataCapability.COMPANY_PROFILE,
                DataCapability.PRICE_HISTORY,
            }

        def search_company(self, query):
            return [query]

        def get_company_profile(self, symbol):
            return symbol

        def get_price_history(self, symbol, start, end):
            return [symbol, start, end]

        def close(self):
            self.closed = True

    provider = FakeProvider()
    service = DataService(provider)

    assert service.search_company("RELIANCE") == ["RELIANCE"]
    assert service.get_company_profile("RELIANCE:BSE") == "RELIANCE:BSE"
    assert service.get_price_history(
        "RELIANCE:BSE",
        "start",
        "end",
    ) == [
        "RELIANCE:BSE",
        "start",
        "end",
    ]

    service.close()
    assert provider.closed is True


def test_data_service_falls_back_when_primary_provider_fails():
    class PrimaryProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            raise TemporaryProviderError("primary unavailable")

        def close(self):
            pass

    class FallbackProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            return "fallback-result"

        def close(self):
            pass

    service = DataService(
        PrimaryProvider(),
        fallback_providers=[FallbackProvider()],
    )

    assert service.get_company_profile("RELIANCE:BSE") == "fallback-result"


def test_data_service_does_not_use_provider_without_capability():
    class ProviderWithoutProfile:
        @property
        def capabilities(self):
            return {
                DataCapability.PRICE_HISTORY,
            }

        def get_company_profile(self, symbol):
            raise AssertionError("Provider without capability should not be called")

        def close(self):
            pass

    service = DataService(
        ProviderWithoutProfile(),
    )

    with pytest.raises(
        RuntimeError,
        match="No configured provider supports company_profile",
    ):
        service.get_company_profile("RELIANCE:BSE")


def test_data_service_falls_back_on_rate_limit():
    class PrimaryProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            raise RateLimitError()

        def close(self):
            pass

    class FallbackProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            return "fallback-result"

        def close(self):
            pass

    service = DataService(
        PrimaryProvider(),
        fallback_providers=[FallbackProvider()],
    )

    assert service.get_company_profile("RELIANCE:BSE") == "fallback-result"


def test_data_service_falls_back_on_server_error():
    class PrimaryProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            raise ProviderServerError()

        def close(self):
            pass

    class FallbackProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            return "fallback-result"

        def close(self):
            pass

    service = DataService(
        PrimaryProvider(),
        fallback_providers=[FallbackProvider()],
    )

    assert service.get_company_profile("RELIANCE:BSE") == "fallback-result"


def test_data_service_does_not_fallback_on_authentication_error():
    class PrimaryProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            raise ProviderAuthenticationError("invalid API key")

        def close(self):
            pass

    class FallbackProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            raise AssertionError("Fallback provider must not be called")

        def close(self):
            pass

    service = DataService(
        PrimaryProvider(),
        fallback_providers=[FallbackProvider()],
    )

    with pytest.raises(
        ProviderAuthenticationError,
        match="invalid API key",
    ):
        service.get_company_profile("RELIANCE:BSE")


def test_data_service_records_success_metrics():
    class FakeProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            return "result"

        def close(self):
            pass

    service = DataService(FakeProvider())

    assert service.get_company_profile("RELIANCE:BSE") == "result"

    metrics = service.last_request_metrics

    assert metrics is not None
    assert metrics.provider == "FakeProvider"
    assert metrics.operation == "company_profile"
    assert metrics.attempts == 1
    assert metrics.retries == 0
    assert metrics.fallback_used is False
    assert metrics.success is True
    assert metrics.error_code is None
    assert metrics.duration_ms >= 0


def test_data_service_records_fallback_metrics():
    class PrimaryProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            raise TemporaryProviderError("primary unavailable")

        def close(self):
            pass

    class FallbackProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            return "fallback-result"

        def close(self):
            pass

    service = DataService(
        PrimaryProvider(),
        fallback_providers=[FallbackProvider()],
    )

    assert service.get_company_profile("RELIANCE:BSE") == "fallback-result"

    metrics = service.last_request_metrics

    assert metrics is not None
    assert metrics.provider == "FallbackProvider"
    assert metrics.operation == "company_profile"
    assert metrics.fallback_used is True
    assert metrics.success is True
    assert metrics.error_code is None


def test_data_service_records_non_fallback_failure():
    class PrimaryProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            raise ProviderAuthenticationError("invalid API key")

        def close(self):
            pass

    service = DataService(PrimaryProvider())

    with pytest.raises(
        ProviderAuthenticationError,
        match="invalid API key",
    ):
        service.get_company_profile("RELIANCE:BSE")

    metrics = service.last_request_metrics

    assert metrics is not None
    assert metrics.provider == "PrimaryProvider"
    assert metrics.operation == "company_profile"
    assert metrics.fallback_used is False
    assert metrics.success is False
    assert metrics.error_code == "authentication"


def test_data_service_falls_back_on_unsupported_data():
    class PrimaryProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            raise UnsupportedDataError("symbol unsupported")

        def close(self):
            pass

    class FallbackProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.COMPANY_PROFILE,
            }

        def get_company_profile(self, symbol):
            return "fallback-result"

        def close(self):
            pass

    service = DataService(
        PrimaryProvider(),
        fallback_providers=[FallbackProvider()],
    )

    assert service.get_company_profile("RELIANCE:BSE") == "fallback-result"


def test_data_service_delegates_news_to_provider():
    class FakeProvider:
        @property
        def capabilities(self):
            return {
                DataCapability.NEWS,
            }

        def get_news(self, symbol, start=None, end=None):
            return [symbol, start, end]

        def close(self):
            pass

    service = DataService(FakeProvider())

    assert service.get_news(
        "RELIANCE:BSE",
        "start",
        "end",
    ) == [
        "RELIANCE:BSE",
        "start",
        "end",
    ]


def test_data_service_does_not_use_provider_without_news_capability():
    class ProviderWithoutNews:
        @property
        def capabilities(self):
            return {
                DataCapability.PRICE_HISTORY,
            }

        def get_news(self, symbol, start=None, end=None):
            raise AssertionError(
                "Provider without NEWS capability should not be called"
            )

        def close(self):
            pass

    service = DataService(ProviderWithoutNews())

    with pytest.raises(
        RuntimeError,
        match="No configured provider supports news",
    ):
        service.get_news("RELIANCE:BSE")


def test_premium_history_limitation_is_fallback_eligible():
    from src.data.errors import is_fallback_eligible

    error = ProviderInvalidRequestError(
        "The outputsize=full parameter value is a premium feature "
        "for the TIME_SERIES_DAILY endpoint."
    )

    assert is_fallback_eligible(error)


def test_ordinary_invalid_request_is_not_fallback_eligible():
    from src.data.errors import is_fallback_eligible

    error = ProviderInvalidRequestError("Invalid symbol")

    assert not is_fallback_eligible(error)


def _fundamentals_report(symbol="RELIANCE", provider="fake-provider"):
    return FundamentalsReport(
        symbol=symbol,
        provider=provider,
        retrieved_at=datetime.now(UTC),
        observations=[
            FundamentalObservation(
                metric=FundamentalMetric.REVENUE,
                value=Decimal("1000"),
                period=FundamentalPeriod.ANNUAL,
                fiscal_year=2026,
                currency="INR",
                unit="crore",
            )
        ],
    )


def test_fundamentals_provider_selection():
    class FakeProvider:
        @property
        def capabilities(self):
            return {DataCapability.FUNDAMENTALS}

        def get_fundamentals(self, symbol):
            return _fundamentals_report(symbol=symbol)

    service = DataService(FakeProvider())

    result = service.get_fundamentals("RELIANCE")

    assert result.symbol == "RELIANCE"
    assert result.observations[0].metric == FundamentalMetric.REVENUE


def test_fundamentals_provider_fallback():
    class PrimaryProvider:
        @property
        def capabilities(self):
            return {DataCapability.FUNDAMENTALS}

        def get_fundamentals(self, symbol):
            raise TemporaryProviderError("primary unavailable")

    class FallbackProvider:
        @property
        def capabilities(self):
            return {DataCapability.FUNDAMENTALS}

        def get_fundamentals(self, symbol):
            return _fundamentals_report(
                symbol=symbol,
                provider="fallback-provider",
            )

    service = DataService(
        PrimaryProvider(),
        fallback_providers=[FallbackProvider()],
    )

    result = service.get_fundamentals("RELIANCE")

    assert result.provider == "fallback-provider"
    assert service.last_request_metrics.fallback_used is True


def test_fundamentals_raises_when_no_provider_supports_capability():
    class FakeProvider:
        @property
        def capabilities(self):
            return {DataCapability.COMPANY_PROFILE}

    service = DataService(FakeProvider())

    with pytest.raises(RuntimeError, match="No configured provider"):
        service.get_fundamentals("RELIANCE")


def test_fundamentals_rejects_mismatched_symbol():
    class FakeProvider:
        @property
        def capabilities(self):
            return {DataCapability.FUNDAMENTALS}

        def get_fundamentals(self, symbol):
            return _fundamentals_report(symbol="TCS")

    service = DataService(FakeProvider())

    with pytest.raises(ValueError, match="different symbol"):
        service.get_fundamentals("RELIANCE")
