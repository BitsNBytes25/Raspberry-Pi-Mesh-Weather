import yaml
from pathlib import Path
from dataclasses import dataclass


@dataclass
class DisplayConfig:
	enabled: bool = False
	type: str | None = None
	interface: str = 'spi'
	device: int | None = None
	port: int | None = None
	dc_gpio: int | None = None
	reset_gpio: int | None = None
	baud_rate: int | None = None
	reset_delay: bool = True
	rotate: int | None = None
	width: int | None = None
	height: int | None = None


@dataclass
class RadioConfig:
	type: str = 'meshcore'
	interface: str = 'serial'
	port: str = '/dev/ttyUSB0'
	baud_rate: int = 115200
	# Public-key prefix used by the CLI radio (`radio.type: "cli"`) as the
	# sender for un-targeted direct messages.  When left empty, the CLI radio
	# falls back to the first entry of `auth_radios` so authorized commands
	# work by default.
	target: str = ''
	# The name of the radio.
	name: str | None = None
	# The radio frequency in MHz.
	frequency: float | None = None
	# The radio bandwidth in kHz.
	bandwidth: float | None = None
	# The radio spreading factor.
	spreading_factor: int | None = None
	# The radio coding rate.
	coding_rate: int | None = None
	# The radio path size.
	path_size: int | None = None


@dataclass
class ResolverConfig:
	"""
	Configuration handler for AI options

	"""
	# Optional in-process command resolver: natural-language handling of direct
	# messages.  Two backends are available, both using the same command
	# catalog anchors:
	#   - "transformer": a small sentence-transformer model (best
	#     natural-language support, but heavy — needs the torch runtime plus a
	#     ~39 MB model, recommended for 2 GB+ devices)
	#   - "nltk": a lightweight lexical resolver (stemmed TF-IDF bag-of-words
	#     cosine similarity).  Tiny footprint; the fallback for low-memory Pis.
	#
	# Exact command/alias matches are always tried first and win; the resolver
	# is only consulted when those fail, and it can only pick from the existing
	# command catalog, with replies still produced by the normal commands.
	# Disabled by default.
	#
	# Anchors are the command functions' docstrings (one phrasing per line);
	# their vectors are generated once at daemon startup.

	enabled: bool = False
	"""
	Set to True to enable this service; setting to False (default) will prevent any natural language support
	"""

	# Backend for the command resolver.  "auto" (default) uses the
	# sentence-transformer resolver when it can load and falls back to the
	# lightweight nltk resolver when it cannot (low-RAM Pis, or an offline Pi
	# without a model cache).  "ai" and "nltk" force a single backend.
	backend: str = 'auto'

	# Hugging Face model ID (auto-downloaded on first load, or cached if already
	# present) or an absolute path to a local directory containing the model
	# files (for offline Pis).  Only used by the transformer backend.
	model_path: str = 'sentence-transformers/all-MiniLM-L6-v2'
	# Minimum cosine similarity between a message embedding and a command's
	# anchors for it to be considered a match (0.0-1.0; higher is stricter).
	# Only used by the transformer backend.
	threshold: float = 0.55
	device: str = 'cpu'
	"""
	 device (str, optional): Device (like "cuda", "cpu", "mps", "npu") that should be used for computation.
	"""

	# Minimum cosine similarity for the nltk resolver to consider a match
	# (0.0-1.0; higher is stricter).  Only used by the nltk backend; defaults
	# to `threshold` when left unset.
	nltk_threshold: float | None = None


@dataclass
class SensorConfig:
	type: str
	port: int | None = None
	address: int | None = None
	baud_rate: int | None = None

@dataclass
class LocationConfig:
	altitude: int | None = None
	label: str = ''  # This key has been migrated to general!
	lat: float | None = None
	lon: float | None = None
	iata: str = 'XYZ'
	region: str | None = None


@dataclass
class WeatherConfig:
	openweather_api_key: str = ''


@dataclass
class GeneralConfig:
	# Icon style used for forecast messages:
	#   'modern'     - colour emoji (best on modern clients)
	#   'compatible' - U+2600-U+27BF block glyphs (safest on mesh devices)
	icon_style: str = 'compatible'
	# Name/organisation operating this service, shown by the 'about' command.
	operated_by: str = ''
	# Short label for this location, shown by the 'forecast' command.
	label: str = ''
	# Set to True to use 24-hour format
	time_24h: bool = False


@dataclass
class HomeAssistantConfig:
	url: str | None = None
	token: str | None = None
	icons: dict[str, str] | None = None


