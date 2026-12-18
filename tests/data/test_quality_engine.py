from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from src.data import quality
from src.data.quality import (
    PRICE_DISCREPANCY_THRESHOLD_PCT,
    VOLUME_DISCREPANCY_THRESHOLD_PCT,
    build_price_quality_report,
)
from src.data.trading_calendar import UnsupportedTradingCalendarError


def make_row(
    day=date(2026, 9, 24),
    *,
    source="provider_a",
    open_price="100",
    high="105",
    low="95",
    close="102",
    volume=100000,
    adjusted_close="102",
    retrieved_at=None,
):
    return {
        "date": day,
        "source": source,
        "open": Decimal(open_price),
        "high": Decimal(high),
        "low": Decimal(low),
        "close": Decimal(close),
        "volume": volume,
        "adjusted_close": Decimal(adjusted_close)
        if adjusted_close is not None
        else None,
        "retrieved_at": retrieved_at or datetime.now(UTC),
    }


def test_cross_provider_identical_observations(monkeypatch):
    """When two providers match identically, agreement is 100% and 0 discrepancies are reported."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [date(2026, 9, 24)],
    )

    row_a = make_row(source="provider_a", close="100.00")
    row_b = make_row(source="provider_b", close="100.00")

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [row_a, row_b],
    )

    assert report["discrepancies"] == []
    assert report["quality_status"] == "healthy"
    assert report["quality_score"] == 100.0

    # Source reliability breakdown
    assert len(report["source_reliability"]) == 2
    for sr in report["source_reliability"]:
        assert sr["agreement_rate_pct"] == 100.0
        assert sr["error_count"] == 0
        assert sr["reliability_score"] == 100.0


def test_cross_provider_close_discrepancy_detection(monkeypatch):
    """Discrepancies exceeding 1% close price are flagged in discrepancies and findings."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [date(2026, 9, 24)],
    )

    # 100 vs 105 is a 4.88% discrepancy (> 1.0%)
    row_a = make_row(source="provider_a", close="100.00")
    row_b = make_row(source="provider_b", close="105.00")

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [row_a, row_b],
    )

    close_discs = [d for d in report["discrepancies"] if d["metric"] == "close"]
    assert len(close_discs) == 1
    assert close_discs[0]["source_a"] == "provider_a"
    assert close_discs[0]["source_b"] == "provider_b"
    assert close_discs[0]["threshold_pct"] == PRICE_DISCREPANCY_THRESHOLD_PCT
    assert close_discs[0]["pct_difference"] > 1.0

    assert any(
        f["code"] == "cross_provider_close_discrepancy" for f in report["findings"]
    )


def test_cross_provider_volume_discrepancy_detection(monkeypatch):
    """Volume discrepancies exceeding 5% are flagged."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [date(2026, 9, 24)],
    )

    # 100,000 vs 120,000 is ~18% difference (> 5.0%)
    row_a = make_row(source="provider_a", volume=100000)
    row_b = make_row(source="provider_b", volume=120000)

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [row_a, row_b],
    )

    vol_discs = [d for d in report["discrepancies"] if d["metric"] == "volume"]
    assert len(vol_discs) == 1
    assert vol_discs[0]["threshold_pct"] == VOLUME_DISCREPANCY_THRESHOLD_PCT
    assert any(
        f["code"] == "cross_provider_volume_discrepancy" for f in report["findings"]
    )


def test_ohlcv_negative_volume_detection(monkeypatch):
    """Negative volume is flagged as a fatal error and penalizes quality score."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [date(2026, 9, 24)],
    )

    row = make_row(volume=-500)
    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [row],
    )

    assert report["status"] == "error"
    assert any(f["code"] == "negative_volume" for f in report["findings"])
    assert report["quality_score"] <= 40.0


