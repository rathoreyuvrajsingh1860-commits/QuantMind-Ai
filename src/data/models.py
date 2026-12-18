from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class CompanyProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str
    name: str
    exchange: str | None = None
    country: str | None = None
    sector: str | None = None
    industry: str | None = None
    currency: str | None = None


class PriceBar(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str
    date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None = None
    adjusted_close: Decimal | None = None
    source: str
    source_url: str | None = None
    retrieved_at: datetime


class NewsArticle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    publisher: str | None = None
    author: str | None = None
    published_at: datetime | None = None
    url: str | None = None
    summary: str | None = None
    symbol: str | None = None
    source: str
    retrieved_at: datetime


class FundamentalPeriod(StrEnum):
    ANNUAL = "annual"
    QUARTERLY = "quarterly"
    TTM = "ttm"


class FundamentalMetric(StrEnum):
    REVENUE = "revenue"
    GROSS_PROFIT = "gross_profit"
    OPERATING_INCOME = "operating_income"
    NET_INCOME = "net_income"
    EPS = "eps"
    TOTAL_ASSETS = "total_assets"
    TOTAL_LIABILITIES = "total_liabilities"
    TOTAL_EQUITY = "total_equity"
    CASH_AND_EQUIVALENTS = "cash_and_equivalents"
    TOTAL_DEBT = "total_debt"
    OPERATING_CASH_FLOW = "operating_cash_flow"
    CAPITAL_EXPENDITURE = "capital_expenditure"
    FREE_CASH_FLOW = "free_cash_flow"
    PE_RATIO = "pe_ratio"
    PB_RATIO = "pb_ratio"
    ROE = "roe"
    ROCE = "roce"
    DEBT_TO_EQUITY = "debt_to_equity"
    GROSS_MARGIN = "gross_margin"
    OPERATING_MARGIN = "operating_margin"
    NET_MARGIN = "net_margin"


class FundamentalObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metric: FundamentalMetric
    value: Decimal
    period: FundamentalPeriod
    fiscal_year: int
    currency: str | None = None
    unit: str | None = None
    fiscal_quarter: int | None = None
    period_end: date | None = None
    provider_metric_name: str | None = None


class FundamentalsReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str
    observations: list[FundamentalObservation]
    retrieved_at: datetime
    provider: str
