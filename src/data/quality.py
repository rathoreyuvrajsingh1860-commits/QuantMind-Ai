import statistics
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

from src.config.settings import settings
from src.data.trading_calendar import (
    UnsupportedTradingCalendarError,
    get_expected_trading_dates,
)

PRICE_DISCREPANCY_THRESHOLD_PCT = 1.0
VOLUME_DISCREPANCY_THRESHOLD_PCT = 5.0
LARGE_PRICE_MOVEMENT_THRESHOLD_PCT = Decimal("20")
ADJUSTED_CLOSE_SHIFT_THRESHOLD = Decimal("0.30")
FLAT_PRICING_STREAK_MIN_DAYS = 3

PROVIDER_ADJUSTMENT_METHODOLOGIES: dict[str, str] = {
    # Known provider adjustment methodology registry
}


def _detect_ohlcv_anomalies(
    ordered: list[dict],
    by_source: dict[str, list[dict]],
) -> list[dict]:
    """Detect OHLCV violations, non-positive prices, flatlines, and volume spikes."""
    findings: list[dict] = []
    seen = set()

    for row in ordered:
        key = (row["date"], row["source"])
        if key in seen:
            findings.append(
                {
                    "severity": "error",
                    "code": "duplicate_observation",
                    "message": "Duplicate stored observation for this source and date.",
                    "date": row["date"],
                    "source": row["source"],
                }
            )
        seen.add(key)

        prices = (row["open"], row["high"], row["low"], row["close"])
        if (
            any(not value.is_finite() or value <= 0 for value in prices)
            or row["high"] < max(row["open"], row["close"])
            or row["low"] > min(row["open"], row["close"])
            or row["low"] > row["high"]
        ):
            findings.append(
                {
                    "severity": "error",
                    "code": "invalid_ohlc",
                    "message": "Stored OHLC values are non-positive or inconsistent.",
                    "date": row["date"],
                    "source": row["source"],
                }
            )

        volume = row.get("volume")
        if volume is not None and volume < 0:
            findings.append(
                {
                    "severity": "error",
                    "code": "negative_volume",
                    "message": f"Negative trading volume ({volume}) recorded for session.",
                    "date": row["date"],
                    "source": row["source"],
                }
            )

        adj_close = row.get("adjusted_close")
        if adj_close is not None and (not adj_close.is_finite() or adj_close <= 0):
            findings.append(
                {
                    "severity": "error",
                    "code": "invalid_adjusted_close",
                    "message": "Adjusted close value is non-positive or non-finite.",
                    "date": row["date"],
                    "source": row["source"],
                }
            )

    # Per-source time-series anomalies
    for source, source_rows in by_source.items():
        # 1. Consecutive price movements and adjusted-close ratio shifts
        for previous, current in pairwise(source_rows):
            previous_price = previous.get("adjusted_close") or previous["close"]
            current_price = current.get("adjusted_close") or current["close"]
            if (
                previous_price.is_finite()
                and current_price.is_finite()
                and previous_price > 0
            ):
                change = (
                    abs(current_price - previous_price)
                    / previous_price
                    * Decimal("100")
                )
                if change > LARGE_PRICE_MOVEMENT_THRESHOLD_PCT:
                    findings.append(
                        {
                            "severity": "warning",
                            "code": "large_daily_price_movement",
                            "message": f"Price movement is {change:.2f}% between consecutive stored observations.",
                            "date": current["date"],
                            "source": source,
                        }
                    )

            # Check close / adjusted_close ratio shifts (indicating corporate actions / split adjustments)
            prev_adj = previous.get("adjusted_close")
            curr_adj = current.get("adjusted_close")
            if (
                prev_adj is not None
                and curr_adj is not None
                and prev_adj > 0
                and curr_adj > 0
                and previous["close"] > 0
                and current["close"] > 0
            ):
                prev_ratio = previous["close"] / prev_adj
                curr_ratio = current["close"] / curr_adj
                ratio_shift = abs(curr_ratio - prev_ratio) / prev_ratio
                if ratio_shift > ADJUSTED_CLOSE_SHIFT_THRESHOLD:
                    findings.append(
                        {
                            "severity": "info",
                            "code": "adjusted_close_shift",
                            "message": f"Close-to-adjusted ratio shifted by {float(ratio_shift * 100):.1f}% between consecutive sessions, indicating corporate action adjustment.",
                            "date": current["date"],
                            "source": source,
                        }
                    )

        # 2. Flat / frozen pricing streak detection
        flat_streak: list[dict] = []
        for r in source_rows:
            is_flat_candle = (
                r["open"] == r["high"] == r["low"] == r["close"] and r["close"] > 0
            )
            if is_flat_candle and (
                not flat_streak or r["close"] == flat_streak[0]["close"]
            ):
                flat_streak.append(r)
            else:
                if len(flat_streak) >= FLAT_PRICING_STREAK_MIN_DAYS:
                    findings.append(
                        {
                            "severity": "warning",
                            "code": "flat_pricing_streak",
                            "message": f"Price remained completely frozen at {flat_streak[0]['close']} across {len(flat_streak)} consecutive trading sessions.",
                            "date": flat_streak[-1]["date"],
                            "source": source,
                        }
                    )
                flat_streak = [r] if is_flat_candle else []

        if len(flat_streak) >= FLAT_PRICING_STREAK_MIN_DAYS:
            findings.append(
                {
                    "severity": "warning",
                    "code": "flat_pricing_streak",
                    "message": f"Price remained completely frozen at {flat_streak[0]['close']} across {len(flat_streak)} consecutive trading sessions.",
                    "date": flat_streak[-1]["date"],
                    "source": source,
                }
            )

        # 3. Unusual volume spikes
        positive_volumes = [
            int(r["volume"])
            for r in source_rows
            if r.get("volume") is not None and r["volume"] > 0
        ]
        if len(positive_volumes) >= 5:
            med_vol = statistics.median(positive_volumes)
            if med_vol > 0:
                for r in source_rows:
                    vol = r.get("volume")
                    if vol is not None and vol > 5 * med_vol:
                        multiple = vol / med_vol
                        findings.append(
                            {
                                "severity": "info",
                                "code": "volume_spike_anomaly",
                                "message": f"Volume of {vol:,} is {multiple:.1f}x the median session volume ({med_vol:,.0f}).",
                                "date": r["date"],
                                "source": source,
                            }
                        )

    return findings


