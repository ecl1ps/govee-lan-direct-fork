# Govee Direct IP Control for Home Assistant

A custom Home Assistant integration that controls Govee lights via **direct unicast UDP** — no cloud, no multicast, no external dependencies.

## Why?

Existing Govee integrations rely on either:
- **Cloud APIs** — adds latency, requires internet, rate-limited to 10K requests/day
- **Multicast discovery** — breaks across VLANs, requires host networking or complex multicast relay setups

This integration sends commands directly to each device's IP address over UDP, making it work reliably across VLANs with standard routed networks.

## Features

- **On/Off**, **Brightness**, **RGB Color**, **Color Temperature** (2000K–9000K)
- Fully async (`asyncio.DatagramProtocol`) — no threads, no blocking
- Zero external dependencies — pure Python sockets
- Works across VLANs/subnets with standard IP routing
- Optimistic state updates with post-command cooldown
- Tested on Home Assistant 2026.5+

## Supported Devices

Any Govee light with **LAN Control** support, including:
- H6076 (Floor Lamp)
- H706A (String Lights)
- H610A, H619A, H6072, H61A2, and more

## Prerequisites

1. Enable **LAN Control** on each device in the Govee Home app:
   > Device → Settings (gear icon) → LAN Control → Toggle ON

2. Ensure UDP traffic can flow between Home Assistant and your Govee devices (ports 4002 and 4003).

## Installation

1. Copy `custom_components/govee_lan` to your Home Assistant `config/custom_components/` directory.
2. Restart Home Assistant.
3. Go to **Settings → Devices & Services → Add Integration → Govee Direct IP Control**.
4. Enter the IP address of your Govee device.
5. Repeat for each device.

### HACS (Manual Repository)

1. In HACS, go to **Integrations → Three dots menu → Custom repositories**.
2. Add this repository URL with category **Integration**.
3. Install and restart Home Assistant.

## How It Works

Govee devices with LAN Control enabled listen on **UDP port 4003** for JSON commands and send all responses to **UDP port 4002** on the sender's IP. This integration:

1. Binds a shared async UDP listener on port 4002
2. Sends commands (turn, brightness, colorwc) directly to each device's IP on port 4003
3. Polls device status via `devStatus` command every 10 seconds
4. Uses a 3-second post-command cooldown to prevent polls from reverting optimistic UI state

## Protocol Reference

All messages use the format `{"msg": {"cmd": "<command>", "data": {<payload>}}}` sent as UDP datagrams.

| Command | Port | Data | Response |
|---------|------|------|----------|
| `scan` | 4001 | `{"account_topic": "reserve"}` | Device info on port 4002 |
| `devStatus` | 4003 | `{}` | `{onOff, brightness, color, colorTemInKelvin}` on port 4002 |
| `turn` | 4003 | `{"value": 1}` or `{"value": 0}` | None |
| `brightness` | 4003 | `{"value": 0-100}` | None |
| `colorwc` | 4003 | `{"color": {"r":N,"g":N,"b":N}, "colorTemInKelvin": N}` | None |

For `colorwc`, set `colorTemInKelvin: 0` for RGB mode, or `color: {r:0, g:0, b:0}` for color temperature mode.

## License

MIT
