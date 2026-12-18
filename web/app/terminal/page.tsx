"use client";

import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import MarketChart, { type MarketBar } from "@/components/MarketChart";

type MarketProfile = {
  symbol: string;
  name: string;
  exchange: string | null;
  country: string | null;
  sector: string | null;
  industry: string | null;
  currency: string | null;
};

type PriceBar = MarketBar & {
  source: string;
  retrieved_at: string;
  adjusted_close?: string | number | null;
};

type PriceHistory = {
  symbol: string;
  start: string;
  end: string;
  count: number;
  data: PriceBar[];
};

type PriceQualityFinding = {
  severity: "error" | "warning" | "info";
  code: string;
  message: string;
  date: string | null;
  source: string | null;
};

type PriceDiscrepancy = {
  date: string;
  metric: string;
  source_a: string;
  value_a: number | string;
  source_b: string;
  value_b: number | string;
  difference: number | string;
  pct_difference: number;
  threshold_pct: number;
  message: string;
};

type SourceReliability = {
  source: string;
  observation_count: number;
  distinct_dates: number;
  coverage_pct: number | null;
  agreement_rate_pct: number | null;
  error_count: number;
  warning_count: number;
  reliability_score: number | null;
  evidence_sufficiency: "high" | "moderate" | "low" | "insufficient";
  latest_retrieved_at: string | null;
  latest_data_age_hours: number | null;
};

type UnsupportedCheck = {
  check: string;
  status: "unsupported" | "insufficient_evidence";
  reason: string;
};

type PriceQuality = {
  symbol: string;
  exchange: string | null;
  start: string;
  end: string;
  status:
    | "healthy"
    | "warning"
    | "error"
    | "poor"
    | "insufficient_data"
    | "no_data";
  observation_count: number;
  distinct_dates: number;
  expected_sessions: number | null;
  missing_sessions: number | null;
  calendar_available: boolean;
  latest_retrieved_at: string | null;
  latest_data_age_hours: number | null;
  findings: PriceQualityFinding[];
  quality_score?: number | null;
  quality_status?:
    | "healthy"
    | "warning"
    | "poor"
    | "error"
    | "insufficient_data"
    | "no_data";
  evidence_sufficiency?: "high" | "moderate" | "low" | "insufficient";
  completeness_pct?: number | null;
  freshness_target_hours?: number;
  discrepancies?: PriceDiscrepancy[];
  source_reliability?: SourceReliability[];
  unsupported_checks?: UnsupportedCheck[];
  independent_provider_verification?: boolean;
  independent_verification_note?: string | null;
};

type ProviderFailure = {
  provider: string | null;
  start: string;
  end: string;
  error: string;
};

type HistoricalRecoveryReport = {
  symbol: string;
  exchange: string | null;
  start: string;
  end: string;
  status:
    | "success"
    | "partial"
    | "failed"
    | "already_covered"
    | "unsupported_calendar";
  expected_sessions: number;
  previously_covered_sessions: number;
  newly_recovered_sessions: number;
  remaining_missing_sessions: number;
  failed_sessions: number;
  calendar_available: boolean;
  calendar_status: string | null;
  recovered_dates: string[];
  remaining_dates: string[];
  failed_dates: string[];
  provider_failures: ProviderFailure[];
  message: string | null;
};

type InstrumentSearchResult = MarketProfile;

const API_URL = "http://localhost:8000/api/market";

