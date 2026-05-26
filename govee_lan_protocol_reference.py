"""
Govee LAN UDP Protocol Reference for H706A String Lights
=========================================================
Complete byte-level protocol details extracted from:
- wez/govee2mqtt source code (Rust)
- egold555/Govee-Reverse-Engineering issue #11
- AlgoClaw/Govee decoded explanation
- Govee undocumented API

This file serves as both documentation and working Python implementation.
"""

import base64
import json
import socket
import struct
from typing import List, Optional

# =============================================================================
# UDP NETWORK CONSTANTS
# =============================================================================
MULTICAST_GROUP = "239.255.255.250"
SCAN_PORT = 4001       # Send discovery/scan packets here
LISTEN_PORT = 4002     # Bind here to receive responses
CMD_PORT = 4003        # Send commands (turn/brightness/color/ptReal) here

# =============================================================================
# COMMAND TYPES (all known LAN API commands)
# =============================================================================
# The LAN API uses JSON over UDP. All commands are wrapped in:
# {"msg": {"cmd": "<command>", "data": {<payload>}}}

# 1. scan       - Device discovery
# 2. devStatus  - Query device state
# 3. turn       - Power on/off
# 4. brightness - Set brightness (0-100)
# 5. colorwc    - Set color RGB + color temperature
# 6. ptReal     - Pass-through BLE command (scenes, segments, effects, DIY)
#
# That's it. There are NO other documented LAN commands.
# Everything advanced goes through ptReal with base64-encoded BLE packets.


# =============================================================================
# JSON COMMAND FORMATS
# =============================================================================

def make_scan_command(account_topic: str = "reserve") -> dict:
    """Device discovery. Send to MULTICAST_GROUP:SCAN_PORT or unicast to device IP:SCAN_PORT."""
    return {"msg": {"cmd": "scan", "data": {"account_topic": account_topic}}}

def make_devstatus_command() -> dict:
    """Query device status. Response includes onOff, brightness, color, colorTemInKelvin."""
    return {"msg": {"cmd": "devStatus", "data": {}}}

def make_turn_command(on: bool) -> dict:
    """Turn device on (1) or off (0)."""
    return {"msg": {"cmd": "turn", "data": {"value": 1 if on else 0}}}

def make_brightness_command(brightness: int) -> dict:
    """Set brightness 0-100."""
    return {"msg": {"cmd": "brightness", "data": {"value": brightness}}}

def make_color_command(r: int, g: int, b: int, color_temp_kelvin: int = 0) -> dict:
    """Set color. If color_temp_kelvin > 0, r/g/b should be 0,0,0."""
    return {"msg": {"cmd": "colorwc", "data": {
        "color": {"r": r, "g": g, "b": b},
        "colorTemInKelvin": color_temp_kelvin
    }}}

def make_ptreal_command(base64_commands: List[str]) -> dict:
    """Pass-through BLE command. Each element is a base64-encoded 20-byte BLE packet."""
    return {"msg": {"cmd": "ptReal", "data": {"command": base64_commands}}}


# =============================================================================
# RESPONSE FORMAT
# =============================================================================
# Scan response:
# {"msg": {"cmd": "scan", "data": {
#     "ip": "x.x.x.x",
#     "device": "AA:BB:CC:DD:EE:FF:GG:HH",
#     "sku": "H706A",
#     "bleVersionHard": "...",
#     "bleVersionSoft": "...",
#     "wifiVersionHard": "...",
#     "wifiVersionSoft": "..."
# }}}
#
# DevStatus response:
# {"msg": {"cmd": "devStatus", "data": {
#     "onOff": 1,           # 1=on, 0=off
#     "brightness": 100,    # 0-100
#     "color": {"r": 255, "g": 0, "b": 0},
#     "colorTemInKelvin": 0
# }}}


# =============================================================================
# BLE PACKET FORMAT & CHECKSUM ALGORITHM
# =============================================================================

def calculate_checksum(data: bytes) -> int:
    """
    XOR checksum over all bytes in the packet.
    This is the ONLY checksum algorithm used.
    """
    checksum = 0
    for b in data:
        checksum ^= b
    return checksum & 0xFF


