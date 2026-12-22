"""
Direct-message handling of the MeshCore radio.  These tests verify that
DMs are resolved via `resolve_message` (the AI-capable path) and that the
reply is sent to the sender.

Also covers disconnect detection: the service must stop (via
`ShutdownRequested`) when the radio loses its USB connection while running.

Skipped when the `meshcore` dependency group is not installed.
"""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip('raspberry_pi_mesh_weather.services.radios.meshcore_radio')

from raspberry_pi_mesh_weather.libs.commands import CommandResponseSuccess
from raspberry_pi_mesh_weather.libs.mesh_contacts import MeshContact
from raspberry_pi_mesh_weather.services.service import ShutdownRequested
import raspberry_pi_mesh_weather.services.radios.meshcore_radio as meshcore_radio


def _radio_with_sender():
	"""Return a MeshcoreRadio with a stubbed `radio.commands.send_msg`."""
	radio = meshcore_radio.MeshcoreRadio()
	radio.radio = AsyncMock()
	send = AsyncMock(return_value=AsyncMock(type='ok'))
	radio.radio.commands.send_msg = send
	return radio, send


@pytest.mark.asyncio
async def test_meshcore_direct_message_resolved_via_ai_path(mocker):
	radio, send = _radio_with_sender()

	mock_cmd = Mock(return_value=CommandResponseSuccess(message='AI TEST'))
	mocker.patch.object(meshcore_radio, 'resolve_message', return_value=mock_cmd)

	event = Mock()
	event.payload = {'text': 'what is the temperature', 'pubkey_prefix': '!123'}

	await radio.run_direct_message(event)

	send.assert_awaited_once()
	target, message = send.call_args.args
	assert target == '!123'
	assert message == 'AI TEST'
	mock_cmd.assert_called_once_with('!123')


@pytest.mark.asyncio
async def test_meshcore_direct_message_unresolvable_sends_fallback(mocker):
	radio, send = _radio_with_sender()

	mocker.patch.object(meshcore_radio, 'resolve_message', return_value=None)

	event = Mock()
	event.payload = {'text': 'blah blah', 'pubkey_prefix': '!456'}

	await radio.run_direct_message(event)

	send.assert_awaited_once()
	target, message = send.call_args.args
	assert target == '!456'
	assert message == (
		"Sorry, I don't understand that command.  Try \"help\" for a list of commands."
	)


@pytest.mark.asyncio
async def test_meshcore_direct_message_exact_match_path(mocker):
	# The AI-capable resolver is used even for exact matches; this test
	# verifies the exact-match result still flows through the same handler
	# (nothing bypasses resolve_message).
	radio, send = _radio_with_sender()

	mock_cmd = Mock(return_value=CommandResponseSuccess(message='EXACT'))
	mocker.patch.object(meshcore_radio, 'resolve_message', return_value=mock_cmd)

	event = Mock()
	event.payload = {'text': 'temp', 'pubkey_prefix': '!789'}

	await radio.run_direct_message(event)

	send.assert_awaited_once()
	target, message = send.call_args.args
	assert target == '!789'
	assert message == 'EXACT'
	mock_cmd.assert_called_once_with('!789')


def _radio_for_run():
	"""Return a MeshcoreRadio whose `run()` can reach the main loop."""
	radio = meshcore_radio.MeshcoreRadio()
	radio.radio = AsyncMock()
	# get_contacts must return an iterable payload for the contact loop
	radio.radio.commands.get_contacts = AsyncMock(return_value=Mock(type='ok', payload={}))
	# subscribe is synchronous and returns a Subscription object
	radio.radio.subscribe = Mock()
	return radio


@pytest.mark.asyncio
async def test_meshcore_disconnected_event_sets_flag_and_event():
	"""The DISCONNECTED event handler must mark the radio as disconnected
	and wake the main loop's sleep (so the service stops promptly)."""
	radio = meshcore_radio.MeshcoreRadio()
	assert not radio._radio_disconnected
	assert not radio._disconnected_event.is_set()

	event = Mock()
	event.payload = {'reason': 'serial_disconnect'}

	await radio.run_disconnected(event)

	assert radio._radio_disconnected is True
	assert radio._disconnected_event.is_set()


