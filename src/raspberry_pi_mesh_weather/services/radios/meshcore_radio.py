import asyncio
import datetime
import logging
import time
from typing import Any
import importlib.metadata

from meshcore import MeshCore, EventType

from raspberry_pi_mesh_weather.auth.mqtt_auth_meshcore_jwt_token import MqttAuthMeshcoreJwtToken
from raspberry_pi_mesh_weather.auth.mqtt_auth_simple import MqttAuthSimple
from raspberry_pi_mesh_weather.libs.commands import get_command, resolve_message
from raspberry_pi_mesh_weather.libs.config import config
from raspberry_pi_mesh_weather.libs.mesh_contacts import (
	MeshContact,
	store_contact, MeshContactType, get_contact_by_public_key,
)
from raspberry_pi_mesh_weather.libs.meshcore_packet import MeshcorePacket
from raspberry_pi_mesh_weather.libs.mqtt import MqttRunner
from raspberry_pi_mesh_weather.libs.system_state import state
from raspberry_pi_mesh_weather.services.radios.prototype import RadioPrototype
from raspberry_pi_mesh_weather.services.service import ShutdownRequested


class MeshcoreRadio(RadioPrototype):
	def __init__(self):
		super().__init__()
		self.status_subscription = None
		self.raw_data_subscription = None
		self.rx_log_subscription = None
		self.direct_subscription = None
		self.channel_subscription = None
		self.contact_subscription = None
		self.disconnect_subscription = None
		self._radio_disconnected = False
		self._disconnected_event = asyncio.Event()
		self.radio: MeshCore | None = None
		self.weather_channel = 1
		self.mqtt_connections = None
		self.ready = False
		self.response_queue: asyncio.Queue[str] | None = None
		self.response_target: str | None = None
		self._authenticated: dict[str, bool] = {}
		"""
		List of radios this node is authenticated to
		"""

	async def broadcast(self, text: str):
		"""
		Broadcast `text` to the weather channel (all nodes).

		Shared transmit interface used by the scheduled tasks service,
		so that job logic can live in one place for both radios.

		:param text: The message to send.
		"""
		await self.radio.commands.send_chan_msg(self.weather_channel, text)

	async def run_channel_message(self, event):
		"""
		Handle messages received on a channel;
		these are generally public and replies are sent out to the entire channel
		:param event:
		:return:
		"""
		logging.debug('Parsing CHANNEL_MSG_RECV Event')

		channel = event.payload['channel_idx']
		text = event.payload.get('text', '')

		if channel == self.weather_channel:
			# 1 is the weather channel, process it!
			if ':' in text:
				text = text.split(':', 1)[1].strip().lower()
				cmd = get_command(text)

				if cmd is not None:
					result = cmd(None)
					await self.radio.commands.send_chan_msg(channel, result.message)

		else:
			logging.debug(f"Ignored message on channel {channel}: {text}")

	async def exec_command(self, target: str, command: str) -> str | None:
		"""
		Execute a command on a remote node and wait for the response

		:param target:
		:param command:
		:return:
		"""

		cache_key = f"meshcore.command.{target}.{command}"
		cached = state.get(cache_key)
		if cached:
			return cached

		request = await self.radio.commands.send_cmd(target, command)
		if request.type == EventType.ERROR:
			logging.warning('Unable to send command %s to %s', command, target)
			return None

		# Tell the direct message handler that we're expecting a response from this node.
		self.response_target = target
		self.response_queue = asyncio.Queue()
		deadline = asyncio.get_running_loop().time() + 5.0
		while asyncio.get_running_loop().time() < deadline:
			timeout = max(0.1, deadline - asyncio.get_running_loop().time())
			try:
				item = await asyncio.wait_for(self.response_queue.get(), timeout=timeout)
				# Successful response, clear the expectation
				self.response_target = None
				self.response_queue = None
				state.set(cache_key, item, 60)
				return item
			except asyncio.TimeoutError:
				break

		# Unsuccessful response, clear the expectation
		self.response_target = None
		self.response_queue = None
		return None

	async def run_direct_message(self, event):
		"""
		Event to handle direct messages received by this radio

		These are usually private queries for weather updates or other direct commands

		:param event:
		:return:
		"""
		logging.debug('Parsing CONTACT_MSG_RECV Event')
		logging.debug(event)

		text = event.payload.get('text', '').lower()
		target = event.payload.get('pubkey_prefix', '')

		if self.response_queue and self.response_target and self.response_target.upper().startswith(target.upper()):
			# This was probably a direct reply from a query
			# Slap the response onto that queue and clear the target.
			await self.response_queue.put(text)
			return

		# Worker-thread call: embedding (when AI is enabled) is blocking and
		# must not stall the daemon event loop.
		cmd = await asyncio.to_thread(resolve_message, text)
		if cmd is None:
			message = 'Sorry, I don\'t understand that command.  Try "help" for a list of commands.'
		else:
			message = cmd(target).message

		result = await self.radio.commands.send_msg(target, message)

		if result.type == EventType.ERROR:
			logging.error(f"Failed to send: {result.payload['reason']}")
		else:
			logging.debug(f"Reply sent to {target}")

	async def run_rx_log(self, event):
		logging.debug('Parsing RX_LOG_DATA Event: %s', event)
		payload = MeshcorePacket(event.payload).as_mqtt()

		payload['origin'] = self.radio.self_info['name']
		payload['origin_id'] = self.radio.self_info['public_key'].upper()

		# Use the default packet format for Meshtastic
		topic = 'meshcore/{IATA}/{PUBLIC_KEY}/packets'

		if self.mqtt_connections:
			for connection in self.mqtt_connections:
				if "packets" in connection.options.usages and connection.connected:
					connection.push_data(topic, payload)

	async def run_raw_data(self, event):
		logging.debug('Parsing RAW_DATA Event')
		from pprint import pprint
		pprint(event.payload)

	async def run_status(self, event):
		logging.debug('Parsing STATUS_RESPONSE Event')
		from pprint import pprint
		pprint(event.payload)

	async def run_disconnected(self, event):
		"""
		Event to handle the radio losing its connection (eg, USB port unplugged).
		Sets an event so the main loop can stop the service immediately.
		:param event:
		:return:
		"""
		logging.error('Meshcore radio disconnected: %s', event.payload.get('reason', 'unknown'))
		self._radio_disconnected = True
		self._disconnected_event.set()

	async def run_new_contact(self, event):
		"""
		Event to handle adding a new contact during the run timer
		:param event:
		:return:
		"""
		if event.type != EventType.ERROR:
			# Convert this to a standardized Contact (so it works on both MT and MC)
			# and save to the persistent state
			store_contact(MeshContact.from_meshcore(event.payload))

	async def _setup_mqtt(self):
		self.mqtt_connections = []
		for opts in config.mqtt:
			# Each mqtt is a set of options for a different broker,
			# This allows the user to define multiple targets to publish data to.
			runner = MqttRunner(opts)

			if opts.token:
				auth = MqttAuthMeshcoreJwtToken(opts, self.radio)
			elif opts.username:
				auth = MqttAuthSimple(opts)
			else:
				auth = None

			runner.set_auth(auth)
			runner.public_key = self.radio.self_info['public_key'].upper()
			await runner.start()
			self.mqtt_connections.append(runner)

	async def _apply_radio_config(self) -> bool:
		"""
		Check current radio settings against config and apply if different.

		:return: True if frequency was changed and a restart is required.
		"""
		if not self.radio:
			return False

		changed = False

		# Current values from self.radio.self_info
		current_name = self.get_public_name()
		current_freq = self.get_radio_frequency()
		current_bw = self.get_radio_bandwidth()
		current_sf = self.get_radio_spreading_factor()
		current_cr = self.get_radio_coding_rate()
		current_ps = await self.radio.commands.get_path_hash_mode()

		# Target values from config.radio
		target_name = config.radio.name
		target_freq = config.radio.frequency or current_freq
		target_bw = config.radio.bandwidth or current_bw
		target_sf = config.radio.spreading_factor or current_sf
		target_cr = config.radio.coding_rate or current_cr
		target_ps = config.radio.path_size

		# Apply name if specified and different
		if target_name and current_name != target_name:
			logging.info(f"Changing name from {current_name} to {target_name}")
			await self.radio.commands.set_name(target_name)
			changed = True

		# Apply frequency if specified and different
		if (
			(target_freq and current_freq != target_freq)
			or (target_bw and current_bw != target_bw)
			or (target_sf and current_sf != target_sf)
			or (target_cr and current_cr != target_cr)
		):
			# These are all shared by one single command
			current_set = f"{current_freq},{current_bw},{current_sf},{current_cr}"
			target_set = f"{target_freq},{target_bw},{target_sf},{target_cr}"
			logging.info(f"Changing frequency from {current_set} to {target_set}")
			await self.radio.commands.set_radio(target_freq, target_bw, target_sf, target_cr)
			changed = True

		# Apply path size if specified and different
		if target_ps and target_ps != current_ps:
			logging.info(f"Changing path hash size from {current_ps} to {target_ps}")
			await self.radio.commands.set_path_hash_mode(target_ps)
			changed = True

		return changed

	async def _setup_radio(self) -> bool:
		"""
		Set up and connect to the meshcore radio
		:return: True if frequency was changed and a restart is required.
		"""
		radio_port = config.radio.port
		radio_baud = config.radio.baud_rate
		retry = 0
		logging.debug(f"Connecting Meshcore via serial port {radio_port}")
		while self.radio is None and retry < 6:
			retry += 1
			try:
				self.radio = await MeshCore.create_serial(radio_port, radio_baud)
			except FileNotFoundError:
				if retry < 6:
					logging.error('Could not connect, retrying...')
					await asyncio.sleep(10)

		if not self.radio:
			logging.error(f"Mesh radio could not be connected to via port {radio_port}.  Please check your settings.")
			return False

		# Apply radio configuration
		if await self._apply_radio_config():
			# If a radio configuration requires restart, stop here
			return True

		# Some devices allow setting this via custom variables or specific commands
		# This ensures discovered nodes are added to memory automatically
		logging.debug('Ensuring contacts are added automatically...')
		await self.radio.commands.set_custom_var('auto_add_contacts', '1')

		logging.debug('Ensuring contacts are added...')
		await self.radio.ensure_contacts()

		# Auto-fetch new messages
		logging.debug('Starting auto-message fetching...')
		await self.radio.start_auto_message_fetching()

		# Sync the clock
		await self.radio.commands.set_time(int(time.time()))

		return False

	async def stop(self):
		if self.radio is None:
			return

		await self.radio.stop_auto_message_fetching()
		self.radio.unsubscribe(self.channel_subscription)
		self.radio.unsubscribe(self.direct_subscription)
		self.radio.unsubscribe(self.rx_log_subscription)
		self.radio.unsubscribe(self.raw_data_subscription)
		self.radio.unsubscribe(self.status_subscription)
		self.radio.unsubscribe(self.contact_subscription)

		# Notify the MQTT servers we are going offline
		await self.publish_status('offline')

		# Shutdown the radio
		self.radio.stop()

		if self.disconnect_subscription:
			self.radio.unsubscribe(self.disconnect_subscription)

		self.radio = None
		self.running = False

	async def load(self) -> bool:
		# Set up the radio connection
		needs_restart = await self._setup_radio()

		if needs_restart:
			logging.info('Frequency change detected, restarting radio...')
			# Apply config changes first (e.g., await mc.commands.set_radio(...))
			await self.radio.commands.reboot()
			await asyncio.sleep(20)
			self.radio = None
			await self._setup_radio()

		if self.radio is None:
			return False

		# Try to set up MQTT brokers that are requested,
		# This must be done after a connection to the radio is established.
		await self._setup_mqtt()

		return True

	def get_public_name(self) -> str:
		"""
		Get the public advertised name for this radio
		:return: User-defined name, such as "My Mobile Radio"
		"""
		return self.radio.self_info.get('name', '')

	def get_public_key(self) -> str:
		"""
		Get the public key for this radio
		:return: Public key, such as "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
		"""
		return self.radio.self_info.get('public_key', '')

	def get_radio_frequency(self) -> float:
		"""
		Get the radio frequency for this radio
		:return: The raw MHz frequency, eg 910.525
		"""
		return self.radio.self_info.get('radio_freq', 0.0)

	def get_radio_bandwidth(self) -> float:
		"""
		Get the radio bandwidth for this radio
		:return: The raw kHz bandwidth, eg 62.5
		"""
		return self.radio.self_info.get('radio_bw', 0.0)

	def get_radio_spreading_factor(self) -> int:
		"""
		Get the radio spreading factor for this radio
		:return:
		"""
		return self.radio.self_info.get('radio_sf', 0)

	def get_radio_coding_rate(self) -> int:
		"""
		Get the radio coding rate for this radio
		:return:
		"""
		return self.radio.self_info.get('radio_cr', 0)

	async def get_battery_voltage(self, target: str | None = None) -> float | None:
		"""
		Get the battery voltage for this radio, in V
		:param target: Target node to query
		:return: eg 4.156
		"""
		# The most accurate reporting would be from stats / status.
		stats = await self.get_stats(target)
		if stats and 'bat' in stats:
			# 'bat' here is in mV, so convert up to volts
			return stats['bat'] / 1000

		# Telemetry will have voltage, less accurate of a measurement
		telemetry = await self.get_telemetry(target)
		if telemetry and 'voltage' in telemetry:
			# 'voltage' here will be in volts
			return telemetry['voltage']

		return None

	async def get_system_temperature(self, target: str | None = None) -> float | None:
		"""
		Get the system temperature for the requested radio, in C
		:param target:
		:return:
		"""
		telemetry = await self.get_telemetry(target)
		if telemetry and 'temperature' in telemetry:
			return telemetry['temperature']
		return None

	async def get_system_uptime(self, target: str | None = None) -> int | None:
		"""
		Get the system uptime (in seconds since last boot) of the target node
		:param target:
		:return:
		"""
		stats = await self.get_stats(target)
		if stats and 'uptime' in stats:
			return stats['uptime']
		return None

	async def get_filesystem_total(self) -> int:
		"""
		Get the size of the filesystem of the radio in bytes
		:return: eg 32000
		"""
		# Battery gives filesystem metrics for some reason...
		dev_bat = await self.radio.commands.get_bat()
		if dev_bat.type == EventType.BATTERY:
			return dev_bat.payload.get('total_kb', 0) * 1024
		# Data not available
		return 0

	async def get_filesystem_used(self) -> int:
		"""
		Get the used size of the filesystem of the radio in bytes
		:return: eg 32000
		"""
		# Battery gives filesystem metrics for some reason...
		dev_bat = await self.radio.commands.get_bat()
		if dev_bat.type == EventType.BATTERY:
			return dev_bat.payload.get('used_kb', 0) * 1024
		# Data not available
		return 0

	async def get_model(self, target: str | None = None) -> str | None:
		"""
		Get the board model for this radio
		:return: eg: Heltec V4 OLED
		"""
		if target and target.upper() == self.get_public_key().upper():
			# re-map this to "self" so it queries the local hardware instead.
			target = None

		if target and target == 'self':
			target = None

		if not target:
			# Local
			res = await self.radio.commands.send_device_query()
			return res.payload.get('model', None)
		else:
			return await self.exec_command(target, 'board')

	async def get_firmware(self, target: str | None = None) -> str | None:
		"""
		Get the board firmware for this radio
		:return: eg: v1.18.0-8192837
		"""
		if target and target.upper() == self.get_public_key().upper():
			# re-map this to "self" so it queries the local hardware instead.
			target = None

		if target and target == 'self':
			target = None

		if not target:
			# Local
			res = await self.radio.commands.send_device_query()
			return res.payload.get('ver', None)
		else:
			return await self.exec_command(target, 'ver')

	async def get_queue_length(self, target: str | None = None) -> int | None:
		"""
		Get the queue length for this radio
		:return: eg 42
		"""
		stats = await self.get_stats(target)
		if stats and 'tx_queue_len' in stats:
			return stats['tx_queue_len']
		return None

	async def get_noise_floor(self, target: str | None = None) -> int | None:
		"""
		Get the noise floor for this radio
		:return: eg -82
		"""
		stats = await self.get_stats(target)
		if stats and 'noise_floor' in stats:
			return stats['noise_floor']
		return None

	async def get_last_rssi(self, target: str | None = None) -> int | None:
		"""
		Get the last rssi for this radio
		:return: eg -12
		"""
		stats = await self.get_stats(target)
		if stats and 'last_rssi' in stats:
			return stats['last_rssi']
		return None

	async def get_last_snr(self, target: str | None = None) -> float | None:
		"""
		Get the last SNR for this radio
		:return: eg 12.0
		"""
		stats = await self.get_stats(target)
		if stats and 'last_snr' in stats:
			return stats['last_snr']
		return None

	async def get_tx_air_seconds(self, target: str | None = None) -> int | None:
		"""
		Get the number of seconds spent in transmitting
		:return: eg 17
		"""
		stats = await self.get_stats(target)
		if stats and 'airtime' in stats:
			return stats['airtime']
		return None

	async def get_rx_air_seconds(self, target: str | None = None) -> int | None:
		"""
		Get the number of seconds spent in receiving
		:return: eg 17
		"""
		stats = await self.get_stats(target)
		if stats and 'rx_airtime' in stats:
			return stats['rx_airtime']
		return None

	async def get_error_count(self, target: str | None = None) -> int | None:
		"""
		Get the RX error count for this radio
		:return: eg 12
		"""
		stats = await self.get_stats(target)
		if stats and 'recv_errors' in stats:
			return stats['recv_errors']
		return None

	async def get_rx_count(self, target: str | None = None) -> int | None:
		"""
		Get the total RX count for this radio
		:return: eg 12
		"""
		stats = await self.get_stats(target)
		if stats and 'recv_flood' in stats and 'recv_direct' in stats:
			return stats['recv_flood'] + stats['recv_direct']
		return None

	async def get_tx_count(self, target: str | None = None) -> int | None:
		"""
		Get the total TX count for this radio
		:return: eg 12
		"""
		stats = await self.get_stats(target)
		if stats and 'sent_flood' in stats and 'sent_direct' in stats:
			return stats['sent_flood'] + stats['sent_direct']
		return None

	async def get_flood_tx_count(self, target: str | None = None) -> int | None:
		"""
		Get the TX flood count for this radio
		:return: eg 12
		"""
		stats = await self.get_stats(target)
		if stats and 'sent_flood' in stats:
			return stats['sent_flood']
		return None

	async def get_flood_rx_count(self, target: str | None = None) -> int | None:
		"""
		Get the RX flood count for this radio
		:return: eg 12
		"""
		stats = await self.get_stats(target)
		if stats and 'recv_flood' in stats:
			return stats['recv_flood']
		return None

	async def get_direct_tx_count(self, target: str | None = None) -> int | None:
		"""
		Get the TX direct count for this radio
		:return: eg 12
		"""
		stats = await self.get_stats(target)
		if stats and 'sent_direct' in stats:
			return stats['sent_direct']
		return None

	async def get_direct_rx_count(self, target: str | None = None) -> int | None:
		"""
		Get the RX direct count for this radio
		:return: eg 12
		"""
		stats = await self.get_stats(target)
		if stats and 'recv_direct' in stats:
			return stats['recv_direct']
		return None

	def is_ready(self) -> bool:
		"""
		Check if this radio is ready to be utilized
		:return:
		"""
		if not self.radio:
			return False
		return self.ready and self.radio.is_connected

	async def get_stats(self, target: str | None = None) -> dict:
		"""
		Get the packet, RX, and TX status for the requested radio

		Keys returned match that of req_status_sync:

		* tx_queue_len
		* noise_floor
		* last_rssi
		* airtime
		* uptime
		* sent_flood
		* sent_direct
		* recv_flood
		* recv_direct
		* last_snr
		* rx_airtime
		* recv_errors
		* bat

		:param target:
		:return:
		"""

		if target and target.upper() == self.get_public_key().upper():
			# re-map this to "self" so it queries the local hardware instead.
			target = None

		if target and target == 'self':
			target = None

		cache_key = f"meshcore.stats.{target}"
		cached = state.get(cache_key)
		if cached:
			return cached

		if not target:
			# Local stats, pulled from various sources and formatted to match remote lookups
			stats = {}
			raw = await self.radio.commands.get_stats_core()
			if raw.type == EventType.STATS_CORE:
				logging.debug('Retrieved core stats from local device: %s', raw)
				if 'uptime_secs' in raw.payload:
					stats['uptime'] = raw.payload['uptime_secs']
				if 'errors' in raw.payload:
					stats['recv_errors'] = raw.payload['errors']
				if 'queue_len' in raw.payload:
					stats['tx_queue_len'] = raw.payload['queue_len']
				if 'battery_mv' in raw.payload:
					stats['bat'] = raw.payload['battery_mv']

			raw = await self.radio.commands.get_stats_radio()
			if raw.type == EventType.STATS_RADIO:
				logging.debug('Retrieved radio stats from local device: %s', raw)
				if 'noise_floor' in raw.payload:
					stats['noise_floor'] = raw.payload['noise_floor']
				if 'last_rssi' in raw.payload:
					stats['last_rssi'] = raw.payload['last_rssi']
				if 'last_snr' in raw.payload:
					stats['last_snr'] = raw.payload['last_snr']
				if 'tx_air_secs' in raw.payload:
					stats['airtime'] = raw.payload['tx_air_secs']
				if 'rx_air_secs' in raw.payload:
					stats['rx_airtime'] = raw.payload['rx_air_secs']

			raw = await self.radio.commands.get_stats_packets()
			if raw.type == EventType.STATS_PACKETS:
				logging.debug('Retrieved packet stats from local device: %s', raw)
				if 'flood_tx' in raw.payload:
					stats['sent_flood'] = raw.payload['flood_tx']
				if 'direct_tx' in raw.payload:
					stats['sent_direct'] = raw.payload['direct_tx']
				if 'flood_rx' in raw.payload:
					stats['recv_flood'] = raw.payload['flood_rx']
				if 'direct_rx' in raw.payload:
					stats['recv_direct'] = raw.payload['direct_rx']

			state.set(cache_key, stats, 60)
			return stats
		else:
			retry = 0
			stats = None
			while not stats and retry < 2:
				retry += 1
				try:
					stats = await self.radio.commands.req_status_sync(target, timeout=5)
					logging.debug('Retrieved status from remote device: %s', stats)
				except Exception as e:
					logging.error('Failed to request status from %s: %s', target, e)

			if stats:
				state.set(cache_key, stats, 60)
			return stats or {}

	async def get_telemetry(self, target: str | None = None) -> dict:
		"""
		Get the full telemetry for either this or a remote radio on the network

		:param target: If a public key is defined, the radio is queried from the LoRa network
		:return:
		"""
		telemetry = {}

		if target and target.upper() == self.get_public_key().upper():
			# re-map this to "self" so it queries the local hardware instead.
			target = None

		if target and target == 'self':
			target = None

		cache_key = f"meshcore.telemetry.{target}"
		cached = state.get(cache_key)
		if cached:
			return cached

		if not target:
			# Local telemetry
			raw = await self.radio.commands.get_self_telemetry()
			if raw.type == EventType.TELEMETRY_RESPONSE:
				logging.debug('Retrieved telemetry from local device: %s', raw)
				for data in raw.payload['lpp']:
					telemetry[data['type']] = data['value']
				state.set(cache_key, telemetry, 60)
		else:
			retry = 0
			raw = None
			while not raw and retry < 2:
				retry += 1
				try:
					raw = await self.radio.commands.req_telemetry_sync(target, timeout=5)
					logging.debug('Retrieved telemetry from remote device: %s', raw)
				except Exception as e:
					logging.error('Failed to request telemetry from %s: %s', target, e)
			if raw:
				for data in raw:
					telemetry[data['type']] = data['value']
				state.set(cache_key, telemetry, 60)

		return telemetry

	async def get_neighbors(self, target: str | None = None) -> list:
		"""
		Get visible neighbors and their signal-to-noise ratio (snr).

		Each list item contains a `contact` for the MeshContact and `snr` (float).

		:param target:
		:return:
		"""
		if target and target.upper() == self.get_public_key().upper():
			# re-map this to "self" so it queries the local hardware instead.
			target = None

		if target and target == 'self':
			target = None

		if not target:
			# MeshCore doesn't support local neighbor lookups in the same fashion it does for repeaters
			return []

		result = await self.radio.commands.req_neighbours_sync(target)
		if not result:
			return []

		ret = []
		expiration = 86400 * 2  # Default timeout, 2 days without data
		for entry in result['neighbours']:
			if entry['secs_ago'] > expiration:
				continue
			contact = get_contact_by_public_key(entry['pubkey'])
			if not contact:
				contact = MeshContact()
				contact.public_key = entry['pubkey']

			ret.append({'contact': contact, 'snr': entry['snr']})
		return ret

	async def test(self):
		contacts = await self.radio.commands.get_contacts()
		if contacts.type != EventType.ERROR:
			raw_contacts = list(contacts.payload.values())
			for contact in raw_contacts:
				# Convert this to a standardized Contact (so it works on both MT and MC)
				# and save to the persistent state
				c = MeshContact.from_meshcore(contact)
				store_contact(c)
				logging.info('MeshCore: Visible Contact: %s - %s', c.public_key[:8], c.name)

		logging.info('MeshCore: Battery: %s', await self.radio.commands.get_bat())
		logging.info('MeshCore: Time: %s', await self.radio.commands.get_time())
		logging.info('MeshCore: Telemetry: %s', await self.get_telemetry())
		logging.info('MeshCore: Tuning: %s', await self.radio.commands.get_tuning())
		logging.info('MeshCore: Device: %s', await self.radio.commands.send_device_query())
		logging.info('MeshCore: Stats: %s', await self.radio.commands.get_stats_core())
		logging.info('MeshCore: Radio Stats: %s', await self.radio.commands.get_stats_radio())
		logging.info('MeshCore: Packets: %s', await self.radio.commands.get_stats_packets())
		logging.info('MeshCore: Self Info: %s', self.radio.self_info)


		#t = '9c234dde73b5153257eed104e321ba89bfc1f2152e7f8091872efbe22f47acd9'
		#logging.info('remote neighbors: %s', await self.get_neighbors(t))
		#logging.info('trace: %s', await self.radio.commands.send_path_discovery_sync(t))
		# EventType.PATH_RESPONSE
		#logging.info('remote req_telemetry_sync: %s', await self.radio.commands.req_telemetry_sync(t))
		#logging.info('remote req_status_sync: %s', await self.radio.commands.req_status_sync(t))
		#logging.info('remote req_basic_sync: %s', await self.radio.commands.req_basic_sync(t))
		# logging.info('remote req_mma_sync: %s', await self.radio.commands.req_mma_sync(t))
		#logging.info('remote req_neighbours_sync: %s', await self.radio.commands.req_neighbours_sync(t))
		#logging.info('remote req_regions_sync: %s', await self.radio.commands.req_regions_sync(t))
		#logging.info('remote req_owner_sync: %s', await self.radio.commands.req_owner_sync(t))


	async def _refresh_mqtt_credentials(self):
		"""Refresh MQTT auth credentials when the token is about to expire.
		
		Paho reuses the last-set username/password when auto-reconnecting,
		so update the credentials on the client once the token is close to
		expiry so any reconnect uses a fresh token.
		"""
		if not self.mqtt_connections:
			return

		for connection in self.mqtt_connections:
			if connection.auth is not None and connection.auth.reauth_required():
				credentials = await connection.auth.get_credentials()
				if credentials is not None and connection.client is not None:
					connection.client.username_pw_set(*credentials)

	async def publish_status(self, status: str):
		"""
		Publish a status message to all configured status MQTT brokers.
		"""

		# @TODO This should be abstracted away from the radio logic
		if not self.mqtt_connections:
			return

		freq = self.get_radio_frequency()
		bw = self.get_radio_bandwidth()
		sf = self.get_radio_spreading_factor()
		cr = self.get_radio_coding_rate()

		# List of stats which may or may not be available in the current environment.
		# Radio stats require a live connection, so skip them when disconnected
		# (otherwise every command times out and shutdown takes several minutes).
		if self.radio.is_connected:
			maybe_stats = {
				'battery_mv': await self.get_battery_voltage(),
				'uptime_secs': await self.get_system_uptime(),
				'queue_len': await self.get_queue_length(),
				'recv_errors': await self.get_error_count(),
				'noise_floor': await self.get_noise_floor(),
				'tx_air_secs': await self.get_tx_air_seconds(),
				'rx_air_secs': await self.get_rx_air_seconds(),
				'recv': await self.get_rx_count(),
				'sent': await self.get_tx_count(),
			}
		else:
			maybe_stats = {}

		payload: dict[str, Any] = {
			'status': status,
			'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
			'origin': self.get_public_name(),
			'origin_id': self.get_public_key().upper(),
			'radio': f"{freq},{bw},{sf},{cr}",
			'model': await self.get_model(),
			'firmware_version': await self.get_firmware(),
			'client_version': f"MeshWeather+/{importlib.metadata.version('raspberry-pi-mesh-weather')}",
			'stats': {}
		}

		for k, v in maybe_stats.items():
			if v is not None:
				if k == 'battery_mv':
					v = v * 1000
				payload['stats'][k] = v
		
		for connection in self.mqtt_connections:
			if "status" in connection.options.usages and connection.connected:
				topic = connection.options.topic or "meshcore/{IATA}/{PUBLIC_KEY}/status"
				connection.push_data(topic, payload)

	async def publish_packet(self, topic: str, payload: dict):
		"""Publish a packet to all configured packet MQTT brokers."""
		if not self.mqtt_connections:
			return

		for connection in self.mqtt_connections:
			if "packets" in connection.options.usages and connection.connected:
				connection.push_data(topic, payload)

	async def authenticate(self, public_key: str, password: str) -> bool:
		"""
		Attempt an authentication to a remote node.

		Caches the result, and if a login was successful, it immediately returns the result.
		:param public_key:
		:param password:
		:return:
		"""
		if public_key in self._authenticated:
			return self._authenticated[public_key]

		retry = 0
		while True:
			retry += 1
			login = await self.radio.commands.send_login_sync(public_key, password)
			if login and login.type == EventType.LOGIN_SUCCESS:
				logging.info('Established admin connection to node %s', public_key)
				self._authenticated[public_key] = True
				return True
			else:
				if retry < 3:
					# Retry the login a couple times because LoRa links are unreliable.
					continue
				# Check if we have access to the node; if we do we can pretty definitely presume it's a bad password.
				path = await self.radio.commands.send_path_discovery_sync(public_key)
				if path and path.type == EventType.PATH_RESPONSE:
					logging.warning('Failed password for node %s', public_key)
					self._authenticated[public_key] = False
					return False
				else:
					logging.warning('Unable to connect to node %s, invalid password or out of range', public_key)
					return False

	async def run(self):
		# Timers in seconds
		LOCAL_INTERVAL = 10800  # 3 hours
		FLOOD_INTERVAL = 86400  # 1 day
		STATUS_INTERVAL = 300 # 5 minutes

		last_local = 0
		last_flood = 0
		last_status = 0

		# Subscribe to the "#weather" channel
		logging.debug('Subscribing to channel #weather...')
		await self.radio.commands.set_channel(self.weather_channel, '#weather')

		# Checks ALL events
		# radio.subscribe(None, handle_event)

		# radio.subscribe(EventType.CONTACT_MSG_RECV, handle_message)

		logging.debug('Subscribing to channel messages...')
		self.channel_subscription = self.radio.subscribe(EventType.CHANNEL_MSG_RECV, self.run_channel_message)
		self.direct_subscription = self.radio.subscribe(EventType.CONTACT_MSG_RECV, self.run_direct_message)
		self.rx_log_subscription = self.radio.subscribe(EventType.RX_LOG_DATA, self.run_rx_log)
		self.raw_data_subscription = self.radio.subscribe(EventType.RAW_DATA, self.run_raw_data)
		self.status_subscription = self.radio.subscribe(EventType.STATUS_RESPONSE, self.run_status)
		self.contact_subscription = self.radio.subscribe(EventType.NEW_CONTACT, self.run_new_contact)
		self.disconnect_subscription = self.radio.subscribe(EventType.DISCONNECTED, self.run_disconnected)

		# Add "self" as a contact, in case it's needed for telemetry
		self_contact = MeshContact()
		self_contact.public_key = self.get_public_key()
		self_contact.name = self.get_public_name()
		self_contact.type = MeshContactType.CLIENT
		store_contact(self_contact)

		# Update Peer/Repeater list
		contacts = await self.radio.commands.get_contacts()
		if contacts.type != EventType.ERROR:
			raw_contacts = list(contacts.payload.values())
			for contact in raw_contacts:
				# Convert this to a standardized Contact (so it works on both MT and MC)
				# and save to the persistent state
				store_contact(MeshContact.from_meshcore(contact))

		logging.debug('Mesh Radio Ready!')
		self.ready = True

		# Send notifications to admin devices to inform them the device has started (or restarted)
		for target in config.auth_radios:
			msg = 'Raspberry Pi Mesh Weather has started!'
			await self.radio.commands.send_msg(target, msg)

		# Initial status publish
		await self.publish_status("online")

		while self.running:
			now = time.time()

			# Detect the radio being disconnected from its USB port (eg, the
			# device was unplugged while running).  The DISCONNECTED event sets
			# the flag immediately; is_connected is a cheap synchronous fallback
			# in case the event was missed.  Stop the whole daemon so it can be
			# restarted (it will fail at startup with the usual "not connected"
			# error if the radio is still missing).
			if self._radio_disconnected or not self.radio.is_connected:
				logging.error('Mesh radio disconnected from USB port; stopping service')
				raise ShutdownRequested

			# Refresh the MQTT auth token before it expires so any reconnect
			# uses a valid credential.
			await self._refresh_mqtt_credentials()

			if now - last_status > STATUS_INTERVAL:
				await self.publish_status("online")
				last_status = now

			if now - last_flood > FLOOD_INTERVAL:
				# Send Flood (Network-wide) Advert
				logging.debug('Sending flood advert...')
				await self.radio.commands.send_advert(True)
				last_flood = now
				last_local = now
			elif now - last_local > LOCAL_INTERVAL:
				# Send Zero-Hop (Local) Advert
				logging.debug('Sending local advert...')
				await self.radio.commands.send_advert(False)
				last_local = now

			# Sleep for up to 60 seconds, but wake early if the radio
			# disconnected so the service can stop promptly.
			try:
				await asyncio.wait_for(self._disconnected_event.wait(), 60)
			except asyncio.TimeoutError:
				pass
