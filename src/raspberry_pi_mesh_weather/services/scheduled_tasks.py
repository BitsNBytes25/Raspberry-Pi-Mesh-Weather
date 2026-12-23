# Raspberry Pi Mesh Weather
#
# https://github.com/BitsNBytes25/Raspberry-Pi-Mesh-Weather
#
# Copyright (c) 2026 Charlie Powell
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://gnu.org>.

import asyncio
import logging
from datetime import datetime

from raspberry_pi_mesh_weather.libs.commands import get_command
from raspberry_pi_mesh_weather.libs.config import config
from raspberry_pi_mesh_weather.libs.weather_alerts import get_new_alerts
from raspberry_pi_mesh_weather.libs.zabbix import zabbix_publish_telemetry, zabbix_is_enabled
from raspberry_pi_mesh_weather.services.radios.prototype import RadioPrototype
from raspberry_pi_mesh_weather.services.service import Service


class ScheduledTasks(Service):
	"""
	Shared scheduler for recurring tasks that are independent of a specific radio.

	Holds a reference to the mesh radio and broadcasts results to it.  The radios
	only implement how they physically transmit (via `broadcast`), so every task
	here can work with either MeshCore or Meshtastic unchanged.

	Scheduled jobs: weather alerts (checked every 5 minutes), the daily
	forecast (6-9 AM and 4-6 PM), current weather (10 AM-4 PM), and remote
	telemetry pulls from configured monitored repeaters (published to MQTT,
	and to Zabbix if configured, but not the mesh).  Alerts are checked first each tick so that an alert
	broadcast takes priority over the other jobs.  This is also the home for
	any additional jobs (sunrise/sunset, ...).
	"""

	# Timers in seconds
	SLEEP_SECONDS = 60  # 1 minute poll

	def __init__(self, sender, clock=None):
		super().__init__()
		self.sender: RadioPrototype = sender  # the mesh radio that transmits the results
		self._clock = clock or datetime.now  # injectable for testing

		self._current_timestamp = self._clock().now().timestamp() # Kept up to date each tick
		self._last_forecast = 0
		self._last_current = 0
		self._last_alert = 0
		self._last_telemetry = 0

	async def run_daily_forecast(self, interval: int) -> bool:
		"""
		Fetch the next forecast entries and broadcast them over the mesh.

		Limited to run only once per hour.
		"""
		if (self._current_timestamp - self._last_forecast) < interval:
			# Last forecast was sent within 1 hour, do not spam the network
			return False

		cmd = get_command('!forecast')
		if cmd is None:
			return False

		result = cmd(None)
		if result.success and result.has_data:
			# Command successfully completed, send the broadcast and make a log of when it was sent
			await self.sender.broadcast(result.message)
			self._last_forecast = self._current_timestamp
			return True
		return False

	async def run_current_weather(self, interval: int) -> bool:
		"""
		Fetch current weather via the 'all' command

		Limited to run only once per hour.
		"""
		if (self._current_timestamp - self._last_current) < interval:
			# Last current was sent within 1 hour, do not spam the network
			return False

		cmd = get_command('!all')
		if cmd is None:
			return False

		result = cmd(None)
		if result.success and result.has_data:
			# Command successfully completed, send the broadcast and make a log of when it was sent
			await self.sender.broadcast(result.message)
			self._last_current = self._current_timestamp
			return True
		return False

	async def run_alerts(self, interval: int) -> bool:
		"""
		Fetch new weather alerts and broadcast them over the mesh.

		Limited to run only once per 5 minutes.
		"""
		if (self._current_timestamp - self._last_alert) < interval:
			# Last alert check was recent, do not hammer the API
			return False

		lat = config.location.lat
		lon = config.location.lon
		if lat is None or lon is None:
			return False

		logging.debug('--- Running Scheduled Alerts Fetch ---')
		new_alerts = get_new_alerts(lat, lon)
		if not new_alerts:
			# No new alerts for this region
			return False

		# Only ever-unseen tracked alerts: dedup lives in weather_alerts.
		alerts = '\n'.join(f"{alert['icon']}  {alert['title']}" for alert in new_alerts)

		# Command successfully completed, send the broadcast and make a log of when it was sent
		await self.sender.broadcast(alerts)
		self._last_alert = self._current_timestamp
		return True

	async def run_repeater_telemetry(self, interval: int) -> bool:
		"""
		Pull telemetry from each configured monitored repeater and publish it
		to monitoring systems.

		Limited to run only once per interval.
		"""
		if (self._current_timestamp - self._last_telemetry) < interval:
			# Last telemetry pull was recent, do not spam the network
			return False

		monitors = []
		if zabbix_is_enabled():
			monitors.append('zabbix')

		if len(monitors) == 0:
			# No monitoring systems configured / enabled, nothing to do.
			self._last_telemetry = self._current_timestamp
			return False

		nodes = config.monitored_nodes
		for node in nodes:
			if node.public_key == 'self':
				node.public_key = self.sender.get_public_key().upper()

			telemetry = await self.sender.get_telemetry(node.public_key)
			stats = await self.sender.get_stats(node.public_key)

			if len(telemetry) == 0 and len(stats) == 0:
				logging.warning(f"No telemetry or stats for node [{node.public_key}]")
				continue

			merged = telemetry | stats

			# Send the metrics for this node to the configured systems
			if 'zabbix' in monitors:
				await zabbix_publish_telemetry(node.public_key, merged)

		self._last_telemetry = self._current_timestamp
		return True

	async def load(self) -> bool:
		# The sender (radio) is already loaded by the caller; nothing else to init.

		for task in config.tasks:
			logging.info(f"Loading scheduled task [{task.name}] to run {task.get_recurrence()}")

		return True

	async def test(self):
		# Run a single forecast to verify the fetch + broadcast path works.
		pass

	async def run(self):
		# Wait until the radio is available
		retry = 0
		while retry < 3 and not self.sender.is_ready():
			retry += 1
			await asyncio.sleep(10)

		if not self.sender.is_ready():
			logging.error('Radio did not become ready within allowed time!  Scheduled tasks disabled')
			return

		while self.running:
			now = self._clock()
			hour = now.hour
			self._current_timestamp = now.timestamp()
			sent = False # Only send one broadcast per tick

			# Iterate over each task as defined and process them if scheduled
			# Limit this to only 1 task per tick!
			for task in config.tasks:
				if sent:
					# Stop processing if a task has been processed
					break

				if not task.scheduled(hour):
					# If not scheduled for "now", skip
					continue

				# Find the appropriate task and try to process it
				if task.name == 'alerts' and await self.run_alerts(task.interval):
					sent = True
				if task.name == 'forecast' and await self.run_daily_forecast(task.interval):
					sent = True
				if task.name == 'current' and await self.run_current_weather(task.interval):
					sent = True
				# Telemetry is pushed to MQTT/Zabbix, not broadcast over the mesh, so it
				# does not count as a broadcast for this tick.
				if task.name == 'telemetry':
					await self.run_repeater_telemetry(task.interval)

			await asyncio.sleep(self.SLEEP_SECONDS)
