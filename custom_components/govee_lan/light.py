"""Govee LAN Control light platform - direct unicast UDP."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from homeassistant import core
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    ColorMode,
    LightEntity,
    LightEntityFeature,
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
from .scenes import encode_scene, load_scene_catalog

_LOGGER = logging.getLogger(__name__)

_SCENE_CATALOG: dict[str, list[dict]] | None = None


async def _get_scenes_for_model(hass: core.HomeAssistant, model: str) -> list[dict]:
    global _SCENE_CATALOG
    if _SCENE_CATALOG is None:
        _SCENE_CATALOG = await hass.async_add_executor_job(load_scene_catalog)
    return _SCENE_CATALOG.get(model, [])


class GoveeProtocol(asyncio.DatagramProtocol):
    """Async UDP protocol for Govee device communication."""

    def __init__(self) -> None:
        self._transport: asyncio.DatagramTransport | None = None
        self._pending: dict[str, asyncio.Future] = {}

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self._transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        ip = addr[0]
        future = self._pending.get(ip)
        if future and not future.done():
            try:
                future.set_result(json.loads(data.decode()))
            except (json.JSONDecodeError, asyncio.InvalidStateError):
                pass

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("UDP error: %s", exc)

    def send_command(self, ip: str, cmd: str, data: dict) -> None:
        if self._transport is None:
            return
        msg = json.dumps({"msg": {"cmd": cmd, "data": data}}).encode()
        self._transport.sendto(msg, (ip, GOVEE_CMD_PORT))

    def send_raw(self, ip: str, msg: dict) -> None:
        if self._transport is None:
            return
        self._transport.sendto(json.dumps(msg).encode(), (ip, GOVEE_CMD_PORT))

    async def send_and_receive(
        self, ip: str, cmd: str, data: dict, timeout: float = 3.0,
    ) -> dict | None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict] = loop.create_future()
        self._pending[ip] = future
        try:
            self.send_command(ip, cmd, data)
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError:
            return None
        finally:
            self._pending.pop(ip, None)

    def close(self) -> None:
        if self._transport:
            self._transport.close()


async def _get_protocol(hass: core.HomeAssistant) -> GoveeProtocol:
    """Get or create the shared GoveeProtocol instance."""
    if "protocol" in hass.data.get(DOMAIN, {}):
        return hass.data[DOMAIN]["protocol"]

    loop = asyncio.get_running_loop()
    _, protocol = await loop.create_datagram_endpoint(
        GoveeProtocol,
        local_addr=("0.0.0.0", GOVEE_SCAN_RESP_PORT),
        reuse_port=True,
    )
    hass.data.setdefault(DOMAIN, {})["protocol"] = protocol
    return protocol


async def async_setup_entry(
    hass: core.HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    ip = entry.data[CONF_DEVICE_IP]
    device_id = entry.data[CONF_DEVICE_ID]
    model = entry.data[CONF_DEVICE_MODEL]
    name = entry.data.get(CONF_DEVICE_NAME, f"Govee {model}")

    protocol = await _get_protocol(hass)
    scenes = await _get_scenes_for_model(hass, model)
    entity = GoveeLanLight(protocol, ip, device_id, model, name, entry.entry_id, scenes)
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
        protocol: GoveeProtocol,
        ip: str,
        device_id: str,
        model: str,
        name: str,
        entry_id: str,
        scenes: list[dict],
    ) -> None:
        self._protocol = protocol
        self._ip = ip
        self._device_id = device_id
        self._model = model
        self._entry_id = entry_id
        self._last_poll: float = 0
        self._last_command: float = 0
        self._consecutive_timeouts = 0

        self._scenes = {s["name"]: s for s in scenes}

        ident = device_id.replace(":", "")
        self._attr_unique_id = f"govee_lan_{model}_{ident}"
        self._attr_name = name
        self._attr_is_on = False
        self._attr_brightness = 255
        self._attr_rgb_color = (255, 255, 255)
        self._attr_color_temp_kelvin = 4000
        self._attr_color_mode = ColorMode.RGB
        self._attr_available = True
        self._attr_effect = None

        if scenes:
            self._attr_supported_features = LightEntityFeature.EFFECT
            self._attr_effect_list = sorted(self._scenes.keys())
        else:
            self._attr_supported_features = LightEntityFeature(0)
            self._attr_effect_list = None

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, self._device_id)},
            name=self._attr_name,
            manufacturer="Govee",
            model=self._model,
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        if ATTR_EFFECT in kwargs:
            effect_name = kwargs[ATTR_EFFECT]
            scene = self._scenes.get(effect_name)
            if scene:
                packets = encode_scene(scene["code"], scene["param"])
                self._protocol.send_raw(
                    self._ip,
                    {"msg": {"cmd": "ptReal", "data": {"command": packets}}},
                )
                self._attr_effect = effect_name
                self._attr_is_on = True
                self._last_command = time.monotonic()
                self.async_write_ha_state()
                return

        if ATTR_RGB_COLOR in kwargs:
            r, g, b = kwargs[ATTR_RGB_COLOR]
            self._protocol.send_command(
                self._ip, "colorwc",
                {"color": {"r": r, "g": g, "b": b}, "colorTemInKelvin": 0},
            )
            self._attr_rgb_color = (r, g, b)
            self._attr_color_mode = ColorMode.RGB
            self._attr_effect = None

        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            kelvin = max(
                min(kwargs[ATTR_COLOR_TEMP_KELVIN], MAX_COLOR_TEMP_KELVIN),
                MIN_COLOR_TEMP_KELVIN,
            )
            self._protocol.send_command(
                self._ip, "colorwc",
                {"color": {"r": 0, "g": 0, "b": 0}, "colorTemInKelvin": kelvin},
            )
            self._attr_color_temp_kelvin = kelvin
            self._attr_color_mode = ColorMode.COLOR_TEMP
            self._attr_effect = None

        if ATTR_BRIGHTNESS in kwargs:
            brightness_pct = max(min(int(kwargs[ATTR_BRIGHTNESS] * 100 / 255), 100), 1)
            self._protocol.send_command(
                self._ip, "brightness", {"value": brightness_pct},
            )
            self._attr_brightness = kwargs[ATTR_BRIGHTNESS]

        no_feature_kwargs = not any(
            k in kwargs for k in (ATTR_RGB_COLOR, ATTR_COLOR_TEMP_KELVIN, ATTR_BRIGHTNESS, ATTR_EFFECT)
        )
        if no_feature_kwargs:
            self._protocol.send_command(self._ip, "turn", {"value": 1})

        self._attr_is_on = True
        self._last_command = time.monotonic()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        self._protocol.send_command(self._ip, "turn", {"value": 0})
        self._attr_is_on = False
        self._attr_effect = None
        self._last_command = time.monotonic()
        self.async_write_ha_state()

    async def async_update(self) -> None:
        now = time.monotonic()
        if self._last_poll and (now - self._last_poll) < DEFAULT_POLL_INTERVAL:
            return
        if self._last_command and (now - self._last_command) < 3:
            return
        self._last_poll = now

        resp = await self._protocol.send_and_receive(
            self._ip, "devStatus", {},
        )

        if resp is None:
            self._consecutive_timeouts += 1
            if self._consecutive_timeouts > 6:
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
