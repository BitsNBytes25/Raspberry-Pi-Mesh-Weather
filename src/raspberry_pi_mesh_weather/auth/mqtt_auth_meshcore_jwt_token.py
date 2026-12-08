import json
import time

import jwt.utils

from meshcore import EventType

from raspberry_pi_mesh_weather.auth.mqtt_auth import MqttAuth
from raspberry_pi_mesh_weather.libs.config import MqttConfig


class MqttAuthMeshcoreJwtToken(MqttAuth):
	"""
	Generate MeshCore broker auth tokens, meshmapper/meshcore broker compatible.

	This produces the same token wire format used by the meshcoretomqtt bridge,
	so devices can push to any meshmapper (LetsMesh / community) broker:

		header   {"alg":"Ed25519","typ":"JWT"}          (compact JSON, base64url, no padding)
		payload  {"publicKey":"<64 hex char uppercase>","iat":<unix>,"exp":<unix>}
		   + "aud": "<audience>" when token_audience is set
		signature Ed25519 signature over "header.payload", uppercase hex (64 chars)
		username: v1_<publicKey>

	The signature is produced by the radio's own hardware crypto engine so the
	private key never leaves the device.

	"""

	def __init__(self, options: MqttConfig, radio) -> None:
		super().__init__(options)
		self.radio = radio
		self.expires = 0
		self._credentials: tuple[str, str] | None = None

	def reauth_required(self) -> bool:
		"""
		Check if a re-auth is required. Only supported for token-based authentication.

		Refetches 60 seconds before expiry so any reconnect attempt uses a
		still-valid token.

		:return:
		"""
		return (
			self.options.token
			and self._credentials is not None
			and 0 < self.expires
			and int(time.time()) >= self.expires - 60
		)

	def get_token_expiration(self) -> int:
		"""
		Get the expiration timestamp of a token based on configurable parameters.

		:return:
		"""
		timeout = self.options.token_timeout
		if timeout is None:
			# Default
			timeout = 3600

		if timeout == 0:
			# No timeout necessary
			return 0

		return int(time.time()) + timeout

	async def get_credentials(self) -> tuple[str, str]:
		"""
		Get the credentials for the requested MQTT server (username, password).

		:return:
		"""
		if self._credentials is not None and not self.reauth_required():
			return self._credentials

		pub_key = self.radio.self_info['public_key'].upper()

		# Meshmapper format header (meshcoretomqtt compatible)
		header = {"alg": "Ed25519", "typ": "JWT"}

		now = int(time.time())
		payload: dict[str, object] = {
			'publicKey': pub_key,
			'iat': now,
		}
		expiry = self.get_token_expiration()
		if expiry:
			payload['exp'] = expiry
		else:
			self.expires = 0

		if self.options.token_audience is not None:
			payload['aud'] = self.options.token_audience

		# Serialize and Base64URL encode the JSON structural chunks (compact,
		# no padding, to match the meshmapper wire format)
		header_json = json.dumps(header, separators=(',', ':')).encode('utf-8')
		payload_json = json.dumps(payload, separators=(',', ':')).encode('utf-8')

		header_b64 = jwt.utils.base64url_encode(header_json).decode('ascii')
		payload_b64 = jwt.utils.base64url_encode(payload_json).decode('ascii')

		# The string that must be signed in a JWT is always: 'encodedHeader.encodedPayload'
		signing_input = f"{header_b64}.{payload_b64}".encode('utf-8')

		# Stream the data to the MeshCore hardware crypto engine
		result = await self.radio.commands.sign(signing_input)
		if result.type == EventType.ERROR:
			raise RuntimeError(f"Device signing failed: {result.payload}")

		raw_sig = result.payload.get('signature')
		if not isinstance(raw_sig, (bytes, bytearray)):
			raise RuntimeError(f"Unexpected signature payload type: {type(raw_sig)!r}")

		# Convert raw signature bytes to uppercase hex (meshmapper format)
		signature_hex = bytes(raw_sig).hex().upper()

		password = f"{header_b64}.{payload_b64}.{signature_hex}"
		username = f"v1_{pub_key}"
		self.expires = int(payload.get('exp', 0))
		self._credentials = (username, password)
		return username, password
