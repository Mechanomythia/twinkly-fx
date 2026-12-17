"""WebSocket API for the show editor (admin only)."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN
from .show import COMMON_PARAMS, EFFECT_PARAMS


def _mgr(hass: HomeAssistant):
    mgr = hass.data.get(DOMAIN, {}).get("shows")
    if mgr is None:
        raise HomeAssistantError("Twinkly FX is not loaded")
    return mgr


def _hosts(hass: HomeAssistant, entity_ids: list[str] | None) -> list[str]:
    from . import _hosts_for
    from .ws import twinkly_lights

    return _hosts_for(hass, set(entity_ids or twinkly_lights(hass)))


@callback
def async_register(hass: HomeAssistant) -> None:
    for cmd in (
        ws_list, ws_get, ws_save, ws_delete, ws_points, ws_draft, ws_frame, ws_play, ws_stop, ws_status,
        ws_hue_pair, ws_hue_areas,
    ):
        websocket_api.async_register_command(hass, cmd)


def _summary(s: dict) -> dict:
    return {"id": s["id"], "name": s.get("name", s["id"]), "duration": s.get("duration", 0), "rev": s.get("rev", 1)}


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/show_list"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_list(hass, connection, msg) -> None:
    mgr = _mgr(hass)
    from .ws import twinkly_lights

    connection.send_result(msg["id"], {
        "shows": [_summary(s) for s in mgr.store.shows.values()],
        "effects": EFFECT_PARAMS,
        "common": COMMON_PARAMS,
        "lights": twinkly_lights(hass),
        "media_players": sorted(hass.states.async_entity_ids("media_player")),
        "status": mgr.status(),
    })


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/show_get", vol.Required("show_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_get(hass, connection, msg) -> None:
    s = _mgr(hass).store.find(msg["show_id"])
    if s is None:
        connection.send_error(msg["id"], "not_found", "No such show")
        return
    connection.send_result(msg["id"], s)


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/show_save", vol.Required("show"): dict})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_save(hass, connection, msg) -> None:
    mgr = _mgr(hass)
    s = await mgr.store.save(msg["show"])
    mgr.live_update(s)
    connection.send_result(msg["id"], s)


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/show_delete", vol.Required("show_id"): str})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_delete(hass, connection, msg) -> None:
    await _mgr(hass).store.delete(msg["show_id"])
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command({
    vol.Required("type"): "twinkly_fx/show_points",
    vol.Optional("entity_id"): [str],
    vol.Optional("area"): vol.Any(None, str),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_points(hass, connection, msg) -> None:
    pts = await _mgr(hass).preview_setup(_hosts(hass, msg.get("entity_id")), msg.get("area"))
    connection.send_result(msg["id"], pts)


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/show_draft", vol.Required("show"): dict})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_draft(hass, connection, msg) -> None:
    mgr = _mgr(hass)
    mgr.preview_draft(msg["show"])
    mgr.live_update(msg["show"])   # editing the show that's playing: hear it change
    connection.send_result(msg["id"], {})


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/show_frame", vol.Required("t"): vol.Coerce(float)})
@websocket_api.require_admin
@callback
def ws_frame(hass, connection, msg) -> None:
    connection.send_result(msg["id"], _mgr(hass).preview_frame(msg["t"]))


@websocket_api.websocket_command({
    vol.Required("type"): "twinkly_fx/show_play",
    vol.Required("show_id"): str,
    vol.Optional("start", default=0.0): vol.Coerce(float),
    vol.Optional("media", default=True): bool,
    vol.Optional("entity_id"): [str],
    vol.Optional("palette"): vol.Any(None, str, list),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_play(hass, connection, msg) -> None:
    from . import _palette

    mgr = _mgr(hass)
    try:
        await mgr.play(
            msg["show_id"], _hosts(hass, msg.get("entity_id")), msg["start"], msg["media"],
            _palette(msg.get("palette")),
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "play_failed", str(err))
        return
    connection.send_result(msg["id"], mgr.status())


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/show_stop"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_stop(hass, connection, msg) -> None:
    mgr = _mgr(hass)
    await mgr.stop()
    connection.send_result(msg["id"], mgr.status())


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/show_status"})
@websocket_api.require_admin
@callback
def ws_status(hass, connection, msg) -> None:
    connection.send_result(msg["id"], _mgr(hass).status())


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/hue_pair"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_hue_pair(hass, connection, msg) -> None:
    ok = await _mgr(hass).hue.pair()
    connection.send_result(msg["id"], {"paired": ok})


@websocket_api.websocket_command({vol.Required("type"): "twinkly_fx/hue_areas"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_hue_areas(hass, connection, msg) -> None:
    try:
        areas = await _mgr(hass).hue.areas()
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "hue", str(err))
        return
    connection.send_result(msg["id"], {"areas": areas})
