"""HA entities as pattern variables.

A binding spec maps a pattern name to an entity:

    temp: sensor.outdoor_temperature            # its state as a number
    vol:  {entity: media_player.living_room, attribute: volume_level}
    ding: {entity: binary_sensor.doorbell, pulse: 3}         # 1 -> 0 over 3 s on each change
    door: {entity: binary_sensor.front_door, pulse: 2, to: "on"}   # only when it turns on

States become numbers: numeric strings as is, on/open/playing/home/true -> 1, other
text -> 0, unknown/unavailable -> 0.
"""

from __future__ import annotations

import math
import time
from typing import Any

import voluptuous as vol

from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_state_change_event

TRUTHY = {"on", "open", "playing", "home", "true", "detected", "unlocked", "active", "heat", "cool"}

BINDING = vol.Any(
    cv.entity_id,
    vol.Schema(
        {
            vol.Required("entity"): cv.entity_id,
            vol.Optional("attribute"): cv.string,
            vol.Optional("pulse"): vol.All(vol.Coerce(float), vol.Range(min=0.05, max=600)),
            vol.Optional("to"): cv.string,
        }
    ),
)
BINDINGS_SCHEMA = vol.Schema({cv.string: BINDING})


def to_number(value: Any) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else 0.0
    s = str(value).strip().lower()
    try:
        v = float(s)
        return v if math.isfinite(v) else 0.0
    except ValueError:
        return 1.0 if s in TRUTHY else 0.0


class Bindings:
    """Live values for one running pattern. Call close() when it is replaced."""

    def __init__(self, hass: HomeAssistant, spec: dict[str, Any]) -> None:
        self.hass = hass
        self.plain: dict[str, tuple[str, str | None]] = {}
        self.pulses: dict[str, dict] = {}
        for name, b in spec.items():
            if isinstance(b, str):
                b = {"entity": b}
            if "pulse" in b:
                self.pulses[name] = {
                    "entity": b["entity"], "attribute": b.get("attribute"),
                    "len": float(b["pulse"]), "to": b.get("to"), "fired": -math.inf,
                }
            else:
                self.plain[name] = (b["entity"], b.get("attribute"))
        self.overrides: dict[str, float] = {}   # faked values (panel), win over the real ones
        self._unsub = None
        if self.pulses:
            self._unsub = async_track_state_change_event(
                hass, sorted({p["entity"] for p in self.pulses.values()}), self._changed
            )

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(self.plain) + tuple(self.pulses)

    @callback
    def _changed(self, event: Event) -> None:
        new, old = event.data.get("new_state"), event.data.get("old_state")
        if new is None:
            return
        for p in self.pulses.values():
            if p["entity"] != event.data["entity_id"]:
                continue
            attr = p["attribute"]
            nv = new.attributes.get(attr) if attr else new.state
            ov = (old.attributes.get(attr) if attr else old.state) if old else None
            if nv == ov:
                continue
            if p["to"] is not None and str(nv) != p["to"]:
                continue
            p["fired"] = time.monotonic()

    def fire(self, name: str) -> None:
        """Trigger a pulse by hand (service / editor button)."""
        if name in self.pulses:
            self.pulses[name]["fired"] = time.monotonic()

    def values(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for name, (eid, attr) in self.plain.items():
            st = self.hass.states.get(eid)
            out[name] = to_number((st.attributes.get(attr) if attr else st.state) if st else None)
        now = time.monotonic()
        for name, p in self.pulses.items():
            dt = now - p["fired"]
            out[name] = max(0.0, 1.0 - dt / p["len"]) if dt >= 0 else 0.0
        out.update(self.overrides)
        return out

    def close(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
