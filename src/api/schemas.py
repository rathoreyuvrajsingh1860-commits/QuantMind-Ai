from __future__ import annotations

from datetime import date as DateType
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict


class MarketProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    symbol: str
    name: str
    exchange: str | None = None
    country: str | None = None
    sector: str | None = None
    industry: str | None = None
    currency: str | None = None


class PriceBarResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    date: DateType
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None = None
    adjusted_close: Decimal | None = None
    source: str
    retrieved_at: datetime


class PriceHistoryResponse(BaseModel):
    symbol: str
    start: DateType
    end: DateType
    count: int
    data: list[PriceBarResponse]


class PriceQualityFindingResponse(BaseModel):
    severity: Literal["error", "warning", "info"]
    code: str
    message: str
    date: DateType | None = None
    source: str | None = None


class PriceDiscrepancyResponse(BaseModel):
    date: DateType
    metric: str
    source_a: str
    value_a: Decimal | float
    source_b: str
    value_b: Decimal | float
    difference: Decimal | float
    pct_difference: float
    threshold_pct: float
    message: str


class SourceReliabilityResponse(BaseModel):
    source: str
    observation_count: int
    distinct_dates: int
    coverage_pct: float | None = None
    agreement_rate_pct: float | None = None
    error_count: int = 0
    warning_count: int = 0
    reliability_score: float | None = None
    evidence_sufficiency: Literal["high", "moderate", "low", "insufficient"] = (
        "insufficient"
    )
    latest_retrieved_at: datetime | None = None
    latest_data_age_hours: float | None = None


class UnsupportedCheckResponse(BaseModel):
    check: str
    status: Literal["unsupported", "insufficient_evidence"]
    reason: str


class PriceQualityResponse(BaseModel):
    symbol: str
    exchange: str | None = None
    start: DateType
    end: DateType
    status: Literal[
        "healthy",
        "warning",
        "error",
        "poor",
        "insufficient_data",
        "no_data",
    ]
    observation_count: int
    distinct_dates: int
    expected_sessions: int | None = None
    missing_sessions: int | None = None
    calendar_available: bool
    latest_retrieved_at: datetime | None = None
    latest_data_age_hours: float | None = None
    findings: list[PriceQualityFindingResponse] = []
    quality_score: float | None = None
    quality_status: Literal[
        "healthy",
        "warning",
        "poor",
        "error",
        "insufficient_data",
        "no_data",
    ] = "no_data"
    evidence_sufficiency: Literal["high", "moderate", "low", "insufficient"] = (
        "insufficient"
    )
    completeness_pct: float | None = None
    freshness_target_hours: int = 24
    discrepancies: list[PriceDiscrepancyResponse] = []
    source_reliability: list[SourceReliabilityResponse] = []
    unsupported_checks: list[UnsupportedCheckResponse] = []
    independent_provider_verification: bool = False
    independent_verification_note: str | None = None


class HistoricalRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: DateType
    end: DateType


class ProviderFailureResponse(BaseModel):
    provider: str | None = None
    start: DateType
    end: DateType
    error: str


class HistoricalRecoveryResponse(BaseModel):
    symbol: str
    exchange: str | None = None
    start: DateType
    end: DateType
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
    recovered_dates: list[DateType] = []
    remaining_dates: list[DateType] = []
    failed_dates: list[DateType] = []
    provider_failures: list[ProviderFailureResponse] = []
    message: str | None = None