def finish_packet(data: list) -> bytes:
    """
    Pad a BLE packet to 19 bytes and append XOR checksum (total = 20 bytes).

    Every BLE packet is exactly 20 bytes:
    - bytes[0:19] = command data (zero-padded if shorter)
    - byte[19]    = XOR of bytes[0:19]
    """
    # Pad to 19 bytes with zeros
    while len(data) < 19:
        data.append(0x00)
    data = data[:19]  # Truncate if somehow longer
    checksum = calculate_checksum(bytes(data))
    data.append(checksum)
    return bytes(data)


# =============================================================================
# SCENE PACKET CONSTRUCTION (ptReal)
# =============================================================================
# A scene activation requires multiple 20-byte BLE packets sent via ptReal.
# The packets are constructed from:
#   1. scence_param (base64-encoded effect parameters from Govee API)
#   2. scene_code (u16 identifier for the scene)
#
# The scence_param and scene_code come from the undocumented Govee API:
#   GET https://app2.govee.com/appsku/v1/light-effect-libraries?sku=H706A
#   Header: AppVersion: 5.9.20  (or any number; without it you get an error)
#
# Response structure:
# {
#   "data": {
#     "categories": [
#       {
#         "categoryId": 1,
#         "categoryName": "Dynamic Scenes",
#         "scenes": [
#           {
#             "sceneId": 130,
#             "sceneName": "Forest",
#             "sceneCode": 212,        # <-- NOT the code used for BLE
#             "lightEffects": [
#               {
#                 "scenceParamId": 1684,
#                 "scenceName": "Forest",
#                 "scenceParam": "AyYAAQA...",   # <-- base64 effect data
#                 "sceneCode": 212,               # <-- THIS is the u16 scene_code
#                 "cmdVersion": null,
#                 "sceneType": 2,
#                 "diyEffectCode": [],
#                 "diyEffectStr": "",
#                 "specialEffect": []
#               }
#             ]
#           }
#         ]
#       }
#     ],
#     "supportSpeed": 0
#   }
# }


def encode_scene_command(scene_code: int, scence_param_b64: str) -> List[str]:
    """
    Encode a scene activation command into base64 BLE packets for ptReal.

    This is the exact algorithm from wez/govee2mqtt src/ble.rs SetSceneCode::encode().

    Args:
        scene_code: u16 scene code from the lightEffects[].sceneCode field
        scence_param_b64: base64-encoded scenceParam string from the API

    Returns:
        List of base64-encoded 20-byte packets to send via ptReal command
    """
    # Step 1: Decode the scenceParam from base64
    param_bytes = base64.b64decode(scence_param_b64)

    # Step 2: Build the multi-line packet with 0xa3 framing
    # First line header: [0xa3, 0x00, 0x01, <line_count_placeholder>, 0x02]
    data = [0xa3, 0x00, 0x01, 0x00, 0x02]  # data[3] = line count, patched later
    num_lines = 0
    last_line_marker = 1  # Index of the line number byte in last 0xa3 line

    for b in param_bytes:
        # Every 19 bytes, start a new 0xa3 line
        if len(data) % 19 == 0:
            num_lines += 1
            data.append(0xa3)
            last_line_marker = len(data) - 1 + 1  # Position of the next byte
            # Actually, the marker is the index where we just pushed 0xa3
            # then the next byte is the line number
            last_line_marker = len(data)
            data.append(num_lines)
        data.append(b)

    # The last line uses 0xff as the indicator, rather than its line number
    data[last_line_marker] = 0xff
    # Back-patch the number of lines into the packet header
    data[3] = num_lines + 1

    # Step 3: Apply padding and checksums to each 19-byte chunk
    padded = bytearray()
    for i in range(0, len(data), 19):
        chunk = list(data[i:i+19])
        padded.extend(finish_packet(chunk))

    # Step 4: Append the scene code as the final packet
    # Scene prefix is ALWAYS "33 05 04" for predefined scenes
    # Scene code is little-endian u16
    lo = scene_code & 0xFF
    hi = (scene_code >> 8) & 0xFF
    padded.extend(finish_packet([0x33, 0x05, 0x04, lo, hi]))

    # Step 5: Split into 20-byte chunks and base64-encode each
    result = []
    for i in range(0, len(padded), 20):
        chunk = padded[i:i+20]
        result.append(base64.b64encode(bytes(chunk)).decode('ascii'))

    return result


