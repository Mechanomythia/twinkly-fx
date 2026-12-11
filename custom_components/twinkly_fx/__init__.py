"""Twinkly FX: realtime effects on top of the core Twinkly integration.

Service twinkly_fx.play streams an effect to the targeted Twinkly lights, then
restores each light's previous mode. A new play while one runs takes over
seamlessly (no restore in between); twinkly_fx.stop ends it early.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import socket

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import (
    ATTR_DURATION,
    ATTR_EFFECT,
    ATTR_ONLY_IF_ON,
    DEFAULT_DURATION,
    DOMAIN,
    FPS,
    SERVICE_PLAY,
    SERVICE_STOP,
    SERVICE_UPLOAD_MOVIE,
)
from .device import TwinklyDevice, TwinklyFxError
from .effects import EFFECTS, MOVIES

_LOGGER = logging.getLogger(__name__)

PLAY_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_EFFECT, default="sparkle_wave"): vol.In(list(EFFECTS)),
        vol.Optional(ATTR_DURATION, default=DEFAULT_DURATION): vol.All(
            vol.Coerce(float), vol.Range(min=1, max=60)
        ),
        vol.Optional(ATTR_ONLY_IF_ON, default=True): cv.boolean,
    }
)


UPLOAD_SCHEMA = cv.make_entity_service_schema(
    {vol.Required("movie", default="warm_twinkle"): vol.In(list(MOVIES))}
)


def _heights(devs: list[TwinklyDevice]) -> dict[str, list[float]]:
    """Per-string LED heights 0..1: layout y normalised over all mapped strings,
    else LED order (fine for a string wound upward around the tree)."""
    ys = [c.get("y", 0) for d in devs if d.coords for c in d.coords]
    y_min, y_max = (min(ys), max(ys)) if ys else (0.0, 1.0)
    span = (y_max - y_min) or 1.0
    return {
        d.host: (
            [(c.get("y", 0) - y_min) / span for c in d.coords]
            if d.coords
            else [i / d.n for i in range(d.n)]
        )
        for d in devs
    }


def _target_entities(hass: HomeAssistant, call: ServiceCall) -> set[str]:
    """Entity ids from the call's target (entities, devices, areas, labels)."""
    try:
        from homeassistant.helpers.service import async_extract_referenced_entity_ids

        sel = async_extract_referenced_entity_ids(hass, call)
        return set(sel.referenced) | set(sel.indirectly_referenced)
    except Exception:  # noqa: BLE001 - helper moved between HA versions
        ids = call.data.get("entity_id", [])
        return {ids} if isinstance(ids, str) else set(ids)


def _hosts_for(hass: HomeAssistant, entity_ids: set[str]) -> list[str]:
    """Map Twinkly light entities to the hosts of their config entries."""
    reg = er.async_get(hass)
    hosts: list[str] = []
    for eid in sorted(entity_ids):
        ent = reg.async_get(eid)
        if not ent or ent.platform != "twinkly" or ent.domain != "light":
            continue
        entry = hass.config_entries.async_get_entry(ent.config_entry_id)
        host = entry and entry.data.get(CONF_HOST)
        if host and host not in hosts:
            hosts.append(host)
    return hosts


