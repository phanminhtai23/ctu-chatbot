import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from heapq import heappop, heappush
from itertools import count


REQUEST_WINDOW_SECONDS = 60


class KeyPool:
    """Danh sách API key, bỏ qua key đang trong thời gian nghỉ.

    Key bị "nghỉ" (cooldown) sẽ bị bỏ qua cho đến khi hết thời gian nghỉ. Thread-safe vì FastAPI
    chạy các endpoint đồng bộ trong thread pool. Lớp này không giữ/ghi log giá trị key.
    """

    def __init__(self, keys: list[str], clock: Callable[[], float] = time.monotonic):
        self._keys = list(keys)
        self._clock = clock
        self._lock = threading.Lock()
        self._current = 0
        self._blocked_until: dict[int, float] = {}

    def __len__(self) -> int:
        return len(self._keys)

    def candidates(self, *, round_robin: bool = False) -> Iterator[tuple[int, str]]:
        """Lần lượt các key dùng được; round_robin phân phối điểm bắt đầu giữa các lượt."""
        with self._lock:
            start = self._current
            if round_robin and self._keys:
                self._current = (start + 1) % len(self._keys)
        for offset in range(len(self._keys)):
            idx = (start + offset) % len(self._keys)
            with self._lock:
                blocked = self._blocked_until.get(idx, 0) > self._clock()
            if not blocked:
                yield idx, self._keys[idx]

    def mark_ok(self, idx: int) -> None:
        """Không xóa cooldown do một request khác vừa ghi nhận."""

    def block(self, idx: int, seconds: float) -> None:
        """Cho key nghỉ `seconds` giây và chuyển key hiện tại sang key kế tiếp."""
        with self._lock:
            self._blocked_until[idx] = max(self._blocked_until.get(idx, 0), self._clock() + seconds)
            if self._current == idx and self._keys:
                self._current = (idx + 1) % len(self._keys)

    def seconds_until_available(self) -> float:
        """Còn bao lâu nữa thì có ít nhất một key dùng lại được (0 nếu đã có)."""
        with self._lock:
            now = self._clock()
            waits = [max(0.0, self._blocked_until.get(i, 0) - now) for i in range(len(self._keys))]
        return min(waits) if waits else 0.0


class GeminiKeyQueue:
    """Hàng chờ key dùng được theo FIFO. Mỗi key chỉ phục vụ một request tại một thời điểm."""

    def __init__(self, keys: list[str], rpm: int, clock: Callable[[], float] = time.monotonic):
        self._keys = tuple(dict.fromkeys(keys))
        self._rpm = rpm
        self._clock = clock
        self._lock = threading.Lock()
        self._available = deque(range(len(self._keys)))
        self._requests: list[deque[float]] = [deque() for _ in self._keys]
        # Lỗi quota ngày hoặc lỗi key có thể có thời gian nghỉ dài hơn quota phút.
        self._cooldown: list[tuple[float, int, int]] = []
        self._order = count()

    def __len__(self) -> int:
        return len(self._keys)

    def _restore_ready(self, now: float) -> None:
        while self._cooldown and self._cooldown[0][0] <= now:
            _, _, idx = heappop(self._cooldown)
            self._available.append(idx)

    def take(self, tried: set[int] | None = None) -> tuple[int, str] | None:
        """Lấy key và dành một lượt bằng cùng một khóa ngắn, không chờ key rảnh."""
        with self._lock:
            now = self._clock()
            self._restore_ready(now)
            if not self._available:
                return None
            if tried:
                for position, idx in enumerate(self._available):
                    if idx not in tried:
                        del self._available[position]
                        break
                else:
                    return None
            else:
                idx = self._available.popleft()
            if self._rpm:
                requests = self._requests[idx]
                while requests and requests[0] <= now - REQUEST_WINDOW_SECONDS:
                    requests.popleft()
                requests.append(now)
            return idx, self._keys[idx]

    def release(self, idx: int, cooldown: float = 0) -> None:
        """Trả key sau khi request kết thúc, kể cả khi stream bị hủy."""
        with self._lock:
            now = self._clock()
            self._restore_ready(now)
            if self._rpm and len(self._requests[idx]) >= self._rpm:
                cooldown = max(cooldown, REQUEST_WINDOW_SECONDS)
            if cooldown > 0:
                heappush(self._cooldown, (now + cooldown, next(self._order), idx))
            else:
                self._available.append(idx)

    def seconds_until_available(self) -> float:
        """Chỉ có thời điểm thử lại chính xác khi mọi key đang cooldown."""
        with self._lock:
            now = self._clock()
            self._restore_ready(now)
            if not self._cooldown or len(self._cooldown) < len(self._keys):
                return 0.0
            return self._cooldown[0][0] - now
