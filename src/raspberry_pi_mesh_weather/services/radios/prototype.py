from raspberry_pi_mesh_weather.services.service import Service


class RadioPrototype(Service):
	def __init__(self):
		super().__init__()

	async def broadcast(self, text: str):
		"""
		Broadcast `text` to the weather channel (all nodes).

		Shared transmit interface used by the scheduled tasks service,
		so that job logic can live in one place for both radios.

		:param text: The message to send.
		"""
		pass

	async def get_battery_voltage(self, target: str | None = None) -> float | None:
		"""
		Get the battery voltage for this radio, in V
		:param target: Target node to query
		:return: eg 4.156
		"""
		pass

	async def get_system_temperature(self, target: str | None = None) -> float | None:
		"""
		Get the system temperature for the requested radio, in C
		:param target:
		:return:
		"""
		pass

	async def get_system_uptime(self, target: str | None = None) -> int | None:
		"""
		Get the system uptime (in seconds since last boot) of the target node
		:param target:
		:return:
		"""
		pass

	async def get_queue_length(self, target: str | None = None) -> int | None:
		"""
		Get the queue length for this radio
		:return: eg 42
		"""
		pass

	async def get_noise_floor(self, target: str | None = None) -> int | None:
		"""
		Get the noise floor for this radio
		:return: eg -82
		"""
		pass

	async def get_last_rssi(self, target: str | None = None) -> int | None:
		"""
		Get the last rssi for this radio
		:return: eg -12
		"""
		pass

	async def get_last_snr(self, target: str | None = None) -> float | None:
		"""
		Get the last SNR for this radio
		:return: eg 12.0
		"""
		pass

	async def get_tx_air_seconds(self, target: str | None = None) -> int | None:
		"""
		Get the number of seconds spent in transmitting
		:return: eg 17
		"""
		pass

	async def get_rx_air_seconds(self, target: str | None = None) -> int | None:
		"""
		Get the number of seconds spent in receiving
		:return: eg 17
		"""
		pass

	async def get_error_count(self, target: str | None = None) -> int | None:
		"""
		Get the RX error count for this radio
		:return: eg 12
		"""
		pass

	async def get_rx_count(self, target: str | None = None) -> int | None:
		"""
		Get the total RX count for this radio
		:return: eg 12
		"""
		pass

	async def get_tx_count(self, target: str | None = None) -> int | None:
		"""
		Get the total TX count for this radio
		:return: eg 12
		"""
		pass

	async def get_flood_tx_count(self, target: str | None = None) -> int | None:
		"""
		Get the TX flood count for this radio
		:return: eg 12
		"""
		pass

	async def get_flood_rx_count(self, target: str | None = None) -> int | None:
		"""
		Get the RX flood count for this radio
		:return: eg 12
		"""
		pass

	async def get_direct_tx_count(self, target: str | None = None) -> int | None:
		"""
		Get the TX direct count for this radio
		:return: eg 12
		"""
		pass

	async def get_direct_rx_count(self, target: str | None = None) -> int | None:
		"""
		Get the RX direct count for this radio
		:return: eg 12
		"""
		pass

	def is_ready(self) -> bool:
		"""
		Check if this radio is ready to be utilized
		:return:
		"""
		pass

	def get_public_name(self) -> str:
		"""
		Get the public advertised name for this radio
		:return: User-defined name, such as "My Mobile Radio"
		"""
		pass
	def get_public_key(self) -> str:
		"""
		Get the public key for this radio
		:return: Public key, such as "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
		"""
		pass

	async def get_model(self, target: str | None = None) -> str | None:
		"""
		Get the board model for this radio
		:return: eg: Heltec V4 OLED
		"""
		pass

	async def get_firmware(self, target: str | None = None) -> str | None:
		"""
		Get the board firmware for this radio
		:return: eg: v1.18.0-8192837
		"""
		pass

	async def authenticate(self, public_key: str, password: str) -> bool:
		"""
		Attempt an authentication to a remote node.

		Caches the result, and if a login was successful, it immediately returns the result.
		:param public_key:
		:param password:
		:return:
		"""
		pass

	async def get_neighbors(self, target: str | None = None) -> list:
		"""
		Get visible neighbors and their signal-to-noise ratio (snr).

		Each list item contains a `contact` for the MeshContact and `snr` (float).

		:param target:
		:return:
		"""
		pass