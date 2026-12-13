"""Saved patterns, kept in .storage/twinkly_fx.patterns."""

from __future__ import annotations

import time
import uuid

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

STORAGE_KEY = "twinkly_fx.patterns"
STORAGE_VERSION = 1

EXAMPLES = [
    {
        "name": "Candy cane spiral",
        "bindings": {},
        "source": """// Red and white stripes spiralling up the tree
export var stripes = 3
export function sliderStripes(v) { stripes = 1 + floor(v * 6) }

export function beforeRender(delta) {
  t1 = time(.08)
}

export function render3D(index, x, y, z) {
  a = atan2(z - .5, x - .5) / PI2          // angle around the trunk, -0.5..0.5
  k = a + y * stripes - t1
  if (square(k * 2, .5)) rgb(1, 0, 0)
  else rgb(.9, .7, .5)
}
""",
    },
    {
        "name": "Snowfall",
        "bindings": {},
        "source": """// Flakes drifting down; each one is its own particle
var n = 25
var fy = array(n), fa = array(n), fs = array(n)
for (i = 0; i < n; i++) { fy[i] = random(1); fa[i] = random(1); fs[i] = .05 + random(.1) }

export function beforeRender(delta) {
  for (i = 0; i < n; i++) {
    fy[i] -= fs[i] * delta / 1000
    if (fy[i] < 0) { fy[i] = 1; fa[i] = random(1) }
  }
}

export function render3D(index, x, y, z) {
  a = atan2(z - .5, x - .5) / PI2 + .5
  v = 0
  for (i = 0; i < n; i++) {
    da = abs(a - fa[i]); da = min(da, 1 - da)
    d = hypot(da * 2, y - fy[i])
    v = max(v, 1 - d * 18)
  }
  hsv(.6, .25 * (1 - v), .08 + v)
}
""",
    },
    {
        "name": "Cold outside",
        "bindings": {"temp": "sensor.outdoor_temperature"},
        "source": """// Warm amber when it's mild, icy blue when it freezes.
// temp is bound to an outdoor temperature sensor (see Bindings).
export function render3D(index, x, y, z) {
  cold = clamp((10 - temp) / 15, 0, 1)
  hue = mix(.07, .6, cold)
  hsv(hue, .85, .15 + .35 * wave(y * 2 - time(.1) + index * .13))
}
""",
    },
    {
        "name": "Doorbell rocket",
        "bindings": {"ding": {"entity": "binary_sensor.doorbell", "pulse": 3, "to": "on"}},
        "source": """// A white flash shoots up the tree when the doorbell rings.
// ding goes 1 -> 0 over 3 s on each ring (pulse binding).
export function render3D(index, x, y, z) {
  base = .25 + .1 * wave(time(.05) + index * .37)
  front = 1 - ding                      // rises with the pulse
  hit = ding > 0 ? clamp(1 - abs(y - front) * 8, 0, 1) : 0
  hsv(.08, .8 * (1 - hit), base + hit)
}
""",
    },
    {
        "name": "Aurora",
        "bindings": {},
        "source": """// Slow perlin curtains in green and violet
export function beforeRender(delta) { t1 = time(.2) * 256 }
export function render3D(index, x, y, z) {
  n = perlinFbm(x * 3 + t1 * .02, y * 2, z * 3 - t1 * .015, 2, .5, 2)
  hsv(.35 + n * .4, .9, pow(clamp(n + .2, 0, 1), 2))
}
""",
    },
]


class PatternStore:
    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.patterns: dict[str, dict] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        if data is None:
            for ex in EXAMPLES:
                self._put(None, ex["name"], ex["source"], ex["bindings"], {})
            await self._save()
        else:
            self.patterns = data.get("patterns", {})

    def _put(self, pid, name, source, bindings, controls) -> dict:
        pid = pid or uuid.uuid4().hex[:10]
        self.patterns[pid] = {
            "id": pid, "name": name, "source": source, "bindings": bindings,
            "controls": controls, "updated": time.time(),
        }
        return self.patterns[pid]

    async def _save(self) -> None:
        await self._store.async_save({"patterns": self.patterns})

    def find(self, ref: str) -> dict | None:
        """By id or (case-insensitive) name."""
        if ref in self.patterns:
            return self.patterns[ref]
        low = ref.strip().lower()
        return next((p for p in self.patterns.values() if p["name"].lower() == low), None)

    async def save(self, pid, name, source, bindings, controls) -> dict:
        p = self._put(pid, name, source, bindings or {}, controls or {})
        await self._save()
        return p

    async def delete(self, pid: str) -> None:
        self.patterns.pop(pid, None)
        await self._save()
