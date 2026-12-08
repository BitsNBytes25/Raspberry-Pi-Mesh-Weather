"""
Tests for meshmapper-compatible Ed25519 JWT auth token generation.

Uses a fake radio whose crypto engine records the signed input, so the
tests can verify the exact wire format without a real device:

  - header   {"alg":"Ed25519","typ":"JWT"}
  - payload  {"publicKey":"<64 hex uppercase>","iat":<unix>,"exp":<unix>}
             + "aud" when token_audience is set
  - signature uppercase hex (64 chars), signed over "header.payload"
  - MQTT username: v1_<publicKey>

The sample public key is the one used by the meshcoretomqtt reference
token tests (the device key for the captured reference token).
"""

import base64
import json
import time

import pytest

from meshcore.events import Event, EventType

from raspberry_pi_mesh_weather.auth.mqtt_auth_meshcore_jwt_token import MqttAuthMeshcoreJwtToken
from raspberry_pi_mesh_weather.libs.config import MqttConfig


# Public key from meshcoretomqtt's reference token tests.  Kept lowercase
# here to exercise the .upper() path (device self_info is case as-is).
DEVICE_PUBKEY = "4852b69364572b52efa1b6bb3e6d0abed4f389a1cbfbb60a9bba2cce649caf0e".lower()


# Token captured from meshcoretomqtt's tests — signed by the sample key pair
# above.  Our tokens must match this wire format for broker interop.
REFERENCE_TOKEN = (
	"eyJhbGciOiJFZDI1NTE5IiwidHlwIjoiSldUIn0."
	"eyJwdWJsaWNLZXkiOiI0ODUyQjY5MzY0NTcyQjUyRUZBMUI2QkIzRTZEMEFCRUQ0RjM4OUExQ0JGQkI2"
	"MEE5QkJBMkNDRTY0OUNBRjBFIiwiaWF0IjoxNzc2NTQxMTAyLCJleHAiOjE3NzY1NDQ3MDIs"
	"InN1YiI6InRlc3QtdXNlciJ9."
	"ADEC2AD6CD692EE266CDD83956104ADA1F742CDD19E60C3CA0A7860BC26683C8F8FB47958BB1"
	"3FC82DBCF84F76B06E644D69BC715497FD1457B012534072700A"
)


class FakeCommands:
	def __init__(self):
		self.signed_inputs = []
		self.sign_error = None

	async def sign(self, data, chunk_size=120, timeout=None):
		self.signed_inputs.append(data)
		if self.sign_error is not None:
			return Event(EventType.ERROR, self.sign_error)
		return Event(EventType.SIGNATURE, {"signature": b"\x01" * 32})


class FakeRadio:
	def __init__(self, public_key=DEVICE_PUBKEY):
		self.self_info = {"name": "test-device", "public_key": public_key}
		self.commands = FakeCommands()


def _b64url_decode(part: str):
	return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _make_auth(options, radio):
	return MqttAuthMeshcoreJwtToken(options, radio)


@pytest.fixture
def fake_radio():
	return FakeRadio()


@pytest.mark.asyncio
async def test_meshmapper_token_format(fake_radio):
	auth = _make_auth(
		MqttConfig(
			host="mqtt.meshmapper.net",
			port=443,
			websocket=True,
			tls=True,
			token=True,
			token_timeout=3600,
			token_audience="mqtt.meshmapper.net",
		),
		fake_radio,
	)
	username, password = await auth.get_credentials()

	# username
	assert username == f"v1_{DEVICE_PUBKEY.upper()}"

	header_b64, payload_b64, sig_b64 = password.split(".")
	header = json.loads(_b64url_decode(header_b64))
	payload = json.loads(_b64url_decode(payload_b64))

	# header
	assert header == {"alg": "Ed25519", "typ": "JWT"}

	# payload
	assert payload["publicKey"] == DEVICE_PUBKEY.upper()
	assert isinstance(payload["iat"], int)
	assert payload["exp"] - payload["iat"] == 3600
	assert payload["aud"] == "mqtt.meshmapper.net"

	# signature: uppercase hex, 64 chars (32 bytes)
	assert len(sig_b64) == 64
	assert sig_b64 == sig_b64.upper()
	assert all(c in "0123456789ABCDEF" for c in sig_b64)

	# signed input is exactly "header.payload"
	signed_input = f"{header_b64}.{payload_b64}".encode()
	assert fake_radio.commands.signed_inputs == [signed_input]


