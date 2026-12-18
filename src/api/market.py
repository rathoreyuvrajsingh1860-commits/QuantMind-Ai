from datetime import UTC, date, datetime

from fastapi import APIRouter, HTTPException, Query, Request

from src.api.protection import in_flight_recovery, rate_limiter
from src.api.schemas import (
    HistoricalRecoveryRequest,
    HistoricalRecoveryResponse,
    MarketProfileResponse,
    PriceHistoryResponse,
    PriceQualityResponse,
)
from src.config.settings import settings
from src.data.errors import ProviderError
from src.data.market_service import MarketService
from src.data.service import create_data_service

router = APIRouter(
    prefix="/market",
    tags=["market"],
)


def create_market_service() -> MarketService:
    """Create the application market-data service."""
    return MarketService(create_data_service())


def _raise_market_http_error(exc: Exception) -> None:
    """Translate market-data exceptions into HTTP responses."""
    message = str(exc)

    if isinstance(exc, ValueError):
        raise HTTPException(
            status_code=400,
            detail=message,
        ) from exc

    if isinstance(exc, LookupError):
        status_code = 404 if "company not found" in message.lower() else 502
        raise HTTPException(
            status_code=status_code,
            detail=message,
        ) from exc

    if isinstance(exc, (ProviderError, RuntimeError)):
        raise HTTPException(
            status_code=502,
            detail=message,
        ) from exc

    raise exc


@router.get(
    "/search",
    response_model=list[MarketProfileResponse],
)
def search_market_instruments(
    q: str = Query(..., min_length=1, max_length=100),
) -> list[MarketProfileResponse]:
    """Search supported market instruments through configured providers."""
    query = q.strip()

    if not query:
        raise HTTPException(
            status_code=422,
            detail="Search query cannot be empty",
        )

    service = create_market_service()

    try:
        results = service.data_service.search_company(query)

        return [
            MarketProfileResponse(
                symbol=item.symbol,
                name=item.name,
                exchange=item.exchange,
                country=item.country,
                sector=item.sector,
                industry=item.industry,
                currency=item.currency,
            )
            for item in results[:20]
        ]
    except (ProviderError, ValueError, LookupError, RuntimeError) as exc:
        _raise_market_http_error(exc)
    finally:
        service.close()


@router.get(
    "/{symbol:path}/profile",
    response_model=MarketProfileResponse,
)
def get_market_profile(symbol: str) -> MarketProfileResponse:
    """Return normalized company/instrument information."""
    service = create_market_service()

    try:
        profile = service.get_profile(symbol)

        return MarketProfileResponse(
            symbol=profile.symbol,
            name=profile.name,
            exchange=profile.exchange,
            country=profile.country,
            sector=profile.sector,
            industry=profile.industry,
            currency=profile.currency,
        )
    except (ProviderError, ValueError, LookupError, RuntimeError) as exc:
        _raise_market_http_error(exc)
    finally:
        service.close()


@router.get(
    "/{symbol:path}/quality",
    response_model=PriceQualityResponse,
)
def get_market_price_quality(
    symbol: str,
    start: date = Query(...),
    end: date = Query(...),
) -> PriceQualityResponse:
    """Return a read-only quality report for stored historical prices."""
    clean_symbol = symbol.strip()
    if not clean_symbol:
        raise HTTPException(
            status_code=422,
            detail="Symbol cannot be empty",
        )

    if len(clean_symbol) > 100:
        raise HTTPException(
            status_code=422,
            detail="Symbol must be at most 100 characters",
        )

    if start > end:
        raise HTTPException(
            status_code=400,
            detail="start date must be before or equal to end date",
        )

    service = create_market_service()
    try:
        report = service.get_price_quality_report(clean_symbol, start, end)
        return PriceQualityResponse(**report)
    except (ProviderError, ValueError, LookupError, RuntimeError) as exc:
        _raise_market_http_error(exc)
    finally:
        service.close()


@router.get(
    "/{symbol:path}/prices",
    response_model=PriceHistoryResponse,
)
def get_market_prices(
    symbol: str,
    start: date = Query(...),
    end: date = Query(...),
) -> PriceHistoryResponse:
    """Return historical daily prices."""
    if start > end:
        raise HTTPException(
            status_code=400,
            detail="start date must be before or equal to end date",
        )

    service = create_market_service()

    try:
        prices = service.get_price_history(
            symbol,
            start,
            end,
        )

        return PriceHistoryResponse(
            symbol=symbol,
            start=start,
            end=end,
            count=len(prices),
            data=prices,
        )
    except (ProviderError, ValueError, LookupError, RuntimeError) as exc:
        _raise_market_http_error(exc)
    finally:
        service.close()


@router.post(
    "/{symbol:path}/recover",
    response_model=HistoricalRecoveryResponse,
)
def recover_market_prices(
    symbol: str,
    payload: HistoricalRecoveryRequest,
    request: Request,
) -> HistoricalRecoveryResponse:
    """Recover missing historical market sessions with persistence verification."""
    clean_symbol = symbol.strip()
    if not clean_symbol:
        raise HTTPException(
            status_code=422,
            detail="Symbol cannot be empty",
        )

    if len(clean_symbol) > 100:
        raise HTTPException(
            status_code=422,
            detail="Symbol must be at most 100 characters",
        )

    current_date = datetime.now(UTC).date()

    if payload.start > current_date:
        raise HTTPException(
            status_code=400,
            detail="start date cannot be in the future",
        )

    if payload.end > current_date:
        raise HTTPException(
            status_code=400,
            detail="end date cannot be in the future",
        )

    if payload.start > payload.end:
        raise HTTPException(
            status_code=400,
            detail="start date must be before or equal to end date",
        )

    range_span_days = (payload.end - payload.start).days
    if range_span_days > settings.recovery_max_range_days:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Requested recovery range span ({range_span_days} days) exceeds "
                f"the maximum allowed limit of {settings.recovery_max_range_days} days."
            ),
        )

    # Lightweight rate limiting protection per client IP
    client_ip = "127.0.0.1"
    if request:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            client_ip = forwarded.split(",")[0].strip()
        elif request.client:
            client_ip = request.client.host
    allowed, retry_after = rate_limiter.check_rate_limit(f"recovery:{client_ip}")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail=(
                "Rate limit exceeded for market data recovery. "
                f"Please try again in {retry_after} seconds."
            ),
            headers={"Retry-After": str(retry_after)},
        )

    # In-flight recovery debouncing and coordination
    in_flight_key = f"{clean_symbol}:{payload.start}:{payload.end}"
    is_primary = in_flight_recovery.acquire(in_flight_key)

    try:
        service = create_market_service()
        try:
            report = service.recover_price_history(
                clean_symbol,
                payload.start,
                payload.end,
            )
            return HistoricalRecoveryResponse(**report.to_dict())
        except (ProviderError, ValueError, LookupError, RuntimeError) as exc:
            _raise_market_http_error(exc)
        finally:
            service.close()
    finally:
        if is_primary:
            in_flight_recovery.release(in_flight_key)


@router.post(
    "/{symbol:path}/recovery",
    response_model=HistoricalRecoveryResponse,
    include_in_schema=False,
)
def recover_market_prices_alias(
    symbol: str,
    payload: HistoricalRecoveryRequest,
    request: Request,
) -> HistoricalRecoveryResponse:
    """Alias for recover_market_prices."""
    return recover_market_prices(symbol, payload, request)
