import logging
from datetime import date, datetime

from src.config.settings import settings
from src.data.base import (
    DataCapability,
    FinancialDataProvider,
)
from src.data.errors import is_fallback_eligible
from src.data.models import (
    CompanyProfile,
    FundamentalsReport,
    NewsArticle,
    PriceBar,
)
from src.data.providers.alpha_vantage import AlphaVantageProvider
from src.data.providers.twelve_data import TwelveDataProvider
from src.data.providers.yahoo_finance import YahooFinanceProvider

PROVIDER_REGISTRY: dict[
    str,
    type[FinancialDataProvider],
] = {
    "alpha_vantage": AlphaVantageProvider,
    "twelve_data": TwelveDataProvider,
    "yahoo_finance": YahooFinanceProvider,
}


def _provider_names_from_settings() -> list[str]:
    """Return configured providers in priority order."""

    primary = settings.financial_data_provider.strip().lower()

    fallbacks = [
        value.strip().lower()
        for value in settings.financial_data_provider_fallbacks.split(",")
        if value.strip()
    ]

    names: list[str] = []

    for name in [primary, *fallbacks]:
        if name and name not in names:
            names.append(name)

    return names


def create_financial_data_providers() -> list[FinancialDataProvider]:
    """Create configured financial data providers in priority order."""

    provider_names = _provider_names_from_settings()

    if not provider_names:
        raise ValueError("No financial data provider is configured")

    providers: list[FinancialDataProvider] = []

    for name in provider_names:
        provider_class = PROVIDER_REGISTRY.get(name)

        if provider_class is None:
            supported = ", ".join(sorted(PROVIDER_REGISTRY))
            raise ValueError(
                f"Unsupported financial data provider: {name!r}. "
                f"Supported providers: {supported}"
            )

        providers.append(provider_class())

    return providers


def create_financial_data_provider() -> FinancialDataProvider:
    """Create the primary configured financial data provider."""

    return create_financial_data_providers()[0]


def _rank_company_search_results(
    query: str,
    companies: list[CompanyProfile],
) -> list[CompanyProfile]:
    """Rank search results by ticker, normalized company name, and relevance."""
    normalized_query = query.strip().casefold()

    if not normalized_query:
        return companies

    # Common legal suffixes that should not affect an exact company-name match.
    legal_suffixes = {
        "inc",
        "incorporated",
        "ltd",
        "limited",
        "corp",
        "corporation",
        "llc",
        "plc",
        "lp",
    }

    def normalized_company_name(name: str) -> str:
        words = name.casefold().strip().split()

        while words and words[-1].rstrip(".,") in legal_suffixes:
            words.pop()

        return " ".join(words)

    def rank(company: CompanyProfile) -> tuple[int, int, str]:
        symbol = company.symbol.strip().casefold()
        name = company.name.strip().casefold()
        core_name = normalized_company_name(company.name)

        if symbol == normalized_query:
            relevance = 0
        elif core_name == normalized_query:
            relevance = 1
        elif symbol.startswith(normalized_query):
            relevance = 2
        elif name.startswith(normalized_query):
            relevance = 3
        elif normalized_query in name:
            relevance = 4
        else:
            relevance = 5

        us_listing = (
            0
            if (company.country or "").casefold() == "united states"
            and (company.currency or "").upper() == "USD"
            else 1
        )

        return (relevance, us_listing, name)

    # Preserve compatibility with providers or test doubles returning strings.
    if all(isinstance(company, str) for company in companies):
        return companies

    return sorted(companies, key=rank)


