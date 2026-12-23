from dataclasses import dataclass
import threading
import time
from typing import Any


@dataclass(frozen=True)
class _Entry:
value: Any
expires_at: float | None  # None = never expires


class SystemState:
def __init__(self, default_ttl: float | None = None) -> None:
self.lock = threading.Lock()
self.data: dict[str, _Entry] = {}
self.default_ttl = default_ttl

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        effective_ttl = self.default_ttl if ttl is None else ttl
        expires_at = None if effective_ttl is None else time.monotonic() + effective_ttl
        with self.lock:
            self.data[key] = _Entry(value=value, expires_at=expires_at)

    def get(self, key: str, default: Any = None) -> Any:
        now = time.monotonic()
        with self.lock:
            entry = self.data.get(key)
            if entry is None:
                return default
            if entry.expires_at is not None and now >= entry.expires_at:
                del self.data[key]
                return default
            return entry.value