@dataclass
class ZabbixConfig:
	"""
	Configuration for pushing repeater telemetry to Zabbix via the JSON API.

	Enabled when both `url` and `api_key` are set.  Host names must match the
	radio's public key, and item keys must match the telemetry stat names (eg.
	`battery_mv`).  Missing hosts or items are skipped rather than pushed.
	"""
	url: str = ''
	api_key: str | None = None
	timeout: int = 10
	autocreate: bool = False
	templates: list[str] | None = None
	groups: list[str] | None = None

	@property
	def enabled(self) -> bool:
		return bool(self.url and self.api_key)


@dataclass
class MqttConfig:
	host: str = ''
	port: int | None = None
	usage: str | list[str] | None = None
	topic: str | None = None  # = 'meshcore/{IATA}/{PUBLIC_KEY}/packets'
	username: str | None = None
	password: str | None = None
	websocket: bool = False
	tls: bool = False
	verify_tls: bool = True
	token: bool = False
	token_audience: str | None = None
	token_timeout: int | None = None
	client_prefix: str = 'v1'

	@property
	def usages(self) -> list[str]:
		"""Return usages as a list for consistent handling."""
		if isinstance(self.usage, list):
			return self.usage
		if self.usage is None:
			return []
		return [self.usage]


@dataclass
class MonitoredNodeConfig:
	"""
	A remote repeater whose telemetry should be pulled on a schedule and
	published to monitoring systems
	"""
	public_key: str = ''
	password: str = ''


@dataclass
class TaskConfig:
	name: str = ''
	start: int = 0
	end: int = 24
	interval: int = 3600

	def scheduled(self, hour: int) -> bool:
		"""
		Check if this task is scheduled to run at the requested hour
		:param hour:
		:return:
		"""
		return self.start <= hour <= self.end

	def get_recurrence(self) -> str:
		"""
		Get the recurrence of this task as a human-readable string.
		:return:
		"""
		between = ''
		if self.start >= 0 and self.end < 24:
			between = f"between {self.start : 02d} and {self.end : 02d}"

		tick = ''
		if self.interval <= 60:
			tick = 'every tick'
		elif self.interval < 3600:
			tick = 'every %.0f minutes' % (self.interval / 60)
		else:
			tick = 'every %.0f hours' % (self.interval / 3600)

		if between and tick:
			return f"{tick} {between}"
		elif between:
			return between
		else:
			return tick


@dataclass
class CommandTempRuleConfig:
	"""
	#  * message - REQUIRED - the message to render
    #  * temp_lt - Temperature (C) is less than N value
    #  * temp_le - Temperature (C) is less than or equal to N value
    #  * temp_gt - Temperature (C) is greater than N value
    #  * temp_ge - Temperature (C) is greater than or equal to N value
    #  * temp_between - Temperature (C) is >= N1 and <= N2
    #  * humidity_lt - Humidity is less than N value
    #  * humidity_le - Humidity is less than or equal to N value
    #  * humidity_gt - Humidity is greater than N value
    #  * humidity_ge - Humidity is greater than or equal to N value
    #  * humidity_between - Humidity is >= N1 and <= N2
    #  * pres_drop - Pressure is dropping quickly
    #  * pres_rise - Pressure is rising quickly
	"""
	message: str = ''
	temp_lt: int | None = None
	temp_le: int | None = None
	temp_gt: int | None = None
	temp_ge: int | None = None
	temp_between: tuple[int, int] | None = None
	humidity_lt: int | None = None
	humidity_le: int | None = None
	humidity_gt: int | None = None
	humidity_ge: int | None = None
	humidity_between: tuple[int, int] | None = None
	pres_drop: bool | None = None
	pres_rise: bool | None = None

	def temp_matches(self, temperature) -> bool:
		"""
		Check if this rule matches the given temperature

		:param temperature:
		:return:
		"""
		if self.temp_lt is not None:
			return temperature < self.temp_lt
		if self.temp_le is not None:
			return temperature <= self.temp_le
		if self.temp_gt is not None:
			return temperature > self.temp_gt
		if self.temp_ge is not None:
			return temperature >= self.temp_ge
		if self.temp_between is not None:
			return self.temp_between[0] <= temperature <= self.temp_between[1]
		# This rule does not contain any temperature checks, default to allow
		return True

	def humidity_matches(self, humidity) -> bool:
		"""
		Checks if the humidity matches the given value

		:param humidity:
		:return:
		"""
		if self.humidity_lt is not None:
			return humidity is not None and humidity < self.humidity_lt
		if self.humidity_le is not None:
			return humidity is not None and humidity <= self.humidity_le
		if self.humidity_gt is not None:
			return humidity is not None and humidity > self.humidity_gt
		if self.humidity_ge is not None:
			return humidity is not None and humidity >= self.humidity_ge
		if self.humidity_between is not None:
			return humidity is not None and self.humidity_between[0] <= humidity <= self.humidity_between[1]
		# This rule does not contain any humidity checks, default to allow
		return True

	def pressure_matches(self, pressure_change) -> bool:
		if self.pres_drop is not None:
			return pressure_change == -1
		if self.pres_rise is not None:
			return pressure_change == 1
		return True


