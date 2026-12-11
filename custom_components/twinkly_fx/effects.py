"""Effects. Each effect gets per-string LED heights (0 = bottom, 1 = top) and
returns, per frame, a list of (r, g, b) per string. Add new ones to EFFECTS."""

from __future__ import annotations

import math
import random

WARM = (255, 150, 40)        # warm yellow base
SPARK = (255, 235, 190)      # white-gold sparkle


def _clamp(v: float) -> int:
    return max(0, min(255, int(v)))


class SparkleWave:
    """Subtle warm twinkle with a sparkle wave rolling up the whole tree."""

    def __init__(self, heights: dict[str, list[float]], duration: float) -> None:
        self.heights = heights
        self.duration = duration
        self.phase = {
            k: [(random.uniform(0, 6.283), random.uniform(1.5, 4.0)) for _ in hs]
            for k, hs in heights.items()
        }
        self.spark = {k: [0.0] * len(hs) for k, hs in heights.items()}
        self.wave_start = 0.6
        self.wave_len = min(2.5, max(1.0, duration * 0.4))

    def render(self, t: float) -> dict[str, list[tuple[int, int, int]]]:
        front = (t - self.wave_start) / self.wave_len * 1.3 - 0.15   # -0.15 .. 1.15
        wave_on = self.wave_start <= t <= self.wave_start + self.wave_len
        out = {}
        for key, hs in self.heights.items():
            ph, sp, px = self.phase[key], self.spark[key], []
            for i, h in enumerate(hs):
                b = 0.30 + 0.12 * math.sin(ph[i][0] + t * ph[i][1])
                r, g, bl = WARM[0] * b, WARM[1] * b, WARM[2] * b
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


EFFECTS = {
    "sparkle_wave": SparkleWave,
}
