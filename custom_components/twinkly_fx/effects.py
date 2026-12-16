"""Effects. Each effect gets per-string LED heights (0 = bottom, 1 = top) and
returns, per frame, a list of (r, g, b) per string. Add new ones to EFFECTS.

WarmTwinkle is the base look. It loops seamlessly (every LED's motion repeats
exactly every `loop` seconds), so it can be uploaded to the strings as a movie.
SparkleWave draws the same base with the same per-LED parameters, so the live
effect looks like the movie and the handover back is barely visible.
"""

from __future__ import annotations

import math
import random
import zlib

WARM = (255, 150, 40)        # warm yellow base
GLINT = (255, 200, 110)      # soft golden glint in the base
SPARK = (255, 235, 190)      # white-gold sparkle of the wave
TAU = 2 * math.pi


def _clamp(v: float) -> int:
    return max(0, min(255, int(v)))


class WarmTwinkle:
    """Subtle warm-yellow twinkle with occasional golden glints. Seamless loop."""

    loop = 20.0  # seconds; 500 frames at 25 fps (Gen1 holds max ~719)
    fps = 25

    def __init__(
        self,
        heights: dict[str, list[float]],
        duration: float = 0.0,
        palette: list[tuple[int, int, int]] | None = None,
    ) -> None:
        self.heights = heights
        self.duration = duration
        self.palette = list(palette or [WARM])
        self.params: dict[str, list[tuple]] = {}
        for key, hs in heights.items():
            # deterministic per string, so the movie and the live effect match
            rng = random.Random(zlib.crc32(f"{key}:{len(hs)}".encode()))
            p = []
            for _ in hs:
                phase = rng.uniform(0, TAU)
                cycles = rng.randint(5, 13)          # whole cycles per loop -> seamless
                glints = [rng.uniform(0, self.loop) for _ in range(rng.choice((0, 1, 1, 2)))]
                col = self.palette[rng.randrange(len(self.palette))]
                glint = GLINT if col == WARM else tuple(c + (255 - c) * 0.55 for c in col)  # toward white
                p.append((phase, cycles, glints, col, glint))
            self.params[key] = p

    def base(self, key: str, i: int, t: float) -> tuple[float, float, float]:
        phase, cycles, glints, col, glint = self.params[key][i]
        b = 0.30 + 0.12 * math.sin(phase + TAU * cycles * t / self.loop)
        r, g, bl = col[0] * b, col[1] * b, col[2] * b
        for gt in glints:
            dt = (t - gt) % self.loop            # wraps around the loop end
            if dt < 0.6:
                s = 0.55 * math.exp(-dt / 0.15)
                r, g, bl = r + glint[0] * s, g + glint[1] * s, bl + glint[2] * s
        return r, g, bl

    def done(self, t: float) -> bool:
        return t >= self.duration

    def render(self, t: float) -> dict[str, list[tuple[int, int, int]]]:
        return {
            key: [tuple(_clamp(c) for c in self.base(key, i, t)) for i in range(len(hs))]
            for key, hs in self.heights.items()
        }


class SparkleWave(WarmTwinkle):
    """Warm twinkle base with a sparkle wave rolling up the whole tree."""

    def __init__(self, heights: dict[str, list[float]], duration: float, palette=None) -> None:
        super().__init__(heights, duration, palette)
        self.spark = {k: [0.0] * len(hs) for k, hs in heights.items()}
        self.wave_start = 0.6
        self.wave_len = min(2.5, max(1.0, duration * 0.4))

    def render(self, t: float) -> dict[str, list[tuple[int, int, int]]]:
        front = (t - self.wave_start) / self.wave_len * 1.3 - 0.15   # -0.15 .. 1.15
        wave_on = self.wave_start <= t <= self.wave_start + self.wave_len
        out = {}
        for key, hs in self.heights.items():
            sp, px = self.spark[key], []
            for i, h in enumerate(hs):
                r, g, bl = self.base(key, i, t)
                if wave_on:
                    band = math.exp(-(((h - front) / 0.07) ** 2))
                    r, g, bl = r + 120 * band, g + 90 * band, bl + 40 * band
                    if random.random() < band * 0.35:
                        sp[i] = 1.0
                if sp[i] > 0.02:
                    s = sp[i]
                    r, g, bl = r + SPARK[0] * s, g + SPARK[1] * s, bl + SPARK[2] * s
                    sp[i] *= 0.82
                else:
                    sp[i] = 0.0
                px.append((_clamp(r), _clamp(g), _clamp(bl)))
            out[key] = px
        return out


WAVE_TRAVEL = 2.5   # s for a wave to roll from the bottom to the top of the tree
WAVE_WIDTH = 0.07   # band half-width, in tree heights