class DataService:
    """Application service for financial data providers."""

    def __init__(
        self,
        provider: FinancialDataProvider,
        fallback_providers: list[FinancialDataProvider] | None = None,
    ):
        self.providers = [
            provider,
            *(fallback_providers or []),
        ]
        self.last_request_metrics = None

    def _providers_for(
        self,
        capability: DataCapability,
    ) -> list[FinancialDataProvider]:
        """Return providers supporting a capability."""

        return [
            provider
            for provider in self.providers
            if capability in provider.capabilities
        ]

    def _execute_with_fallback(
        self,
        capability: DataCapability,
        operation,
        operation_name: str,
    ):
        """Execute an operation using configured provider fallback."""

        from time import perf_counter

        from src.observability.provider import ProviderRequestMetrics

        providers = self._providers_for(capability)

        if not providers:
            raise RuntimeError(f"No configured provider supports {capability.value}")

        last_error: Exception | None = None
        started_at = perf_counter()

        for provider_index, provider in enumerate(providers):
            provider_name = provider.__class__.__name__

            metrics = ProviderRequestMetrics(
                provider=provider_name,
                operation=operation_name,
                fallback_used=provider_index > 0,
            )

            provider_started_at = perf_counter()

            try:
                result = operation(provider)

                metrics.record_attempt(1)
                metrics.record_success()

                metrics.duration_ms = (perf_counter() - provider_started_at) * 1000

                self.last_request_metrics = metrics

                return result

            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "Financial data provider %s failed for %s (%s): %s",
                    provider_name,
                    operation_name,
                    capability.value,
                    str(exc),
                )
                metrics.record_attempt(1)

                error_code = getattr(
                    getattr(exc, "code", None),
                    "value",
                    None,
                )

                metrics.record_failure(error_code)

                metrics.duration_ms = (perf_counter() - provider_started_at) * 1000

                if not is_fallback_eligible(exc):
                    self.last_request_metrics = metrics
                    raise

                last_error = exc

        total_duration_ms = (perf_counter() - started_at) * 1000

        if last_error is not None:
            metrics.duration_ms = total_duration_ms
            self.last_request_metrics = metrics

        raise RuntimeError(
            f"All providers failed for {capability.value}"
        ) from last_error

    def search_company(
        self,
        query: str,
    ) -> list[CompanyProfile]:
        normalized_query = query.strip()

        if not normalized_query:
            return []

        companies = self._execute_with_fallback(
            DataCapability.COMPANY_SEARCH,
            lambda provider: provider.search_company(normalized_query),
            "search_company",
        )

        return _rank_company_search_results(normalized_query, companies)

    def get_company_profile(
        self,
        symbol: str,
    ) -> CompanyProfile:
        return self._execute_with_fallback(
            DataCapability.COMPANY_PROFILE,
            lambda provider: provider.get_company_profile(symbol),
            "company_profile",
        )

    def get_price_history(
        self,
        symbol: str,
        start: date,
        end: date,
    ) -> list[PriceBar]:
        return self._execute_with_fallback(
            DataCapability.PRICE_HISTORY,
            lambda provider: provider.get_price_history(
                symbol,
                start,
                end,
            ),
            "price_history",
        )

    def get_fundamentals(self, symbol: str) -> FundamentalsReport:
        """Retrieve normalized fundamentals with configured provider fallback."""
        normalized_symbol = symbol.strip()
        if not normalized_symbol:
            raise ValueError("Symbol cannot be empty")

        report = self._execute_with_fallback(
            DataCapability.FUNDAMENTALS,
            lambda provider: provider.get_fundamentals(normalized_symbol),
            "get_fundamentals",
        )

        if not isinstance(report, FundamentalsReport):
            raise TypeError("Provider returned an invalid fundamentals report")

        if report.symbol.strip().casefold() != normalized_symbol.casefold():
            raise ValueError(
                "Fundamentals provider returned data for a different symbol"
            )

        if not report.provider.strip():
            raise ValueError("Fundamentals report must identify its provider")

        return report

    def get_news(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[NewsArticle]:
        return self._execute_with_fallback(
            DataCapability.NEWS,
            lambda provider: provider.get_news(
                symbol,
                start,
                end,
            ),
            "get_news",
        )

    def close(self) -> None:
        for provider in self.providers:
            close = getattr(provider, "close", None)

            if close is not None:
                close()


def create_data_service() -> DataService:
    """Create the configured financial data service."""

    providers = create_financial_data_providers()

    return DataService(
        providers[0],
        fallback_providers=providers[1:],
    )