class CommandTempConfig:
	rules: list[CommandTempRuleConfig]

	def __init__(self, options):
		self.rules = []
		raw_rules = options.get('rules', None)
		if raw_rules is not None:
			for rule in raw_rules:
				self.rules.append(CommandTempRuleConfig(**rule))


class CommandsConfig:
	temp: CommandTempConfig

	def __init__(self, options):
		self.temp = CommandTempConfig(options.get('temp', {}))


@dataclass
class Config:
	display: DisplayConfig
	radio: RadioConfig
	sensors: list[SensorConfig]
	location: LocationConfig
	resolver: ResolverConfig
	weather: WeatherConfig
	general: GeneralConfig
	home_assistant: HomeAssistantConfig
	zabbix: ZabbixConfig
	auth_radios: list[str]
	mqtt: list[MqttConfig]
	commands: CommandsConfig
	tasks: list[TaskConfig]
	monitored_nodes: list[MonitoredNodeConfig]

	@classmethod
	def load(cls, config_path: Path):
		if not config_path.exists():
			raise FileNotFoundError(f"Configuration file not found at {config_path}")

		with open(config_path, 'r') as f:
			raw_data = yaml.safe_load(f)

		sensors = []
		if 'sensors' in raw_data and isinstance(raw_data['sensors'], list):
			for sensor in raw_data['sensors']:
				sensors.append(SensorConfig(**sensor))

		mqtts = []
		if 'mqtt' in raw_data and isinstance(raw_data['mqtt'], list):
			for mqtt in raw_data['mqtt']:
				if mqtt.get('provider', False):
					# Allow a provider alias to be provided to allow the user to not have to enter full details
					provider = mqtt.get('provider')
					if provider == 'meshmapper':
						params = {
							'host': 'mqtt.meshmapper.net',
							'port': 443,
							'usage': ['packets', 'status'],
							'websocket': True,
							'tls': True,
							'verify_tls': True,
							'token': True,
							'token_audience': 'mqtt.meshmapper.net'
						}
					elif provider == 'meshsonar':
						params = {
							'host': 'mqtt.meshsonar.com',
							'port': 443,
							'usage': ['packets', 'status'],
							'websocket': True,
							'tls': True,
							'verify_tls': True,
							'token': True,
							'token_audience': 'mqtt.meshsonar.com'
						}
					elif provider == 'okimesh':
						params = {
							'host': 'mqtt1.okimesh.org',
							'port': 1883,
							'usage': ['packets', 'status'],
						}
					else:
						params = None

					if params is not None:
						mqtts.append(MqttConfig(**params))
					else:
						mqtts.append(MqttConfig(**mqtt))
				else:
					mqtts.append(MqttConfig(**mqtt))

		tasks = []
		if 'tasks' in raw_data and isinstance(raw_data['tasks'], list):
			for task in raw_data['tasks']:
				tasks.append(TaskConfig(**task))

		location = LocationConfig(**raw_data.get('location', {}))
		general = GeneralConfig(**raw_data.get('general', {}))

		if location.label and not general.label:
			# Label has been migrated from location to general,
			# support pulling from the legacy config option
			general.label = location.label

		monitored_nodes = []
		if 'monitored_nodes' in raw_data and isinstance(raw_data['monitored_nodes'], list):
			for repeater in raw_data['monitored_nodes']:
				monitored_nodes.append(MonitoredNodeConfig(**repeater))

		return cls(
			display=DisplayConfig(**raw_data.get('display', {})),
			radio=RadioConfig(**raw_data.get('radio', {})),
			sensors=sensors,
			location=location,
			resolver=ResolverConfig(**raw_data.get('resolver', {})),
			weather=WeatherConfig(**raw_data.get('weather', {})),
			general=general,
			home_assistant=HomeAssistantConfig(**raw_data.get('home_assistant', {})),
			zabbix=ZabbixConfig(**raw_data.get('zabbix', {})),
			auth_radios=raw_data.get('auth_radios', []),
			mqtt=mqtts,
			commands=CommandsConfig(raw_data.get('commands', {})),
			tasks=tasks,
			monitored_nodes=monitored_nodes
		)


# Singleton instance for easy importing
# This ensures the file is only read once per process
config = Config.load(Path(__file__).parent.parent.parent.parent / 'config.yaml')
