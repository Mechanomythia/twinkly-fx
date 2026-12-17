"""Which show The Button plays: a fixed show, or "Cycle" through all of them.

Cycle starts with CYCLE_FIRST, moves one on after every cycle play, and starts over when
the last cycle play is more than CYCLE_RESET seconds ago. The choice and the cycle position
survive restarts. Entities (select + sensor) listen through `listeners`."""

from __future__ import annotations

from collections.abc import Callable
import time

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store

CYCLE = "Cycle"
CYCLE_FIRST = "carol_of_the_bells"
CYCLE_RESET = 3600.0
STORAGE_KEY = "twinkly_fx.picker"


class ShowPicker:
    def __init__(self, hass: HomeAssistant, store) -> None:
        self.hass = hass
        self.shows = store                    # ShowStore
        self._store = Store(hass, 1, STORAGE_KEY)
        self.selected: str = CYCLE            # CYCLE or a show id
        self.index = 0                        # position in the cycle of the next cycle play
        self.last_play = 0.0                  # wall clock of the last cycle play
        self.listeners: list[Callable[[], None]] = []
        self._unsub_reset: Callable[[], None] | None = None
        store.listeners.append(self._shows_changed)

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.selected = data.get("selected", CYCLE)
        self.index = int(data.get("index", 0))
        self.last_play = float(data.get("last_play", 0.0))
        if self.selected != CYCLE and self.selected not in self.shows.shows:
            self.selected = CYCLE
        self._schedule_reset()

    def _save(self) -> None:
        self._store.async_delay_save(
            lambda: {"selected": self.selected, "index": self.index, "last_play": self.last_play}, 1
        )

    # ------------------------------------------------------------ what's what
    def order(self) -> list[str]:
        """Show ids in cycle order: CYCLE_FIRST, then the rest by name."""
        shows = self.shows.shows
        rest = sorted((s for s in shows if s != CYCLE_FIRST), key=lambda s: shows[s].get("name", s).lower())
        return ([CYCLE_FIRST] if CYCLE_FIRST in shows else []) + rest

    def name(self, sid: str | None) -> str | None:
        if sid is None:
            return None
        return self.shows.shows.get(sid, {}).get("name", sid)

    def options(self) -> list[str]:
        return [CYCLE] + [self.name(s) for s in self.order()]

    @property
    def current_option(self) -> str:
        return CYCLE if self.selected == CYCLE else self.name(self.selected)

    def cycle_index(self, now: float | None = None) -> int:
        order = self.order()
        if not order:
            return 0
        now = time.time() if now is None else now
        if now - self.last_play > CYCLE_RESET:
            return 0
        return self.index % len(order)

    def next_show(self, now: float | None = None) -> str | None:
        """Id of the show a press plays now."""
        if self.selected != CYCLE:
            return self.selected
        order = self.order()
        return order[self.cycle_index(now)] if order else None

    # ------------------------------------------------------------ changes
    async def select(self, option: str) -> None:
        if option == CYCLE:
            self.selected = CYCLE
        else:
            sid = option if option in self.shows.shows else next(
                (s for s in self.shows.shows if self.name(s) == option), None)
            if sid is None:
                raise ValueError(f"No show called '{option}'")
            self.selected = sid
        self._save()
        self._notify()

    def take(self, now: float | None = None) -> str | None:
        """The show to play for a press; in Cycle mode also moves the cycle on."""
        sid = self.next_show(now)
        if sid is not None and self.selected == CYCLE:
            now = time.time() if now is None else now
            self.index = self.cycle_index(now) + 1
            self.last_play = now
            self._save()
            self._schedule_reset()
            self._notify()
        return sid

    @callback
    def _schedule_reset(self) -> None:
        """Wake when the cycle runs out, so the next-show sensor goes back to the first."""
        if self._unsub_reset:
            self._unsub_reset()
            self._unsub_reset = None
        left = self.last_play + CYCLE_RESET - time.time()
        if left > 0:
            self._unsub_reset = async_call_later(self.hass, left + 1, self._reset_due)

    @callback
    def _reset_due(self, _now) -> None:
        self._unsub_reset = None
        self._notify()

    @callback
    def _shows_changed(self) -> None:
        if self.selected != CYCLE and self.selected not in self.shows.shows:
            self.selected = CYCLE
            self._save()
        self._notify()

    @callback
    def _notify(self) -> None:
        for cb in list(self.listeners):
            cb()

    def unload(self) -> None:
        if self._unsub_reset:
            self._unsub_reset()
        if self._shows_changed in self.shows.listeners:
            self.shows.listeners.remove(self._shows_changed)
