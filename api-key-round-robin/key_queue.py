import time
from collections import deque
from collections.abc import Callable
from heapq import heappop, heappush
from itertools import count


class GeminiKeyQueue:
    """Lease each key once at a time, in FIFO order, within one route and model."""

    def __init__(self, keys: tuple[str, ...], rpm: int, clock: Callable[[], float] = time.monotonic):
        self._keys = keys
        self._rpm = rpm
        self._clock = clock
        self._available = deque(range(len(keys)))
        self._requests: list[deque[float]] = [deque() for _ in keys]
        self._cooldown: list[tuple[float, int, int]] = []
        self._order = count()

    def _restore_ready(self, now: float) -> None:
        while self._cooldown and self._cooldown[0][0] <= now:
            _, _, idx = heappop(self._cooldown)
            self._available.append(idx)

    def take(self, tried: set[int]) -> tuple[int, str] | None:
        now = self._clock()
        self._restore_ready(now)
        for position, idx in enumerate(self._available):
            if idx in tried:
                continue
            del self._available[position]
            if self._rpm:
                requests = self._requests[idx]
                while requests and requests[0] <= now - 60:
                    requests.popleft()
                requests.append(now)
            return idx, self._keys[idx]
        return None

    def release(self, idx: int, cooldown: float = 0) -> None:
        now = self._clock()
        self._restore_ready(now)
        ready_at = now + cooldown
        if self._rpm and len(self._requests[idx]) >= self._rpm:
            ready_at = max(ready_at, self._requests[idx][0] + 60)
        if ready_at > now:
            heappush(self._cooldown, (ready_at, next(self._order), idx))
        else:
            self._available.append(idx)

    def seconds_until_available(self) -> float:
        now = self._clock()
        self._restore_ready(now)
        if self._cooldown and len(self._cooldown) == len(self._keys):
            return self._cooldown[0][0] - now
        return 0
