from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque

from src.config.settings import settings

logger = logging.getLogger(__name__)


class InMemoryRateLimiter:
    """Thread-safe sliding-window in-memory rate limiter."""

    def __init__(
        self,
        default_max_requests: int | None = None,
        default_window_seconds: int | None = None,
    ) -> None:
        self.default_max_requests = (
            default_max_requests or settings.recovery_rate_limit_requests
        )
        self.default_window_seconds = (
            default_window_seconds or settings.recovery_rate_limit_window_seconds
        )
        self._lock = threading.Lock()
        self._requests: dict[str, deque[float]] = defaultdict(deque)

    def check_rate_limit(
        self,
        key: str,
        max_requests: int | None = None,
        window_seconds: int | None = None,
    ) -> tuple[bool, int]:
        """Check if request is permitted under sliding window.

        Returns (allowed, retry_after_seconds).
        """
        limit = max_requests or self.default_max_requests
        window = window_seconds or self.default_window_seconds
        now = time.monotonic()
        cutoff = now - window

        with self._lock:
            timestamps = self._requests[key]

            # Prune timestamps older than sliding window
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= limit:
                oldest = timestamps[0]
                retry_after = max(1, int(oldest + window - now) + 1)
                return False, retry_after

            timestamps.append(now)
            return True, 0

    def reset(self) -> None:
        """Reset all rate limiter state (used in testing)."""
        with self._lock:
            self._requests.clear()


class InFlightRecoveryTracker:
    """Thread-safe coordinator for in-flight recovery requests.

    Prevents duplicate simultaneous network fetches for the identical
    symbol and date range.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_flight: dict[str, threading.Event] = {}

    def acquire(self, key: str, timeout: float = 30.0) -> bool:
        """Attempt to become the primary executor for a recovery key.

        Returns True if caller is primary executor.
        Returns False if caller waited for an existing execution to complete.
        """
        with self._lock:
            if key in self._in_flight:
                event = self._in_flight[key]
                is_primary = False
            else:
                event = threading.Event()
                self._in_flight[key] = event
                return True

        # Wait for the primary executor to finish
        event.wait(timeout=timeout)
        return is_primary

    def release(self, key: str) -> None:
        """Release the in-flight key and notify any waiting callers."""
        with self._lock:
            event = self._in_flight.pop(key, None)

        if event is not None:
            event.set()

    def reset(self) -> None:
        """Reset all in-flight state (used in testing)."""
        with self._lock:
            for event in self._in_flight.values():
                event.set()
            self._in_flight.clear()


rate_limiter = InMemoryRateLimiter()
in_flight_recovery = InFlightRecoveryTracker()
