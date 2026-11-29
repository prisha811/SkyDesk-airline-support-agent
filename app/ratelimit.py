import threading
import time
from collections import defaultdict, deque


class RateLimiter:
    """Sliding window: at most max_calls per per_seconds for each key.
    Kept in memory, so it is per process (fine for one server; use Redis for several)."""

    def __init__(self, max_calls: int, per_seconds: float, clock=time.monotonic):
        self.max_calls = max_calls
        self.per_seconds = per_seconds
        self._clock = clock
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        with self._lock:
            now = self._clock()
            events = self._events[key]
            while events and now - events[0] > self.per_seconds:
                events.popleft()
            if len(events) >= self.max_calls:
                return False
            events.append(now)
            return True