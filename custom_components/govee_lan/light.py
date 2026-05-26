"""Govee LAN Control light platform - direct unicast UDP."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import time
from typing import Any

from homeassistant import core
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    CONF_DEVICE_IP,
    CONF_DEVICE_ID,
    CONF_DEVICE_MODEL,
    CONF_DEVICE_NAME,
    GOVEE_CMD_PORT,
    DEFAULT_POLL_INTERVAL,
    MIN_COLOR_TEMP_KELVIN,
    MAX_COLOR_TEMP_KELVIN,
)

_LOGGER = logging.getLogger(__name__)


class GoveeUdpClient:
    """Handles UDP communication with a single Govee device."""

    def __init__(self, ip: str, port: int = GOVEE_CMD_PORT):
        self._ip = ip
        self._port = port
        self._sock: socket.socket | None = None

    @property
    def ip(self) -> str:
        return self._ip

    @ip.setter
    def ip(self, value: str) -> None:
        self._ip = value

    def _ensure_socket(self) -> socket.socket:
        if self._sock is None:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.settimeout(2)
        return self._sock

    def send_command(self, cmd: str, data: dict) -> dict | None:
        msg = json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()
        sock = self._ensure_socket()
        try:
            sock.sendto(msg, (self._ip, self._port))
            resp_data, _ = sock.recvfrom(4096)
            return json.loads(resp_data.decode())
        except (socket.timeout, OSError, json.JSONDecodeError) as exc:
            _LOGGER.debug("UDP error for %s: %s", self._ip, exc)
            return None

    def send_command_no_response(self, cmd: str, data: dict) -> None:
        msg = json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()
        sock = self._ensure_socket()
        try:
            sock.sendto(msg, (self._ip, self._port))
        except OSError as exc:
            _LOGGER.debug("UDP send error for %s: %s", self._ip, exc)

    def close(self) -> None:
        if self._sock:
            self._sock.close()
            self._sock = None


async def async_setup_entry(
    hass: core.HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    ip = entry.data[CONF_DEVICE_IP]
    device_id = entry.data[CONF_DEVICE_ID]
    model = entry.data[CONF_DEVICE_MODEL]
    name = entry.data.get(CONF_DEVICE_NAME, f"Govee {model}")

    client = GoveeUdpClient(ip)
    entity = GoveeLanLight(client, device_id, model, name, entry.entry_id)

    hass.data[DOMAIN][entry.entry_id]["client"] = client
    entry.async_on_unload(client.close)

    async_add_entities([entity])


class GoveeLanLight(LightEntity):
    _attr_has_entity_name = False
    _attr_min_color_temp_kelvin = MIN_COLOR_TEMP_KELVIN
    _attr_max_color_temp_kelvin = MAX_COLOR_TEMP_KELVIN
    _attr_supported_color_modes = {
        ColorMode.COLOR_TEMP,
        ColorMode.RGB,
    }

    def __init__(
        self,
        client: GoveeUdpClient,
        device_id: str,
        model: str,
        name: str,
        entry_id: str,
    ) -> None:
        self._client = client
        self._device_id = device_id
        self._model = model
        self._entry_id = entry_id
        self._last_poll: float = 0
        self._consecutive_timeouts = 0

        ident = device_id.replace(":", "")
        self._attr_unique_id = f"govee_lan_{model}_{ident}"
        self._attr_name = name
        self._attr_is_on = False
        self._attr_brightness = 255
        self._attr_rgb_color = (255, 255, 255)
        self._attr_color_temp_kelvin = 4000
        self._attr_color_mode = ColorMode.RGB
        self._attr_available = True

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=self._attr_name,
            manufacturer="Govee",
            model=self._model,
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        loop = asyncio.get_event_loop()

        if ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            await loop.run_in_executor(
                None,
                self._client.send_command_no_response,
                "colorwc",
                {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0},
            )
            self._attr_rgb_color = (r, g, b)
            self._attr_color_mode = ColorMode.RGB

        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            kelvin = max(
                min(kwargs[ATTR_COLOR_TEMP_KELVIN], MAX_COLOR_TEMP_KELVIN),
                MIN_COLOR_TEMP_KELVIN,
            )
            await loop.run_in_executor(
                None,
                self._client.send_command_no_response,
                "colorwc",
                {"color": {"r": 0, "g": 0, "b": 0}, "colorTemInKelvin": kelvin},
            )
            self._attr_color_temp_kelvin = kelvin
            self._attr_color_mode = ColorMode.COLOR_TEMP

        if ATTR_BRIGHTNESS in kwargs:
            brightness_pct = max(min(int(kwargs[ATTR_BRIGHTNESS] * 100 / 255), 100), 1)
            await loop.run_in_executor(
                None,
                self._client.send_command_no_response,
                "brightness",
                {"value": brightness_pct},
            )
            self._attr_brightness = kwargs[ATTR_BRIGHTNESS]

        no_feature_kwargs = not any(
            k in kwargs for k in (ATTR_RGB_COLOR, ATTR_COLOR_TEMP_KELVIN, ATTR_BRIGHTNESS)
        )
        if no_feature_kwargs:
            await loop.run_in_executor(
                None,
                self._client.send_command_no_response,
                "turn",
                {"value": 1},
            )

        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(
            None,
            self._client.send_command_no_response,
            "turn",
            {"value": 0},
        )
        self._attr_is_on = False
        self.async_write_ha_state()

    async def async_update(self) -> None:
        now = time.monotonic()
        if self._last_poll and (now - self._last_poll) < DEFAULT_POLL_INTERVAL:
            return
        self._last_poll = now

        loop = asyncio.get_event_loop()
        resp = await loop.run_in_executor(
            None,
            self._client.send_command,
            "devStatus",
            {},
        )

        if resp is None:
            self._consecutive_timeouts += 1
            if self._consecutive_timeouts > 3:
                self._attr_available = False
            return

        self._consecutive_timeouts = 0
        self._attr_available = True

        data = resp.get("msg", {}).get("data", {})
        if not data:
            return

        on_off = data.get("onOff")
        if on_off is None:
            self._attr_is_on = False
        elif isinstance(on_off, bool):
            self._attr_is_on = on_off
        else:
            self._attr_is_on = int(on_off) == 1

        brightness_pct = data.get("brightness", 100)
        self._attr_brightness = max(min(int(255 * brightness_pct / 100), 255), 0)

        color = data.get("color", {})
        color_temp = data.get("colorTemInKelvin", 0)

        if color_temp and color_temp > 0:
            self._attr_color_temp_kelvin = color_temp
            self._attr_color_mode = ColorMode.COLOR_TEMP
        elif color:
            self._attr_rgb_color = (
                color.get("r", 255),
                color.get("g", 255),
                color.get("b", 255),
            )
            self._attr_color_mode = ColorMode.RGB
