"""WebSocket API for the Tree FX panel (admin only).

The preview runs the same Pixelblaze engine as the tree, in its own worker
process, and streams frames to the browser. Broadcasting hands the pattern to
the live tree (twinkly_fx.play_pattern), so the panel and automations share
one code path.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .bindings import BINDINGS_SCHEMA, Bindings
from .const import DOMAIN
from .pixelblaze import PatternError, PixelblazeEngine

_LOGGER = logging.getLogger(__name__)
PREVIEW_FPS = 20


def _runner(hass: HomeAssistant):
    runner = hass.data.get(DOMAIN, {}).get("runner")
    if runner is None:
        raise HomeAssistantError("Twinkly FX is not loaded")
    return runner


def twinkly_lights(hass: HomeAssistant) -> list[str]:
    reg = er.async_get(hass)
    return sorted(
        e.entity_id for e in reg.entities.values()
        if e.platform == "twinkly" and e.domain == "light" and not e.disabled_by
    )


class Preview:
    """The panel's preview: one engine, the latest subscriber wins."""

    def __init__(self) -> None:
        self.engine = PixelblazeEngine()
        self.task: asyncio.Task | None = None
        self.bindings: Bindings | None = None

    async def stop(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        self.task = None
        if self.bindings:
            self.bindings.close()
            self.bindings = None
        await self.engine.kill()


def _preview(hass: HomeAssistant) -> Preview:
    data = hass.data.setdefault(DOMAIN, {})
    if "preview" not in data:
        data["preview"] = Preview()
    return data["preview"]


@callback
def async_register(hass: HomeAssistant) -> None:
    for cmd in (ws_info, ws_save, ws_delete, ws_preview, ws_control, ws_pulse, ws_broadcast, ws_bench, ws_layout, ws_fake):
        websocket_api.async_register_command(hass, cmd)


def _status(runner) -> dict:
    runner.reap_stale()
    st = runner.live
    return {
        "live": bool(st and not st.ended),
        "pattern_live": bool(st and not st.ended and st.pattern_active),
        "source": runner.engine.source if st and not st.ended and st.pattern_active else None,
        "error": st.pattern_error if st else None,
    }


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/info"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_info(hass, connection, msg) -> None:
    runner = _runner(hass)
    connection.send_result(msg["id"], {
        "lights": twinkly_lights(hass),
        "patterns": sorted(runner.store.patterns.values(), key=lambda p: p["name"].lower()),
        "status": _status(runner),
    })


@websocket_api.websocket_command({
    vol.Required("type"): "twinkly_fx/save",
    vol.Optional("pattern_id"): vol.Any(None, str),
    vol.Required("name"): vol.All(str, vol.Length(min=1, max=80)),
    vol.Required("source"): vol.All(str, vol.Length(max=50000)),
    vol.Optional("bindings", default={}): BINDINGS_SCHEMA,
    vol.Optional("controls", default={}): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_save(hass, connection, msg) -> None:
    p = await _runner(hass).store.save(
        msg.get("pattern_id"), msg["name"], msg["source"], msg["bindings"], msg["controls"]
    )
    connection.send_result(msg["id"], p)


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/delete", vol.Required("pattern_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_delete(hass, connection, msg) -> None:
    await _runner(hass).store.delete(msg["pattern_id"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command({
    vol.Required("type"): "twinkly_fx/preview",
    vol.Required("source"): vol.All(str, vol.Length(max=50000)),
    vol.Optional("fakes", default={}): {str: vol.Coerce(float)},
    vol.Optional("bindings", default={}): BINDINGS_SCHEMA,
    vol.Optional("controls", default={}): dict,
    vol.Optional("entity_id"): [str],
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_preview(hass, connection, msg) -> None:
    """Subscription: first event {map}, then {rgb} frames, or {error}."""
    runner = _runner(hass)
    pv = _preview(hass)
    await pv.stop()
    from . import _hosts_for  # noqa: PLC0415 - avoid an import cycle

    hosts = _hosts_for(hass, set(msg.get("entity_id") or twinkly_lights(hass)))
    if not hosts:
        connection.send_error(msg["id"], "no_lights", "No Twinkly lights found")
        return
    _, maps = await runner.maps_for(hosts)
    binds = Bindings(hass, msg["bindings"])
    binds.overrides = dict(msg["fakes"])
    pv.bindings = binds
    msg_id = msg["id"]

    async def run() -> None:
        try:
            controls = await pv.engine.load(msg["source"], maps)
            for c in controls:
                if c["name"] in msg["controls"]:
                    v = msg["controls"][c["name"]]
                    await pv.engine.control(c["name"], v if isinstance(v, list) else [v])
            connection.send_message(websocket_api.event_message(msg_id, {
                "map": {k: [list(p) for p in v] for k, v in maps.items()},
                "order": list(maps), "controls": controls,
            }))
            loop = asyncio.get_running_loop()
            start = last = loop.time()
            while True:
                now = loop.time()
                frame = await pv.engine.frame(now - start, (now - last) * 1000, binds.values())
                last = now
                ms = (loop.time() - now) * 1000
                connection.send_message(websocket_api.event_message(msg_id, {
                    "rgb": "".join(bytes(c for px in frame[k] for c in px).hex() for k in maps),
                    "ms": round(ms, 1), "vars": binds.values(),
                }))
                await asyncio.sleep(max(0.0, now + 1 / PREVIEW_FPS - loop.time()))
        except PatternError as err:
            connection.send_message(websocket_api.event_message(msg_id, {"error": str(err)}))

    @callback
    def unsub() -> None:
        hass.async_create_task(pv.stop())

    connection.subscriptions[msg_id] = unsub
    connection.send_result(msg_id)
    pv.task = hass.async_create_background_task(run(), f"{DOMAIN}_preview")


@websocket_api.websocket_command({
    vol.Required("type"): "twinkly_fx/control",
    vol.Required("name"): str,
    vol.Optional("args", default=[]): list,
    vol.Optional("live", default=False): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_control(hass, connection, msg) -> None:
    """Set a UI control on the preview, and on the tree when `live`."""
    errors = []
    targets = [_preview(hass).engine]
    runner = _runner(hass)
    if msg["live"] and runner.live and runner.live.pattern_active:
        targets.append(runner.engine)
    for eng in targets:
        if eng.source is None:
            continue
        try:
            await eng.control(msg["name"], msg["args"])
        except PatternError as err:
            errors.append(str(err))
    connection.send_result(msg["id"], {"errors": errors})


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/pulse", vol.Required("name"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_pulse(hass, connection, msg) -> None:
    pv = _preview(hass)
    if pv.bindings:
        pv.bindings.fire(msg["name"])
    _runner(hass).fire_pulse(msg["name"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command({
    vol.Required("type"): "twinkly_fx/broadcast",
    vol.Required("on"): bool,
    vol.Optional("fakes", default={}): {str: vol.Coerce(float)},
    vol.Optional("source"): vol.All(str, vol.Length(max=50000)),
    vol.Optional("bindings", default={}): BINDINGS_SCHEMA,
    vol.Optional("controls", default={}): dict,
    vol.Optional("entity_id"): [str],
    vol.Optional("only_if_on", default=True): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_broadcast(hass, connection, msg) -> None:
    runner = _runner(hass)
    if not msg["on"]:
        runner.stop_pattern()
        connection.send_result(msg["id"], _status(runner))
        return
    from . import _hosts_for  # noqa: PLC0415

    hosts = _hosts_for(hass, set(msg.get("entity_id") or twinkly_lights(hass)))
    try:
        await runner.play_pattern(
            hosts, msg["source"], msg["bindings"], 0, msg["only_if_on"],
            controls=msg["controls"], fakes=msg["fakes"],
        )
    except Exception as err:  # noqa: BLE001 - shown in the panel
        connection.send_error(msg["id"], "pattern_failed", str(err))
        return
    connection.send_result(msg["id"], _status(runner))


@websocket_api.websocket_command({
    vol.Required("type"): "twinkly_fx/bench",
    vol.Required("pattern"): str,
    vol.Optional("frames", default=60): vol.All(int, vol.Range(min=1, max=600)),
    vol.Optional("entity_id"): [str],
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_bench(hass, connection, msg) -> None:
    """Time a pattern on this machine with the real pixel map (no lights touched)."""
    import time

    from . import _hosts_for  # noqa: PLC0415

    runner = _runner(hass)
    saved = runner.store.find(msg["pattern"])
    source = saved["source"] if saved else msg["pattern"]
    values = {k: 0.0 for k in (saved or {}).get("bindings", {})}
    hosts = _hosts_for(hass, set(msg.get("entity_id") or twinkly_lights(hass)))
    devs, maps = await runner.maps_for(hosts)
    eng = PixelblazeEngine()
    try:
        t0 = time.perf_counter()
        await eng.load(source, maps)
        load_ms = (time.perf_counter() - t0) * 1000
        times = []
        for k in range(msg["frames"]):
            t0 = time.perf_counter()
            await eng.frame(k / 30, 33.3, values)
            times.append((time.perf_counter() - t0) * 1000)
    except PatternError as err:
        connection.send_error(msg["id"], "pattern_failed", str(err))
        return
    finally:
        await eng.kill()
    times.sort()
    connection.send_result(msg["id"], {
        "leds": sum(len(v) for v in maps.values()),
        "load_ms": round(load_ms), "avg_ms": round(sum(times) / len(times), 2),
        "p50_ms": round(times[len(times) // 2], 2), "max_ms": round(times[-1], 2),
        "strings": [{"name": d.name, "leds": d.n, "layout": bool(d.coords)} for d in devs],
    })


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/layout", vol.Optional("entity_id"): [str]})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_layout(hass, connection, msg) -> None:
    """Raw layout and group info per string, for diagnosing 3D maps."""
    from . import _hosts_for  # noqa: PLC0415

    runner = _runner(hass)
    hosts = _hosts_for(hass, set(msg.get("entity_id") or twinkly_lights(hass)))
    devs, _ = await runner.maps_for(hosts)
    out = []
    for d in devs:
        row = {"name": d.name, "leds": d.n, "group": (d.info or {}).get("group"),
               "gestalt_keys": sorted((d.info or {}).keys())}
        for path in ("led/layout/full", "led/layout/full?aspectXY=0&aspectXZ=0"):
            try:
                lay = await d._req("GET", path)  # noqa: SLF001
                coords = lay.get("coordinates") or []
                row[path] = {k: v for k, v in lay.items() if k != "coordinates"} | {
                    "count": len(coords), "first": coords[:2], "last": coords[-2:]}
            except Exception as err:  # noqa: BLE001
                row[path] = str(err)
        out.append(row)
    connection.send_result(msg["id"], out)


@websocket_api.websocket_command({
    vol.Required("type"): "twinkly_fx/fake",
    vol.Required("name"): str,
    vol.Optional("value"): vol.Any(None, vol.Coerce(float)),
    vol.Optional("live", default=False): bool,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_fake(hass, connection, msg) -> None:
    """Fake a binding's value (None = back to the real entity) in the preview,
    and on the tree when `live`."""
    targets = [_preview(hass).bindings]
    runner = _runner(hass)
    if msg["live"]:
        targets.append(runner.bindings)
    for b in targets:
        if b is None:
            continue
        if msg.get("value") is None:
            b.overrides.pop(msg["name"], None)
        else:
            b.overrides[msg["name"]] = msg["value"]
    connection.send_result(msg["id"])
