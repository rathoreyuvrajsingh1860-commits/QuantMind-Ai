from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx

from src.config.settings import settings
from src.data.base import (
    DataCapability,
    FinancialDataProvider,
)
from src.data.errors import (
    ProviderAuthenticationError,
    ProviderInvalidRequestError,
    ProviderServerError,
    RateLimitError,
    UnsupportedDataError,
)
from src.data.models import (
    CompanyProfile,
    FundamentalMetric,
    FundamentalObservation,
    FundamentalPeriod,
    FundamentalsReport,
    NewsArticle,
    PriceBar,
)
from src.data.retry import retry_with_backoff


class AlphaVantageProvider(FinancialDataProvider):
    """Alpha Vantage implementation of the normalized data-provider interface."""

    BASE_URL = "https://www.alphavantage.co/query"

    @property
    def capabilities(self) -> set[DataCapability]:
        return {
            DataCapability.COMPANY_SEARCH,
            DataCapability.COMPANY_PROFILE,
            DataCapability.PRICE_HISTORY,
            DataCapability.NEWS,
            DataCapability.FUNDAMENTALS,
        }

    def __init__(self) -> None:
        api_key = settings.alpha_vantage_api_key or settings.financial_data_api_key
        if not api_key:
            raise ValueError("Alpha Vantage API key is not configured")
        self.api_key = api_key

        self.client = httpx.Client(
            base_url=self.BASE_URL,
            timeout=20.0,
        )

    def close(self) -> None:
        self.client.close()

    def _request_once(self, params: dict[str, str]) -> dict:
        try:
            response = self.client.get(
                "",
                params={
                    **params,
                    "apikey": self.api_key,
                },
            )
        except httpx.TimeoutException as exc:
            raise ProviderServerError("Alpha Vantage request timed out") from exc
        except httpx.RequestError as exc:
            raise ProviderServerError(f"Alpha Vantage request failed: {exc}") from exc

        if response.status_code in {401, 403}:
            raise ProviderAuthenticationError("Alpha Vantage authentication failed")

        if response.status_code == 429:
            raise RateLimitError("Alpha Vantage rate limit exceeded")

        if response.status_code >= 500:
            raise ProviderServerError(
                f"Alpha Vantage server error: HTTP {response.status_code}"
            )

        if response.status_code >= 400:
            raise ProviderInvalidRequestError(
                f"Alpha Vantage request failed: HTTP {response.status_code}"
            )

        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderServerError(
                "Alpha Vantage returned an invalid JSON response"
            ) from exc

        if not isinstance(payload, dict) or not payload:
            raise ProviderServerError(
                "Alpha Vantage returned an empty or invalid response"
            )

        if "Error Message" in payload:
            raise UnsupportedDataError(payload["Error Message"])

        if "Information" in payload:
            message = payload["Information"]

            if "rate limit" in message.lower():
                raise RateLimitError(message)

            raise ProviderInvalidRequestError(message)

        if "Note" in payload:
            raise RateLimitError(payload["Note"])

        return payload

    def _request(
        self,
        params: dict[str, str],
        *,
        on_attempt: Callable[[int], None] | None = None,
    ) -> dict:
        """Request provider data with controlled transient retries."""

        def operation() -> dict:
            return self._request_once(params)

        return retry_with_backoff(
            operation,
            on_attempt=on_attempt,
        )

    def _normalize_symbol(self, symbol: str) -> str:
        """
        Convert QuantMind's SYMBOL:EXCHANGE notation
        into Alpha Vantage's symbol notation.
        """
        if ":" not in symbol:
            return symbol.strip()

        ticker, exchange = symbol.rsplit(":", 1)

        ticker = ticker.strip()
        exchange = exchange.strip().upper()

        exchange_suffixes = {
            "BSE": ".BSE",
            "NSE": ".NSE",
            "NASDAQ": "",
            "NYSE": "",
        }

        suffix = exchange_suffixes.get(exchange)

        if suffix is None:
            raise ValueError(f"Unsupported Alpha Vantage exchange: {exchange}")

        return f"{ticker}{suffix}"

    def search_company(self, query: str) -> list[CompanyProfile]:
        payload = self._request(
            {
                "function": "SYMBOL_SEARCH",
                "keywords": query,
            }
        )

        results = []

        for item in payload.get("bestMatches", []):
            results.append(
                CompanyProfile(
                    symbol=item.get("1. symbol", ""),
                    name=item.get("2. name", ""),
                    exchange=item.get("4. region"),
                    country=item.get("4. region"),
                    currency=item.get("8. currency"),
                )
            )

        return results

    def get_company_profile(self, symbol: str) -> CompanyProfile:
        """Return a normalized company reference record."""

        normalized_symbol = self._normalize_symbol(symbol)

        if ":" in symbol:
            ticker, exchange = symbol.rsplit(":", 1)
            ticker = ticker.strip()
            exchange = exchange.strip().upper()

            exchange_names = {
                "BSE": "BSE",
                "NSE": "NSE",
                "NASDAQ": "NASDAQ",
                "NYSE": "NYSE",
            }

            if exchange not in exchange_names:
                raise ValueError(f"Unsupported Alpha Vantage exchange: {exchange}")

            return CompanyProfile(
                symbol=f"{ticker}:{exchange}",
                name=ticker,
                exchange=exchange_names[exchange],
                country="India" if exchange in {"BSE", "NSE"} else "United States",
                currency="INR" if exchange in {"BSE", "NSE"} else "USD",
            )

        results = self.search_company(normalized_symbol)

        for company in results:
            if company.symbol.upper() == normalized_symbol.upper():
                return company

        return CompanyProfile(
            symbol=normalized_symbol,
            name=normalized_symbol,
            currency=None,
        )

    def get_price_history(
        self,
        symbol: str,
        start: date,
        end: date,
    ) -> list[PriceBar]:
        """Return normalized daily historical prices."""

        normalized_symbol = self._normalize_symbol(symbol)

        payload = self._request(
            {
                "function": "TIME_SERIES_DAILY",
                "symbol": normalized_symbol,
                "outputsize": "compact",
            }
        )

        time_series = payload.get("Time Series (Daily)", {})

        if not time_series:
            raise ProviderServerError(f"No daily price data returned for {symbol}")

        retrieved_at = datetime.now(UTC)

        prices: list[PriceBar] = []

        for date_string, values in time_series.items():
            price_date = datetime.strptime(
                date_string,
                "%Y-%m-%d",
            ).date()

            if not (start <= price_date <= end):
                continue

            prices.append(
                PriceBar(
                    symbol=symbol,
                    date=price_date,
                    open=Decimal(values["1. open"]),
                    high=Decimal(values["2. high"]),
                    low=Decimal(values["3. low"]),
                    close=Decimal(values["4. close"]),
                    volume=int(values["5. volume"]),
                    adjusted_close=None,
                    source="alpha_vantage",
                    source_url="https://www.alphavantage.co/documentation/#daily",
                    retrieved_at=retrieved_at,
                )
            )

        prices.sort(key=lambda item: item.date)

        if not prices:
            raise UnsupportedDataError(
                f"Alpha Vantage has no price history for {symbol} "
                f"between {start} and {end}"
            )

        if (prices[0].date - start).days > 7:
            raise UnsupportedDataError(
                f"Alpha Vantage compact history does not cover the requested "
                f"start date for {symbol}: requested {start}, "
                f"earliest available {prices[0].date}"
            )

        return prices

    @staticmethod
    def _normalize_fundamental_statement(
        records: list[dict],
        period: FundamentalPeriod,
        metric_mapping: dict[str, FundamentalMetric],
        currency: str | None,
    ) -> list[FundamentalObservation]:
        observations = []

        for record in records:
            fiscal_date = record.get("fiscalDateEnding")
            if not fiscal_date:
                continue

            try:
                period_end = date.fromisoformat(fiscal_date)
            except (TypeError, ValueError):
                continue

            fiscal_year = period_end.year
            fiscal_quarter = None  # Do not infer fiscal quarters from calendar months.

            for provider_name, metric in metric_mapping.items():
                raw_value = record.get(provider_name)
                if raw_value in (None, "", "None", "null"):
                    continue

                try:
                    value = Decimal(str(raw_value))
                except Exception:
                    continue

                if not value.is_finite():
                    continue

                observations.append(
                    FundamentalObservation(
                        metric=metric,
                        value=value,
                        period=period,
                        fiscal_year=fiscal_year,
                        fiscal_quarter=fiscal_quarter,
                        period_end=period_end,
                        currency=currency,
                        unit=None,
                        provider_metric_name=provider_name,
                    )
                )

        return observations

    def get_fundamentals(self, symbol: str) -> FundamentalsReport:
        """Fetch and normalize Alpha Vantage company fundamentals."""

        normalized_symbol = self._normalize_symbol(symbol)
        retrieved_at = datetime.now(UTC)

        income_mapping = {
            "totalRevenue": FundamentalMetric.REVENUE,
            "grossProfit": FundamentalMetric.GROSS_PROFIT,
            "operatingIncome": FundamentalMetric.OPERATING_INCOME,
            "netIncome": FundamentalMetric.NET_INCOME,
            "reportedEPS": FundamentalMetric.EPS,
        }

        balance_mapping = {
            "totalAssets": FundamentalMetric.TOTAL_ASSETS,
            "totalLiabilities": FundamentalMetric.TOTAL_LIABILITIES,
            "totalShareholderEquity": FundamentalMetric.TOTAL_EQUITY,
            "cashAndCashEquivalentsAtCarryingValue": (
                FundamentalMetric.CASH_AND_EQUIVALENTS
            ),
            "shortLongTermDebtTotal": FundamentalMetric.TOTAL_DEBT,
        }

        cash_flow_mapping = {
            "operatingCashflow": FundamentalMetric.OPERATING_CASH_FLOW,
            "capitalExpenditures": FundamentalMetric.CAPITAL_EXPENDITURE,
            "freeCashFlow": FundamentalMetric.FREE_CASH_FLOW,
        }

        overview = self._request(
            {"function": "OVERVIEW", "symbol": normalized_symbol}
        )

        if not overview or not overview.get("Symbol"):
            raise UnsupportedDataError(
                f"Alpha Vantage returned no company overview for {symbol}"
            )

        currency = overview.get("Currency")
        observations = []

        statement_requests = (
            ("INCOME_STATEMENT", income_mapping),
            ("BALANCE_SHEET", balance_mapping),
            ("CASH_FLOW", cash_flow_mapping),
        )

        for function, mapping in statement_requests:
            payload = self._request(
                {"function": function, "symbol": normalized_symbol}
            )

            observations.extend(
                self._normalize_fundamental_statement(
                    payload.get("annualReports", []),
                    FundamentalPeriod.ANNUAL,
                    mapping,
                    payload.get("reportedCurrency") or currency,
                )
            )

            observations.extend(
                self._normalize_fundamental_statement(
                    payload.get("quarterlyReports", []),
                    FundamentalPeriod.QUARTERLY,
                    mapping,
                    currency,
                )
            )

        overview_mapping = {
            "PERatio": FundamentalMetric.PE_RATIO,
            "PriceToBookRatio": FundamentalMetric.PB_RATIO,
            "ReturnOnEquityTTM": FundamentalMetric.ROE,
            "ReturnOnCapitalEmployedTTM": FundamentalMetric.ROCE,
            "DebtToEquityRatio": FundamentalMetric.DEBT_TO_EQUITY,
            "GrossProfitTTM": FundamentalMetric.GROSS_PROFIT,
            "OperatingMarginTTM": FundamentalMetric.OPERATING_MARGIN,
            "ProfitMargin": FundamentalMetric.NET_MARGIN,
        }

        for provider_name, metric in overview_mapping.items():
            raw_value = overview.get(provider_name)
            if raw_value in (None, "", "None", "null", "N/A"):
                continue

            try:
                value = Decimal(str(raw_value))
            except Exception:
                continue

            if not value.is_finite():
                continue

            observations.append(
                FundamentalObservation(
                    metric=metric,
                    value=value,
                    period=FundamentalPeriod.TTM,
                    fiscal_year=retrieved_at.year,
                    currency=currency,
                    unit=None,
                    provider_metric_name=provider_name,
                )
            )

        return FundamentalsReport(
            symbol=symbol,
            observations=observations,
            retrieved_at=retrieved_at,
            provider="alpha_vantage",
        )

    def get_news(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[NewsArticle]:
        """Return normalized market news for a company."""

        normalized_symbol = self._normalize_symbol(symbol)

        params = {
            "function": "NEWS_SENTIMENT",
            "tickers": normalized_symbol,
            "sort": "LATEST",
            "limit": "1000",
        }

        if start is not None:
            params["time_from"] = start.strftime("%Y%m%dT%H%M")

        if end is not None:
            params["time_to"] = end.strftime("%Y%m%dT%H%M")

        payload = self._request(params)

        retrieved_at = datetime.now(UTC)

        articles: list[NewsArticle] = []

        for item in payload.get("feed", []):
            published_at = None
            if item.get("time_published"):
                try:
                    published_at = datetime.strptime(
                        item["time_published"],
                        "%Y%m%dT%H%M%S",
                    ).replace(tzinfo=UTC)
                except ValueError:
                    published_at = None

            articles.append(
                NewsArticle(
                    title=item.get("title", ""),
                    publisher=item.get("source"),
                    author=item.get("authors", [None])[0]
                    if item.get("authors")
                    else None,
                    published_at=published_at,
                    url=item.get("url"),
                    summary=item.get("summary"),
                    symbol=normalized_symbol,
                    source="alpha_vantage",
                    retrieved_at=retrieved_at,
                )
            )

        articles.sort(
            key=lambda item: item.published_at or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )

        return articles
