"""Plays shows: tree through FxRunner, Hue through HueEntertainment, the leds lane through
Home Assistant light calls, music through a media_player, all on one clock. Also keeps
the saved shows and the editor's preview."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import copy
import hashlib
import json
import logging
from pathlib import Path
import time
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .hue_ent import HueEntertainment
from .show import (
    LaneRenderer,
    ShowPlayer,
    ShowTreeFx,
    Timeline,
    hue_points,
    hue_skip,
    led_points,
    order_tree,
    tree_points,
    wait_for_playing,
)

_LOGGER = logging.getLogger(__name__)
STORAGE_KEY = "twinkly_fx.shows"
HUE_FPS = 50
LED_FPS = 25
LED_SCENE = "twinkly_fx_leds_before_show"
SHOWS_DIR = Path(__file__).parent / "shows"


def show_hash(show: dict) -> str:
    """Content hash of a show, ignoring bookkeeping keys (for bundled-show upgrades)."""
    body = {k: v for k, v in show.items() if k not in ("updated", "rev", "supersedes")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]


class ShowStore:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store = Store(hass, 1, STORAGE_KEY)
        self.shows: dict[str, dict] = {}
        self.listeners: list = []   # called after a save or delete

    async def async_load(self) -> None:
        data = await self._store.async_load()
        self.shows = (data or {}).get("shows", {})
        # bundled shows: added once (by id). A newer bundled "rev" replaces the stored copy
        # only while that copy is untouched: never saved from the editor, or byte-for-byte
        # one of the bundled versions listed in "supersedes" (content hashes).
        bundled = await self.hass.async_add_executor_job(self._bundled)
        added = False
        for show in bundled:
            old = self.shows.get(show["id"])
            if old is None or (
                show.get("rev", 1) > old.get("rev", 1)
                and ("updated" not in old or show_hash(old) in show.get("supersedes", []))
            ):
                self.shows[show["id"]] = show
                added = True
        if added or data is None:
            await self._save()

    @staticmethod
    def _bundled() -> list[dict]:
        out = []
        if SHOWS_DIR.is_dir():
            for f in sorted(SHOWS_DIR.glob("*.json")):
                out.append(json.loads(f.read_text()))
        return out

    async def _save(self) -> None:
        await self._store.async_save({"shows": self.shows})

    def find(self, ref: str) -> dict | None:
        if ref in self.shows:
            return self.shows[ref]
        low = ref.strip().lower()
        return next((s for s in self.shows.values() if s.get("name", "").lower() == low), None)

    async def save(self, show: dict) -> dict:
        show = dict(show)
        show["id"] = show.get("id") or uuid.uuid4().hex[:10]
        show["updated"] = time.time()
        self.shows[show["id"]] = show
        await self._save()
        self._changed()
        return show

    async def delete(self, sid: str) -> None:
        self.shows.pop(sid, None)
        await self._save()
        self._changed()

    def _changed(self) -> None:
        for cb in list(self.listeners):
            cb()


class ShowManager:
    def __init__(self, hass: HomeAssistant, runner) -> None:
        self.hass = hass
        self.runner = runner
        self.store = ShowStore(hass)
        self.hue = HueEntertainment(hass)
        self.player: ShowPlayer | None = None
        self.show_id: str | None = None
        self.media_entity: str | None = None
        self.task: asyncio.Task | None = None
        self.hue_task: asyncio.Task | None = None
        self.led_task: asyncio.Task | None = None
        self.led_restore = False
        self.last_error: str | None = None
        # editor preview (no devices)
        self.preview_show: dict | None = None
        self.preview_tree: dict[str, LaneRenderer] = {}
        self.preview_hue: LaneRenderer | None = None
        self.preview_leds: LaneRenderer | None = None
        self.preview_dark: set[int] = set()
        self.preview_points: dict | None = None
        self.preview_last_t: float | None = None

    async def async_load(self) -> None:
        await self.store.async_load()
        await self.hue.async_load()

    # ------------------------------------------------------------ playing
    async def play(
        self, ref: str, hosts: list[str], start: float = 0.0, media: bool = True,
        palette=None, wait: bool = False,
    ) -> None:
        show = self.store.find(ref)
        if show is None:
            raise HomeAssistantError(f"No show called '{ref}'")
        await self.stop(stop_media=False)
        loop = asyncio.get_running_loop()
        player = ShowPlayer(copy.deepcopy(show), loop.time)
        self.player, self.show_id, self.last_error = player, show["id"], None

        # Hue first (slowest to set up); a failure leaves the tree-only show running
        area = (show.get("hue") or {}).get("area")
        if area and self.hue.paired:
            try:
                player.hue_channels = await self.hue.start(area)
                self.hue_task = self.hass.async_create_background_task(
                    self._hue_loop(player), "twinkly_fx_show_hue"
                )
            except HomeAssistantError as err:
                self.last_error = str(err)
                _LOGGER.warning("Show without Hue: %s", err)

        leds = show.get("leds") or {}
        if leds.get("entities"):
            try:
                await self._leds_start(leds)
                self.led_task = self.hass.async_create_background_task(
                    self._led_loop(player, leds), "twinkly_fx_show_leds"
                )
            except HomeAssistantError as err:
                _LOGGER.warning("Show without the leds lane: %s", err)

        if hosts:
            _, maps = await self.runner.maps_for(hosts)
            strings = order_tree(show, tree_points(maps))
            await self.runner._start(  # noqa: SLF001 - same package
                hosts, False, lambda devs: ShowTreeFx(player, strings, palette), "show"
            )
        await asyncio.sleep(0.4)   # let the tree and Hue go dark before the music starts

        m = show.get("media") or {}
        ent = m.get("entity_id")
        if media and ent and m.get("content_id"):
            self.media_entity = ent
            if m.get("volume") is not None:
                with suppress(Exception):
                    await self.hass.services.async_call(
                        "media_player", "volume_set", {"entity_id": ent, "volume_level": float(m["volume"])},
                        blocking=True,
                    )
            await self.hass.services.async_call(
                "media_player", "play_media",
                {"entity_id": ent, "media_content_id": m["content_id"],
                 "media_content_type": m.get("content_type", "music")},
                blocking=True,
            )
            pos = await wait_for_playing(self.hass, ent)
            if pos is None:
                self.last_error = f"{ent} did not start playing"
                _LOGGER.warning("Show: %s; running the lights on their own", self.last_error)
                player.clock.start_at(start)
            else:
                if start > 0.5:
                    await self.hass.services.async_call(
                        "media_player", "media_seek", {"entity_id": ent, "seek_position": start}, blocking=True,
                    )
                    await asyncio.sleep(0.25)
                    p2 = await wait_for_playing(self.hass, ent, 3.0)
                    pos = p2 if p2 is not None and p2 >= start - 1 else start
                player.clock.start_at(pos)
        else:
            self.media_entity = None
            player.clock.start_at(start)

        self.task = self.hass.async_create_background_task(self._watch(player), "twinkly_fx_show")
        if wait:
            with suppress(asyncio.CancelledError):
                await asyncio.shield(self.task)

    async def _watch(self, player: ShowPlayer) -> None:
        """End the show at the end of the song, or when someone stops the music."""
        dur = float(player.show.get("duration", 0)) + 0.3
        grace = asyncio.get_running_loop().time() + 3.0
        while not player.finished:
            await asyncio.sleep(0.1)
            t = player.clock.t()
            if t is not None and t >= dur:
                break
            if self.media_entity and asyncio.get_running_loop().time() > grace:
                st = self.hass.states.get(self.media_entity)
                if st is None or st.state in ("idle", "off", "paused", "standby"):
                    _LOGGER.debug("music stopped (%s): ending the show", st and st.state)
                    break
        await self._finish(player)

    async def _finish(self, player: ShowPlayer) -> None:
        player.finished = True
        for task in (self.hue_task, self.led_task):
            if task and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        self.hue_task = self.led_task = None
        await self.hue.stop()
        await self._leds_restore()

    # ------------------------------------------------------------ leds lane
    async def _leds_start(self, leds: dict) -> None:
        """Remember how the lights were, switch them (and `off`) off."""
        ents = list(leds.get("entities") or [])
        extra = list(leds.get("off") or [])
        await self.hass.services.async_call(
            "scene", "create", {"scene_id": LED_SCENE, "snapshot_entities": ents + extra}, blocking=True
        )
        self.led_restore = True
        await self.hass.services.async_call(
            "light", "turn_off", {"entity_id": ents + extra, "transition": 0}, blocking=True
        )

    async def _leds_restore(self) -> None:
        if not self.led_restore:
            return
        self.led_restore = False
        with suppress(Exception):
            await self.hass.services.async_call(
                "scene", "turn_on", {"entity_id": f"scene.{LED_SCENE}", "transition": 0.5}, blocking=True
            )

    async def _led_loop(self, player: ShowPlayer, leds: dict) -> None:
        """Send the leds lane as light calls, only when a light changes enough."""
        ents = list(leds.get("entities") or [])
        fps = float(leds.get("fps") or LED_FPS)
        sent: dict[str, tuple] = {e: ("off",) for e in ents}
        loop = asyncio.get_running_loop()
        start, n = loop.time(), 0
        while not player.finished:
            cols = player.led_frame()
            if cols is not None:
                for ent, c in zip(ents, cols):
                    call = _led_call(c, sent[ent], 1.0 / fps)
                    if call is None:
                        continue
                    service, data, state = call
                    sent[ent] = state
                    with suppress(Exception):
                        await self.hass.services.async_call(
                            "light", service, {"entity_id": ent, **data}, blocking=False
                        )
            n += 1
            await asyncio.sleep(max(0.0, start + n / fps - loop.time()))

    async def _hue_loop(self, player: ShowPlayer) -> None:
        loop = asyncio.get_running_loop()
        start, n = loop.time(), 0
        while not player.finished:
            self.hue.send(player.hue_frame())
            n += 1
            await asyncio.sleep(max(0.0, start + n / HUE_FPS - loop.time()))

    async def stop(self, stop_media: bool = True) -> None:
        player = self.player
        if player is None:
            return
        if self.task and not self.task.done():
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        await self._finish(player)
        if stop_media and self.media_entity:
            with suppress(Exception):
                await self.hass.services.async_call(
                    "media_player", "media_stop", {"entity_id": self.media_entity}, blocking=True
                )
        self.media_entity = None

    def status(self) -> dict:
        p = self.player
        playing = bool(p and not p.finished and p.clock.anchor is not None)
        return {
            "playing": playing,
            "show_id": self.show_id if playing else None,
            "t": p.clock.t() if playing else None,
            "error": self.last_error,
            "hue": {"paired": self.hue.paired, "pairing": self.hue.pairing, "streaming": bool(self.hue.dtls)},
        }

    def live_update(self, show: dict) -> None:
        if self.player and not self.player.finished and self.show_id == show.get("id"):
            self.player.update_show(copy.deepcopy(show))

    # ------------------------------------------------------------ editor preview
    async def preview_setup(self, hosts: list[str], area: str | None) -> dict:
        """Points for the editor's preview: tree LEDs (0..1, y up) and Hue channels."""
        tree: dict[str, list] = {}
        if hosts:
            _, maps = await self.runner.maps_for(hosts)
            tree = {k: [list(p) for p in v] for k, v in maps.items()}
        hue: list[dict] = []
        if area and self.hue.paired:
            try:
                hue = (await self.hue.find_area(area))["channels"]
            except HomeAssistantError as err:
                self.last_error = str(err)
        self.preview_points = {"tree": tree, "hue": hue}
        self.preview_tree, self.preview_hue, self.preview_leds = {}, None, None
        return self.preview_points

    def preview_draft(self, show: dict) -> None:
        self.preview_show = show
        self.preview_tree, self.preview_hue, self.preview_leds = {}, None, None

    def preview_frame(self, t: float) -> dict:
        show, pts = self.preview_show, self.preview_points
        if not show or pts is None:
            return {"tree": {}, "hue": []}
        if self.preview_last_t is not None and (t < self.preview_last_t - 0.05 or t > self.preview_last_t + 1.0):
            self.preview_tree, self.preview_hue, self.preview_leds = {}, None, None   # seek
        self.preview_last_t = t
        tl = None
        if not self.preview_tree and pts["tree"]:
            tl = Timeline(show)
            strings = order_tree(show, tree_points(pts["tree"]))
            self.preview_tree = {k: LaneRenderer(show, "tree", v, tl, k) for k, v in strings.items()}
        if self.preview_hue is None and pts["hue"]:
            tl = tl or Timeline(show)
            self.preview_hue = LaneRenderer(show, "hue", hue_points(pts["hue"], show), tl, "hue")
            self.preview_dark = hue_skip(show, pts["hue"])
        if self.preview_leds is None and (show.get("leds") or {}).get("entities"):
            self.preview_leds = LaneRenderer(show, "leds", led_points(show), tl or Timeline(show), "leds")
        hue = []
        if self.preview_hue:
            hue = [
                "000000" if ch["id"] in self.preview_dark else _hex1(c)
                for ch, c in zip(pts["hue"], self.preview_hue.render(t))
            ]
        return {
            "tree": {k: _hex(r.render(t)) for k, r in self.preview_tree.items()},
            "hue": hue,
            "leds": [_hex1(c) for c in self.preview_leds.render(t)] if self.preview_leds else [],
        }


def _led_call(c, last: tuple, period: float):
    """light service call for one colour, or None if it hasn't changed enough.
    Returns (service, data, state) where state is what we remember as sent."""
    v = max(c)
    if v < 8:
        if last[0] == "off":
            return None
        return "turn_off", {"transition": 0}, ("off",)
    rgb = tuple(int(round(x * 255 / v)) for x in c)
    bri = int(round(v))
    if last[0] == "on":
        _, lrgb, lbri = last
        if abs(bri - lbri) < 10 and max(abs(a - b) for a, b in zip(rgb, lrgb)) < 16:
            return None
        # jumps up (a note) are instant, the rest glides to the next frame
        tr = 0 if bri - lbri > 60 else round(period, 3)
    else:
        tr = 0
    return "turn_on", {"rgb_color": list(rgb), "brightness": bri, "transition": tr}, ("on", rgb, bri)


def _hex1(c) -> str:
    return "%02x%02x%02x" % (int(c[0]), int(c[1]), int(c[2]))


def _hex(cols) -> str:
    return "".join(_hex1(c) for c in cols)