def _detect_cross_provider_discrepancies(
    ordered: list[dict],
) -> tuple[list[dict], list[dict], dict[str, dict[str, int]], list[dict]]:
    """Compare overlapping observations from different sources on matching dates."""
    by_date: dict[date, dict[str, dict]] = {}
    for r in ordered:
        by_date.setdefault(r["date"], {})[r["source"]] = r

    discrepancies: list[dict] = []
    findings: list[dict] = []
    cross_provider_stats: dict[str, dict[str, int]] = {}
    unsupported_checks: list[dict] = []
    seen_unsupported_reasons: set[tuple[str, str]] = set()

    for d, sources_map in sorted(by_date.items()):
        source_names = sorted(sources_map.keys())
        if len(source_names) < 2:
            continue

        for i in range(len(source_names)):
            for j in range(i + 1, len(source_names)):
                s_a = source_names[i]
                s_b = source_names[j]
                r_a = sources_map[s_a]
                r_b = sources_map[s_b]

                stats_a = cross_provider_stats.setdefault(
                    s_a, {"total": 0, "agreed": 0}
                )
                stats_b = cross_provider_stats.setdefault(
                    s_b, {"total": 0, "agreed": 0}
                )
                stats_a["total"] += 1
                stats_b["total"] += 1

                # Compare Close price
                close_agreed = True
                if (
                    r_a["close"].is_finite()
                    and r_b["close"].is_finite()
                    and r_a["close"] > 0
                    and r_b["close"] > 0
                ):
                    diff = abs(r_a["close"] - r_b["close"])
                    mean_val = (r_a["close"] + r_b["close"]) / Decimal("2")
                    pct_diff = float((diff / mean_val) * Decimal("100"))
                    if pct_diff > PRICE_DISCREPANCY_THRESHOLD_PCT:
                        close_agreed = False
                        discrepancies.append(
                            {
                                "date": d,
                                "metric": "close",
                                "source_a": s_a,
                                "value_a": r_a["close"],
                                "source_b": s_b,
                                "value_b": r_b["close"],
                                "difference": diff,
                                "pct_difference": round(pct_diff, 2),
                                "threshold_pct": PRICE_DISCREPANCY_THRESHOLD_PCT,
                                "message": f"Close price differs by {pct_diff:.2f}% between {s_a} and {s_b}.",
                            }
                        )
                        findings.append(
                            {
                                "severity": "warning",
                                "code": "cross_provider_close_discrepancy",
                                "message": f"Close price differs by {pct_diff:.2f}% between {s_a} ({r_a['close']}) and {s_b} ({r_b['close']}).",
                                "date": d,
                                "source": f"{s_a} vs {s_b}",
                            }
                        )

                if close_agreed:
                    stats_a["agreed"] += 1
                    stats_b["agreed"] += 1

                # Compare Open, High, Low
                for metric in ("open", "high", "low"):
                    v_a = r_a[metric]
                    v_b = r_b[metric]
                    if v_a.is_finite() and v_b.is_finite() and v_a > 0 and v_b > 0:
                        diff = abs(v_a - v_b)
                        mean_val = (v_a + v_b) / Decimal("2")
                        pct_diff = float((diff / mean_val) * Decimal("100"))
                        if pct_diff > PRICE_DISCREPANCY_THRESHOLD_PCT:
                            discrepancies.append(
                                {
                                    "date": d,
                                    "metric": metric,
                                    "source_a": s_a,
                                    "value_a": v_a,
                                    "source_b": s_b,
                                    "value_b": v_b,
                                    "difference": diff,
                                    "pct_difference": round(pct_diff, 2),
                                    "threshold_pct": PRICE_DISCREPANCY_THRESHOLD_PCT,
                                    "message": f"{metric.capitalize()} price differs by {pct_diff:.2f}% between {s_a} and {s_b}.",
                                }
                            )

                # Compare Adjusted Close ONLY where explicit methodology compatibility is established
                adj_a = r_a.get("adjusted_close")
                adj_b = r_b.get("adjusted_close")
                if (
                    adj_a is not None
                    and adj_b is not None
                    and adj_a.is_finite()
                    and adj_b.is_finite()
                    and adj_a > 0
                    and adj_b > 0
                ):
                    method_a = r_a.get(
                        "adjustment_methodology"
                    ) or PROVIDER_ADJUSTMENT_METHODOLOGIES.get(s_a)
                    method_b = r_b.get(
                        "adjustment_methodology"
                    ) or PROVIDER_ADJUSTMENT_METHODOLOGIES.get(s_b)

                    if method_a is None or method_b is None:
                        reason = (
                            f"Adjusted close comparison between {s_a} and {s_b} is unsupported "
                            "because adjustment methodology metadata is unknown or unverified."
                        )
                        key = ("adjusted_close_comparison", reason)
                        if key not in seen_unsupported_reasons:
                            seen_unsupported_reasons.add(key)
                            unsupported_checks.append(
                                {
                                    "check": "adjusted_close_comparison",
                                    "status": "unsupported",
                                    "reason": reason,
                                }
                            )
                    elif method_a != method_b:
                        reason = (
                            f"Adjusted close comparison between {s_a} ({method_a}) and {s_b} ({method_b}) "
                            "is unsupported due to incompatible adjustment methodologies."
                        )
                        key = ("adjusted_close_comparison", reason)
                        if key not in seen_unsupported_reasons:
                            seen_unsupported_reasons.add(key)
                            unsupported_checks.append(
                                {
                                    "check": "adjusted_close_comparison",
                                    "status": "unsupported",
                                    "reason": reason,
                                }
                            )
                    else:
                        # Explicit methodology compatibility established!
                        diff = abs(adj_a - adj_b)
                        mean_val = (adj_a + adj_b) / Decimal("2")
                        pct_diff = float((diff / mean_val) * Decimal("100"))
                        if pct_diff > PRICE_DISCREPANCY_THRESHOLD_PCT:
                            discrepancies.append(
                                {
                                    "date": d,
                                    "metric": "adjusted_close",
                                    "source_a": s_a,
                                    "value_a": adj_a,
                                    "source_b": s_b,
                                    "value_b": adj_b,
                                    "difference": diff,
                                    "pct_difference": round(pct_diff, 2),
                                    "threshold_pct": PRICE_DISCREPANCY_THRESHOLD_PCT,
                                    "message": f"Adjusted close differs by {pct_diff:.2f}% between {s_a} and {s_b}.",
                                }
                            )

                # Compare Volume
                vol_a = r_a.get("volume")
                vol_b = r_b.get("volume")
                if vol_a is not None and vol_b is not None and vol_a > 0 and vol_b > 0:
                    dec_vol_a = Decimal(str(vol_a))
                    dec_vol_b = Decimal(str(vol_b))
                    diff = abs(dec_vol_a - dec_vol_b)
                    mean_vol = (dec_vol_a + dec_vol_b) / Decimal("2")
                    pct_diff = float((diff / mean_vol) * Decimal("100"))
                    if pct_diff > VOLUME_DISCREPANCY_THRESHOLD_PCT:
                        discrepancies.append(
                            {
                                "date": d,
                                "metric": "volume",
                                "source_a": s_a,
                                "value_a": dec_vol_a,
                                "source_b": s_b,
                                "value_b": dec_vol_b,
                                "difference": diff,
                                "pct_difference": round(pct_diff, 2),
                                "threshold_pct": VOLUME_DISCREPANCY_THRESHOLD_PCT,
                                "message": f"Volume differs by {pct_diff:.2f}% between {s_a} and {s_b}.",
                            }
                        )
                        findings.append(
                            {
                                "severity": "info",
                                "code": "cross_provider_volume_discrepancy",
                                "message": f"Volume differs by {pct_diff:.2f}% between {s_a} ({vol_a}) and {s_b} ({vol_b}).",
                                "date": d,
                                "source": f"{s_a} vs {s_b}",
                            }
                        )

    return discrepancies, findings, cross_provider_stats, unsupported_checks