function isoDate(date: Date) {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

function dateMonthsAgo(months: number) {
  const date = new Date();
  date.setMonth(date.getMonth() - months);
  return isoDate(date);
}

function formatPrice(
  value: string | number | null | undefined,
  currency: string,
) {
  if (value == null || !Number.isFinite(Number(value))) return "—";

  try {
    return new Intl.NumberFormat("en-IN", {
      style: "currency",
      currency,
      maximumFractionDigits: 2,
    }).format(Number(value));
  } catch {
    return `${currency} ${Number(value).toLocaleString("en-IN")}`;
  }
}

function formatDate(value: string) {
  if (!value) return "—";

  const date = new Date(`${value.slice(0, 10)}T12:00:00`);
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleDateString("en-IN", {
        day: "2-digit",
        month: "short",
        year: "numeric",
      });
}

function formatTimestamp(value: string | undefined) {
  if (!value) return "Unavailable";

  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleString("en-IN", {
        dateStyle: "medium",
        timeStyle: "short",
      });
}

export default function MarketTerminalPage() {
  const [symbolInput, setSymbolInput] = useState("RELIANCE:NSE");
  const [symbol, setSymbol] = useState("RELIANCE:NSE");
  const [start, setStart] = useState(() => dateMonthsAgo(12));
  const [end, setEnd] = useState(() => isoDate(new Date()));
  const [profile, setProfile] = useState<MarketProfile | null>(null);
  const [history, setHistory] = useState<PriceHistory | null>(null);
  const [quality, setQuality] = useState<PriceQuality | null>(null);
  const [qualityLoading, setQualityLoading] = useState(false);
  const [qualityError, setQualityError] = useState("");
  const [recovering, setRecovering] = useState(false);
  const [recoveryReport, setRecoveryReport] =
    useState<HistoricalRecoveryReport | null>(null);
  const [recoveryError, setRecoveryError] = useState("");
  const [mode, setMode] = useState<"candles" | "line">("candles");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [searchResults, setSearchResults] = useState<InstrumentSearchResult[]>(
    [],
  );
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState("");
  const [hasSearched, setHasSearched] = useState(false);

  async function searchInstruments(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const query = symbolInput.trim();

    if (!query) {
      setSearchError("Enter a company name or ticker to search.");
      setSearchResults([]);
      setHasSearched(false);
      return;
    }

    setSearching(true);
    setSearchError("");
    setHasSearched(true);

    try {
      const response = await fetch(
        `${API_URL}/search?q=${encodeURIComponent(query)}`,
        { cache: "no-store" },
      );
      const payload = await response.json().catch(() => null);

      if (!response.ok) {
        throw new Error(
          payload?.detail ?? `Instrument search failed (${response.status}).`,
        );
      }

      if (!Array.isArray(payload)) {
        throw new Error(
          "The instrument search returned an unexpected response.",
        );
      }

      setSearchResults(payload as InstrumentSearchResult[]);
    } catch (err) {
      setSearchResults([]);
      setSearchError(
        err instanceof Error ? err.message : "Unable to search instruments.",
      );
    } finally {
      setSearching(false);
    }
  }

  function selectInstrument(instrument: InstrumentSearchResult) {
    setSymbolInput(instrument.symbol);
    setSearchResults([]);
    setSearchError("");
    setHasSearched(false);
    setRecoveryReport(null);
    setRecoveryError("");
    setSymbol(instrument.symbol);
  }

  const loadMarket = useCallback(async () => {
    if (!symbol.trim()) {
      setError("Enter a market symbol.");
      return;
    }

    if (!start || !end || start > end) {
      setError("Choose a valid date range. Start must not be after end.");
      return;
    }

    setLoading(true);
    setError("");
    setQuality(null);
    setQualityLoading(true);
    setQualityError("");

    try {
      const encodedSymbol = encodeURIComponent(symbol.trim());
      const query = new URLSearchParams({ start, end });

      const [profileResponse, historyResponse] = await Promise.all([
        fetch(`${API_URL}/${encodedSymbol}/profile`, { cache: "no-store" }),
        fetch(`${API_URL}/${encodedSymbol}/prices?${query.toString()}`, {
          cache: "no-store",
        }),
      ]);

      const profilePayload = await profileResponse.json().catch(() => null);
      const historyPayload = await historyResponse.json().catch(() => null);

      if (!profileResponse.ok) {
        throw new Error(
          profilePayload?.detail ??
            `Profile request failed (${profileResponse.status}).`,
        );
      }

      if (!historyResponse.ok) {
        throw new Error(
          historyPayload?.detail ??
            `Price history request failed (${historyResponse.status}).`,
        );
      }

      setProfile(profilePayload as MarketProfile);
      setHistory(historyPayload as PriceHistory);
      setSymbol(symbol.trim());

      try {
        const qualityResponse = await fetch(
          `${API_URL}/${encodedSymbol}/quality?${query.toString()}`,
          { cache: "no-store" },
        );
        const qualityPayload = await qualityResponse.json().catch(() => null);

        if (!qualityResponse.ok) {
          throw new Error(
            qualityPayload?.detail ??
              `Quality report request failed (${qualityResponse.status}).`,
          );
        }

        setQuality(qualityPayload as PriceQuality);
      } catch (qualityErr) {
        setQuality(null);
        setQualityError(
          qualityErr instanceof Error
            ? qualityErr.message
            : "Unable to load the data quality report.",
        );
      }
    } catch (err) {
      setProfile(null);
      setHistory(null);
      setQuality(null);
      setError(
        err instanceof Error
          ? err.message
          : "Unable to load market data. Check that the API is running.",
      );
    } finally {
      setLoading(false);
      setQualityLoading(false);
    }
  }, [symbol, start, end]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadMarket();
    }, 0);

    return () => window.clearTimeout(timer);
  }, [loadMarket]);

  const chartData = useMemo<MarketBar[]>(
    () =>
      (history?.data ?? []).map((bar) => ({
        date: bar.date,
        open: bar.open,
        high: bar.high,
        low: bar.low,
        close: bar.close,
        volume: bar.volume,
      })),
    [history],
  );

  const latestBar = history?.data.at(-1);
  const currency = profile?.currency || "INR";
  const sources = [...new Set((history?.data ?? []).map((bar) => bar.source))];
  const latestRetrievedAt = history?.data.reduce<string | undefined>(
    (latest, bar) =>
      !latest || bar.retrieved_at > latest ? bar.retrieved_at : latest,
    undefined,
  );

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setRecoveryReport(null);
    setRecoveryError("");
    setSymbol(symbolInput.trim());
  }

  function chooseRange(months: number) {
    setRecoveryReport(null);
    setRecoveryError("");
    setStart(dateMonthsAgo(months));
    setEnd(isoDate(new Date()));
  }

  async function handleRecover() {
    if (!symbol.trim()) {
      setRecoveryError("Enter a market symbol.");
      return;
    }
    if (!start || !end || start > end) {
      setRecoveryError(
        "Choose a valid date range. Start must not be after end.",
      );
      return;
    }

    setRecovering(true);
    setRecoveryError("");

    try {
      const encodedSymbol = encodeURIComponent(symbol.trim());
      const response = await fetch(`${API_URL}/${encodedSymbol}/recover`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ start, end }),
      });

      const payload = await response.json().catch(() => null);

      if (!response.ok) {
        throw new Error(
          payload?.detail ?? `Historical recovery failed (${response.status}).`,
        );
      }

      const report = payload as HistoricalRecoveryReport;
      setRecoveryReport(report);

      if (report.newly_recovered_sessions > 0) {
        await loadMarket();
      }
    } catch (err) {
      setRecoveryError(
        err instanceof Error
          ? err.message
          : "Unable to complete historical data recovery.",
      );
    } finally {
      setRecovering(false);
    }
  }

  return (
    <main className="min-h-screen bg-[#f7f7f5] text-[#171717]">
      <header className="border-b border-black/[0.07] bg-[#f7f7f5]">
        <div className="mx-auto flex min-h-16 max-w-[1440px] items-center justify-between gap-4 px-5 sm:px-8 lg:px-10">
          <Link href="/" className="flex items-center gap-3">
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-[#171717] text-sm font-semibold text-white">
              Q
            </span>
            <span className="text-sm font-semibold tracking-tight">
              QuantMind AI
            </span>
          </Link>

          <nav className="flex items-center gap-5 text-sm">
            <Link
              href="/"
              className="text-black/50 transition hover:text-black"
            >
              Research
            </Link>
            <span className="font-medium">Market Terminal</span>
          </nav>
        </div>
      </header>

      <div className="mx-auto max-w-[1440px] px-5 py-8 sm:px-8 lg:px-10 lg:py-10">
        <div className="flex flex-col justify-between gap-5 sm:flex-row sm:items-end">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-black/40">
              Market workspace
            </p>
            <h1 className="mt-2 text-3xl font-semibold tracking-tight sm:text-4xl">
              Market Terminal
            </h1>
            <p className="mt-2 max-w-xl text-sm leading-6 text-black/50">
              Explore historical market prices with candlesticks, volume, and
              closing-price trends.
            </p>
          </div>

          <span className="w-fit rounded-full border border-black/10 bg-white px-3 py-1.5 text-[11px] text-black/55">
            Historical daily data · Not live quotes
          </span>
        </div>

        <form
          onSubmit={handleSubmit}
          className="mt-8 grid gap-4 rounded-2xl border border-black/[0.08] bg-white p-5 sm:grid-cols-2 lg:grid-cols-[minmax(220px,1.4fr)_minmax(150px,1fr)_minmax(150px,1fr)_auto] lg:items-end"
        >
          <div className="block">
            <label className="mb-2 block text-xs font-medium text-black/55">
              Symbol or company
            </label>
            <div className="flex gap-2">
              <input
                value={symbolInput}
                onChange={(event) => setSymbolInput(event.target.value)}
                placeholder="Search Reliance, AAPL…"
                aria-label="Company name or market symbol"
                className="h-11 min-w-0 flex-1 rounded-lg border border-black/10 bg-[#fafaf8] px-3 text-sm outline-none transition focus:border-[#527b68]"
              />
              <button
                type="button"
                onClick={(event) => {
                  const form = event.currentTarget.form;
                  if (form)
                    void searchInstruments({
                      preventDefault: () => {},
                      currentTarget: form,
                    } as FormEvent<HTMLFormElement>);
                }}
                disabled={searching}
                className="h-11 rounded-lg border border-black/10 px-3 text-sm font-medium transition hover:bg-[#fafaf8] disabled:opacity-60"
              >
                {searching ? "Searching…" : "Search"}
              </button>
            </div>
          </div>

          <label className="block">
            <span className="mb-2 block text-xs font-medium text-black/55">
              Start date
            </span>
            <input
              type="date"
              value={start}
              max={end}
              onChange={(event) => setStart(event.target.value)}
              className="h-11 w-full rounded-lg border border-black/10 bg-[#fafaf8] px-3 text-sm outline-none focus:border-[#527b68]"
            />
          </label>

          <label className="block">
            <span className="mb-2 block text-xs font-medium text-black/55">
              End date
            </span>
            <input
              type="date"
              value={end}
              min={start}
              onChange={(event) => setEnd(event.target.value)}
              className="h-11 w-full rounded-lg border border-black/10 bg-[#fafaf8] px-3 text-sm outline-none focus:border-[#527b68]"
            />
          </label>

          <button
            type="submit"
            disabled={loading}
            className="h-11 rounded-lg bg-[#171717] px-5 text-sm font-medium text-white transition hover:bg-black/75 disabled:cursor-wait disabled:opacity-60"
          >
            {loading ? "Loading…" : "Load market"}
          </button>

          <div className="flex flex-wrap items-center gap-2 sm:col-span-2 lg:col-span-4">
            <span className="mr-1 text-xs text-black/40">Quick range</span>
            {[
              { label: "1M", months: 1 },
              { label: "3M", months: 3 },
              { label: "6M", months: 6 },
              { label: "1Y", months: 12 },
            ].map((range) => (
              <button
                key={range.label}
                type="button"
                onClick={() => chooseRange(range.months)}
                className="rounded-md border border-black/10 px-3 py-1.5 text-xs text-black/60 transition hover:border-black/30 hover:bg-[#fafaf8]"
              >
                {range.label}
              </button>
            ))}
          </div>
        </form>

        {(searchError ||
          (hasSearched && searchResults.length === 0 && !searching)) && (
          <div
            role={searchError ? "alert" : "status"}
            className="mt-4 rounded-xl border border-black/[0.08] bg-white px-4 py-3 text-sm text-black/60"
          >
            {searchError ||
              "No instruments found. Try another company name or ticker."}
          </div>
        )}

        {searchResults.length > 0 && (
          <section
            aria-label="Instrument search results"
            className="mt-4 overflow-hidden rounded-xl border border-black/[0.08] bg-white"
          >
            <div className="border-b border-black/[0.07] px-4 py-3">
              <p className="text-xs font-medium text-black/50">
                Search results · Select an instrument to load its chart
              </p>
            </div>
            <ul className="divide-y divide-black/[0.06]">
              {searchResults.map((instrument) => (
                <li key={`${instrument.symbol}-${instrument.exchange ?? ""}`}>
                  <button
                    type="button"
                    onClick={() => selectInstrument(instrument)}
                    className="flex w-full flex-col gap-1 px-4 py-3 text-left transition hover:bg-[#fafaf8] sm:flex-row sm:items-center sm:justify-between"
                  >
                    <span className="min-w-0">
                      <span className="block text-sm font-medium">
                        {instrument.name}
                      </span>
                      <span className="mt-1 block text-xs text-black/45">
                        {instrument.symbol}
                      </span>
                    </span>
                    <span className="text-xs text-black/45 sm:text-right">
                      {[instrument.exchange, instrument.currency]
                        .filter(Boolean)
                        .join(" · ") || "Exchange details unavailable"}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </section>
        )}

        {error && (
          <div
            role="alert"
            className="mt-5 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800"
          >
            <p className="font-medium">Market data could not be loaded</p>
            <p className="mt-1 break-words">{error}</p>
            <p className="mt-2 text-xs text-red-700/80">
              Confirm the FastAPI server is running and that the symbol is
              supported by your configured provider.
            </p>
          </div>
        )}

        <section className="mt-6 rounded-2xl border border-black/[0.08] bg-white p-5 sm:p-7">
          {loading && !history ? (
            <div className="flex min-h-72 items-center justify-center text-sm text-black/40">
              Fetching instrument profile and historical prices…
            </div>
          ) : profile && history ? (
            <>
              <div className="flex flex-col justify-between gap-5 border-b border-black/[0.07] pb-6 sm:flex-row sm:items-start">
                <div>
                  <p className="text-xs text-black/40">
                    {[profile.exchange, profile.country, currency]
                      .filter(Boolean)
                      .join(" · ")}
                  </p>
                  <h2 className="mt-2 text-2xl font-semibold tracking-tight">
                    {profile.name}
                  </h2>
                  <p className="mt-1 font-mono text-xs text-black/40">
                    {profile.symbol}
                  </p>
                  {(profile.sector || profile.industry) && (
                    <p className="mt-3 text-xs text-black/50">
                      {[profile.sector, profile.industry]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>
                  )}
                </div>

                <div className="sm:text-right">
                  <p className="text-[11px] uppercase tracking-[0.14em] text-black/40">
                    Latest available close
                  </p>
                  <p className="mt-2 text-3xl font-semibold tracking-tight">
                    {formatPrice(latestBar?.close, currency)}
                  </p>
                  <p className="mt-1 text-xs text-black/40">
                    {latestBar ? formatDate(latestBar.date) : "No observations"}
                  </p>
                </div>
              </div>

              <div className="mt-6 flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
                <div>
                  <h3 className="text-sm font-semibold">Price history</h3>
                  <p className="mt-1 text-xs text-black/40">
                    {formatDate(history.start)} – {formatDate(history.end)} ·{" "}
                    {history.count} observations
                  </p>
                </div>

                <div className="flex w-fit rounded-lg border border-black/10 bg-[#fafaf8] p-1">
                  <button
                    type="button"
                    onClick={() => setMode("candles")}
                    aria-pressed={mode === "candles"}
                    className={`rounded-md px-3 py-2 text-xs transition ${
                      mode === "candles"
                        ? "bg-white font-medium text-black shadow-sm"
                        : "text-black/45 hover:text-black"
                    }`}
                  >
                    Candles + volume
                  </button>
                  <button
                    type="button"
                    onClick={() => setMode("line")}
                    aria-pressed={mode === "line"}
                    className={`rounded-md px-3 py-2 text-xs transition ${
                      mode === "line"
                        ? "bg-white font-medium text-black shadow-sm"
                        : "text-black/45 hover:text-black"
                    }`}
                  >
                    Line
                  </button>
                </div>
              </div>

              <div className="mt-4 rounded-xl bg-[#fafaf8] p-2 sm:p-4">
                <MarketChart
                  data={chartData}
                  mode={mode}
                  currency={currency}
                  height={440}
                />
              </div>

              <section
                aria-label="Market data quality"
                className="mt-6 rounded-xl border border-black/[0.08] bg-[#fafaf8] p-4 sm:p-5"
              >
                <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-start">
                  <div>
                    <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-black/40">
                      Evidence before trust
                    </p>
                    <h3 className="mt-1 text-sm font-semibold">
                      Data quality
                    </h3>
                    <p className="mt-1 text-xs text-black/45">
                      Validation of stored historical observations for this
                      date range.
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {quality && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {quality.quality_score != null && (
                          <span className="flex items-center gap-1 rounded-full bg-black/[0.05] px-2.5 py-1 text-[11px] font-semibold tabular-nums text-black/80">
                            Score: {quality.quality_score}/100
                          </span>
                        )}
                        <span
                          className={`w-fit rounded-full px-3 py-1 text-[11px] font-medium ${
                            quality.status === "healthy"
                              ? "bg-[#e8f0eb] text-[#416650]"
                              : quality.status === "error" ||
                                  quality.status === "poor"
                                ? "bg-red-50 text-red-700"
                                : quality.status === "warning"
                                  ? "bg-amber-50 text-amber-800"
                                  : "bg-black/[0.06] text-black/50"
                          }`}
                        >
                          {quality.status.replace("_", " ")}
                        </span>
                        {quality.evidence_sufficiency && (
                          <span className="rounded-full border border-black/10 px-2 py-0.5 text-[10px] font-medium text-black/50">
                            {quality.evidence_sufficiency} evidence
                          </span>
                        )}
                        {quality.independent_provider_verification ? (
                          <span className="rounded-full bg-[#e8f0eb] px-2 py-0.5 text-[10px] font-medium text-[#416650]">
                            Independently verified
                          </span>
                        ) : (
                          <span className="rounded-full border border-black/10 bg-black/[0.02] px-2 py-0.5 text-[10px] font-medium text-black/50">
                            Single provider (unverified)
                          </span>
                        )}
                      </div>
                    )}
                    <button
                      type="button"
                      onClick={handleRecover}
                      disabled={recovering || loading || !profile}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-[#171717] px-3 py-1 text-[11px] font-medium text-white transition hover:bg-black/80 disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      {recovering ? (
                        <>
                          <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-blue-400" />
                          <span>Recovering…</span>
                        </>
                      ) : (
                        <span>Recover missing data</span>
                      )}
                    </button>
                  </div>
                </div>

                {recovering && (
                  <div className="mt-4 rounded-lg border border-black/[0.07] bg-white p-3.5 text-xs text-black/60">
                    <div className="flex items-center gap-2">
                      <span className="inline-block h-2 w-2 animate-ping rounded-full bg-[#171717]" />
                      <p className="font-medium text-[#171717]">
                        Historical recovery in progress…
                      </p>
                    </div>
                    <p className="mt-1 text-[11px] text-black/45">
                      Scanning full range coverage, grouping contiguous missing
                      sessions, and verifying persistence.
                    </p>
                  </div>
                )}

                {recoveryError && (
                  <div
                    role="status"
                    className="mt-4 rounded-lg border border-red-200 bg-red-50 p-3.5 text-xs text-red-800"
                  >
                    <p className="font-semibold">Recovery failed</p>
                    <p className="mt-1 text-[11px] text-red-700">
                      {recoveryError}
                    </p>
                  </div>
                )}

                {recoveryReport && (
                  <div
                    className={`mt-4 rounded-lg border p-4 text-xs ${
                      recoveryReport.status === "success"
                        ? "border-[#d1e3d6] bg-[#f4f8f5]"
                        : recoveryReport.status === "partial"
                          ? "border-amber-200 bg-amber-50/60"
                          : recoveryReport.status === "failed"
                            ? "border-red-200 bg-red-50/60"
                            : "border-black/[0.08] bg-white"
                    }`}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <span
                          className={`rounded-full px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${
                            recoveryReport.status === "success"
                              ? "bg-[#e8f0eb] text-[#416650]"
                              : recoveryReport.status === "partial"
                                ? "bg-amber-100 text-amber-900"
                                : recoveryReport.status === "failed"
                                  ? "bg-red-100 text-red-800"
                                  : "bg-black/[0.06] text-black/60"
                          }`}
                        >
                          {recoveryReport.status.replace("_", " ")}
                        </span>
                        <span className="font-medium text-black/80">
                          Historical Recovery Report
                        </span>
                      </div>
                      <span className="text-[11px] text-black/45">
                        {recoveryReport.message}
                      </span>
                    </div>

                    <div className="mt-3 grid grid-cols-2 gap-3 border-t border-black/[0.06] pt-3 sm:grid-cols-5">
                      <div>
                        <p className="text-[10px] text-black/40">Expected</p>
                        <p className="mt-0.5 text-base font-semibold tabular-nums">
                          {recoveryReport.expected_sessions}
                        </p>
                      </div>
                      <div>
                        <p className="text-[10px] text-black/40">
                          Previously covered
                        </p>
                        <p className="mt-0.5 text-base font-semibold tabular-nums">
                          {recoveryReport.previously_covered_sessions}
                        </p>
                      </div>
                      <div>
                        <p className="text-[10px] text-black/40">
                          Newly recovered
                        </p>
                        <p className="mt-0.5 text-base font-semibold tabular-nums text-emerald-700">
                          {recoveryReport.newly_recovered_sessions}
                        </p>
                      </div>
                      <div>
                        <p className="text-[10px] text-black/40">
                          Remaining missing
                        </p>
                        <p className="mt-0.5 text-base font-semibold tabular-nums text-amber-800">
                          {recoveryReport.remaining_missing_sessions}
                        </p>
                      </div>
                      <div>
                        <p className="text-[10px] text-black/40">Failed</p>
                        <p className="mt-0.5 text-base font-semibold tabular-nums text-red-700">
                          {recoveryReport.failed_sessions}
                        </p>
                      </div>
                    </div>

                    {recoveryReport.recovered_dates.length > 0 && (
                      <div className="mt-3 border-t border-black/[0.06] pt-2.5">
                        <p className="text-[11px] font-medium text-[#416650]">
                          Recovered sessions (
                          {recoveryReport.recovered_dates.length}):
                        </p>
                        <div className="mt-1.5 flex flex-wrap gap-1.5">
                          {recoveryReport.recovered_dates.map((d) => (
                            <span
                              key={d}
                              className="rounded bg-[#e8f0eb] px-1.5 py-0.5 font-mono text-[10px] text-[#416650]"
                            >
                              {formatDate(d)}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {recoveryReport.remaining_dates.length > 0 && (
                      <div className="mt-3 border-t border-black/[0.06] pt-2.5">
                        <p className="text-[11px] font-medium text-amber-900">
                          Remaining missing sessions (
                          {recoveryReport.remaining_dates.length}):
                        </p>
                        <div className="mt-1.5 flex flex-wrap gap-1.5">
                          {recoveryReport.remaining_dates.map((d) => (
                            <span
                              key={d}
                              className="rounded bg-amber-100/70 px-1.5 py-0.5 font-mono text-[10px] text-amber-900"
                            >
                              {formatDate(d)}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {recoveryReport.failed_dates.length > 0 && (
                      <div className="mt-3 border-t border-black/[0.06] pt-2.5">
                        <p className="text-[11px] font-medium text-red-800">
                          Failed sessions ({recoveryReport.failed_dates.length}
                          ):
                        </p>
                        <div className="mt-1.5 flex flex-wrap gap-1.5">
                          {recoveryReport.failed_dates.map((d) => (
                            <span
                              key={d}
                              className="rounded bg-red-100 px-1.5 py-0.5 font-mono text-[10px] text-red-800"
                            >
                              {formatDate(d)}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {recoveryReport.provider_failures.length > 0 && (
                      <div className="mt-3 border-t border-black/[0.06] pt-2.5">
                        <p className="text-[11px] font-medium text-red-800">
                          Provider errors:
                        </p>
                        <ul className="mt-1 space-y-1">
                          {recoveryReport.provider_failures.map((pf, idx) => (
                            <li key={idx} className="text-[10px] text-red-700">
                              <span className="font-semibold">
                                {pf.provider || "Provider"}
                              </span>{" "}
                              ({formatDate(pf.start)} – {formatDate(pf.end)}
                              ): {pf.error}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>
                )}

                {qualityLoading ? (
                  <p className="mt-5 text-xs text-black/45">
                    Assessing stored market data…
                  </p>
                ) : qualityError ? (
                  <p role="status" className="mt-5 text-xs text-amber-800">
                    Quality report unavailable: {qualityError}
                  </p>
                ) : quality ? (
                  <>
                    {/* Metrics grid */}
                    <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
                      <div className="rounded-lg border border-black/[0.05] bg-white p-3">
                        <p className="text-[10px] text-black/40">Quality score</p>
                        <p className="mt-1 text-lg font-semibold tabular-nums">
                          {quality.quality_score != null ? (
                            <span>
                              {quality.quality_score}
                              <span className="text-xs font-normal text-black/40">
                                /100
                              </span>
                            </span>
                          ) : (
                            "—"
                          )}
                        </p>
                      </div>
                      <div className="rounded-lg border border-black/[0.05] bg-white p-3">
                        <p className="text-[10px] text-black/40">Completeness</p>
                        <p className="mt-1 text-lg font-semibold tabular-nums">
                          {quality.completeness_pct != null
                            ? `${quality.completeness_pct}%`
                            : "—"}
                        </p>
                      </div>
                      <div className="rounded-lg border border-black/[0.05] bg-white p-3">
                        <p className="text-[10px] text-black/40">Distinct dates</p>
                        <p className="mt-1 text-lg font-semibold tabular-nums">
                          {quality.distinct_dates}
                          {quality.expected_sessions != null && (
                            <span className="text-xs font-normal text-black/40">
                              {" "}/ {quality.expected_sessions}
                            </span>
                          )}
                        </p>
                      </div>
                      <div className="rounded-lg border border-black/[0.05] bg-white p-3">
                        <p className="text-[10px] text-black/40">Missing sessions</p>
                        <p className="mt-1 text-lg font-semibold tabular-nums text-amber-800">
                          {quality.missing_sessions ?? "—"}
                        </p>
                      </div>
                      <div className="rounded-lg border border-black/[0.05] bg-white p-3">
                        <p className="text-[10px] text-black/40">Observations</p>
                        <p className="mt-1 text-lg font-semibold tabular-nums">
                          {quality.observation_count}
                        </p>
                      </div>
                      <div className="rounded-lg border border-black/[0.05] bg-white p-3">
                        <p className="text-[10px] text-black/40">Data age</p>
                        <p className="mt-1 text-lg font-semibold tabular-nums">
                          {quality.latest_data_age_hours == null
                            ? "—"
                            : `${quality.latest_data_age_hours.toFixed(1)}h`}
                        </p>
                      </div>
                    </div>

                    {/* Metadata & Status info */}
                    <div className="mt-4 grid gap-2 border-t border-black/[0.07] pt-3 text-xs sm:grid-cols-2">
                      <p className="text-black/55">
                        <span className="text-black/35">Exchange calendar: </span>
                        {quality.calendar_available
                          ? "Verified calendar"
                          : "Unavailable (unsupported range)"}
                      </p>
                      <p className="text-black/55">
                        <span className="text-black/35">Latest retrieval: </span>
                        {quality.latest_retrieved_at
                          ? formatTimestamp(quality.latest_retrieved_at)
                          : "Unavailable"}
                      </p>
                    </div>

                    {/* Source Reliability Breakdown */}
                    {quality.source_reliability &&
                      quality.source_reliability.length > 0 && (
                        <div className="mt-5 border-t border-black/[0.07] pt-4">
                          <h4 className="text-xs font-semibold">
                            Provider reliability assessment
                          </h4>
                          <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                            {quality.source_reliability.map((src) => (
                              <div
                                key={src.source}
                                className="rounded-lg border border-black/[0.06] bg-white p-3.5 text-xs"
                              >
                                <div className="flex items-center justify-between">
                                  <span className="font-semibold text-black/80">
                                    {src.source}
                                  </span>
                                  {src.reliability_score != null ? (
                                    <span className="rounded bg-black/[0.05] px-2 py-0.5 font-mono text-[11px] font-semibold text-black/80">
                                      {src.reliability_score}/100
                                    </span>
                                  ) : (
                                    <span className="text-[10px] text-black/40">
                                      —
                                    </span>
                                  )}
                                </div>
                                <div className="mt-2.5 grid grid-cols-2 gap-2 text-[11px]">
                                  <div>
                                    <p className="text-black/40">Coverage</p>
                                    <p className="font-medium text-black/75">
                                      {src.coverage_pct != null
                                        ? `${src.coverage_pct}%`
                                        : `${src.distinct_dates} days`}
                                    </p>
                                  </div>
                                  <div>
                                    <p className="text-black/40">Agreement</p>
                                    <p className="font-medium text-black/75">
                                      {src.agreement_rate_pct != null
                                        ? `${src.agreement_rate_pct}%`
                                        : "Single source"}
                                    </p>
                                  </div>
                                  <div>
                                    <p className="text-black/40">
                                      Errors / Warnings
                                    </p>
                                    <p className="font-medium text-black/75">
                                      {src.error_count} err · {src.warning_count}{" "}
                                      warn
                                    </p>
                                  </div>
                                  <div>
                                    <p className="text-black/40">Sufficiency</p>
                                    <p className="font-medium capitalize text-black/75">
                                      {src.evidence_sufficiency}
                                    </p>
                                  </div>
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>
                      )}

                    {/* Cross-Provider Discrepancies */}
                    {quality.discrepancies &&
                      quality.discrepancies.length > 0 && (
                        <div className="mt-5 border-t border-black/[0.07] pt-4">
                          <div className="flex items-center justify-between gap-3">
                            <h4 className="text-xs font-semibold text-amber-900">
                              Cross-provider discrepancies
                            </h4>
                            <span className="rounded bg-amber-100 px-2 py-0.5 text-[10px] font-medium text-amber-900">
                              {quality.discrepancies.length} detected
                            </span>
                          </div>
                          <div className="mt-3 overflow-x-auto rounded-lg border border-black/[0.06] bg-white">
                            <table className="w-full text-left text-xs">
                              <thead className="border-b border-black/[0.06] bg-black/[0.02] text-[10px] uppercase text-black/45">
                                <tr>
                                  <th className="px-3 py-2">Date</th>
                                  <th className="px-3 py-2">Metric</th>
                                  <th className="px-3 py-2">Sources</th>
                                  <th className="px-3 py-2">Values</th>
                                  <th className="px-3 py-2">Deviation</th>
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-black/[0.04]">
                                {quality.discrepancies
                                  .slice(0, 10)
                                  .map((disc, idx) => (
                                    <tr
                                      key={idx}
                                      className="hover:bg-black/[0.01]"
                                    >
                                      <td className="px-3 py-2 font-mono text-[11px] text-black/70">
                                        {formatDate(disc.date)}
                                      </td>
                                      <td className="px-3 py-2 font-medium capitalize text-black/80">
                                        {disc.metric.replace("_", " ")}
                                      </td>
                                      <td className="px-3 py-2 text-black/60">
                                        {disc.source_a} vs {disc.source_b}
                                      </td>
                                      <td className="px-3 py-2 tabular-nums text-black/70">
                                        {String(disc.value_a)} /{" "}
                                        {String(disc.value_b)}
                                      </td>
                                      <td className="px-3 py-2 font-mono text-[11px] font-medium text-amber-800">
                                        {disc.pct_difference.toFixed(2)}%
                                        <span className="text-[10px] text-black/35">
                                          {" "}
                                          (&gt;{disc.threshold_pct}%)
                                        </span>
                                      </td>
                                    </tr>
                                  ))}
                              </tbody>
                            </table>
                            {quality.discrepancies.length > 10 && (
                              <p className="p-2 text-center text-[11px] text-black/40">
                                Showing 10 of {quality.discrepancies.length}{" "}
                                discrepancies
                              </p>
                            )}
                          </div>
                        </div>
                      )}

                    {/* Storage Model & Unsupported Checks Disclosures */}
                    {quality.unsupported_checks &&
                      quality.unsupported_checks.length > 0 && (
                        <div className="mt-5 border-t border-black/[0.07] pt-4">
                          <div className="rounded-lg border border-black/[0.07] bg-black/[0.02] p-3 text-xs text-black/60">
                            <p className="font-medium text-black/75">
                              Audit &amp; Methodology Disclosures
                            </p>
                            <ul className="mt-1.5 space-y-1 text-[11px]">
                              {quality.unsupported_checks.map((uc, idx) => (
                                <li
                                  key={idx}
                                  className="flex items-start gap-1.5"
                                >
                                  <span className="font-mono text-black/40">
                                    •
                                  </span>
                                  <span>
                                    <strong className="capitalize text-black/70">
                                      {uc.check.replace(/_/g, " ")}:
                                    </strong>{" "}
                                    {uc.reason}
                                  </span>
                                </li>
                              ))}
                            </ul>
                          </div>
                        </div>
                      )}

                    {/* Findings */}
                    <div className="mt-5 border-t border-black/[0.07] pt-4">
                      <div className="flex items-center justify-between gap-3">
                        <h4 className="text-xs font-semibold">
                          Quality findings
                        </h4>
                        <span className="text-[10px] text-black/40">
                          {quality.findings.length} reported
                        </span>
                      </div>

                      {quality.findings.length === 0 ? (
                        <p className="mt-3 text-xs text-black/45">
                          No quality findings were reported for this period.
                        </p>
                      ) : (
                        <ul className="mt-3 space-y-2">
                          {quality.findings.map((finding, index) => (
                            <li
                              key={`${finding.code}-${finding.date ?? "range"}-${index}`}
                              className="rounded-lg border border-black/[0.06] bg-white px-3 py-3"
                            >
                              <div className="flex flex-wrap items-center gap-2">
                                <span
                                  className={`rounded px-2 py-0.5 text-[10px] font-semibold uppercase ${
                                    finding.severity === "error"
                                      ? "bg-red-50 text-red-700"
                                      : finding.severity === "warning"
                                        ? "bg-amber-50 text-amber-800"
                                        : "bg-blue-50 text-blue-700"
                                  }`}
                                >
                                  {finding.severity}
                                </span>
                                <span className="font-mono text-[10px] text-black/35">
                                  {finding.code}
                                </span>
                              </div>
                              <p className="mt-2 text-xs leading-5 text-black/70">
                                {finding.message}
                              </p>
                              {(finding.date || finding.source) && (
                                <p className="mt-2 text-[10px] text-black/40">
                                  {[
                                    finding.date && formatDate(finding.date),
                                    finding.source,
                                  ]
                                    .filter(Boolean)
                                    .join(" · ")}
                                </p>
                              )}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  </>
                ) : (
                  <p className="mt-5 text-xs text-black/45">
                    No quality report is available for this instrument and
                    period.
                  </p>
                )}
              </section>

              <div className="mt-6 grid gap-4 border-t border-black/[0.07] pt-5 sm:grid-cols-2 lg:grid-cols-4">
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-[0.13em] text-black/40">
                    First open
                  </p>
                  <p className="mt-2 text-sm font-medium">
                    {formatPrice(history.data[0]?.open, currency)}
                  </p>
                </div>
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-[0.13em] text-black/40">
                    Period high
                  </p>
                  <p className="mt-2 text-sm font-medium">
                    {formatPrice(
                      history.data.length
                        ? Math.max(
                            ...history.data.map((bar) => Number(bar.high)),
                          )
                        : null,
                      currency,
                    )}
                  </p>
                </div>
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-[0.13em] text-black/40">
                    Period low
                  </p>
                  <p className="mt-2 text-sm font-medium">
                    {formatPrice(
                      history.data.length
                        ? Math.min(
                            ...history.data.map((bar) => Number(bar.low)),
                          )
                        : null,
                      currency,
                    )}
                  </p>
                </div>
                <div>
                  <p className="text-[10px] font-semibold uppercase tracking-[0.13em] text-black/40">
                    Latest volume
                  </p>
                  <p className="mt-2 text-sm font-medium">
                    {latestBar?.volume == null
                      ? "Unavailable"
                      : Number(latestBar.volume).toLocaleString("en-IN")}
                  </p>
                </div>
              </div>

              <div className="mt-6 rounded-xl border border-black/[0.07] bg-[#fafaf8] p-4">
                <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-black/40">
                  Data provenance
                </p>
                <div className="mt-3 grid gap-3 text-xs text-black/55 sm:grid-cols-3">
                  <p>
                    <span className="block text-black/35">Provider/source</span>
                    <span className="mt-1 block break-words">
                      {sources.length ? sources.join(", ") : "Not reported"}
                    </span>
                  </p>
                  <p>
                    <span className="block text-black/35">Retrieved at</span>
                    <span className="mt-1 block">
                      {formatTimestamp(latestRetrievedAt)}
                    </span>
                  </p>
                  <p>
                    <span className="block text-black/35">Data type</span>
                    <span className="mt-1 block">
                      Historical daily observations
                    </span>
                  </p>
                </div>
                <p className="mt-3 text-[11px] leading-5 text-black/40">
                  The chart displays data returned by the configured market-data
                  provider. The latest available historical close is not
                  necessarily the current market price.
                </p>
              </div>
            </>
          ) : (
            <div className="flex min-h-64 items-center justify-center text-center">
              <div>
                <p className="text-sm font-medium">No market data loaded</p>
                <p className="mt-2 text-xs text-black/45">
                  Enter a supported symbol and choose a date range to begin.
                </p>
              </div>
            </div>
          )}
        </section>

        <footer className="mt-6 flex flex-col justify-between gap-2 text-[11px] text-black/35 sm:flex-row">
          <span>QuantMind AI · Think Beyond the Market.</span>
          <span>Historical data only · Not investment advice</span>
        </footer>
      </div>
    </main>
  );
}
