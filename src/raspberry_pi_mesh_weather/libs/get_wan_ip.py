import importlib.metadata
import urllib.request
import ipaddress
import urllib.error

WAN_IP_SOURCES = (
	"https://wan.eval.bz",           # Simple what-is-my-ip service based off a single nginx script, no logging
	"https://api.ipify.org",         # ipify plain-text endpoint
	"https://checkip.amazonaws.com", # AWS checkip
	"https://ifconfig.me/ip",        # ifconfig.me IP-only endpoint
)


def get_wan_ip() -> str | None:
	headers = {
		'User-Agent': f"MeshWeather+/{importlib.metadata.version('raspberry-pi-mesh-weather')}"
	}
	for url in WAN_IP_SOURCES:
		req = urllib.request.Request(url, headers=headers)
		try:
			with urllib.request.urlopen(req, timeout=3) as resp:
				candidate = resp.read().decode("utf-8", errors="replace").strip()
			# Reject HTML error pages, captive portals, or partial payloads
			ip = ipaddress.ip_address(candidate)
			return str(ip)
		except (urllib.error.URLError, TimeoutError, ValueError, OSError):
			continue
	return None
