"""Govee LAN Control light platform - direct unicast UDP."""
from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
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
    GOVEE_SCAN_RESP_PORT,
    DEFAULT_POLL_INTERVAL,
    MIN_COLOR_TEMP_KELVIN,
    MAX_COLOR_TEMP_KELVIN,
)

_LOGGER = logging.getLogger(__name__)


class GoveeUdpListener:
    """Shared UDP listener on port 4002 for all Govee device responses."""

    _instance: GoveeUdpListener | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("0.0.0.0", GOVEE_SCAN_RESP_PORT))
        self._sock.settimeout(0.5)
        self._pending: dict[str, asyncio.Future] = {}
        self._running = False
        self._thread: threading.Thread | None = None
        self._send_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    @classmethod
    def get_instance(cls) -> GoveeUdpListener:
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
        self._sock.close()
        self._send_sock.close()

    def _listen_loop(self) -> None:
        while self._running:
            try:
                data, addr = self._sock.recvfrom(4096)
                ip = addr[0]
                future = self._pending.get(ip)
                if future and not future.done():
                    try:
                        resp = json.loads(data.decode())
                        future.get_loop().call_soon_threadsafe(future.set_result, resp)
                    except (json.JSONDecodeError, RuntimeError):
                        pass
            except socket.timeout:
                continue
            except OSError:
                if self._running:
                    _LOGGER.debug("Listener socket error, will retry")
                    time.sleep(0.5)

    def send_command(self, ip: str, cmd: str, data: dict) -> None:
        msg = json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()
        try:
            self._send_sock.sendto(msg, (ip, GOVEE_CMD_PORT))
        except OSError as exc:
            _LOGGER.debug("UDP send error for %s: %s", ip, exc)

    async def send_and_receive(self, ip: str, cmd: str, data: dict) -> dict | None:
        loop = asyncio.get_event_loop()
        future: asyncio.Future[dict] = loop.create_future()
        self._pending[ip] = future
        try:
            await loop.run_in_executor(None, self.send_command, ip, cmd, data)
            return await asyncio.wait_for(future, timeout=3)
        except asyncio.TimeoutError:
            _LOGGER.debug("Timeout waiting for %s response from %s", cmd, ip)
            return None
        finally:
            self._pending.pop(ip, None)


async def async_setup_entry(
    hass: core.HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    ip = entry.data[CONF_DEVICE_IP]
    device_id = entry.data[CONF_DEVICE_ID]
    model = entry.data[CONF_DEVICE_MODEL]
    name = entry.data.get(CONF_DEVICE_NAME, f"Govee {model}")

    listener = GoveeUdpListener.get_instance()
    listener.start()

    entity = GoveeLanLight(listener, ip, device_id, model, name, entry.entry_id)

    hass.data[DOMAIN][entry.entry_id]["listener"] = listener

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
        listener: GoveeUdpListener,
        ip: str,
        device_id: str,
        model: str,
        name: str,
        entry_id: str,
    ) -> None:
        self._listener = listener
        self._ip = ip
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
        if ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            self._listener.send_command(
                self._ip, "colorwc",
                {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0},
            )
            self._attr_rgb_color = (r, g, b)
            self._attr_color_mode = ColorMode.RGB

        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            kelvin = max(
                min(kwargs[ATTR_COLOR_TEMP_KELVIN], MAX_COLOR_TEMP_KELVIN),
                MIN_COLOR_TEMP_KELVIN,
            )
            self._listener.send_command(
                self._ip, "colorwc",
                {"color": {"r": 0, "g": 0, "b": 0}, "colorTemInKelvin": kelvin},
            )
            self._attr_color_temp_kelvin = kelvin
            self._attr_color_mode = ColorMode.COLOR_TEMP

        if ATTR_BRIGHTNESS in kwargs:
            brightness_pct = max(min(int(kwargs[ATTR_BRIGHTNESS] * 100 / 255), 100), 1)
            self._listener.send_command(
                self._ip, "brightness", {"value": brightness_pct},
            )
            self._attr_brightness = kwargs[ATTR_BRIGHTNESS]

        no_feature_kwargs = not any(
            k in kwargs for k in (ATTR_RGB_COLOR, ATTR_COLOR_TEMP_KELVIN, ATTR_BRIGHTNESS)
        )
        if no_feature_kwargs:
            self._listener.send_command(self._ip, "turn", {"value": 1})

        self._attr_is_on = True
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._listener.send_command(self._ip, "turn", {"value": 0})
        self._attr_is_on = False
        self.async_write_ha_state()

    async def async_update(self) -> None:
        now = time.monotonic()
        if self._last_poll and (now - self._last_poll) < DEFAULT_POLL_INTERVAL:
            return
        self._last_poll = now

        resp = await self._listener.send_and_receive(
            self._ip, "devStatus", {},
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
