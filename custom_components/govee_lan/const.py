DOMAIN = "govee_lan"
CONF_DEVICES = "devices"
CONF_DEVICE_IP = "ip"
CONF_DEVICE_MODEL = "model"
CONF_DEVICE_NAME = "name"
CONF_DEVICE_ID = "device_id"

GOVEE_CMD_PORT = 4003
GOVEE_SCAN_PORT = 4001
GOVEE_SCAN_RESP_PORT = 4002
GOVEE_MULTICAST_ADDR = "239.255.255.250"

DEFAULT_POLL_INTERVAL = 10
MIN_COLOR_TEMP_KELVIN = 2000
MAX_COLOR_TEMP_KELVIN = 9000

# devStatus polling is single unicast UDP across subnets (no retransmit in UDP).
# Send each poll a few times with a short per-try timeout so one lost datagram
# doesn't count as a failure. Total worst case = ATTEMPTS * PER_TRY_TIMEOUT.
POLL_ATTEMPTS = 3
POLL_TRY_TIMEOUT = 1.0