class LiveState:
    """Shared between the services and the running LiveTree.

    Inputs only change this object (no HTTP), so services can fire many times a
    second. `target` is the dial position in turns (unbounded: 1.0 = one lap
    around the tree); None until the dial is first turned. `waves` holds the
    clock time each wave was launched: every click adds one, and each rolls up
    the tree on its own. The session stays live for `linger` seconds after the
    last input, then hands back to the movie.
    """

    def __init__(self, hosts: list[str], now: float, linger: float) -> None:
        self.hosts = tuple(hosts)
        self.target: float | None = None
        self.hold = 4.0
        self.dial_touched = -1e9
        self.touched = now
        self.linger = linger
        self.waves: list[float] = []
        self.ended = False
        self.started = now
        self.last_frame: float | None = None   # clock time of the last frame streamed
        self.stop_now = False       # all strings were switched off: end at once
        self.dormant_until = 0.0    # strings were off: ignore calls until then
        # pattern layer (Pixelblaze engine): replaces the base twinkle while it runs.
        # The runner's pump writes the latest frame here; LiveTree only blends it.
        self.pattern_active = False
        self.pattern_frame: dict[str, list[tuple[int, int, int]]] | None = None
        self.pattern_until = math.inf      # clock time the pattern ends (fades out)
        self.pattern_error: str | None = None

    def set_pattern(self, now: float, duration: float, linger: float | None = None) -> None:
        self.pattern_active = True
        self.pattern_until = now + duration if duration > 0 else math.inf
        self.pattern_error = None
        self.touched = now
        if linger is not None:
            self.linger = linger

    def clear_pattern(self, now: float) -> None:
        self.pattern_until = min(self.pattern_until, now)
        self.touched = now

    def update(self, position: float, hold: float, now: float, linger: float | None = None) -> None:
        self.target = position
        self.hold = hold
        self.dial_touched = self.touched = now
        if linger is not None:
            self.linger = linger

    def add_wave(self, now: float, linger: float | None = None) -> None:
        self.waves.append(now)
        self.touched = now
        if linger is not None:
            self.linger = linger


DialState = LiveState  # old name


SWOOSH_HEAD = (255, 236, 190)  # white-gold head
SWOOSH_TAIL = (255, 120, 20)   # amber tail
TWIST = 0.12                   # turns of twist bottom→top, makes the ribbon a swirl


