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

    def __init__(self, heights: dict[str, list[float]], duration: float = 0.0) -> None:
        self.heights = heights
        self.params: dict[str, list[tuple]] = {}
        for key, hs in heights.items():
            # deterministic per string, so the movie and the live effect match
            rng = random.Random(zlib.crc32(f"{key}:{len(hs)}".encode()))
            p = []
            for _ in hs:
                phase = rng.uniform(0, TAU)
                cycles = rng.randint(5, 13)          # whole cycles per loop -> seamless
                glints = [rng.uniform(0, self.loop) for _ in range(rng.choice((0, 1, 1, 2)))]
                p.append((phase, cycles, glints))
            self.params[key] = p

    def base(self, key: str, i: int, t: float) -> tuple[float, float, float]:
        phase, cycles, glints = self.params[key][i]
        b = 0.30 + 0.12 * math.sin(phase + TAU * cycles * t / self.loop)
        r, g, bl = WARM[0] * b, WARM[1] * b, WARM[2] * b
        for gt in glints:
            dt = (t - gt) % self.loop            # wraps around the loop end
            if dt < 0.6:
                s = 0.55 * math.exp(-dt / 0.15)
                r, g, bl = r + GLINT[0] * s, g + GLINT[1] * s, bl + GLINT[2] * s
        return r, g, bl

    def render(self, t: float) -> dict[str, list[tuple[int, int, int]]]:
        return {
            key: [tuple(_clamp(c) for c in self.base(key, i, t)) for i in range(len(hs))]
            for key, hs in self.heights.items()
        }


class SparkleWave(WarmTwinkle):
    """Warm twinkle base with a sparkle wave rolling up the whole tree."""

    def __init__(self, heights: dict[str, list[float]], duration: float) -> None:
        super().__init__(heights, duration)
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


# effects for twinkly_fx.play
EFFECTS = {
    "sparkle_wave": SparkleWave,
    "warm_twinkle": WarmTwinkle,
}

# looping effects for twinkly_fx.upload_movie
MOVIES = {
    "warm_twinkle": ("Warm twinkle", WarmTwinkle),
}
