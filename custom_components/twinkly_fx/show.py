"""Light shows: a timeline of cues, played in sync with a song.

A show is JSON (kept in .storage/twinkly_fx.shows, edited in the Tree FX panel):

  media     what to play, on which speaker
  latency   s; positive = lights later (to match the speaker's output delay)
  duration  s, song length
  grid      {start, bar, beats}: the beat grid, for effects that follow the beat
  tracks    {name: [times]}: markers (hits, bass, ...) effects can fire on
  env       {low, mid, high, all}: loudness envelopes at ENV_RATE Hz, 0..1
  hue       {area, skip}: the Hue entertainment area to stream to; `skip` (channel ids or
            names) stay dark
  leds      {entities, off, fps}: Home Assistant lights driven as their own lane (e.g. the
            NFC reader's LEDs); `off` are lights switched off during the show
  order     [[ref, ...], ...]: where the lights are in the room, one slot per place, in
            physical order. A ref is "tree", "hue:<channel id or name>" or
            "leds:<index or entity_id>". Effects like step and walk use it.
  cues      [{id, lane: tree|hue|leds, start, end, effect, params}]

Both lanes use the same effect library: every light is a point (x, y, z) in
0..1 with y up, the tree's LEDs from its 3D map and the Hue lights from their
entertainment-area positions. So "rise" fills the tree from the bottom and the
room's lights from the floor up, and a "chase" runs around the tree or around
the room. Cues in one lane that overlap add up.
"""

from __future__ import annotations

import asyncio
from bisect import bisect_left, bisect_right
import logging
import math
import random
from typing import Callable

from .effects import WarmTwinkle

_LOGGER = logging.getLogger(__name__)

ENV_RATE = 20  # envelope samples per second
TAU = 2 * math.pi
Color = tuple[float, float, float]


# ---------------------------------------------------------------- helpers
def parse_color(c) -> Color:
    if isinstance(c, (list, tuple)) and len(c) == 3:
        return tuple(float(v) for v in c)
    s = str(c).strip().lstrip("#")
    if len(s) == 6:
        return tuple(float(int(s[i:i + 2], 16)) for i in (0, 2, 4))
    return (255.0, 255.0, 255.0)


def colors(p, key="colors", default=("#ffffff",)) -> list[Color]:
    v = p.get(key) or p.get("color") or default
    if isinstance(v, str):
        v = [x for x in v.replace(";", ",").split(",") if x.strip()]
    return [parse_color(c) for c in v] or [(255.0, 255.0, 255.0)]


def mix(a: Color, b: Color, k: float) -> Color:
    return (a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k)


def ramp(cols: list[Color], x: float) -> Color:
    """Colour along a list of colours, x in 0..1."""
    if len(cols) == 1:
        return cols[0]
    x = min(max(x, 0.0), 1.0) * (len(cols) - 1)
    i = min(int(x), len(cols) - 2)
    return mix(cols[i], cols[i + 1], x - i)


def smooth(x: float) -> float:
    x = min(max(x, 0.0), 1.0)
    return x * x * (3 - 2 * x)


class Point:
    __slots__ = ("x", "y", "z", "a", "r", "o")

    def __init__(self, x: float, y: float, z: float) -> None:
        self.x, self.y, self.z = x, y, z
        self.a = (math.atan2(z - 0.5, x - 0.5) / TAU) % 1.0   # angle around the centre, turns
        self.r = math.hypot(x - 0.5, z - 0.5) * 2              # distance from the centre axis
        self.o: int | None = None                              # slot in the show's `order`


def _norm(s) -> str:
    return str(s).strip().lower()


def apply_order(show: dict, points: list[Point], refs: list[list[str]]) -> list[Point]:
    """Give each point its slot in show["order"]. refs[i] are the names point i
    answers to (e.g. ["hue:3", "hue:signe couch"])."""
    slot_of: dict[str, int] = {}
    for i, slot in enumerate(show.get("order") or []):
        for ref in ([slot] if isinstance(slot, str) else slot):
            slot_of.setdefault(_norm(ref), i)
    for pt, names in zip(points, refs):
        pt.o = next((slot_of[_norm(n)] for n in names if _norm(n) in slot_of), None)
    return points


