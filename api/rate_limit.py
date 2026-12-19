"""Lightweight in-memory sliding-window rate limiter per client IP."""

from __future__ import annotations

import threading
import time
from collections import deque


class SlidingWindowRateLimiter:
    """Thread-safe per-key sliding-window rate limiter with bounded memory."""

    def __init__(self, max_requests: int = 20, window_seconds: int = 60) -> None:
        self.max_requests = max(1, max_requests)
        self.window_seconds = max(1, window_seconds)
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._last_prune = time.monotonic()

    def allow(self, key: str) -> tuple[bool, int]:
        """Check and record one request for `key`.

        Returns (allowed, retry_after_seconds).
        """
        now = time.monotonic()
        cutoff = now - self.window_seconds

        with self._lock:
            if now - self._last_prune > self.window_seconds:
                self._prune_stale_unlocked(cutoff)
                self._last_prune = now

            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
                return False, retry_after

            bucket.append(now)
            return True, 0

    def _prune_stale_unlocked(self, cutoff: float) -> None:
        stale_keys = [
            k for k, bucket in self._buckets.items() if not bucket or bucket[-1] <= cutoff
        ]
        for k in stale_keys:
            del self._buckets[k]
