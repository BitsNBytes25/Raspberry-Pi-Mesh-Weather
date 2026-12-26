"""
Zabbix integration.

Pushes repeater telemetry to Zabbix via the Zabbix JSON API
(https://zabbix.github.io/api/).  No Zabbix agent is required on the gateway or
on any mesh node: hosts and items are resolved dynamically by name/key and
values are pushed with `item.value.set`.

Host names must match the radio's public key, and item keys must match the
telemetry stat names (eg. `battery_mv`, `temperature`).  Telemetry for hosts or
items that do not exist in Zabbix is skipped rather than treated as an error.
"""
import json
import logging
from typing import Any
import requests
from raspberry_pi_mesh_weather.libs.config import config
from raspberry_pi_mesh_weather.libs.geo import haversine_distance
from raspberry_pi_mesh_weather.libs.mesh_contacts import MeshContact, get_contact_by_public_key
from raspberry_pi_mesh_weather.libs.system_state import state


def zabbix_is_enabled() -> bool:
	"""
	Simple and quick check if Zabbix monitoring is enabled
	:return:
	"""
	if config.zabbix.url == '':
		return False
	if config.zabbix.api_key == '':
		return False

	return True


async def zabbix_publish_telemetry(public_key: str):
	"""
	Publish telemetry about a node and send it to a Zabbix server

	The payload mirrors the local status payload shape so that self and
	remote-node telemetry share the same topic, with `origin`/`origin_id`
	identifying which node the data came from.

	:param public_key: The full public key (or a prefix resolvable via the
		discovered contacts) of the target node.
	:return: None
	"""
	contact = get_contact_by_public_key(public_key)
	if not contact:
		logging.debug('[zabbix_publish_telemetry]: Could not resolve public key %s to a known node', public_key)
		return
	if not contact.public_key:
		logging.debug('[zabbix_publish_telemetry]: Could not resolve public key %s to a known node', public_key)
		return

	neighbors_raw = await state.radio.get_neighbors(public_key)
	neighbors = []
	neighbors_data = {}
	for neighbor in neighbors_raw:
		if contact.lat and contact.lon and neighbor['contact'].lat and neighbor['contact'].lon:
			# Calculate the distance between the the nodes.
			# This is an important metric for providing context to SNR.
			distance = haversine_distance(contact.lat, contact.lon,neighbor['contact'].lat, neighbor['contact'].lon)
		else:
			distance = None

		neighbor_key = neighbor['contact'].public_key[:8].upper()

		neighbors.append({
			'{#PUBKEY}': neighbor_key,
			'{#NAME}': neighbor['contact'].name,
		})

		neighbors_data[neighbor_key] = {
			'snr': neighbor['snr'],
			'distance': distance
		}

	data = {
		'meshcore.battery.voltage': await state.radio.get_battery_voltage(public_key),
		'meshcore.system.temperature': await state.radio.get_system_temperature(public_key),
		'meshcore.system.uptime': await state.radio.get_system_uptime(public_key),
		'meshcore.system.model': await state.radio.get_model(public_key),
		'meshcore.system.version': await state.radio.get_firmware(public_key),
		'meshcore.tx.queue_len': await state.radio.get_queue_length(public_key),
		'meshcore.tx.airtime': await state.radio.get_tx_air_seconds(public_key),
		'meshcore.rx.airtime': await state.radio.get_rx_air_seconds(public_key),
		'meshcore.tx.flood': await state.radio.get_flood_tx_count(public_key),
		'meshcore.rx.flood': await state.radio.get_flood_rx_count(public_key),
		'meshcore.tx.direct': await state.radio.get_direct_tx_count(public_key),
		'meshcore.rx.direct': await state.radio.get_direct_rx_count(public_key),
		'meshcore.rx.errors': await state.radio.get_error_count(public_key),
		'meshcore.radio.last_snr': await state.radio.get_last_snr(public_key),
		'meshcore.radio.last_rssi': await state.radio.get_last_rssi(public_key),
		'meshcore.radio.noise_floor': await state.radio.get_noise_floor(public_key),
		'meshcore.location.lat': contact.lat,
		'meshcore.location.lon': contact.lon,
		'meshcore.neighbors.raw': json.dumps(neighbors),
		'meshcore.neighbors.data': json.dumps(neighbors_data),
	}

	handler = Zabbix()
	handler.push(contact, data)