@pytest.mark.asyncio
async def test_meshcore_run_stops_when_radio_not_connected():
	"""When the radio is no longer connected to its USB port, run() must
	raise ShutdownRequested so the daemon stops (and can be restarted)."""
	radio = _radio_for_run()
	radio.radio.is_connected = False
	radio.running = True

	with pytest.raises(ShutdownRequested):
		await radio.run()


@pytest.mark.asyncio
async def test_meshcore_run_stops_when_disconnected_event_fired():
	"""A DISCONNECTED event received while run() is idle (between loops)
	must wake it up and stop the service without waiting for the full
	60-second sleep."""
	radio = _radio_for_run()
	radio.radio.is_connected = True
	radio.running = True

	async def fire_disconnect():
		await asyncio.sleep(0.2)
		event = Mock()
		event.payload = {'reason': 'serial_disconnect'}
		await radio.run_disconnected(event)

	fire_task = asyncio.create_task(fire_disconnect())
	with pytest.raises(ShutdownRequested):
		await asyncio.wait_for(radio.run(), timeout=10)
	await fire_task


# --- Remote telemetry -------------------------------------------------------

FULL_PUBLIC_KEY = '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef'


def _radio_for_telemetry():
	"""Return a MeshcoreRadio with a stubbed radio and empty MQTT connections."""
	radio = meshcore_radio.MeshcoreRadio()
	radio.radio = AsyncMock()
	radio.radio.is_connected = True
	radio.radio.self_info = {'name': 'Test Radio', 'public_key': FULL_PUBLIC_KEY}
	radio.mqtt_connections = []
	return radio


def _mqtt_connection(connected=True, usages=('status',), topic=None):
	"""Return a stubbed MqttRunner-like connection."""
	runner = Mock()
	runner.options = Mock()
	runner.options.usages = list(usages)
	runner.options.topic = topic
	runner.connected = connected
	runner.push_data = Mock(return_value=True)
	return runner


def _contact(public_key, name='Repeater 1'):
	contact = MeshContact()
	contact.public_key = public_key
	contact.name = name
	return contact


@pytest.mark.asyncio
async def test_get_remote_telemetry_returns_lpp_data(mocker):
	radio = _radio_for_telemetry()
	lpp = [{'type': 'temperature', 'value': 21.5}]
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=lpp)

	result = await radio.get_remote_telemetry(FULL_PUBLIC_KEY)

	# LPP stats are reformatted into a simple dict of stat name to value
	assert result == {'temperature': 21.5}
	radio.radio.commands.req_telemetry_sync.assert_awaited_once()
	args, kwargs = radio.radio.commands.req_telemetry_sync.call_args
	assert args[0] == FULL_PUBLIC_KEY
	assert kwargs['timeout'] == 5


@pytest.mark.asyncio
async def test_get_remote_telemetry_resolves_prefix_via_contacts(mocker):
	radio = _radio_for_telemetry()
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=None)
	contact = _contact(FULL_PUBLIC_KEY)
	mocker.patch.object(meshcore_radio, 'get_contacts', return_value=[contact])

	await radio.get_remote_telemetry('0123')

	args, _ = radio.radio.commands.req_telemetry_sync.call_args
	assert args[0] == FULL_PUBLIC_KEY


@pytest.mark.asyncio
async def test_get_remote_telemetry_unknown_prefix_returns_none(mocker):
	radio = _radio_for_telemetry()
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=None)
	mocker.patch.object(meshcore_radio, 'get_contacts', return_value=[])

	result = await radio.get_remote_telemetry('0123')

	assert result is None
	radio.radio.commands.req_telemetry_sync.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_remote_telemetry_radio_not_connected_returns_none():
	radio = _radio_for_telemetry()
	radio.radio.is_connected = False
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=None)

	result = await radio.get_remote_telemetry(FULL_PUBLIC_KEY)

	assert result is None
	radio.radio.commands.req_telemetry_sync.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_remote_telemetry_exception_returns_none():
	radio = _radio_for_telemetry()
	radio.radio.commands.req_telemetry_sync = AsyncMock(side_effect=Exception('timeout'))

	result = await radio.get_remote_telemetry(FULL_PUBLIC_KEY)

	assert result is None