@pytest.mark.asyncio
async def test_no_audience_without_audience_option(fake_radio):
	auth = _make_auth(MqttConfig(token=True, token_audience=None), fake_radio)
	_, password = await auth.get_credentials()
	_, payload_b64, _ = password.split(".")
	payload = json.loads(_b64url_decode(payload_b64))
	assert "aud" not in payload


@pytest.mark.asyncio
async def test_credentials_cached_until_near_expiry(fake_radio):
	auth = _make_auth(MqttConfig(token=True), fake_radio)
	first = await auth.get_credentials()
	second = await auth.get_credentials()

	assert first == second
	assert len(fake_radio.commands.signed_inputs) == 1
	assert not auth.reauth_required()


@pytest.mark.asyncio
async def test_reauth_required_when_token_near_expiry(fake_radio):
	auth = _make_auth(MqttConfig(token=True, token_timeout=3600), fake_radio)
	await auth.get_credentials()
	assert not auth.reauth_required()

	# 30 seconds before expiry: reauth required (60s buffer)
	auth.expires = int(time.time()) - 30
	assert auth.reauth_required()

	# re-auth generates a fresh token
	second = await auth.get_credentials()
	assert len(fake_radio.commands.signed_inputs) == 2
	assert second[0] == f"v1_{DEVICE_PUBKEY.upper()}"
	assert auth.expires > int(time.time())

	# still within the 60s buffer
	auth.expires = int(time.time()) - 30
	assert auth.reauth_required()

	# comfortably before expiry: no reauth needed
	auth.expires = int(time.time()) + 300
	assert not auth.reauth_required()


@pytest.mark.asyncio
async def test_fresh_auth_not_reauth_required(fake_radio):
	auth = _make_auth(MqttConfig(token=True), fake_radio)
	assert not auth.reauth_required()


@pytest.mark.asyncio
async def test_sign_error_raises(fake_radio):
	auth = _make_auth(MqttConfig(token=True), fake_radio)
	fake_radio.commands.sign_error = {"reason": "bad_state"}
	with pytest.raises(RuntimeError, match="Device signing failed"):
		await auth.get_credentials()


@pytest.mark.asyncio
async def test_timeout_zero_no_exp_claim(fake_radio):
	auth = _make_auth(MqttConfig(token=True, token_timeout=0), fake_radio)
	await auth.get_credentials()
	assert auth.expires == 0
	assert not auth.reauth_required()
	_, password = await auth.get_credentials()
	_, payload_b64, _ = password.split(".")
	payload = json.loads(_b64url_decode(payload_b64))
	assert "exp" not in payload


@pytest.mark.asyncio
async def test_matches_reference_token_structure(fake_radio):
	auth = _make_auth(
		MqttConfig(token=True, token_timeout=3600, token_audience="mqtt.meshmapper.net"),
		fake_radio,
	)
	_, password = await auth.get_credentials()
	header_b64, payload_b64, _ = password.split(".")

	ref_header, ref_payload, ref_sig = (
		json.loads(_b64url_decode(part)) for part in REFERENCE_TOKEN.split(".")[:2]
	) | {None: None}
	# decode header + payload separately
	ref_header = json.loads(_b64url_decode(REFERENCE_TOKEN.split(".")[0]))
	ref_payload = json.loads(_b64url_decode(REFERENCE_TOKEN.split(".")[1]))
	assert json.loads(_b64url_decode(header_b64)) == ref_header
	assert ours_payload := json.loads(_b64url_decode(payload_b64))
	assert ours_payload["publicKey"] == ref_payload["publicKey"]

	# reference token signature is also 64-char uppercase hex (the convention)
	assert len(ref_sig := REFERENCE_TOKEN.split(".")[2]) == 64
	assert all(c in "0123456789ABCDEF" for c in ref_sig)
	assert ref_sig == ref_sig.upper()

	# our payload uses only fields the reference format uses (plus aud)
	assert set(ours_payload) <= {"publicKey", "iat", "exp", "aud", "sub"}