class Zabbix:
	"""Minimal client for pushing item values over the Zabbix JSON API."""

	def __init__(self):
		self.url = config.zabbix.url.rstrip('/')
		self.api_key = config.zabbix.api_key
		self.timeout = config.zabbix.timeout
		self.groups = []
		self.templates = []
		if config.zabbix.groups is not None:
			self.groups = config.zabbix.groups
		if config.zabbix.templates is not None:
			self.templates = config.zabbix.templates
		# Auto-create can be disabled by a configurable option, additionally it requires groups + templates
		self.can_autocreate = config.zabbix.autocreate and len(self.groups) > 0 and len(self.templates) > 0

	def _call(self, method: str, params: dict | None = None) -> Any:
		"""
		Make a single JSON-RPC call to the Zabbix API.

		:param method: The Zabbix API method (eg. `item.value.set`)
		:param params: The method parameters, or None
		:return: The API result, or None if the call failed (logged)
		"""
		payload = {
			'jsonrpc': '2.0',
			'id': 1,
			'method': method,
			'params': params if params is not None else {},
		}
		try:
			headers = {
				'Authorization': f"Bearer {self.api_key}"
			}
			logging.debug('Zabbix API call: %s', payload)
			response = requests.post(f'{self.url}/api_jsonrpc.php', json=payload, timeout=self.timeout, headers=headers)
		except requests.RequestException as e:
			logging.error('Zabbix API request failed for %s: %s', method, e)
			return None
		if response.status_code != 200:
			logging.error('Zabbix API returned HTTP %s for %s: %s', response.status_code, method, response.text)
			return None
		try:
			result = response.json()
		except ValueError as e:
			logging.error('Zabbix API returned invalid JSON for %s: %s', method, e)
			return None
		if 'error' in result:
			logging.error('Zabbix API error for %s: %s', method, result['error'])
			return None
		return result['result']

	def get_host_id(self, contact: MeshContact) -> int | None:
		"""
		Get the host ID for the host with the given name.

		:param contact: The contact to resolve
		:return: The host ID, or None if no such host exists
		"""
		if not contact.public_key:
			return None
		public_key = contact.public_key.upper()

		# If this host is already known within Zabbix, quickly resolve that ID without bothering Zabbix.
		zabbix_id = state.get(f"zabbix_host_{public_key}")
		if zabbix_id:
			return zabbix_id

		result = self._call('host.get', {'filter': {'host': public_key}, 'output': ['hostid'], 'limit': 1})
		if result:
			zabbix_id = result[0]['hostid']
		elif self.can_autocreate:
			# Support autocreate
			zabbix_id = self.create_host(public_key)
		else:
			return None

		state.set(f"zabbix_host_{public_key}", zabbix_id)

		if self.can_autocreate and zabbix_id:
			# Sync the host to Zabbix
			# The same permissions for create host generally also apply to update host.
			self.sync_host(zabbix_id, contact)

		return zabbix_id

	def sync_host(self, zabbix_id: int, contact: MeshContact):
		"""
		Sync the Host within Zabbix based on data available on the mesh
		:param zabbix_id:
		:param contact:
		:return:
		"""
		self._call(
			'host.update',
			{
				'hostid': zabbix_id,
				'name': contact.name,
				'macros': [
					{
						'macro': '{$TRAPPER.ALLOWED_HOSTS}',
						# 'value': get_wan_ip()
						'value': '0.0.0.0/0'  # Use IPv4 wildcard to allow multiple observers to populate metrics.
					}
				],
				'inventory_mode': 1
			}
		)

	def create_host(self, public_key: str) -> int | None:
		"""
		Create a new Host entry within Zabbix based on the given public key
		:param public_key:
		:return:
		"""
		result = self._call(
			'host.create',
			{
				'host': public_key,
				'groups': self.get_default_group_ids(),
				'templates': self.get_default_template_ids(),
				'inventory_mode': 1
			}
		)

		if result is None:
			logging.error('Unable to create host within Zabbix')
			return None
		return result['hostids'][0]

	def get_default_group_ids(self) -> list[dict]:
		groups = []
		for g_name in self.groups:
			result = self._call('hostgroup.get', {'filter': {'name': g_name}, 'output': ['groupid'], 'limit': 1})
			if result:
				groups.append({'groupid': result[0]['groupid']})

		return groups

	def get_default_template_ids(self) -> list[dict]:
		templates = []
		for t_name in self.templates:
			result = self._call('template.get', {'filter': {'name': t_name}, 'output': ['templateid'], 'limit': 1})
			if result:
				templates.append({'templateid': result[0]['templateid']})

		return templates

	def get_item_id(self, host_id: int, key: str) -> int | None:
		"""
		Get the item ID for the item with the given key on the given host.

		:param host_id: The Zabbix host ID (see `get_host_id`)
		:param key: The item key (expected to be a telemetry stat name)
		:return: The item ID, or None if no such item exists
		"""
		items_cache = state.get(f"zabbix_items_{host_id}")
		if not items_cache:
			result = self._call('item.get', {'filter': {'hostid': host_id}, 'output': ['itemid', 'key_']})
			if not result:
				return None
			items_cache = {}
			for item in result:
				items_cache[item['key_']] = item['itemid']

			state.set(f"zabbix_items_{host_id}", items_cache)
		try:
			return items_cache[key]
		except KeyError:
			return None

	def push(self, contact: MeshContact, stats: dict[str, Any]) -> bool:
		"""
		Push telemetry values to the items on the host with the given name.

		Item IDs are resolved dynamically, so no manual item ID management is
		required.  Stats whose item does not exist on the host are skipped.

		:param contact: The MeshContact to sync
		:param stats: A mapping of telemetry stat names to values (eg. `{'battery': 4.156}`)
		:return: True if at least one value was pushed, False otherwise
		"""
		host_id = self.get_host_id(contact)
		if host_id is None:
			logging.debug('Zabbix: No host found for %s; skipping', contact.name)
			return False

		values = []

		for key, value in stats.items():
			item_id = self.get_item_id(host_id, key)
			if item_id is None:
				logging.debug('Zabbix: No item with key %s on host %s; skipping', key, contact.name)
				continue
			if value is None:
				logging.debug('Zabbix: item %s has no value, skipping', key)
				continue
			values.append({'itemid': item_id, 'value': value})

		if not values:
			return False

		result = self._call('history.push', values)
		if result is None:
			return False
		logging.debug('Zabbix: history.push response: %s', result)
		logging.info('Zabbix: Pushed %d value(s) for host %s', len(values), contact.name)
		return True
