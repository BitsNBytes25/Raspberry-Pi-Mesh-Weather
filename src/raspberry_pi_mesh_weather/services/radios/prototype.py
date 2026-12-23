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

	async def get_telemetry(self, target: str | None = None) -> dict:
		"""
		Get the full telemetry for either this or a remote radio on the network

		:param target: If a public key is defined, the radio is queried from the LoRa network
		:return:
		"""
		pass

	async def get_stats(self, target: str | None = None) -> dict:
		"""
		Get the packet, RX, and TX status for the requested radio

		:param target:
		:return:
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