@pytest.mark.asyncio
async def test_publish_remote_telemetry_pushes_to_status_brokers(mocker):
	radio = _radio_for_telemetry()
	lpp = [{'type': 'temperature', 'value': 21.5}]
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=lpp)
	contact = _contact(FULL_PUBLIC_KEY)
	mocker.patch.object(meshcore_radio, 'get_contact_by_public_key', return_value=contact)

	connection = _mqtt_connection(connected=True, usages=('status',))
	radio.mqtt_connections = [connection]

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	connection.push_data.assert_called_once()
	topic, payload = connection.push_data.call_args.args
	assert topic == 'meshcore/{IATA}/{PUBLIC_KEY}/status'
	assert payload['status'] == 'telemetry'
	assert payload['origin'] == 'Repeater 1'
	assert payload['origin_id'] == FULL_PUBLIC_KEY.upper()
	assert payload['telemetry'] == {'temperature': 21.5}
	assert isinstance(payload['timestamp'], str)


@pytest.mark.asyncio
async def test_publish_remote_telemetry_uses_configured_topic():
	radio = _radio_for_telemetry()
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=[{'type': 'temperature', 'value': 21.5}])

	connection = _mqtt_connection(connected=True, usages=('status',), topic='custom/topic')
	radio.mqtt_connections = [connection]

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	topic, _ = connection.push_data.call_args.args
	assert topic == 'custom/topic'


@pytest.mark.asyncio
async def test_publish_remote_telemetry_no_response_does_not_push():
	radio = _radio_for_telemetry()
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=None)

	connection = _mqtt_connection(connected=True, usages=('status',))
	radio.mqtt_connections = [connection]

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	connection.push_data.assert_not_called()


@pytest.mark.asyncio
async def test_publish_remote_telemetry_non_status_brokers_ignored():
	radio = _radio_for_telemetry()
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=[{'type': 'temperature', 'value': 21.5}])

	connection = _mqtt_connection(connected=True, usages=('packets',))
	radio.mqtt_connections = [connection]

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	connection.push_data.assert_not_called()


@pytest.mark.asyncio
async def test_publish_remote_telemetry_disconnected_broker_ignored():
	radio = _radio_for_telemetry()
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=[{'type': 'temperature', 'value': 21.5}])

	connection = _mqtt_connection(connected=False, usages=('status',))
	radio.mqtt_connections = [connection]

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	connection.push_data.assert_not_called()


@pytest.mark.asyncio
async def test_publish_remote_telemetry_pushes_to_zabbix_when_configured(mocker):
	radio = _radio_for_telemetry()
	lpp = [{'type': 'voltage', 'value': 4.156}, {'type': 'temperature', 'value': 21.5}]
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=lpp)
	contact = _contact(FULL_PUBLIC_KEY)
	mocker.patch.object(meshcore_radio, 'get_contact_by_public_key', return_value=contact)

	connection = _mqtt_connection(connected=True, usages=('status',))
	radio.mqtt_connections = [connection]
	radio.zabbix = Mock()

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	radio.zabbix.push.assert_called_once_with(
		FULL_PUBLIC_KEY.upper(),
		{'battery_mv': 4156, 'temperature': 21.5}
	)
	connection.push_data.assert_called_once()


@pytest.mark.asyncio
async def test_publish_remote_telemetry_pushes_to_zabbix_without_mqtt(mocker):
	radio = _radio_for_telemetry()
	lpp = [{'type': 'voltage', 'value': 4.156}]
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=lpp)

	# No MQTT brokers configured; the Zabbix push must still happen
	radio.mqtt_connections = []
	radio.zabbix = Mock()

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	radio.zabbix.push.assert_called_once_with(
		FULL_PUBLIC_KEY.upper(),
		{'battery_mv': 4156}
	)


@pytest.mark.asyncio
async def test_publish_remote_telemetry_does_not_push_to_zabbix_when_disabled():
	radio = _radio_for_telemetry()
	lpp = [{'type': 'voltage', 'value': 4.156}]
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=lpp)

	connection = _mqtt_connection(connected=True, usages=('status',))
	radio.mqtt_connections = [connection]
	radio.zabbix = None

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	assert radio.zabbix is None
	connection.push_data.assert_called_once()


@pytest.mark.asyncio
async def test_publish_remote_telemetry_no_response_does_not_push_to_zabbix():
	radio = _radio_for_telemetry()
	radio.radio.commands.req_telemetry_sync = AsyncMock(return_value=None)

	radio.mqtt_connections = []
	radio.zabbix = Mock()

	await radio.publish_remote_telemetry(FULL_PUBLIC_KEY)

	radio.zabbix.push.assert_not_called()
