import asyncio
import datetime
import importlib
import logging
import time
from typing import Any

import meshtastic
import meshtastic.serial_interface
from google.protobuf.json_format import MessageToDict
from meshtastic.serial_interface import SerialInterface
from pubsub import pub

from raspberry_pi_mesh_weather.auth.mqtt_auth_simple import MqttAuthSimple
from raspberry_pi_mesh_weather.libs.commands import resolve_message
from raspberry_pi_mesh_weather.libs.config import config
from raspberry_pi_mesh_weather.libs.mesh_contacts import MeshContact, store_contact
from raspberry_pi_mesh_weather.libs.mqtt import MqttRunner
from raspberry_pi_mesh_weather.services.service import Service


class MeshtasticRadio(Service):
	def __init__(self):
		super().__init__()
		self.radio: SerialInterface | None = None
		self.weather_channel = 1
		self.mqtt_connections = None


	async def broadcast(self, text: str):
		"""
		Broadcast `text` to all nodes (weather channel).

		Shared transmit interface used by the scheduled tasks service,
		so that job logic can live in one place for both radios.

		:param text: The message to send.
		"""
		self.radio.sendText(text=text)

	def run_direct_message(self, packet, interface):
		"""
		Event to handle direct messages received by this radio

		These are usually private queries for weather updates or other direct commands

		:param event:
		:return:
		"""
		logging.error('Parsing CONTACT_MSG_RECV Event: %s', packet)

		# Extract destination routing addresses
		destination = packet.get("to")
		sender_raw = packet.get("from")

		radio_id = interface.localNode.nodeNum
		direct = destination == radio_id

		# Format the sender's ID into standard !hex format for replying
		if isinstance(sender_raw, int):
			target = f"!{sender_raw:08x}"
		else:
			target = str(sender_raw)

		text = packet.get("decoded", {}).get("text", "").lower()

		cmd = resolve_message(text)
		if cmd is None:
			if direct:
				message = 'Sorry, I don\'t understand that command.  Try "help" for a list of commands.'
			else:
				# Just ignore them
				message = ''
		else:
			message = cmd(target).message

		if direct:
			interface.sendText(text=message, destinationId=target)
			logging.debug(f"Reply sent to {target}")
		elif message:
			interface.sendText(text=message)
			logging.debug(f"Sent response to general")

	def run_rx_log(self, packet, interface):
		if not packet:
			return

		if not interface:
			return

		def safe_serialize_val(val):
			"""Recursively converts bytes to hexadecimal strings for JSON compliance."""
			if hasattr(val, "DESCRIPTOR"):
				return MessageToDict(val, preserving_proto_field_name=True)
			if isinstance(val, bytes):
				return val.hex()  # Converts b'\x12\x34' to "1234"
			if isinstance(val, dict):
				return {k: safe_serialize_val(v) for k, v in val.items()}
			if isinstance(val, list):
				return [safe_serialize_val(item) for item in val]
			return val

		logging.debug('Parsing RX_LOG_DATA Packet: %s', packet)

		if config.location.region is not None:
			# Allow the region to be defined manually
			region = config.location.region
		else:
			# automatic from the radio
			region = interface.localNode.localConfig.lora.region
			if region == 1:
				region = 'US'
			elif region == 2 or region == 3 or 29 <= region <= 32:
				region = 'EU'
			elif region == 4:
				region = 'CN'
			elif region == 5:
				region = 'JP'
			elif region == 6 or region == 22:
				region = 'ANZ'
			elif region == 7:
				region = 'KR'
			elif region == 8:
				region = 'TW'
			elif region == 9:
				region = 'RU'
			elif region == 10:
				region = 'IN'
			elif region == 11:
				region = 'NZ'
			elif region == 12:
				region = 'TH'
			elif region == 14 or region == 15:
				region = 'UA'
			elif region == 16 or region == 17:
				region = 'MY'
			elif region == 18:
				region = 'SG'
			elif region == 19 or region == 20 or region == 21:
				region = 'PH'
			elif region == 23 or region == 24:
				region = 'KZ'
			elif region == 25:
				region = 'NP'
			elif region == 26:
				region = 'BR'
			else:
				region = 'UNSET'

		channel_name = interface.localNode.channels[0].settings.name
		channel_id = packet.get("channel", 0)

		# Extract the source hardware node identifier
		# Meshtastic nodes use integers natively, convert to standard !hex format
		raw_sender = packet.get("from") or packet.get("fromId")
		if isinstance(raw_sender, int):
			node_hex = f"!{raw_sender:08x}"
		else:
			node_hex = str(raw_sender) if raw_sender else "!unknown"

		# Build policy-compliant topic string
		topic = '/'.join([
			'msh',
			region,
			str(channel_id),
			'json',
			channel_name,
			node_hex
		])

		payload = {
			"channel": channel_id,
			"from": packet.get("from"),
			"to": packet.get("to"),
			"id": packet.get("id"),
			"type": "packet",
			"timestamp": int(time.time())
		}

		# Inject safely decoded data if available
		if "decoded" in packet:
			payload["payload"] = safe_serialize_val(packet["decoded"])

		if self.mqtt_connections:
			for connection in self.mqtt_connections:
				if "packets" in connection.options.usages and connection.connected:
					connection.push_data(topic, payload)

	async def _setup_mqtt(self):
		self.mqtt_connections = []
		for opts in config.mqtt:
			# Each mqtt is a set of options for a different broker,
			# This allows the user to define multiple targets to publish data to.
			runner = MqttRunner(opts)

			if opts.username:
				auth = MqttAuthSimple(opts)
			else:
				auth = None

			runner.set_auth(auth)
			await runner.start()
			self.mqtt_connections.append(runner)

	async def _refresh_mqtt_credentials(self):
		"""Refresh MQTT auth credentials when the token is about to expire."""
		for connection in self.mqtt_connections or []:
			if connection.auth is not None and connection.auth.reauth_required():
				credentials = await connection.auth.get_credentials()
				if credentials is not None and connection.client is not None:
					connection.client.username_pw_set(*credentials)

	async def stop(self):
		if self.radio is None:
			return

		pub.unsubAll()

		self.radio = None
		self.running = False

	async def load(self) -> bool:
		# Set up the radio connection
		await self._setup_radio()

		# Try to set up MQTT brokers that are requested,
		# This must be done after a connection to the radio is established.
		await self._setup_mqtt()

		return True

	async def test(self):
		# @todo
		pass

	async def publish_status(self, status: str):
		"""Publish a status message to all configured status MQTT brokers."""
		if not self.mqtt_connections:
			return

		payload: dict[str, Any] = {
			'status': status,
			'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
			'origin': self.radio.localNode.get("name"),
			'origin_id': str(self.radio.localNode.get("id", "")).upper(),
			'radio': "meshtastic",
			'model': self.radio.localNode.get("hardware_version"),
			'firmware_version': self.radio.localNode.get("version"),
			'client_version': f"Raspberry-Pi-Mesh-Weather/{importlib.metadata.version('raspberry-pi-mesh-weather')}",
			'stats': {}
		}

		for connection in self.mqtt_connections:
			if "status" in connection.options.usages and connection.connected:
				topic = connection.options.topic or "meshtastic/status"
				connection.push_data(topic, payload)

	async def publish_packet(self, topic: str, payload: dict):
		"""Publish a packet to all configured packet MQTT brokers."""
		if not self.mqtt_connections:
			return

		for connection in self.mqtt_connections:
			if "packets" in connection.options.usages and connection.connected:
				connection.push_data(topic, payload)

	async def run(self):
		# Timers in seconds
		FLOOD_INTERVAL = 3600  # 1 hour
		STATUS_INTERVAL = 3600 # 1 hour

		last_flood = 0
		last_status = 0

		logging.debug('Subscribing to channel messages...')
		pub.subscribe(self.run_rx_log, 'meshtastic.receive')
		pub.subscribe(self.run_direct_message, 'meshtastic.receive.text')

		logging.debug('Mesh Radio Ready!')

		# Initial status publish
		await self.publish_status("online")

		while self.running:
			now = time.time()

			# Refresh the MQTT auth token before it expires so any reconnect
			# uses a valid credential.
			await self._refresh_mqtt_credentials()

			if now - last_status > STATUS_INTERVAL:
				await self.publish_status("online")
				last_status = now

			if now - last_flood > FLOOD_INTERVAL:
				# Send Flood (Network-wide) Advert
				logging.debug('Sending flood advert...')
				self.radio.sendTelemetry()
				last_flood = now

			await asyncio.sleep(60)