# =============================================================================
# CONCRETE EXAMPLE: Forest scene (from govee2mqtt test suite)
# =============================================================================

FOREST_SCENE_CODE = 212  # 0x00D4
FOREST_SCENCE_PARAM = "AyYAAQAKAgH/GQG0CgoCyBQF//8AAP//////AP//lP8AFAGWAAAAACMAAg8FAgH/FAH7AAAB+goEBP8AtP8AR///4/8AAAAAAAAAABoAAAABAgH/BQHIFBQC7hQBAP8AAAAAAAAAAA=="

# Expected output (from govee2mqtt k9 snapshot test):
# a3 00 01 07 02 03 26 00 01 00 0a 02 01 ff 19 01 b4 0a 0a d9
# a3 01 02 c8 14 05 ff ff 00 00 ff ff ff ff ff 00 ff ff 94 12
# a3 02 ff 00 14 01 96 00 00 00 00 23 00 02 0f 05 02 01 ff 0a
# a3 03 14 01 fb 00 00 01 fa 0a 04 04 ff 00 b4 ff 00 47 ff b3
# a3 04 ff e3 ff 00 00 00 00 00 00 00 00 1a 00 00 00 01 02 5d
# a3 05 01 ff 05 01 c8 14 14 02 ee 14 01 00 ff 00 00 00 00 92
# a3 ff 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 5c
# 33 05 04 d4 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 e6
#
# Note: 0xd4 = 212 (lo byte), 0x00 = 0 (hi byte) for scene_code 212
# Final byte of each line is XOR checksum


# =============================================================================
# PER-SKU QUIRKS (from AlgoClaw/Govee model_specific_parameters.json)
# =============================================================================
# Different SKUs have different packet framing. The "Generic:Light" codec in
# govee2mqtt uses the algorithm above. Some SKUs need modifications:
#
# Standard (most SKUs):
#   - hex_multi_prefix: 0xa3
#   - First data line: [0xa3, 0x00, 0x01, <num_lines>, 0x02, <params...>]
#   - Last data line marker: 0xff
#   - Scene code line: [0x33, 0x05, 0x04, <lo>, <hi>]
#
# Per-SKU type_entry modifications:
#   type_entry 0 (e.g., H6052):
#     - hex_prefix_remove: "0111" (remove this prefix from params before encoding)
#     - hex_prefix_add: "07" (add this instead)
#     - No on_command needed
#   type_entry 1 (e.g., H6065, most lights):
#     - hex_prefix_remove: "1200000000" (remove 5-byte prefix from params)
#     - hex_prefix_add: "04" (add this instead)
#     - normal_command_suffix: varies per scene (appended to scene code line)
#
# For H706A: Use the "Generic:Light" codec (standard framing, no quirks).
# The govee2mqtt code uses "Generic:Light" as the default for all light SKUs
# that don't have a specific codec registered.


# =============================================================================
# SEGMENT CONTROL
# =============================================================================
# Individual LED/segment control is done through ptReal with specific BLE packets.
# The Govee protocol supports segments but the exact packet format depends on the
# device. For string lights like H706A:
#
# Segment colors are encoded in the scenceParam data itself. The params contain:
#   - gradientColors: colors for each segment
#   - segmentSizes: how many LEDs per segment
#
# From AlgoClaw's research, gradient segments work as follows:
#   1 color  -> [14] (all 14 segments same color)
#   2 colors -> [7, 7]
#   3 colors -> [5, 4, 5]
#   4 colors -> [4, 3, 3, 4]
#   5 colors -> [3, 3, 3, 3, 2]
#   6 colors -> [3, 2, 2, 2, 2, 3]
#   7 colors -> [2, 2, 2, 2, 2, 2, 2]
#
# Direct per-LED control is NOT available through the standard LAN API.
# The closest you can get is gradient/segment control through DIY effects
# encoded in ptReal packets.
#
# To control segments, you would need to:
# 1. Construct DIY effect params with desired segment colors
# 2. Encode as BLE packets using the same 0xa3 framing
# 3. Send via ptReal
# The DIY effect prefix is different from scene prefix (not 0x33 0x05 0x04).
# The exact DIY prefix is not fully documented but can be captured via BLE sniffing.