def _assess_source_reliability(
    by_source: dict[str, list[dict]],
    expected_dates: list[date],
    findings: list[dict],
    cross_provider_stats: dict[str, dict[str, int]],
) -> list[dict]:
    """Calculate deterministic source reliability metrics per provider."""
    source_reliability: list[dict] = []

    for source, source_rows in sorted(by_source.items()):
        obs_count = len(source_rows)
        source_dates = {r["date"] for r in source_rows}
        dist_dates = len(source_dates)

        coverage_pct = (
            min(100.0, round((dist_dates / len(expected_dates)) * 100.0, 1))
            if expected_dates
            else None
        )

        error_count = sum(
            1
            for f in findings
            if f["severity"] == "error" and f.get("source") == source
        )
        warning_count = sum(
            1
            for f in findings
            if f["severity"] == "warning"
            and (
                f.get("source") == source
                or (f.get("source") and source in f["source"].split(" vs "))
            )
        )

        stats = cross_provider_stats.get(source)
        agreement_rate_pct = None
        if stats and stats["total"] > 0:
            agreement_rate_pct = round((stats["agreed"] / stats["total"]) * 100.0, 1)

        # Timestamps for this source
        ts_list = [
            r["retrieved_at"] for r in source_rows if r.get("retrieved_at") is not None
        ]
        latest_ts = max(ts_list) if ts_list else None
        age_hours = None
        if latest_ts is not None:
            if latest_ts.tzinfo is None:
                latest_ts = latest_ts.replace(tzinfo=UTC)
            age_hours = round((datetime.now(UTC) - latest_ts).total_seconds() / 3600, 2)

        # Evidence sufficiency classification
        if obs_count >= 15:
            sufficiency = "high"
        elif obs_count >= 5:
            sufficiency = "moderate"
        elif obs_count >= 1:
            sufficiency = "low"
        else:
            sufficiency = "insufficient"

        # Deterministic Reliability Score (0 to 100)
        if obs_count == 0:
            score = None
        else:
            base = 100.0
            error_pen = min(50.0, error_count * 25.0)
            warning_pen = min(25.0, warning_count * 5.0)

            cov_factor = (
                0.5 + 0.5 * (coverage_pct / 100.0) if coverage_pct is not None else 1.0
            )
            agr_factor = (
                0.8 + 0.2 * (agreement_rate_pct / 100.0)
                if agreement_rate_pct is not None
                else 1.0
            )

            raw = (base - error_pen - warning_pen) * cov_factor * agr_factor
            if error_count > 0:
                raw = min(raw, 40.0)
            score = round(min(100.0, max(0.0, raw)), 1)

        source_reliability.append(
            {
                "source": source,
                "observation_count": obs_count,
                "distinct_dates": dist_dates,
                "coverage_pct": coverage_pct,
                "agreement_rate_pct": agreement_rate_pct,
                "error_count": error_count,
                "warning_count": warning_count,
                "reliability_score": score,
                "evidence_sufficiency": sufficiency,
                "latest_retrieved_at": latest_ts,
                "latest_data_age_hours": age_hours,
            }
        )

    return source_reliability


