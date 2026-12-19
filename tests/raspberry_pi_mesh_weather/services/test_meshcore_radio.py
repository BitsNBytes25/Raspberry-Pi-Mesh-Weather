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