class FxRunner:
    """Owns the devices and the single running effect."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.devices: dict[str, TwinklyDevice] = {}
        self.saved_modes: dict[str, str] = {}
        self.task: asyncio.Task | None = None
        self._superseded = False

    def _device(self, host: str) -> TwinklyDevice:
        if host not in self.devices:
            self.devices[host] = TwinklyDevice(self.hass, host)
        return self.devices[host]

    async def play(self, hosts: list[str], effect: str, duration: float, only_if_on: bool) -> None:
        devs = [self._device(h) for h in hosts]
        try:
            await asyncio.gather(*(d.async_prepare() for d in devs))
        except TwinklyFxError as err:
            raise HomeAssistantError(str(err)) from err

        # take over a running effect without restoring in between
        if self.task and not self.task.done():
            self._superseded = True
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self._superseded = False
            # strings that were in the old effect but not in this one: restore now
            for host in [h for h in self.saved_modes if h not in hosts]:
                await self._restore_one(host)

        active: list[TwinklyDevice] = []
        for d in devs:
            if d.host not in self.saved_modes:
                mode = await d.get_mode()
                if mode == "rt":
                    mode = "movie"
                if only_if_on and mode == "off":
                    _LOGGER.debug("%s is off, skipping", d.name)
                    continue
                self.saved_modes[d.host] = mode
            active.append(d)
        if not active:
            return

        self.task = self.hass.async_create_background_task(
            self._run(active, effect, duration), f"{DOMAIN}_{effect}"
        )

    async def upload_movie(self, hosts: list[str], movie: str) -> None:
        """Render a looping effect and store it on the strings as their movie."""
        await self.stop()
        devs = [self._device(h) for h in hosts]
        try:
            await asyncio.gather(*(d.async_prepare() for d in devs))
            name, cls = MOVIES[movie]
            fx = cls(_heights(devs))
            n_frames = round(fx.loop * FPS)

            def render_all() -> dict[str, list[bytes]]:
                out: dict[str, list[bytes]] = {d.host: [] for d in devs}
                for f in range(n_frames):
                    frame = fx.render(f / FPS)
                    for d in devs:
                        pad = b"\x00" * (d.bpl - 3)
                        out[d.host].append(b"".join(bytes(p) + pad for p in frame[d.host]))
                return out

            frames = await self.hass.async_add_executor_job(render_all)
            for d in devs:
                await d.upload_movie(name, frames[d.host], FPS)
        except TwinklyFxError as err:
            raise HomeAssistantError(str(err)) from err

    async def stop(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

    async def _run(self, devs: list[TwinklyDevice], effect: str, duration: float) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        try:
            for d in devs:
                await d.set_mode("rt")

            heights = _heights(devs)
            fx = EFFECTS[effect](heights, duration)

            loop = asyncio.get_running_loop()
            start, frame = loop.time(), 0
            while (t := loop.time() - start) < duration:
                frames = fx.render(t)
                for d in devs:
                    d.send(sock, frames[d.host])
                frame += 1
                await asyncio.sleep(max(0.0, start + frame / FPS - loop.time()))
        except TwinklyFxError as err:
            _LOGGER.warning("Effect %s failed: %s", effect, err)
        finally:
            sock.close()
            if not self._superseded:
                for host in list(self.saved_modes):
                    await self._restore_one(host)

    async def _restore_one(self, host: str) -> None:
        mode = self.saved_modes.pop(host, "movie")
        try:
            await self.devices[host].set_mode(mode)
        except TwinklyFxError as err:
            _LOGGER.warning("Could not restore %s to %s: %s", host, mode, err)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    runner = FxRunner(hass)
    entry.runtime_data = runner

    async def handle_play(call: ServiceCall) -> None:
        hosts = _hosts_for(hass, _target_entities(hass, call))
        if not hosts:
            raise ServiceValidationError("No Twinkly lights in the target")
        await runner.play(
            hosts, call.data[ATTR_EFFECT], call.data[ATTR_DURATION], call.data[ATTR_ONLY_IF_ON]
        )

    async def handle_stop(call: ServiceCall) -> None:
        await runner.stop()

    async def handle_upload(call: ServiceCall) -> None:
        hosts = _hosts_for(hass, _target_entities(hass, call))
        if not hosts:
            raise ServiceValidationError("No Twinkly lights in the target")
        await runner.upload_movie(hosts, call.data["movie"])

    hass.services.async_register(DOMAIN, SERVICE_PLAY, handle_play, schema=PLAY_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_STOP, handle_stop)
    hass.services.async_register(DOMAIN, SERVICE_UPLOAD_MOVIE, handle_upload, schema=UPLOAD_SCHEMA)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await entry.runtime_data.stop()
    hass.services.async_remove(DOMAIN, SERVICE_PLAY)
    hass.services.async_remove(DOMAIN, SERVICE_STOP)
    hass.services.async_remove(DOMAIN, SERVICE_UPLOAD_MOVIE)
    return True