def test_flat_pricing_streak_detection(monkeypatch):
    """Prices frozen (open==high==low==close) across 3+ consecutive sessions are flagged."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [],
    )

    rows = [
        make_row(
            day=date(2026, 9, 21),
            open_price="100",
            high="100",
            low="100",
            close="100",
        ),
        make_row(
            day=date(2026, 9, 22),
            open_price="100",
            high="100",
            low="100",
            close="100",
        ),
        make_row(
            day=date(2026, 9, 23),
            open_price="100",
            high="100",
            low="100",
            close="100",
        ),
    ]

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 21),
        date(2026, 9, 23),
        rows,
    )

    assert any(f["code"] == "flat_pricing_streak" for f in report["findings"])


def test_volume_spike_anomaly_detection(monkeypatch):
    """Volume exceeding 5x the median of historical sessions is flagged."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [],
    )

    rows = [
        make_row(day=date(2026, 9, 20), volume=10000),
        make_row(day=date(2026, 9, 21), volume=10500),
        make_row(day=date(2026, 9, 22), volume=9800),
        make_row(day=date(2026, 9, 23), volume=10200),
        make_row(day=date(2026, 9, 24), volume=10100),
        make_row(day=date(2026, 9, 25), volume=65000),  # 6.5x median
    ]

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 20),
        date(2026, 9, 25),
        rows,
    )

    assert any(f["code"] == "volume_spike_anomaly" for f in report["findings"])


def test_adjusted_close_shift_detection(monkeypatch):
    """Step shifts in close / adjusted_close ratio (>30%) are detected."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [],
    )

    rows = [
        make_row(
            day=date(2026, 9, 21),
            close="100",
            adjusted_close="100",  # ratio = 1.0
        ),
        make_row(
            day=date(2026, 9, 22),
            close="100",
            adjusted_close="50",  # ratio = 2.0 (100% shift)
        ),
    ]

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 21),
        date(2026, 9, 22),
        rows,
    )

    assert any(f["code"] == "adjusted_close_shift" for f in report["findings"])


def test_insufficient_data_status_when_few_observations(monkeypatch):
    """When expected sessions >= 5 but fewer than 3 dates exist, status is insufficient_data."""
    expected_dates = [
        date(2026, 9, 20),
        date(2026, 9, 21),
        date(2026, 9, 22),
        date(2026, 9, 23),
        date(2026, 9, 24),
    ]
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: expected_dates,
    )

    # Only 1 observation out of 5 expected
    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 20),
        date(2026, 9, 24),
        [make_row(day=date(2026, 9, 20))],
    )

    assert report["status"] == "insufficient_data"
    assert report["quality_status"] == "insufficient_data"
    assert report["quality_score"] is None
    assert report["evidence_sufficiency"] == "insufficient"


def test_unsupported_checks_disclosure(monkeypatch):
    """Corporate actions and single provider checks are explicitly documented."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [],
    )

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [make_row(source="single_source")],
    )

    checks = {c["check"]: c for c in report["unsupported_checks"]}
    assert "corporate_action_events" in checks
    assert checks["corporate_action_events"]["status"] == "unsupported"

    assert "cross_provider_comparison" in checks
    assert checks["cross_provider_comparison"]["status"] == "insufficient_evidence"