class LiveTree(WarmTwinkle):
    """The tree as a live scene: the warm twinkle base, a comet that follows the
    dial, and any number of independent sparkle waves.

    The comet chases LiveState.target on a critically damped spring, so sparse
    updates still give a smooth swoosh that lands exactly on the dial position;
    its tail grows with speed and it fades `hold` s after the last turn. Strings
    with a 3D layout use the angle around the trunk; strings without one fall back
    to height. Each wave is its own front rolling up the tree; overlapping waves
    add up. Ends `linger` s after the last input, once everything has faded.
    """

    fps = 30
    OMEGA = 11.0  # spring stiffness (rad/s): higher = snappier

    def __init__(
        self,
        heights: dict[str, list[float]],
        angles: dict[str, list[float] | None],
        state: LiveState,
        clock,
        palette=None,
    ) -> None:
        super().__init__(heights, 0.0, palette)
        self.state = state
        self.clock = clock
        self.p_env = 0.0      # pattern layer opacity, fades in and out
        self.phases = {
            k: [
                (a if a is not None else h) + TWIST * h
                for a, h in zip(angles.get(k) or [None] * len(hs), hs)
            ]
            for k, hs in heights.items()
        }
        self.head = state.target if state.target is not None else 0.0
        self.has_head = state.target is not None
        self.vel = 0.0
        self.dir = 1.0
        self.env = 0.0
        self.last_t = 0.0
        self.spark = {k: [0.0] * len(hs) for k, hs in heights.items()}

    def done(self, t: float) -> bool:
        st = self.state
        if st.stop_now:
            return True
        if st.pattern_active and (self.clock() < st.pattern_until or self.p_env > 0.01):
            return False
        return (
            self.clock() - st.touched > st.linger
            and self.env < 0.01
            and not st.waves
            and not any(v > 0.02 for sp in self.spark.values() for v in sp)
        )

    def _step(self, t: float) -> None:
        dt = min(0.1, max(0.0, t - self.last_t))
        self.last_t = t
        st = self.state
        if st.target is not None and not self.has_head:
            self.head, self.vel, self.has_head = st.target, 0.0, True   # first turn: start there
        if self.has_head:
            # critically damped spring, sub-stepped for stability
            n = max(1, int(dt / 0.005))
            h = dt / n
            w = self.OMEGA
            for _ in range(n):
                acc = w * w * (st.target - self.head) - 2 * w * self.vel
                self.vel += acc * h
                self.head += self.vel * h
            if abs(self.vel) > 0.02:
                self.dir = 1.0 if self.vel > 0 else -1.0
        want = 1.0 if self.has_head and self.clock() - st.dial_touched < st.hold else 0.0
        rate = 8.0 if want > self.env else 2.0   # quick in, softer fade out
        self.env += (want - self.env) * min(1.0, rate * dt)
        p_want = 1.0 if st.pattern_active and st.pattern_frame and self.clock() < st.pattern_until else 0.0
        self.p_env += (p_want - self.p_env) * min(1.0, 3.0 * dt)
        if st.pattern_active and self.clock() >= st.pattern_until and self.p_env < 0.01:
            st.pattern_active, st.pattern_frame, self.p_env = False, None, 0.0
            st.touched = self.clock()

    def _fronts(self) -> list[float]:
        """Height of each live wave front; drops waves that left the top."""
        now = self.clock()
        fronts, keep = [], []
        for w0 in self.state.waves:
            f = (now - w0) / WAVE_TRAVEL * 1.3 - 0.15   # -0.15 .. 1.15
            if f < 1.15 + 3 * WAVE_WIDTH:
                keep.append(w0)
                fronts.append(f)
        self.state.waves[:] = keep
        return fronts

    def render(self, t: float) -> dict[str, list[tuple[int, int, int]]]:
        self._step(t)
        fronts = self._fronts()
        env, head, d = self.env, self.head, self.dir
        speed = abs(self.vel)
        tail_len = 0.035 + min(0.45, speed * 0.2)
        tail_gain = min(1.0, 0.25 + speed * 1.2)
        spawn = min(0.5, speed * 0.12)
        dim = 1.0 - 0.45 * env                       # let the swoosh pop
        pat = self.state.pattern_frame if self.p_env > 0.003 else None
        pa = self.p_env
        out = {}
        for key, phases in self.phases.items():
            sp, px, hs = self.spark[key], [], self.heights[key]
            pk = pat.get(key) if pat else None
            for i, ph in enumerate(phases):
                r, g, b = self.base(key, i, t)
                if pk is not None:
                    q = pk[i]
                    r, g, b = r + (q[0] - r) * pa, g + (q[1] - g) * pa, b + (q[2] - b) * pa
                r, g, b = r * dim, g * dim, b * dim
                if fronts:
                    h = hs[i]
                    band = 0.0
                    for f in fronts:
                        x = (h - f) / WAVE_WIDTH
                        if -3.0 < x < 3.0:
                            band += math.exp(-x * x)
                    if band > 0.003:
                        r, g, b = r + 120 * band, g + 90 * band, b + 40 * band
                        if random.random() < min(1.0, band) * 0.35:
                            sp[i] = 1.0
                if env > 0.005:
                    delta = (ph - head + 0.5) % 1.0 - 0.5   # signed, in turns
                    glow = math.exp(-((delta / 0.045) ** 2))
                    behind = -delta * d
                    tail = math.exp(-behind / tail_len) * tail_gain if behind > 0 else 0.0
                    total = glow + 0.8 * tail
                    if total > 0.003:
                        mix = glow / (glow + tail + 1e-9)
                        i_ = env * min(1.3, total)
                        r += i_ * (SWOOSH_TAIL[0] + (SWOOSH_HEAD[0] - SWOOSH_TAIL[0]) * mix)
                        g += i_ * (SWOOSH_TAIL[1] + (SWOOSH_HEAD[1] - SWOOSH_TAIL[1]) * mix)
                        b += i_ * (SWOOSH_TAIL[2] + (SWOOSH_HEAD[2] - SWOOSH_TAIL[2]) * mix)
                        if random.random() < glow * spawn * env:
                            sp[i] = 1.0
                if sp[i] > 0.02:
                    s = sp[i]
                    r, g, b = r + SPARK[0] * s, g + SPARK[1] * s, b + SPARK[2] * s
                    sp[i] *= 0.84
                else:
                    sp[i] = 0.0
                px.append((_clamp(r), _clamp(g), _clamp(b)))
            out[key] = px
        return out


DialSwoosh = LiveTree  # old name


# effects for twinkly_fx.play
EFFECTS = {
    "sparkle_wave": SparkleWave,
    "warm_twinkle": WarmTwinkle,
}

# looping effects for twinkly_fx.upload_movie
MOVIES = {
    "warm_twinkle": ("Warm twinkle", WarmTwinkle),
}