# =============================================================================
# HOW TO GET AVAILABLE SCENES FOR H706A
# =============================================================================

def get_scenes_for_device(sku: str = "H706A") -> dict:
    """
    Fetch available scenes from Govee's undocumented (but public, no auth) API.

    GET https://app2.govee.com/appsku/v1/light-effect-libraries?sku={sku}
    Header: AppVersion: 5.9.20

    Returns the full JSON response with categories -> scenes -> lightEffects.
    Each lightEffect has scenceParam (base64) and sceneCode (u16) needed
    for encode_scene_command().
    """
    import urllib.request
    req = urllib.request.Request(
        f"https://app2.govee.com/appsku/v1/light-effect-libraries?sku={sku}",
        headers={"AppVersion": "5.9.20"}
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read())


# =============================================================================
# SENDING COMMANDS
# =============================================================================

def send_command(device_ip: str, command: dict) -> None:
    """Send a JSON command to a Govee device via UDP."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    data = json.dumps(command).encode('utf-8')
    sock.sendto(data, (device_ip, CMD_PORT))
    sock.close()


def send_scene(device_ip: str, scene_code: int, scence_param_b64: str) -> None:
    """Activate a scene on a device."""
    packets = encode_scene_command(scene_code, scence_param_b64)
    cmd = make_ptreal_command(packets)
    send_command(device_ip, cmd)


def discover_devices(timeout: float = 5.0) -> list:
    """Discover Govee devices on the network."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", LISTEN_PORT))
    sock.settimeout(timeout)

    # Send scan
    scan_cmd = json.dumps(make_scan_command()).encode('utf-8')
    sock.sendto(scan_cmd, (MULTICAST_GROUP, SCAN_PORT))

    devices = []
    try:
        while True:
            data, addr = sock.recvfrom(4096)
            try:
                msg = json.loads(data)
                if msg.get("msg", {}).get("cmd") == "scan":
                    devices.append(msg["msg"]["data"])
            except json.JSONDecodeError:
                pass
    except socket.timeout:
        pass

    sock.close()
    return devices


# =============================================================================
# COMPLETE WORKED EXAMPLE
# =============================================================================

def verify_forest_encoding():
    """
    Verify our encoding matches the expected output from govee2mqtt test suite.
    This validates the entire algorithm.
    """
    packets = encode_scene_command(FOREST_SCENE_CODE, FOREST_SCENCE_PARAM)

    expected_hex = [
        "a3 00 01 07 02 03 26 00 01 00 0a 02 01 ff 19 01 b4 0a 0a d9",
        "a3 01 02 c8 14 05 ff ff 00 00 ff ff ff ff ff 00 ff ff 94 12",
        "a3 02 ff 00 14 01 96 00 00 00 00 23 00 02 0f 05 02 01 ff 0a",
        "a3 03 14 01 fb 00 00 01 fa 0a 04 04 ff 00 b4 ff 00 47 ff b3",
        "a3 04 ff e3 ff 00 00 00 00 00 00 00 00 1a 00 00 00 01 02 5d",
        "a3 05 01 ff 05 01 c8 14 14 02 ee 14 01 00 ff 00 00 00 00 92",
        "a3 ff 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 5c",
        "33 05 04 d4 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00 e6",
    ]

    print("Verifying Forest scene encoding...")
    print(f"Scene code: {FOREST_SCENE_CODE} (0x{FOREST_SCENE_CODE:04x})")
    print(f"Number of packets: {len(packets)}")
    print()

    all_match = True
    for i, (pkt_b64, expected) in enumerate(zip(packets, expected_hex)):
        pkt_bytes = base64.b64decode(pkt_b64)
        actual = " ".join(f"{b:02x}" for b in pkt_bytes)
        match = actual == expected
        status = "OK" if match else "MISMATCH"
        print(f"  Packet {i}: {actual}  [{status}]")
        if not match:
            print(f"  Expected: {expected}")
            all_match = False

    print()
    print(f"Result: {'ALL PACKETS MATCH' if all_match else 'MISMATCHES FOUND'}")

    # Show the ptReal JSON command that would be sent
    print()
    print("ptReal command JSON:")
    print(json.dumps(make_ptreal_command(packets), indent=2))

    return all_match


if __name__ == "__main__":
    verify_forest_encoding()
