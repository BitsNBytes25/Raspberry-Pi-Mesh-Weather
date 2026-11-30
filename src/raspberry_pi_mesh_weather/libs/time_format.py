from datetime import datetime
from raspberry_pi_mesh_weather.libs.config import config


def format_datetime_time_full(date: datetime) -> str:
	if config.general.time_24h:
		return date.strftime('%H:%M')
	else:
		h = int(date.strftime('%I'))
		m = date.strftime('%M')
		suffix = date.strftime('%p')[:-1]
		return f'{h}:{m} {suffix}'


def format_datetime_time_short(date: datetime) -> str:
	if config.general.time_24h:
		return date.strftime('%H:00')
	else:
		h = int(date.strftime('%I'))
		suffix = date.strftime('%p')[:-1]
		return f'{h}{suffix}'


def format_timestamp_time_full(timestamp: float) -> str:
	return format_datetime_time_full(datetime.fromtimestamp(timestamp))


def format_timestamp_time_short(timestamp: float) -> str:
	return format_datetime_time_short(datetime.fromtimestamp(timestamp))


def format_hour_time_short(hour: int) -> str:
	if config.general.time_24h:
		return f"{hour:02}:00"
	else:
		if hour < 12:
			suffix = 'A'
		else:
			suffix = 'P'
			hour -= 12
		return f'{hour}{suffix}'