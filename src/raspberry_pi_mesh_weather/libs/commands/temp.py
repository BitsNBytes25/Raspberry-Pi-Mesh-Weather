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

import math
from .handler import command, CommandResponse, CommandResponseError, CommandResponseSuccess
from raspberry_pi_mesh_weather.libs.humidity import get_humidity
from raspberry_pi_mesh_weather.libs.icon_map import get_icon
from raspberry_pi_mesh_weather.libs.pressure import get_pressure_change
from raspberry_pi_mesh_weather.libs.temperature import get_temperature
from raspberry_pi_mesh_weather.libs.config import config
from raspberry_pi_mesh_weather.libs.wind import get_wind_speed


def get_heat_index(temp_c, humidity):
	# Heat Index is generally not applicable below 26.7C
	if temp_c < 26.7:
		return temp_c

	# Convert Celsius to Fahrenheit for the formula
	T = (temp_c * 9/5) + 32
	R = humidity

	# Constants for the Rothfusz regression
	hi_f = (-42.379 + (2.04901523 * T) + (10.14333127 * R) +
			(-0.22475541 * T * R) + (-0.00683783 * T**2) +
			(-0.05481717 * R**2) + (0.00122874 * T**2 * R) +
			(0.00085282 * T * R**2) + (-0.00000199 * T**2 * R**2))

	# Convert back to Celsius
	return (hi_f - 32) * 5/9


def steadman_apparent_temp(temp_c: float, humidity_pct: float, wind_ms: float) -> float:
	"""
	Calculate Steadman's apparent temperature (shade) in °C.

	Parameters:
		temp_c: Air (dry-bulb) temperature in °C
		humidity_pct: Relative humidity in % (0 to 100)
		wind_ms: Wind speed in m/s (at standard 10 m height)
	"""
	vapor_pressure_hpa = (humidity_pct / 100.0) * 6.105 * math.exp(
		(17.27 * temp_c) / (237.7 + temp_c)
	)
	return temp_c + 0.33 * vapor_pressure_hpa - 0.70 * wind_ms - 4.00


@command('temperature', direct=True, group=True, alias='temp')
def cmd_temp(target: str | None = None) -> CommandResponse:
	"""
	Report the current outdoor temperature and comfort level.
	What is the temperature
	What's the temp
	How hot is it
	How cold is it
	Temp outside
	Is it hot outside
	"""
	temp = get_temperature()
	humidity = get_humidity()
	wind = get_wind_speed()
	cmd_config = config.commands.temp
	"""
	:param cmd_config CommandTempConfig:
	"""
	pressure_change = get_pressure_change()

	if temp is None:
		# Temperature not available.
		return CommandResponseError('Sorry, but no temperature is available right now.')

	if humidity is not None and wind is not None:
		# If there is humidity and wind data, the "apparent" temperature can be calculated
		feels_like_temp = steadman_apparent_temp(temp, humidity, wind)
	elif humidity is not None:
		# Only humidity is available, fallback to the heat index only
		feels_like_temp = get_heat_index(temp, humidity)
	else:
		# Humidity and wind speed not available, just fallback to the detected temperature
		feels_like_temp = temp

	temp_f = round(temp * 1.8 + 32)
	temp = round(temp)
	feels_like_temp_f = round(feels_like_temp * 1.8 + 32)
	feels_like_temp = round(feels_like_temp)

	if cmd_config.rules is not None:
		# There are rules defined, iterate through them and find a matching rule.
		for rule in cmd_config.rules:
			if rule.message is None:
				# Only process rules with a message
				continue

			if not rule.temp_matches(feels_like_temp):
				continue

			if not rule.humidity_matches(humidity):
				continue

			if not rule.pressure_matches(pressure_change):
				continue

			# All rules match
			replacements = {
				# Resolve the icons used in the bands below through the active icon style.
				# (see libs/icon_map.py).
				'{sun_icon}': get_icon('sun'),
				'{cloud_icon}': get_icon('cloud'),
				'{rain_icon}': get_icon('rain'),
				'{freezing_icon}': get_icon('freezing'),
				'{snow_icon}': get_icon('snow'),
				'{heat_icon}': get_icon('heat'),
				'{fire_icon}': get_icon('fire'),
				'{temps}': f"{temp}°C ({temp_f}°F)",
				'{feels_like}': f"{feels_like_temp}°C ({feels_like_temp_f}°F)",
			}
			message = rule.message
			for r, s in replacements.items():
				message = message.replace(r, s)
			return CommandResponseSuccess(message)

	# No rule matched or no rules defined
	return CommandResponseSuccess(f"Current temperature here is {temp}°C ({temp_f}°F)")