def test_quality_score_capping_on_fatal_error(monkeypatch):
    """Fatal OHLC errors cap quality score to 40.0 maximum."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [date(2026, 9, 24)],
    )

    # High lower than Open/Close is a fatal error
    row = make_row(open_price="100", high="90", low="80", close="95")
    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [row],
    )

    assert report["status"] == "error"
    assert report["quality_score"] <= 40.0


def test_adjusted_close_comparison_skipped_when_methodologies_not_comparable(
    monkeypatch,
):
    """When providers use incompatible adjustment methodologies, raw adjusted close is not compared."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [date(2026, 9, 24)],
    )

    # Provider A has unadjusted prices (ratio = 1.0), Provider B has split-adjusted (ratio = 0.5)
    row_a = make_row(
        source="provider_a",
        close="100.00",
        adjusted_close="100.00",
    )
    row_b = make_row(
        source="provider_b",
        close="100.00",
        adjusted_close="50.00",
    )
    row_a["adjustment_methodology"] = "unadjusted"
    row_b["adjustment_methodology"] = "split_adjusted"

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [row_a, row_b],
    )

    # Adjusted close discrepancy should NOT be recorded because adjustment methodologies differ
    adj_discs = [d for d in report["discrepancies"] if d["metric"] == "adjusted_close"]
    assert len(adj_discs) == 0

    # Explicitly compatible methodologies should allow adjusted-close comparison:
    row_a2 = make_row(
        source="provider_a",
        close="100.00",
        adjusted_close="50.00",
    )
    row_b2 = make_row(
        source="provider_b",
        close="110.00",
        adjusted_close="55.00",
    )
    row_a2["adjustment_methodology"] = "split_adjusted"
    row_b2["adjustment_methodology"] = "split_adjusted"

    report2 = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [row_a2, row_b2],
    )
    adj_discs2 = [
        d for d in report2["discrepancies"] if d["metric"] == "adjusted_close"
    ]
    assert len(adj_discs2) == 1


def test_calendar_unavailable_data_does_not_receive_unjustified_completeness_points(
    monkeypatch,
):
    """Calendar-unavailable data must receive 0 completeness points, not 35."""

    def unsupported_calendar(start, end, exchange):
        raise UnsupportedTradingCalendarError("Calendar unavailable")

    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        unsupported_calendar,
    )

    report = build_price_quality_report(
        "UNKNOWN",
        "UNKNOWN",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [make_row()],
    )

    assert report["calendar_available"] is False
    assert report["completeness_pct"] is None
    # Cannot receive full 100 points without completeness verification
    # Freshness (20) + Validity (30) = 50 / 85 * 100 = 58.8
    assert report["quality_score"] is not None
    assert report["quality_score"] < 65.0
    assert any(
        c["check"] == "trading_session_completeness"
        for c in report["unsupported_checks"]
    )


def test_single_provider_scores_clearly_disclose_unverified_status(monkeypatch):
    """Single-provider datasets disclose lack of independent verification."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [date(2026, 9, 24)],
    )

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 24),
        date(2026, 9, 24),
        [make_row(source="single_source")],
    )

    assert report["independent_provider_verification"] is False
    assert report["independent_verification_note"] is not None
    assert "single provider" in report["independent_verification_note"].lower()

    checks = {c["check"]: c for c in report["unsupported_checks"]}
    assert "independent_provider_verification" in checks
    assert (
        checks["independent_provider_verification"]["status"] == "insufficient_evidence"
    )


def test_quality_status_poor_when_score_below_60(monkeypatch):
    """Scores below 60 without fatal errors must be classified as 'poor'."""
    monkeypatch.setattr(
        quality,
        "get_expected_trading_dates",
        lambda start, end, exchange: [
            date(2026, 9, d) for d in range(1, 21)
        ],  # 20 expected sessions
    )

    # Stale data with 3 missing sessions and multiple warnings, score < 60
    rows = [
        make_row(
            day=date(2026, 9, 1),
            retrieved_at=datetime.now(UTC) - timedelta(days=10),  # Stale: freshness 0
        ),
        make_row(
            day=date(2026, 9, 2),
            close="100",
            retrieved_at=datetime.now(UTC) - timedelta(days=10),
        ),
        make_row(
            day=date(2026, 9, 3),
            high="135",
            close="130",  # Large movement: warning
            retrieved_at=datetime.now(UTC) - timedelta(days=10),
        ),
    ]

    report = build_price_quality_report(
        "RELIANCE.BSE",
        "BSE",
        date(2026, 9, 1),
        date(2026, 9, 20),
        rows,
    )

    # 3 distinct dates out of 20 = 15% completeness. Stale = 0 freshness. Warnings present.
    assert report["quality_score"] is not None
    assert report["quality_score"] < 60.0
    assert report["status"] == "poor"
    assert report["quality_status"] == "poor"
