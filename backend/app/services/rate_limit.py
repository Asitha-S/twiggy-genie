import time
from collections import defaultdict, deque
from threading import Lock

from app.errors import AppError

_hits: dict[str, deque] = defaultdict(deque)
_lock = Lock()


def check(key: str, limit: int, window: float = 60) -> None:
    """Allow `limit` calls per window for each key. In memory, so it covers one process only."""
    now = time.monotonic()
    with _lock:
        if len(_hits) > 10_000:
            _hits.clear()
        hits = _hits[key]
        while hits and hits[0] <= now - window:
            hits.popleft()
        if len(hits) >= limit:
            raise AppError("RATE_LIMITED", "Too many requests.", "Wait a minute and try again.")
        hits.append(now)
