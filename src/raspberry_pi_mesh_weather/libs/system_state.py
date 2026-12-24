from dataclasses import dataclass
import threading
from collections import deque
import time
from typing import Any

from raspberry_pi_mesh_weather.services.radios.prototype import RadioPrototype


@dataclass()
class _StateEntry:
	value: Any
	expires_at: float | None  # None = never expires


class SystemState:
	"""
    The 'Single Source of Truth'.
    Every worker that needs persistent data across threads interacts with this object.
    """
	def __init__(self):
		self.data: dict[str, _StateEntry] = {}
		self.history: dict[str, deque] = {}
		self.history_timestamp: dict[str, int] = {}
		# Lock to prevent multiple threads from writing to the dict at the exact same time
		self.lock = threading.Lock()
		self.radio: RadioPrototype | None = None

	def set(self, key: str, value: Any, ttl: float | None = None):
		"""
		Set a value in the application state

		:param key:
		:param value:
		:return:
		"""
		expires_at = None if ttl is None else time.monotonic() + ttl
		with self.lock:
			self.data[key] = _StateEntry(value=value, expires_at=expires_at)

	def set_with_history(self, key: str, value: int | float):
		"""
		Set a metric value supporting history in the application state

		Metrics behave slightly differently than basic keys, as they retain a 1-hour history too

		:param key:
		:param value:
		:return:
		"""
		with self.lock:
			if key not in self.history:
				# Allow arbitrary values to be stored as new sensors are added.
				self.history[key] = deque(maxlen=60)
				self.history_timestamp[key] = 0

			# Only store 1-minute snapshots for values
			now = int(time.time())
			if self.history_timestamp[key] + 60 <= now:
				self.history[key].append(value)
				self.history_timestamp[key] = now

			# Record the live value too
			self.data[key] = _StateEntry(value=value, expires_at=None)

	def get(self, key: str, default = None) -> Any:
		"""
		Get a value from the application state

		:param key:
		:param default:
		:return:
		"""
		now = time.monotonic()
		with self.lock:
			entry = self.data.get(key, None)
			if entry is None:
				return default

			if entry.expires_at is not None and now >= entry.expires_at:
				del self.data[key]
				return default

			return entry.value

	def get_all(self) -> dict:
		"""
		Get all values in the application state

		:return:
		"""
		now = time.monotonic()
		with self.lock:
			ret = {}
			for key, entry in self.data.items():
				if entry.expires_at is None or now < entry.expires_at:
					ret[key] = entry.value
			return ret

	def get_earliest(self, key: str) -> int | float | None:
		"""
		Get the earliest value (up to approximately 1 hour ago), from the history

		:param key:
		:return:
		"""
		with self.lock:
			if key in self.history:
				# Return the first (earliest) value
				return self.history[key][0]
			else:
				# No values stored or metric isn't set yet
				return None

	def get_history(self, key: str) -> list[int | float]:
		"""
		Get the full history (up to approximately 1 hour ago), from the history

		:param key:
		:return:
		"""
		with self.lock:
			if key in self.history:
				return list(self.history[key])
			else:
				return []


# Singleton for the system state
state = SystemState()
