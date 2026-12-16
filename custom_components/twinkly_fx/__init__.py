"""Twinkly FX: realtime effects on top of the core Twinkly integration.

Service twinkly_fx.play streams an effect to the targeted Twinkly lights, then
restores each light's previous mode. A new play while one runs takes over
seamlessly (no restore in between); twinkly_fx.stop ends it early.
Service twinkly_fx.dial points a swoosh at a dial position; repeated calls only
move the target of the running session.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from pathlib import Path
import logging
import math
import socket

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import color as color_util

from .const import (
    ATTR_DURATION,
    ATTR_EFFECT,
    ATTR_HOLD,
    ATTR_LINGER,
    ATTR_ONLY_IF_ON,
    ATTR_PALETTE,
    ATTR_POSITION,
    BLACK_FADE,
    DEFAULT_DURATION,
    DEFAULT_HOLD,
    DEFAULT_LINGER,
    DOMAIN,
    FADE_IN,
    FADE_IN_STEPS,
    FPS,
    MOVIE_FADE,
    MOVIE_NAME,
    SERVICE_DIAL,
    SERVICE_PLAY,
    SERVICE_STOP,
    SERVICE_UPLOAD_MOVIE,
    WATCH_INTERVAL,
)
from .bindings import BINDINGS_SCHEMA, Bindings
from .device import TwinklyDevice, TwinklyFxError
from . import ws
from .pixelblaze import PatternError, PixelblazeEngine, pixel_maps
from .store import PatternStore
from .show_manager import ShowManager
from . import show_ws
from .effects import EFFECTS, MOVIES, LiveState, LiveTree, WarmTwinkle

_LOGGER = logging.getLogger(__name__)

# A live session that has sent no frame for this long (or for its linger, if
# longer) is stale: something failed between going live and streaming.
STALE_GRACE = 30.0

PLAY_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_EFFECT, default="sparkle_wave"): vol.In(list(EFFECTS)),
        vol.Optional(ATTR_DURATION, default=DEFAULT_DURATION): vol.All(
            vol.Coerce(float), vol.Range(min=1, max=60)
        ),
        vol.Optional(ATTR_ONLY_IF_ON, default=True): cv.boolean,
        vol.Optional(ATTR_PALETTE): vol.Any(None, cv.string, list),
        vol.Optional(ATTR_LINGER, default=DEFAULT_LINGER): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=3600)
        ),
    }
)


DIAL_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required(ATTR_POSITION): vol.Coerce(float),
        vol.Optional(ATTR_HOLD, default=DEFAULT_HOLD): vol.All(
            vol.Coerce(float), vol.Range(min=0.5, max=60)
        ),
        vol.Optional(ATTR_ONLY_IF_ON, default=True): cv.boolean,
        vol.Optional(ATTR_PALETTE): vol.Any(None, cv.string, list),
        vol.Optional(ATTR_LINGER, default=DEFAULT_LINGER): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=3600)
        ),
    }
)


PATTERN_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required("pattern"): cv.string,
        vol.Optional("bindings", default={}): BINDINGS_SCHEMA,
        vol.Optional("controls", default={}): dict,
        vol.Optional(ATTR_DURATION, default=0): vol.All(vol.Coerce(float), vol.Range(min=0, max=86400)),
        vol.Optional(ATTR_ONLY_IF_ON, default=True): cv.boolean,
        vol.Optional(ATTR_PALETTE): vol.Any(None, cv.string, list),
        vol.Optional(ATTR_LINGER, default=DEFAULT_LINGER): vol.All(
            vol.Coerce(float), vol.Range(min=0, max=3600)
        ),
    }
)

PULSE_SCHEMA = vol.Schema({vol.Required("name"): cv.string})

PLAY_SHOW_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required("show"): cv.string,
        vol.Optional("start", default=0.0): vol.All(vol.Coerce(float), vol.Range(min=0, max=3600)),
        vol.Optional("media", default=True): cv.boolean,
        vol.Optional("wait", default=False): cv.boolean,
        vol.Optional(ATTR_PALETTE): vol.Any(None, cv.string, list),
    }
)
STOP_SHOW_SCHEMA = vol.Schema({vol.Optional("stop_media", default=True): cv.boolean})
HUE_PAIR_SCHEMA = vol.Schema({vol.Optional("host"): cv.string})


UPLOAD_SCHEMA = cv.make_entity_service_schema(
    {
        vol.Required("movie", default="warm_twinkle"): vol.In(list(MOVIES)),
        vol.Optional(ATTR_PALETTE): vol.Any(None, cv.string, list),
    }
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


def _palette(value) -> list[tuple[int, int, int]] | None:
    """'red, #ffaa00, 0 128 0' or a list of those -> RGB tuples. Empty -> None."""
    if value is None:
        return None
    items = value if isinstance(value, list) else str(value).replace(";", ",").split(",")
    out = []
    for item in items:
        if isinstance(item, (list, tuple)) and len(item) == 3:
            out.append(tuple(max(0, min(255, int(c))) for c in item))
            continue
        name = str(item).strip()
        if not name or name.lower() in ("unknown", "unavailable"):
            continue
        if name.startswith("#") and len(name) == 7:
            out.append(tuple(int(name[i : i + 2], 16) for i in (1, 3, 5)))
            continue
        parts = name.split()
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            out.append(tuple(max(0, min(255, int(p))) for p in parts))
            continue
        try:
            out.append(tuple(color_util.color_name_to_rgb(name.lower())))
        except ValueError as err:
            raise ServiceValidationError(f"Unknown colour '{name}'") from err
    return out or None


def _angles(devs: list[TwinklyDevice]) -> dict[str, list[float] | None]:
    """Per-string LED angle around the trunk, 0..1 turns (layout x/z around the
    centre of all mapped LEDs). None for strings without a layout."""
    pts = [(c.get("x", 0), c.get("z", 0)) for d in devs if d.coords for c in d.coords]
    if not pts:
        return {d.host: None for d in devs}
    cx = sum(p[0] for p in pts) / len(pts)
    cz = sum(p[1] for p in pts) / len(pts)
    if max(abs(p[0] - cx) + abs(p[1] - cz) for p in pts) < 1e-6:
        return {d.host: None for d in devs}   # flat 2D layout: no angle to use
    return {
        d.host: (
            [(math.atan2(c.get("z", 0) - cz, c.get("x", 0) - cx) / math.tau) % 1.0 for c in d.coords]
            if d.coords
            else None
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
        # how each string goes back when an effect ends: "movie" = crossfade into our
        # own movie (seamless), "black" = fade to black, then fade the old mode in
        self.handover: dict[str, str] = {}
        self.task: asyncio.Task | None = None
        self.fx = None
        self.live: LiveState | None = None
        self._lock = asyncio.Lock()
        self._superseded = False
        self.bindings: Bindings | None = None
        self.engine = PixelblazeEngine()
        self.store: PatternStore | None = None
        self.pump: asyncio.Task | None = None

    def _device(self, host: str) -> TwinklyDevice:
        if host not in self.devices:
            self.devices[host] = TwinklyDevice(self.hass, host)
        dev = self.devices[host]
        dev.shared = self._core_client(host)  # re-read: the core entry may have reloaded
        return dev

    def _core_client(self, host: str):
        entries = getattr(self.hass, "config_entries", None)
        for entry in entries.async_entries("twinkly") if entries else ():
            if entry.data.get(CONF_HOST) == host:
                return getattr(getattr(entry, "runtime_data", None), "client", None)
        return None

    async def _watch(self, devs: list[TwinklyDevice], fx=None) -> None:
        """While an effect streams: keep the tokens valid (a 401 re-logs in, and the
        UDP frames pick up the new token) and put a string that dropped out of
        realtime (rt timeout, group sync) back in. A string switched off stays off."""
        while True:
            await asyncio.sleep(WATCH_INTERVAL)
            off = 0
            for d in devs:
                try:
                    mode = await d.get_mode()
                    if mode == "off":
                        off += 1
                        self.saved_modes[d.host] = "off"
                    elif mode != "rt":
                        _LOGGER.debug("%s left realtime (%s), back in", d.name, mode)
                        await d.set_mode("rt")
                except TwinklyFxError as err:
                    _LOGGER.debug("watch %s: %s", d.host, err)
            state = getattr(fx, "state", None)
            if off == len(devs) and state is not None:
                _LOGGER.debug("all strings switched off, ending the live tree")
                state.stop_now = True
                return

    async def play(
        self, hosts: list[str], effect: str, duration: float, only_if_on: bool, palette=None,
        linger: float = DEFAULT_LINGER,
    ) -> None:
        if effect == "sparkle_wave":
            # a wave is an input to the live tree: every call adds one more
            await self._live(hosts, only_if_on, palette, linger, lambda st, now: st.add_wave(now, linger))
            return
        await self._start(
            hosts, only_if_on, lambda devs: EFFECTS[effect](_heights(devs), duration, palette), effect
        )

    async def dial(
        self, hosts: list[str], position: float, hold: float, only_if_on: bool, palette=None,
        linger: float = DEFAULT_LINGER,
    ) -> None:
        """Point the swoosh at `position` (turns)."""
        await self._live(
            hosts, only_if_on, palette, linger, lambda st, now: st.update(position, hold, now, linger)
        )

    async def maps_for(self, hosts: list[str]) -> tuple[list[TwinklyDevice], dict]:
        """Prepared devices and their Pixelblaze pixel maps (0..1 world units)."""
        devs = [self._device(h) for h in hosts]
        try:
            await asyncio.gather(*(d.async_prepare() for d in devs))
        except TwinklyFxError as err:
            raise HomeAssistantError(str(err)) from err
        return devs, pixel_maps(devs, _heights(devs), _angles(devs))

    async def play_pattern(
        self, hosts: list[str], source: str, bindings: dict, duration: float, only_if_on: bool,
        palette=None, linger: float = DEFAULT_LINGER, controls: dict | None = None,
        fakes: dict[str, float] | None = None,
    ) -> None:
        """Run a Pixelblaze pattern as the base layer of the live tree. It is compiled
        (and its controls set) before the tree is touched, so a broken pattern
        never interrupts what the tree is showing."""
        _, maps = await self.maps_for(hosts)
        binds = Bindings(self.hass, bindings)
        binds.overrides = dict(fakes or {})
        try:
            ctl = await self.engine.load(source, maps)
            for c in ctl:
                if controls and c["name"] in controls:
                    v = controls[c["name"]]
                    await self.engine.control(c["name"], v if isinstance(v, list) else [v])
        except PatternError as err:
            binds.close()
            raise ServiceValidationError(f"Pattern: {err}") from err
        old, self.bindings = self.bindings, binds
        if old:
            old.close()
        if self.pump and not self.pump.done():
            self.pump.cancel()
        await self._live(
            hosts, only_if_on, palette, linger,
            lambda st, now: st.set_pattern(now, duration, linger),
        )
        st = self.live
        if st is not None and not st.ended and st.pattern_active:
            self.pump = self.hass.async_create_background_task(
                self._pump(st, binds), f"{DOMAIN}_pattern"
            )

    async def _pump(self, st: LiveState, binds: Bindings) -> None:
        """Pull frames from the pattern engine into the live scene, up to 30 fps.
        If the engine is slower, the tree keeps the last frame (no stalls)."""
        loop = asyncio.get_running_loop()
        start = last = loop.time()
        period = 1 / 30
        try:
            while st is self.live and st.pattern_active and not st.ended:
                now = loop.time()
                if now >= st.pattern_until:
                    await asyncio.sleep(0.1)   # fading out on the last frame
                    continue
                st.pattern_frame = await self.engine.frame(now - start, (now - last) * 1000, binds.values())
                last = now
                await asyncio.sleep(max(0.0, now + period - loop.time()))
        except PatternError as err:
            _LOGGER.warning("Pattern stopped: %s", err)
            st.pattern_error = str(err)
            st.clear_pattern(loop.time())

    def stop_pattern(self) -> None:
        if self.pump and not self.pump.done():
            self.pump.cancel()
        if self.live and not self.live.ended:
            self.live.clear_pattern(asyncio.get_running_loop().time())

    def fire_pulse(self, name: str) -> None:
        if self.bindings:
            self.bindings.fire(name)

    def _streaming(self, st: LiveState) -> bool:
        """True while a task is streaming this live state to the strings."""
        return (
            self.task is not None and not self.task.done()
            and getattr(self.fx, "state", None) is st
        )

    def reap_stale(self) -> None:
        """Watchdog: end a live state that claims to be live but streams nothing.

        A session is live from the first input until its task hands back. If the
        start fails in between, or the stream stalls, nothing would ever end it
        and every later play/dial call would only update a state nobody renders."""
        st = self.live
        if st is None or st.ended:
            return
        now = asyncio.get_running_loop().time()
        if not self._streaming(st) and not self._lock.locked():
            reason = "no effect task is streaming it"
        else:
            quiet = now - (st.last_frame if st.last_frame is not None else st.started)
            if quiet <= max(st.linger, STALE_GRACE):
                return
            reason = f"no frame sent for {quiet:.0f} s"
        _LOGGER.warning("Live session on %s was stuck (%s); resetting it", ", ".join(st.hosts), reason)
        st.ended = True
        if self._streaming(st):
            self.task.cancel()   # its finally restores the strings

    async def _live(self, hosts, only_if_on: bool, palette, linger: float, apply) -> None:
        """Feed an input to the live tree. While a session runs this only updates
        the shared state: no HTTP, so it can be called many times a second. Starts
        a session (realtime mode) when none is running."""
        loop = asyncio.get_running_loop()
        now = loop.time()
        self.reap_stale()
        st = self.live
        if st and st.hosts == tuple(hosts):
            if not st.ended:
                apply(st, now)
                return
            if now < st.dormant_until:   # strings were off (or failed) a moment ago
                _LOGGER.debug("Ignoring input: the last start on %s ended %.1f s ago", ", ".join(hosts), now - (st.dormant_until - 2.0))
                return
        st = LiveState(hosts, now, linger)
        apply(st, now)
        self.live = st
        try:
            await self._start(
                hosts,
                only_if_on,
                lambda devs: LiveTree(_heights(devs), _angles(devs), st, loop.time, palette),
                "live",
            )
        finally:
            # whatever happened (all strings off, a light timed out, cancelled):
            # a state no task streams must not stay live
            if not self._streaming(st):
                st.ended = True
                st.dormant_until = loop.time() + 2.0

    async def _prepare(self, hosts: list[str]) -> list[TwinklyDevice]:
        """Prepared devices for `hosts`. A string that does not answer is skipped
        (with a warning) so the others still play; none answering is an error."""
        devs = [self._device(h) for h in hosts]
        results = await asyncio.gather(*(d.async_prepare() for d in devs), return_exceptions=True)
        ok: list[TwinklyDevice] = []
        for d, res in zip(devs, results):
            if isinstance(res, TwinklyFxError):
                _LOGGER.warning("Twinkly %s is not responding, playing without it: %s", d.host, res)
            elif isinstance(res, BaseException):
                raise res
            else:
                ok.append(d)
        if not ok:
            raise HomeAssistantError(f"No Twinkly light responded ({', '.join(hosts)})")
        return ok

    async def _start(self, hosts: list[str], only_if_on: bool, make_fx, name: str) -> None:
        async with self._lock:
            _LOGGER.debug("Starting %s on %s", name, ", ".join(hosts))
            devs = await self._prepare(hosts)
            ready = [d.host for d in devs]

            # take over a running effect without restoring in between
            superseded = False
            if self.task and not self.task.done():
                superseded = True
                self._superseded = True
                self.task.cancel()
                with suppress(asyncio.CancelledError):
                    await self.task
                self._superseded = False
                # strings that were in the old effect but not in this one: restore now
                for host in [h for h in self.saved_modes if h not in ready]:
                    await self._restore_one(host)

            added: list[str] = []   # saved this call; never switched to realtime
            started = False
            try:
                active: list[TwinklyDevice] = []
                unresponsive: list[str] = []
                for d in devs:
                    if d.host not in self.saved_modes:
                        try:
                            mode = await d.get_mode()
                        except TwinklyFxError as err:
                            _LOGGER.warning("Twinkly %s did not report its mode, playing without it: %s", d.host, err)
                            unresponsive.append(d.host)
                            continue
                        if mode == "rt":
                            mode = "movie"
                        if only_if_on and mode == "off":
                            _LOGGER.debug("%s is off, skipping", d.name)
                            continue
                        self.saved_modes[d.host] = mode
                        self.handover[d.host] = "black"
                        added.append(d.host)
                        if mode == "movie":
                            movie = await d.current_movie_name()
                            # Gen1 has a single slot, assumed to hold our uploaded movie
                            if movie is None or MOVIE_NAME.lower() in movie.lower():
                                self.handover[d.host] = "movie"
                    active.append(d)
                if not active:
                    self.fx = None
                    if unresponsive and len(unresponsive) == len(devs):
                        raise HomeAssistantError(f"No Twinkly light responded ({', '.join(unresponsive)})")
                    _LOGGER.debug("Nothing to play %s on: every string is off", name)
                    return

                self.fx = make_fx(active)
                self.task = self.hass.async_create_background_task(
                    self._run(active, self.fx, name), f"{DOMAIN}_{name}"
                )
                started = True
                _LOGGER.debug("Playing %s on %s", name, ", ".join(d.host for d in active))
            finally:
                if not started:
                    for host in added:   # untouched: just forget what we saved
                        self.saved_modes.pop(host, None)
                        self.handover.pop(host, None)
                    if superseded and self.saved_modes:
                        # the old effect left these in realtime: give them back
                        await asyncio.gather(*(self._restore_one(h) for h in list(self.saved_modes)))

    async def upload_movie(self, hosts: list[str], movie: str, palette=None) -> None:
        """Render a looping effect and store it on the strings as their movie."""
        await self.stop()
        devs = [self._device(h) for h in hosts]
        try:
            await asyncio.gather(*(d.async_prepare() for d in devs))
            name, cls = MOVIES[movie]
            fx = cls(_heights(devs), 0.0, palette)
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
        if self.pump and not self.pump.done():
            self.pump.cancel()
        if self.task and not self.task.done():
            _LOGGER.debug("Stopping the running effect")
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        if self.live and not self.live.ended:
            # nothing streams it any more: stop means not live, whatever state it was in
            _LOGGER.debug("Clearing the live session on %s", ", ".join(self.live.hosts))
            self.live.ended = True

    async def _run(self, devs: list[TwinklyDevice], fx, name: str) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        watch = None
        state = getattr(fx, "state", None)
        try:
            await asyncio.gather(*(d.set_mode("rt") for d in devs))
            watch = self.hass.async_create_background_task(self._watch(devs, fx), f"{DOMAIN}_watch")

            fps = getattr(fx, "fps", FPS)
            loop = asyncio.get_running_loop()
            start, frame = loop.time(), 0
            while not fx.done(t := loop.time() - start):
                frames = fx.render(t)
                for d in devs:
                    d.send(sock, frames[d.host])
                if state is not None:
                    state.last_frame = loop.time()
                frame += 1
                await asyncio.sleep(max(0.0, start + frame / fps - loop.time()))
            if not getattr(getattr(fx, "state", None), "stop_now", False):
                await self._handover(devs, fx, sock, t, fps)
        except TwinklyFxError as err:
            _LOGGER.warning("Effect %s failed: %s", name, err)
        except Exception:
            _LOGGER.exception("Effect %s crashed", name)
        finally:
            if watch is not None:
                watch.cancel()
            sock.close()
            if state is not None:
                state.ended = True
            _LOGGER.debug("Effect %s ended%s", name, " (taken over)" if self._superseded else "")
            if not self._superseded:
                # together, so a sync group starts its movie at the same moment
                await asyncio.gather(*(self._restore_one(h) for h in list(self.saved_modes)))

    async def _handover(self, devs: list[TwinklyDevice], fx, sock, t_end: float, fps: int) -> None:
        """Fade the end of an effect into what the strings show next.

        Strings going back to our own movie get a crossfade into the movie's last
        second, so the final realtime frame is the movie's first frame: switching to
        movie mode (which starts the movie at frame 0) is then invisible. Other
        strings fade to black; _restore_one fades their mode in with brightness."""
        kinds = {d.host: self.handover.get(d.host, "black") for d in devs}
        to_movie = "movie" in kinds.values()
        length = MOVIE_FADE if to_movie else BLACK_FADE
        loop = asyncio.get_running_loop()
        start, frame = loop.time(), 0
        while True:
            s = min(length, loop.time() - start)
            a = s / length
            a = a * a * (3 - 2 * a)  # smoothstep
            cur = fx.render(t_end + s)
            # movie time runs up to the loop end, which equals movie frame 0
            tgt = WarmTwinkle.render(fx, (fx.loop - length + s) % fx.loop) if to_movie else None
            for d in devs:
                c = cur[d.host]
                if kinds[d.host] == "movie":
                    g = tgt[d.host]
                    px = [
                        (
                            round(p[0] + (q[0] - p[0]) * a),
                            round(p[1] + (q[1] - p[1]) * a),
                            round(p[2] + (q[2] - p[2]) * a),
                        )
                        for p, q in zip(c, g)
                    ]
                else:
                    k = 1.0 - a
                    px = [(round(p[0] * k), round(p[1] * k), round(p[2] * k)) for p in c]
                d.send(sock, px)
            if s >= length:
                return
            frame += 1
            await asyncio.sleep(max(0.0, start + frame / fps - loop.time()))

    async def _restore_one(self, host: str) -> None:
        mode = self.saved_modes.pop(host, "movie")
        kind = self.handover.pop(host, "black")
        dev = self.devices[host]
        if kind == "movie" or mode == "off":
            try:
                await dev.set_mode(mode)
            except TwinklyFxError as err:
                _LOGGER.warning("Could not restore %s to %s: %s", host, mode, err)
            return
        # came from black: switch at brightness 0, then fade the old mode in
        try:
            level = await dev.get_brightness()
        except TwinklyFxError:
            level = None
        try:
            if level is not None:
                await dev.set_brightness(0)
            await dev.set_mode(mode)
            if level is not None:
                for i in range(1, FADE_IN_STEPS + 1):
                    await asyncio.sleep(FADE_IN / FADE_IN_STEPS)
                    await dev.set_brightness(round(level * (i / FADE_IN_STEPS) ** 2))
        except asyncio.CancelledError:
            if level is not None:
                with suppress(TwinklyFxError):
                    await dev.set_brightness(level)
            raise
        except TwinklyFxError as err:
            _LOGGER.warning("Could not restore %s to %s: %s", host, mode, err)
            if level is not None:
                with suppress(TwinklyFxError):
                    await dev.set_brightness(level)


PANEL_URL = "twinkly-fx"
STATIC_URL = "/twinkly_fx_static"


async def _setup_panel(hass: HomeAssistant) -> None:
    from homeassistant.components import panel_custom
    from homeassistant.components.http import StaticPathConfig

    data = hass.data.setdefault(DOMAIN, {})
    if not data.get("static"):
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "frontend"), cache_headers=False)]
        )
        ws.async_register(hass)
        show_ws.async_register(hass)
        data["static"] = True
    version = (await hass.async_add_executor_job(
        (Path(__file__).parent / "manifest.json").read_text
    )).split('"version"')[1].split('"')[1]
    await panel_custom.async_register_panel(
        hass,
        webcomponent_name="twinkly-fx-panel",
        frontend_url_path=PANEL_URL,
        module_url=f"{STATIC_URL}/panel.js?v={version}",
        sidebar_title="Tree FX",
        sidebar_icon="mdi:pine-tree",
        require_admin=True,
        config={},
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    runner = FxRunner(hass)
    entry.runtime_data = runner
    runner.store = PatternStore(hass)
    await runner.store.async_load()
    hass.data.setdefault(DOMAIN, {})["runner"] = runner
    shows = ShowManager(hass, runner)
    await shows.async_load()
    hass.data[DOMAIN]["shows"] = shows
    await _setup_panel(hass)

    async def handle_play(call: ServiceCall) -> None:
        hosts = _hosts_for(hass, _target_entities(hass, call))
        if not hosts:
            raise ServiceValidationError("No Twinkly lights in the target")
        await runner.play(
            hosts, call.data[ATTR_EFFECT], call.data[ATTR_DURATION], call.data[ATTR_ONLY_IF_ON],
            _palette(call.data.get(ATTR_PALETTE)), call.data[ATTR_LINGER],
        )

    async def handle_dial(call: ServiceCall) -> None:
        hosts = _hosts_for(hass, _target_entities(hass, call))
        if not hosts:
            raise ServiceValidationError("No Twinkly lights in the target")
        await runner.dial(
            hosts, call.data[ATTR_POSITION], call.data[ATTR_HOLD], call.data[ATTR_ONLY_IF_ON],
            _palette(call.data.get(ATTR_PALETTE)), call.data[ATTR_LINGER],
        )

    async def handle_stop(call: ServiceCall) -> None:
        await runner.stop()

    async def handle_pattern(call: ServiceCall) -> None:
        hosts = _hosts_for(hass, _target_entities(hass, call))
        if not hosts:
            raise ServiceValidationError("No Twinkly lights in the target")
        ref = call.data["pattern"]
        saved = runner.store.find(ref) if "\n" not in ref and len(ref) <= 80 else None
        source = saved["source"] if saved else ref
        bindings = {**(saved or {}).get("bindings", {}), **call.data["bindings"]}
        controls = {**(saved or {}).get("controls", {}), **call.data["controls"]}
        await runner.play_pattern(
            hosts, source, bindings, call.data[ATTR_DURATION], call.data[ATTR_ONLY_IF_ON],
            _palette(call.data.get(ATTR_PALETTE)), call.data[ATTR_LINGER], controls,
        )

    async def handle_stop_pattern(call: ServiceCall) -> None:
        runner.stop_pattern()

    async def handle_pulse(call: ServiceCall) -> None:
        runner.fire_pulse(call.data["name"])

    async def handle_upload(call: ServiceCall) -> None:
        hosts = _hosts_for(hass, _target_entities(hass, call))
        if not hosts:
            raise ServiceValidationError("No Twinkly lights in the target")
        await runner.upload_movie(hosts, call.data["movie"], _palette(call.data.get(ATTR_PALETTE)))

    hass.services.async_register(DOMAIN, SERVICE_PLAY, handle_play, schema=PLAY_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_DIAL, handle_dial, schema=DIAL_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_STOP, handle_stop)
    hass.services.async_register(DOMAIN, SERVICE_UPLOAD_MOVIE, handle_upload, schema=UPLOAD_SCHEMA)
    hass.services.async_register(DOMAIN, "play_pattern", handle_pattern, schema=PATTERN_SCHEMA)
    hass.services.async_register(DOMAIN, "stop_pattern", handle_stop_pattern)
    hass.services.async_register(DOMAIN, "pulse", handle_pulse, schema=PULSE_SCHEMA)

    async def handle_play_show(call: ServiceCall) -> None:
        ents = _target_entities(hass, call)
        hosts = _hosts_for(hass, ents or set(ws.twinkly_lights(hass)))
        await shows.play(
            call.data["show"], hosts, call.data["start"], call.data["media"],
            _palette(call.data.get(ATTR_PALETTE)), call.data["wait"],
        )

    async def handle_stop_show(call: ServiceCall) -> None:
        await shows.stop(call.data["stop_media"])

    async def handle_hue_pair(call: ServiceCall) -> None:
        from homeassistant.components import persistent_notification

        ok = await shows.hue.pair(call.data.get("host"))
        persistent_notification.async_create(
            hass,
            "Paired with the Hue bridge: shows can now stream to your entertainment areas."
            if ok else "Hue pairing timed out: nobody pressed the bridge's link button within 90 s.",
            title="Twinkly FX", notification_id="twinkly_fx_hue_pair",
        )

    hass.services.async_register(DOMAIN, "play_show", handle_play_show, schema=PLAY_SHOW_SCHEMA)
    hass.services.async_register(DOMAIN, "stop_show", handle_stop_show, schema=STOP_SHOW_SCHEMA)
    hass.services.async_register(DOMAIN, "hue_pair", handle_hue_pair, schema=HUE_PAIR_SCHEMA)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    shows = hass.data.get(DOMAIN, {}).pop("shows", None)
    if shows:
        await shows.stop()
    await entry.runtime_data.stop()
    hass.services.async_remove(DOMAIN, SERVICE_PLAY)
    hass.services.async_remove(DOMAIN, SERVICE_DIAL)
    hass.services.async_remove(DOMAIN, SERVICE_STOP)
    hass.services.async_remove(DOMAIN, SERVICE_UPLOAD_MOVIE)
    for name in ("play_pattern", "stop_pattern", "pulse", "play_show", "stop_show", "hue_pair"):
        hass.services.async_remove(DOMAIN, name)
    if entry.runtime_data.bindings:
        entry.runtime_data.bindings.close()
    await entry.runtime_data.engine.kill()
    from homeassistant.components import frontend

    frontend.async_remove_panel(hass, PANEL_URL)
    data = hass.data.get(DOMAIN, {})
    data.pop("runner", None)
    if "preview" in data:
        await data["preview"].stop()
    return True