def build_price_quality_report(
    symbol: str,
    exchange: str | None,
    start: date,
    end: date,
    rows: list[dict],
) -> dict:
    """Build a comprehensive, deterministic quality intelligence assessment."""
    findings: list[dict] = []
    ordered = sorted(rows, key=lambda row: (row["date"], row["source"]))
    dates = {row["date"] for row in ordered}

    by_source: dict[str, list[dict]] = {}
    for row in ordered:
        by_source.setdefault(row["source"], []).append(row)

    # 1. OHLCV Anomaly Detection
    findings.extend(_detect_ohlcv_anomalies(ordered, by_source))

    # 2. Calendar and Trading Session Coverage
    try:
        expected = get_expected_trading_dates(start, end, exchange)
        calendar_available = True
    except UnsupportedTradingCalendarError:
        expected = []
        calendar_available = False
        findings.append(
            {
                "severity": "info",
                "code": "calendar_unavailable",
                "message": "No verified exchange calendar is configured for this exchange and date range.",
                "date": None,
                "source": None,
            }
        )

    missing = [value for value in expected if value not in dates]
    for value in missing:
        findings.append(
            {
                "severity": "warning",
                "code": "missing_trading_session",
                "message": "No stored price observation exists for an expected trading session.",
                "date": value,
                "source": None,
            }
        )

    # 3. Cross-Provider Price Discrepancies
    (
        discrepancies,
        disc_findings,
        cross_provider_stats,
        adj_unsupported,
    ) = _detect_cross_provider_discrepancies(ordered)
    findings.extend(disc_findings)

    # 4. Freshness and Age Verification
    timestamps = [
        row["retrieved_at"] for row in ordered if row.get("retrieved_at") is not None
    ]
    latest = max(timestamps) if timestamps else None
    age_hours = None

    if latest is not None:
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=UTC)
        age = datetime.now(UTC) - latest
        age_hours = round(age.total_seconds() / 3600, 2)
        if age > timedelta(hours=settings.market_data_freshness_hours):
            findings.append(
                {
                    "severity": "warning",
                    "code": "stale_data",
                    "message": f"Latest stored observation exceeds the {settings.market_data_freshness_hours}-hour freshness target.",
                    "date": None,
                    "source": None,
                }
            )
    elif ordered:
        findings.append(
            {
                "severity": "warning",
                "code": "missing_retrieval_timestamp",
                "message": "Stored observations have no retrieval timestamp.",
                "date": None,
                "source": None,
            }
        )

    # 5. Unsupported Checks & Storage Disclosures
    unsupported_checks: list[dict] = [
        {
            "check": "corporate_action_events",
            "status": "unsupported",
            "reason": "Corporate action event history (splits and cash dividends) is not tracked in the current storage model.",
        }
    ]
    unsupported_checks.extend(adj_unsupported)
    if not calendar_available:
        unsupported_checks.append(
            {
                "check": "trading_session_completeness",
                "status": "unsupported",
                "reason": "Exchange trading calendar is unavailable for this exchange and date range; session completeness cannot be verified.",
            }
        )
    if len(by_source) < 2:
        unsupported_checks.append(
            {
                "check": "cross_provider_comparison",
                "status": "insufficient_evidence",
                "reason": "Only a single data provider is present for this range; cross-provider discrepancy analysis requires 2 or more sources.",
            }
        )
        unsupported_checks.append(
            {
                "check": "independent_provider_verification",
                "status": "insufficient_evidence",
                "reason": "Single-provider dataset; independent cross-provider price verification is unavailable.",
            }
        )

    # 6. Source Reliability Assessment
    source_reliability = _assess_source_reliability(
        by_source,
        expected,
        findings,
        cross_provider_stats,
    )

    # 7. Instrument-Level Quality Scoring & Sufficiency
    errors = sum(item["severity"] == "error" for item in findings)
    warnings = sum(item["severity"] == "warning" for item in findings)
    has_multiple_sources = len(by_source) >= 2 and bool(cross_provider_stats)
    independent_verification = has_multiple_sources
    independent_verification_note = (
        None
        if has_multiple_sources
        else "Score is based on a single provider; independent cross-provider verification is unavailable."
    )

    completeness_pct: float | None = None
    if calendar_available and expected:
        completeness_pct = min(100.0, round((len(dates) / len(expected)) * 100.0, 1))
    elif calendar_available and not expected and ordered:
        completeness_pct = 100.0

    if not ordered:
        quality_score = None
        quality_status = "no_data"
        status = "no_data"
        sufficiency = "insufficient"
    elif calendar_available and len(expected) >= 5 and len(dates) < 3:
        quality_score = None
        quality_status = "insufficient_data"
        status = "insufficient_data"
        sufficiency = "insufficient"
    else:
        # Determine evidence sufficiency
        if len(dates) >= 20 or (
            completeness_pct is not None
            and completeness_pct >= 80.0
            and len(dates) >= 10
        ):
            sufficiency = "high"
        elif len(dates) >= 5:
            sufficiency = "moderate"
        else:
            sufficiency = "low"

        # Deterministic Score Components:
        # A. Completeness (35 pts) - Calendar-unavailable data receives 0 completeness points
        if completeness_pct is not None:
            completeness_pts = 35.0 * (completeness_pct / 100.0)
        else:
            completeness_pts = 0.0

        # B. Freshness (20 pts)
        if age_hours is None:
            freshness_pts = 10.0
        elif age_hours <= settings.market_data_freshness_hours:
            freshness_pts = 20.0
        else:
            excess = age_hours - settings.market_data_freshness_hours
            freshness_pts = max(0.0, 20.0 - (excess / 24.0) * 5.0)

        # C. Validity & Integrity (30 pts)
        fatal_deduction = min(30.0, errors * 15.0)
        warning_deduction = min(15.0, warnings * 3.0)
        validity_pts = max(0.0, 30.0 - fatal_deduction - warning_deduction)

        # D. Cross-Provider Agreement (15 pts)
        if cross_provider_stats:
            total_overlaps = sum(s["total"] for s in cross_provider_stats.values())
            agreed_overlaps = sum(s["agreed"] for s in cross_provider_stats.values())
            agreement_ratio = (
                (agreed_overlaps / total_overlaps) if total_overlaps > 0 else 1.0
            )
            consistency_pts = 15.0 * agreement_ratio
            raw_score = (
                completeness_pts + freshness_pts + validity_pts + consistency_pts
            )
        else:
            # Single provider: re-normalize the remaining 85 points to 100-point scale
            raw_sum = completeness_pts + freshness_pts + validity_pts
            raw_score = (raw_sum / 85.0) * 100.0

        if errors > 0:
            raw_score = min(raw_score, 40.0)

        quality_score = round(min(100.0, max(0.0, raw_score)), 1)

        if errors > 0:
            quality_status = "error" if quality_score < 40.0 else "poor"
            status = "error"
        elif quality_score < 60.0:
            quality_status = "poor"
            status = "poor"
        elif quality_score < 85.0 or warnings > 0:
            quality_status = "warning"
            status = "warning"
        else:
            quality_status = "healthy"
            status = "healthy"

    return {
        "symbol": symbol,
        "exchange": exchange,
        "start": start,
        "end": end,
        "status": status,
        "observation_count": len(ordered),
        "distinct_dates": len(dates),
        "expected_sessions": len(expected) if calendar_available else None,
        "missing_sessions": len(missing) if calendar_available else None,
        "calendar_available": calendar_available,
        "latest_retrieved_at": latest,
        "latest_data_age_hours": age_hours,
        "findings": findings,
        "quality_score": quality_score,
        "quality_status": quality_status,
        "evidence_sufficiency": sufficiency,
        "completeness_pct": completeness_pct,
        "freshness_target_hours": settings.market_data_freshness_hours,
        "discrepancies": discrepancies,
        "source_reliability": source_reliability,
        "unsupported_checks": unsupported_checks,
        "independent_provider_verification": independent_verification,
        "independent_verification_note": independent_verification_note,
    }