# ---------------------------------------------------------------- timing context
class Timeline:
    """Song-wide timing data shared by all effects."""

    def __init__(self, show: dict) -> None:
        g = show.get("grid") or {}
        self.duration = float(show.get("duration", 0))
        self.g_start = float(g.get("start", 0.0))
        self.bar = float(g.get("bar", 2.0))
        self.beats = int(g.get("beats", 4))
        self.tracks = {k: sorted(float(t) for t in v) for k, v in (show.get("tracks") or {}).items()}
        n = int(self.duration / (self.bar / self.beats)) + 2 if self.bar > 0 else 0
        beat = self.bar / self.beats if self.beats else self.bar
        self.tracks.setdefault("beat", [self.g_start + i * beat for i in range(n)])
        self.tracks.setdefault("bar", [self.g_start + i * self.bar for i in range(n // max(1, self.beats) + 1)])
        self.env = {k: list(v) for k, v in (show.get("env") or {}).items()}
        self.nslots = len(show.get("order") or [])

    def level(self, band: str, t: float) -> float:
        v = self.env.get(band) or self.env.get("all")
        if not v:
            return 1.0
        x = t * ENV_RATE
        i = int(x)
        if i < 0:
            return v[0]
        if i >= len(v) - 1:
            return v[-1]
        return v[i] + (v[i + 1] - v[i]) * (x - i)

    def markers(self, track: str, a: float, b: float) -> list[float]:
        m = self.tracks.get(track) or []
        return m[bisect_left(m, a):bisect_right(m, b)]

    def last_marker(self, track: str, t: float, since: float) -> float | None:
        m = self.tracks.get(track) or []
        i = bisect_right(m, t) - 1
        return m[i] if i >= 0 and m[i] >= since else None

    def bar_phase(self, t: float) -> float:
        return (t - self.g_start) / self.bar if self.bar > 0 else t


# ---------------------------------------------------------------- effects
class Effect:
    """Base: render(t, lt) -> colours per point. t = song time, lt = time since the
    cue started. Subclasses fill `out`."""

    def __init__(self, cue: dict, points: list[Point], tl: Timeline, seed: int) -> None:
        self.cue, self.p, self.points, self.tl = cue, cue.get("params") or {}, points, tl
        self.start, self.end = float(cue["start"]), float(cue["end"])
        self.dur = max(1e-3, self.end - self.start)
        self.rng = random.Random(seed)
        self.n = len(points)

    def render(self, t: float, lt: float) -> list[Color]:
        raise NotImplementedError


class Solid(Effect):
    """One colour, or a gradient bottom to top (colors: list)."""

    def render(self, t, lt):
        cols = colors(self.p)
        return [ramp(cols, pt.y) for pt in self.points]


class Sparkle(Effect):
    """Random sparkles that fade out. density = new sparkles per second per 100 lights;
    with `on` (a track) every marker also sets off `burst` sparkles at once."""

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.v = [0.0] * self.n
        self.c = [0] * self.n
        self.cols = colors(self.p, default=("#fff0c8",))
        self.last_t = None

    def render(self, t, lt):
        dt = 0.0 if self.last_t is None else min(0.2, max(0.0, t - self.last_t))
        decay = float(self.p.get("decay", 0.4))
        k = math.exp(-dt / max(0.02, decay)) if dt else 1.0
        self.v = [x * k for x in self.v]
        births = float(self.p.get("density", 8)) * self.n / 100 * dt
        track, burst = self.p.get("on"), int(self.p.get("burst", max(1, self.n // 8)))
        if track and self.last_t is not None:
            births += burst * len(self.tl.markers(track, self.last_t + 1e-6, t))
        low = float(self.p.get("min_height", 0.0))
        cand = [i for i, pt in enumerate(self.points) if pt.y >= low] or list(range(self.n))
        whole = int(births) + (1 if self.rng.random() < births - int(births) else 0)
        for _ in range(min(whole, self.n)):
            i = self.rng.choice(cand)
            self.v[i], self.c[i] = 1.0, self.rng.randrange(len(self.cols))
        self.last_t = t
        return [
            (self.cols[c][0] * v, self.cols[c][1] * v, self.cols[c][2] * v) if v > 0.004 else (0.0, 0.0, 0.0)
            for v, c in zip(self.v, self.c)
        ]


class Rise(Effect):
    """Light fills up from the bottom over the cue: colors run bottom to top,
    the level goes from `from` to `to` (heights 0..1), soft edge `edge`."""

    def render(self, t, lt):
        cols = colors(self.p, default=("#ff7a1a", "#ffd890"))
        a, b = float(self.p.get("from", 0.0)), float(self.p.get("to", 1.0))
        lvl = a + (b - a) * smooth(lt / self.dur)
        edge = max(0.01, float(self.p.get("edge", 0.12)))
        shimmer = float(self.p.get("shimmer", 0.25))
        out = []
        for i, pt in enumerate(self.points):
            k = smooth((lvl - pt.y) / edge + 0.5)
            if k <= 0:
                out.append((0.0, 0.0, 0.0))
                continue
            s = 1 - shimmer * 0.5 * (1 + math.sin(t * 7.0 + i * 2.39))
            c = ramp(cols, pt.y)
            out.append((c[0] * k * s, c[1] * k * s, c[2] * k * s))
        return out


class Flash(Effect):
    """Every marker of a track (or `beat` / `bar`) flashes, then decays.
    colors cycle per flash; `every` takes only every n-th marker."""

    def render(self, t, lt):
        cols = colors(self.p)
        track, decay = self.p.get("on", "beat"), max(0.02, float(self.p.get("decay", 0.25)))
        every = max(1, int(self.p.get("every", 1)))
        m = self.tl.tracks.get(track) or []
        i = bisect_right(m, t) - 1
        while i >= 0 and every > 1 and i % every:
            i -= 1
        if i < 0 or m[i] < self.start - 0.02:
            return [(0.0, 0.0, 0.0)] * self.n
        k = math.exp(-(t - m[i]) / decay)
        c = cols[i % len(cols)]
        return [(c[0] * k, c[1] * k, c[2] * k)] * self.n


class Spiral(Effect):
    """Stripes spiralling around the centre, `turns` per bar (follows the beat grid);
    `arms` stripes, `twist` turns bottom to top. colors alternate per arm."""

    def render(self, t, lt):
        cols = colors(self.p, default=("#c81e1e", "#fff0d8"))
        arms, twist = int(self.p.get("arms", 3)), float(self.p.get("twist", 1.0))
        turns = float(self.p.get("turns", 0.5))
        width = float(self.p.get("width", 0.5))
        ph = self.tl.bar_phase(t) * turns
        out = []
        for pt in self.points:
            x = (pt.a + pt.y * twist - ph) * arms
            arm = int(math.floor(x)) % arms
            f = x - math.floor(x)
            k = smooth((width - abs(f - 0.5) * 2) / 0.15 + 0.5) if width < 1 else 1.0
            c = cols[arm % len(cols)]
            out.append((c[0] * k, c[1] * k, c[2] * k))
        return out


class Wave(Effect):
    """A band of light rolls up (or `down`) on every marker of a track; each
    wave is independent, overlapping ones add up."""

    def render(self, t, lt):
        c = colors(self.p, default=("#fff0c8",))[0]
        track = self.p.get("on", "bar")
        travel = float(self.p.get("travel", 0.8))
        width = float(self.p.get("width", 0.1))
        down = bool(self.p.get("down", False))
        fronts = [(t - m) / travel * 1.3 - 0.15 for m in self.tl.markers(track, max(self.start, t - travel * 1.5), t)]
        out = []
        for pt in self.points:
            y = 1 - pt.y if down else pt.y
            k = sum(math.exp(-(((y - f) / width) ** 2)) for f in fronts)
            k = min(1.2, k)
            out.append((c[0] * k, c[1] * k, c[2] * k))
        return out


class Chase(Effect):
    """The lights split into `groups` slices around the centre (tree: around the
    trunk; room: around the middle of the room). Each marker lights the next
    slice, which then decays."""

    def render(self, t, lt):
        cols = colors(self.p)
        track, decay = self.p.get("on", "beat"), max(0.02, float(self.p.get("decay", 0.35)))
        groups = max(2, int(self.p.get("groups", 4)))
        m = self.tl.tracks.get(track) or []
        i = bisect_right(m, t) - 1
        lvl = [0.0] * groups
        col = [cols[0]] * groups
        j = i
        while j >= 0 and t - m[j] < decay * 5 and m[j] >= self.start - 0.02:
            g = j % groups
            if lvl[g] == 0.0:
                lvl[g] = math.exp(-(t - m[j]) / decay)
                col[g] = cols[j % len(cols)]
            j -= 1
        out = []
        for pt in self.points:
            g = int(pt.a * groups) % groups
            k = lvl[g]
            c = col[g]
            out.append((c[0] * k, c[1] * k, c[2] * k))
        return out


class Strobe(Effect):
    """Hard on/off at `rate` Hz (keep it short; people have eyes)."""

    def render(self, t, lt):
        c = colors(self.p)[0]
        on = (lt * float(self.p.get("rate", 8))) % 1.0 < float(self.p.get("duty", 0.3))
        return [c if on else (0.0, 0.0, 0.0)] * self.n


class Twinkle(Effect):
    """Calm warm twinkle: every light breathes on its own."""

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.ph = [(self.rng.uniform(0, TAU), self.rng.uniform(0.6, 1.6)) for _ in range(self.n)]

    def render(self, t, lt):
        cols = colors(self.p, default=("#ff9628",))
        depth = float(self.p.get("depth", 0.5))
        out = []
        for i, (ph, sp) in enumerate(self.ph):
            k = 1 - depth * 0.5 * (1 + math.sin(ph + t * sp * 2.2))
            c = cols[i % len(cols)]
            out.append((c[0] * k, c[1] * k, c[2] * k))
        return out


def _cycle(cols: list[Color], i: int) -> Color:
    return cols[i % len(cols)]


class Step(Effect):
    """Every marker lights the next light (or place) in order. along=lane: the lights
    of this lane, grouped by their place in the show's order (or one by one);
    along=all: the show's order across all lanes, so the k-th marker lights the k-th
    place wherever it is. hold: lights stay on; otherwise each fades over `fade` s."""

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.along_all = str(self.p.get("along", "lane")) == "all"
        if self.along_all:
            keys = list(range(self.tl.nslots))
            self.key = [pt.o for pt in self.points]
        else:
            if any(pt.o is not None for pt in self.points):   # lights not in the order sit out
                self.key = [pt.o for pt in self.points]
            else:
                self.key = list(range(self.n))
            keys = sorted({k for k in self.key if k is not None})
        if self.p.get("reverse"):
            keys.reverse()
        self.seq = keys or [None]

    def render(self, t, lt):
        cols = colors(self.p)
        track = self.p.get("on") or "beat"
        hold = bool(self.p.get("hold", False))
        fade = max(0.02, float(self.p.get("fade", 0.5)))
        ms = self.tl.markers(track, self.start - 0.02, t)
        if not hold:
            ms_i = [(i, m) for i, m in enumerate(ms) if t - m < fade]
        else:
            ms_i = list(enumerate(ms))
        lvl: dict = {}
        for i, m in ms_i:
            k = 1.0 if hold else 1.0 - (t - m) / fade
            key = self.seq[i % len(self.seq)]
            if k > lvl.get(key, (0.0, None))[0]:
                lvl[key] = (k, _cycle(cols, i))
        out = []
        for key in self.key:
            k, c = lvl.get(key, (0.0, None)) if key is not None else (0.0, None)
            out.append((c[0] * k, c[1] * k, c[2] * k) if c else (0.0, 0.0, 0.0))
        return out


class Walk(Effect):
    """A pulse walks through the show's order (tree, then the lamps, in the room's
    physical order) on every marker, taking `travel` s from the first place to the
    last. width in places; reverse walks back. Lights not in the order stay dark."""

    def render(self, t, lt):
        cols = colors(self.p)
        n = max(1, self.tl.nslots)
        track = self.p.get("on") or "bar"
        travel = max(0.05, float(self.p.get("travel", 1.0)))
        width = max(0.1, float(self.p.get("width", 0.7)))
        rev = bool(self.p.get("reverse", False))
        span = (n - 1) + 4 * width
        pulses = [(i, m) for i, m in enumerate(self.tl.markers(track, self.start - 0.02, t)) if t - m < travel * 1.6]
        out = []
        for pt in self.points:
            if pt.o is None:
                out.append((0.0, 0.0, 0.0))
                continue
            o = (n - 1 - pt.o) if rev else pt.o
            r = g = b = 0.0
            for i, m in pulses:
                head = (t - m) / travel * span - 2 * width
                k = math.exp(-(((o - head) / width) ** 2))
                c = _cycle(cols, i)
                r, g, b = r + c[0] * k, g + c[1] * k, b + c[2] * k
            out.append((min(255.0, r), min(255.0, g), min(255.0, b)))
        return out


class Fill(Effect):
    """Fills the lights in hard steps, one step per marker (no smooth fade), from the
    bottom (or the top with `down`) until full. steps 0 = as many as there are markers
    in the cue. sparkle 0..1 makes the lit part glitter."""

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.ph = [(self.rng.uniform(0, TAU), self.rng.uniform(5.0, 14.0)) for _ in range(self.n)]

    def render(self, t, lt):
        cols = colors(self.p, default=("#ffd890", "#ffffff"))
        track = self.p.get("on") or "beat"
        steps = int(self.p.get("steps", 0) or 0)
        if steps <= 0:
            steps = max(1, len(self.tl.markers(track, self.start - 0.02, self.end)))
        k = len(self.tl.markers(track, self.start - 0.02, t))
        lvl = min(1.0, k / steps)
        down = bool(self.p.get("down", False))
        sp = min(1.0, max(0.0, float(self.p.get("sparkle", 0.6))))
        base = 1.0 - 0.6 * sp
        out = []
        for pt, (ph, w) in zip(self.points, self.ph):
            h = 1.0 - pt.y if down else pt.y
            if lvl <= 0 or h > lvl + 1e-6:
                out.append((0.0, 0.0, 0.0))
                continue
            c = ramp(cols, pt.y)
            g = max(0.0, math.sin(ph + t * w)) ** 6 if sp else 0.0
            v = base + (1 - base) * g
            c = mix(c, (255.0, 255.0, 255.0), g * sp * 0.6)
            out.append((c[0] * v, c[1] * v, c[2] * v))
        return out


class Swoosh(Effect):
    """Comets that swirl around the centre while they climb (or fall with `down`), one
    swoosh per marker. arms comets side by side, `turns` around the trunk bottom to
    top, `travel` s to climb, tail length in heights; colours run head to tail."""

    def render(self, t, lt):
        cols = colors(self.p, default=("#ffffff", "#9fc8ff", "#4060ff"))
        track = self.p.get("on") or "bar"
        travel = max(0.1, float(self.p.get("travel", 1.4)))
        turns = float(self.p.get("turns", 1.5))
        width = max(0.01, float(self.p.get("width", 0.07)))
        tail = max(0.02, float(self.p.get("tail", 0.35)))
        arms = max(1, int(self.p.get("arms", 2)))
        down = bool(self.p.get("down", False))
        pulses = [(i, m) for i, m in enumerate(self.tl.markers(track, self.start - 0.02, t))
                  if t - m < travel * (1 + tail) + 0.05]
        out = []
        for pt in self.points:
            y = 1.0 - pt.y if down else pt.y
            r = g = b = 0.0
            for i, m in pulses:
                head = (t - m) / travel
                d = head - y
                if d < 0 or d > tail:
                    continue
                a0 = (i * 0.37) % 1.0
                ca = (a0 + turns * y) * arms
                da = abs(((pt.a * arms - ca) + 0.5) % 1.0 - 0.5) / arms
                k = (1 - d / tail) * math.exp(-((da / width) ** 2))
                if k < 0.01:
                    continue
                c = ramp(cols, d / tail)
                r, g, b = r + c[0] * k, g + c[1] * k, b + c[2] * k
            out.append((min(255.0, r), min(255.0, g), min(255.0, b)))
        return out


class Cluster(Effect):
    """Every marker lights a small cluster of lights around a random spot (radius in
    the 0..1 space) that fades over `fade` s."""

    def __init__(self, *a) -> None:
        super().__init__(*a)
        self.cache: dict[int, list[tuple[int, float]]] = {}

    def _members(self, i: int) -> list[tuple[int, float]]:
        """Same spot on every string of the tree: the centre comes from the cue and the
        marker number, not from this string's lights."""
        if i not in self.cache:
            rng = random.Random(int(self.start * 1000) * 7919 + i)
            yc, ac, depth = rng.uniform(0.08, 0.92), rng.random(), rng.uniform(0.7, 1.0)
            near = sorted(pt.r for pt in self.points if abs(pt.y - yc) < 0.08) or [0.5]
            rc = near[int(len(near) * 0.75)] * depth / 2
            cx, cz = 0.5 + rc * math.cos(ac * TAU), 0.5 + rc * math.sin(ac * TAU)
            rad = max(0.01, float(self.p.get("radius", 0.12)))
            mem = []
            for j, pt in enumerate(self.points):
                d = math.dist((pt.x, pt.y, pt.z), (cx, yc, cz))
                if d < rad:
                    mem.append((j, 1 - (d / rad) ** 2))
            self.cache[i] = mem
        return self.cache[i]

    def render(self, t, lt):
        cols = colors(self.p, default=("#ffffff", "#ffd890"))
        track = self.p.get("on") or "beat"
        fade = max(0.02, float(self.p.get("fade", 0.6)))
        acc = [[0.0, 0.0, 0.0] for _ in range(self.n)]
        for i, m in enumerate(self.tl.markers(track, self.start - 0.02, t)):
            if t - m >= fade:
                continue
            k = 1 - (t - m) / fade
            c = _cycle(cols, i)
            for j, w in self._members(i):
                a = acc[j]
                a[0] += c[0] * k * w
                a[1] += c[1] * k * w
                a[2] += c[2] * k * w
        return [(min(255.0, a[0]), min(255.0, a[1]), min(255.0, a[2])) for a in acc]


EFFECTS: dict[str, type[Effect]] = {
    "solid": Solid,
    "sparkle": Sparkle,
    "rise": Rise,
    "flash": Flash,
    "spiral": Spiral,
    "wave": Wave,
    "chase": Chase,
    "strobe": Strobe,
    "twinkle": Twinkle,
    "step": Step,
    "walk": Walk,
    "fill": Fill,
    "swoosh": Swoosh,
    "cluster": Cluster,
}

# what the editor shows for each effect: param -> default
EFFECT_PARAMS = {
    "solid": {"colors": ["#ffffff"]},
    "sparkle": {"colors": ["#fff0c8"], "density": 8, "decay": 0.4, "on": "", "burst": 20, "min_height": 0},
    "rise": {"colors": ["#ff7a1a", "#ffd890"], "from": 0, "to": 1, "edge": 0.12, "shimmer": 0.25},
    "flash": {"colors": ["#ffffff"], "on": "beat", "decay": 0.25, "every": 1},
    "spiral": {"colors": ["#c81e1e", "#fff0d8"], "arms": 3, "turns": 0.5, "twist": 1, "width": 0.5},
    "wave": {"colors": ["#fff0c8"], "on": "bar", "travel": 0.8, "width": 0.1, "down": False},
    "chase": {"colors": ["#c81e1e", "#1e8c3c"], "on": "beat", "groups": 4, "decay": 0.35},
    "strobe": {"colors": ["#ffffff"], "rate": 8, "duty": 0.3},
    "twinkle": {"colors": ["#ff9628"], "depth": 0.5},
    "step": {"colors": ["#ffffff"], "on": "beat", "along": "lane", "reverse": False, "hold": False, "fade": 0.5},
    "walk": {"colors": ["#ffffff"], "on": "bar", "travel": 1.0, "width": 0.7, "reverse": False},
    "fill": {"colors": ["#ffd890", "#ffffff"], "on": "beat", "steps": 0, "down": False, "sparkle": 0.6},
    "swoosh": {"colors": ["#ffffff", "#9fc8ff", "#4060ff"], "on": "bar", "travel": 1.4, "turns": 1.5,
               "width": 0.07, "tail": 0.35, "arms": 2, "down": False},
    "cluster": {"colors": ["#ffffff", "#ffd890"], "on": "beat", "radius": 0.12, "fade": 0.6},
}
COMMON_PARAMS = {"brightness": 1.0, "fade_in": 0.0, "fade_out": 0.0, "react": "", "react_amount": 0.6}


# ---------------------------------------------------------------- rendering a lane
class LaneRenderer:
    """Renders one lane of a show for one set of points (a tree string, the Hue area)."""

    def __init__(self, show: dict, lane: str, points: list[Point], tl: Timeline, key: str) -> None:
        self.lane, self.points, self.tl, self.key = lane, points, tl, key
        self.cues = sorted((c for c in show.get("cues", []) if c.get("lane") == lane), key=lambda c: c["start"])
        self.live: dict[str, Effect] = {}

    def render(self, t: float) -> list[Color]:
        n = len(self.points)
        acc = [[0.0, 0.0, 0.0] for _ in range(n)]
        active = set()
        for cue in self.cues:
            s, e = float(cue["start"]), float(cue["end"])
            if not s <= t < e:
                continue
            cid = cue.get("id") or f"{s}:{cue.get('effect')}"
            active.add(cid)
            fx = self.live.get(cid)
            if fx is None:
                cls = EFFECTS.get(cue.get("effect", ""))
                if cls is None:
                    continue
                fx = self.live[cid] = cls(cue, self.points, self.tl, hash((cid, self.key)) & 0xFFFFFFFF)
            p = cue.get("params") or {}
            k = float(p.get("brightness", 1.0))
            fi, fo = float(p.get("fade_in", 0) or 0), float(p.get("fade_out", 0) or 0)
            if fi > 0:
                k *= smooth((t - s) / fi)
            if fo > 0:
                k *= smooth((e - t) / fo)
            band = p.get("react")
            if band:
                amt = float(p.get("react_amount", 0.6))
                k *= 1 - amt + amt * self.tl.level(band, t)
            if k <= 0.001:
                continue
            try:
                cols = fx.render(t, t - s)
            except Exception as err:  # noqa: BLE001 - a bad parameter must not stop the show
                _LOGGER.debug("cue %s: %s", cid, err)
                continue
            for a, c in zip(acc, cols):
                a[0] += c[0] * k
                a[1] += c[1] * k
                a[2] += c[2] * k
        for cid in list(self.live):
            if cid not in active:
                del self.live[cid]
        return [(min(255.0, a[0]), min(255.0, a[1]), min(255.0, a[2])) for a in acc]


def tree_points(maps: dict[str, list[tuple[float, float, float]]]) -> dict[str, list[Point]]:
    return {k: [Point(*p) for p in v] for k, v in maps.items()}


def hue_points(channels: list[dict], show: dict | None = None) -> list[Point]:
    """Hue positions are -1..1 with z up; ours are 0..1 with y up."""
    pts = [Point((c["x"] + 1) / 2, (c["z"] + 1) / 2, (c["y"] + 1) / 2) for c in channels]
    if show:
        apply_order(show, pts, [[f"hue:{c['id']}", f"hue:{c.get('name', '')}"] for c in channels])
    return pts


def hue_skip(show: dict, channels: list[dict]) -> set[int]:
    """Channel ids the show leaves dark (hue.skip: ids or names)."""
    skip = {_norm(x) for x in (show.get("hue") or {}).get("skip") or []}
    return {c["id"] for c in channels if _norm(c["id"]) in skip or _norm(c.get("name", "")) in skip}


def led_points(show: dict) -> list[Point]:
    """The leds lane: its lights in a row, left to right in the order given."""
    ents = (show.get("leds") or {}).get("entities") or []
    n = len(ents)
    pts = [Point(i / (n - 1) if n > 1 else 0.5, 0.5, 0.5) for i in range(n)]
    return apply_order(show, pts, [[f"leds:{i}", f"leds:{e}", e] for i, e in enumerate(ents)])


def order_tree(show: dict, strings: dict[str, list[Point]]) -> dict[str, list[Point]]:
    for k, pts in strings.items():
        apply_order(show, pts, [["tree", f"tree:{k}"]] * len(pts))
    return strings


# ---------------------------------------------------------------- the clock
class ShowClock:
    """Song time. Not running until anchored; then song time = now - anchor - latency."""

    def __init__(self, now: Callable[[], float], latency: float) -> None:
        self.now = now
        self.latency = latency
        self.anchor: float | None = None
        self.paused_at: float | None = None

    def start_at(self, song_t: float) -> None:
        self.anchor = self.now() - song_t

    def t(self) -> float | None:
        if self.anchor is None:
            return None
        return self.now() - self.anchor - self.latency


class ShowTreeFx(WarmTwinkle):
    """The tree side of a show, as a FxRunner effect (fps, render, done). Black
    until the clock runs; done when the player says so. It is a WarmTwinkle so
    the runner's handover crossfades the end of the show into the tree's movie."""

    fps = 30

    def __init__(self, player: "ShowPlayer", strings: dict[str, list[Point]], palette=None) -> None:
        super().__init__({k: [p.y for p in v] for k, v in strings.items()}, 0.0, palette)
        self.player = player
        self.strings = strings
        self.renderers: dict[str, LaneRenderer] = {}
        self.version = -1
        self.last: dict[str, list[tuple[int, int, int]]] = {}

    def _sync(self) -> None:
        if self.version != self.player.version:
            self.version = self.player.version
            order_tree(self.player.show, self.strings)
            self.renderers = {
                k: LaneRenderer(self.player.show, "tree", pts, self.player.tl, k)
                for k, pts in self.strings.items()
            }

    def render(self, t: float) -> dict[str, list[tuple[int, int, int]]]:
        st = self.player.clock.t() if not self.player.finished else None
        if st is None:
            frame = {k: [(0, 0, 0)] * len(v) for k, v in self.strings.items()}
        else:
            self._sync()
            frame = {
                k: [(int(c[0]), int(c[1]), int(c[2])) for c in r.render(st)]
                for k, r in self.renderers.items()
            }
        self.last = frame
        return frame

    def done(self, t: float) -> bool:
        return self.player.finished


class ShowPlayer:
    """One running show. Owns the clock; the tree streams through FxRunner and the
    Hue area through HueEntertainment."""

    def __init__(self, show: dict, now: Callable[[], float]) -> None:
        self.show = show
        self.tl = Timeline(show)
        self.version = 0
        self.clock = ShowClock(now, float(show.get("latency", 0.0)))
        self.finished = False
        self.hue_renderer: LaneRenderer | None = None
        self.hue_channels: list[dict] = []
        self.hue_version = -1
        self.hue_last: list[Color] = []
        self.hue_dark: set[int] = set()
        self.led_renderer: LaneRenderer | None = None
        self.led_version = -1

    def update_show(self, show: dict) -> None:
        """Live edit while playing (from the editor)."""
        self.show = show
        self.tl = Timeline(show)
        self.clock.latency = float(show.get("latency", 0.0))
        self.version += 1

    def song_time(self) -> float | None:
        return self.clock.t()

    def hue_frame(self) -> dict[int, Color]:
        st = self.clock.t()
        if st is None or self.finished or not self.hue_channels:
            return {c["id"]: (0.0, 0.0, 0.0) for c in self.hue_channels}
        if self.hue_version != self.version or self.hue_renderer is None:
            self.hue_version = self.version
            self.hue_renderer = LaneRenderer(
                self.show, "hue", hue_points(self.hue_channels, self.show), self.tl, "hue"
            )
            self.hue_dark = hue_skip(self.show, self.hue_channels)
        cols = self.hue_renderer.render(st)
        cols = [(0.0, 0.0, 0.0) if c["id"] in self.hue_dark else col for c, col in zip(self.hue_channels, cols)]
        self.hue_last = cols
        return {c["id"]: col for c, col in zip(self.hue_channels, cols)}

    def led_frame(self) -> list[Color] | None:
        """Colours for the leds lane, or None while the clock isn't running."""
        st = self.clock.t()
        if st is None or self.finished:
            return None
        if self.led_version != self.version or self.led_renderer is None:
            self.led_version = self.version
            self.led_renderer = LaneRenderer(self.show, "leds", led_points(self.show), self.tl, "leds")
        return self.led_renderer.render(st)


async def wait_for_playing(hass, entity_id: str, timeout: float = 12.0) -> float | None:
    """Wait until the player reports 'playing'; return the song position at this
    moment (from media_position + updated_at), or None if it never played."""
    from homeassistant.util import dt as dt_util

    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        st = hass.states.get(entity_id)
        if st and st.state == "playing":
            pos = st.attributes.get("media_position")
            upd = st.attributes.get("media_position_updated_at")
            if pos is not None and upd is not None:
                try:
                    if isinstance(upd, str):
                        upd = dt_util.parse_datetime(upd)
                    return float(pos) + max(0.0, (dt_util.utcnow() - upd).total_seconds())
                except (TypeError, ValueError):
                    pass
            return 0.0
        await asyncio.sleep(0.02)
    return None
