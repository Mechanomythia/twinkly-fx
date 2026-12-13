"""Async front end for the Pixelblaze worker process (pb_worker.py).

The worker runs Duktape in its own process: Home Assistant's event loop never
runs pattern code, and a pattern that hangs is killed after FRAME_TIMEOUT.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import logging
import math
import os
import sys

_LOGGER = logging.getLogger(__name__)

WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pb_worker.py")
LOAD_TIMEOUT = 20.0     # first load compiles Babel inside Duktape: slow on a Green
FRAME_TIMEOUT = 0.5     # a frame slower than this is a runaway pattern
MAX_LINE = 4 * 1024 * 1024


class PatternError(Exception):
    """Pattern failed to compile or run; message is meant for the user."""


class PixelblazeEngine:
    """One worker process running one pattern at a time."""

    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self.controls: list[dict] = []
        self.source: str | None = None
        self.counts: list[tuple[str, int]] = []   # (string key, LEDs) in frame order

    async def _spawn(self) -> None:
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
        self.proc = await asyncio.create_subprocess_exec(
            sys.executable, WORKER,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=env, limit=MAX_LINE,
        )

    async def _ask(self, msg: dict, timeout: float) -> dict:
        if self.proc is None or self.proc.returncode is not None:
            await self._spawn()
        proc = self.proc
        try:
            proc.stdin.write((json.dumps(msg) + "\n").encode())
            await proc.stdin.drain()
            line = await asyncio.wait_for(proc.stdout.readline(), timeout)
        except asyncio.TimeoutError:
            await self.kill()
            raise PatternError(
                f"pattern took longer than {timeout:g} s and was stopped (endless loop?)"
            ) from None
        except (BrokenPipeError, ConnectionResetError) as err:
            await self.kill()
            raise PatternError(f"pattern engine crashed: {err}") from None
        if not line:
            await self.kill()
            raise PatternError("pattern engine stopped unexpectedly")
        reply = json.loads(line)
        if not reply.get("ok"):
            raise PatternError(reply.get("error") or "unknown error")
        return reply

    async def load(self, source: str, maps: dict[str, list[tuple[float, float, float]]]) -> list[dict]:
        """Compile and start `source` on the given per-string pixel maps (0..1 world units)."""
        async with self._lock:
            self.counts = [(k, len(v)) for k, v in maps.items()]
            pts = [p for v in maps.values() for p in v]
            reply = await self._ask(
                {"op": "load", "src": source,
                 "x": [p[0] for p in pts], "y": [p[1] for p in pts], "z": [p[2] for p in pts]},
                LOAD_TIMEOUT,
            )
            self.source = source
            self.controls = reply.get("controls", [])
            return self.controls

    async def frame(self, t: float, delta_ms: float, values: dict[str, float]) -> dict[str, list[tuple[int, int, int]]]:
        async with self._lock:
            reply = await self._ask(
                {"op": "frame", "t": t, "delta": delta_ms, "vars": values}, FRAME_TIMEOUT
            )
        raw = bytes.fromhex(reply["rgb"])
        out, pos = {}, 0
        for key, n in self.counts:
            out[key] = [tuple(raw[pos + 3 * i : pos + 3 * i + 3]) for i in range(n)]
            pos += 3 * n
        return out

    async def control(self, name: str, args: list) -> object:
        async with self._lock:
            return (await self._ask({"op": "control", "name": name, "args": args}, FRAME_TIMEOUT)).get("value")

    async def kill(self) -> None:
        proc, self.proc = self.proc, None
        self.source = None
        if proc and proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            with suppress(Exception):
                await proc.wait()


def _fit_cone(pts: list[tuple[float, float, float]]):
    """Fit a cone to mapped LEDs (y up): centre, radius = a + b*y, apex height,
    height per turn of the winding, and winding direction."""
    n = len(pts)
    cx = sum(p[0] for p in pts) / n
    cz = sum(p[2] for p in pts) / n
    ys = [p[1] for p in pts]
    rs = [math.hypot(p[0] - cx, p[2] - cz) for p in pts]
    my, mr = sum(ys) / n, sum(rs) / n
    var = sum((y - my) ** 2 for y in ys) or 1e-9
    b = sum((y - my) * (r - mr) for y, r in zip(ys, rs)) / var
    a = mr - b * my
    y_lo, y_hi = min(ys), max(ys)
    apex = -a / b if b < -1e-6 else y_hi + (y_hi - y_lo) * 0.25
    # winding: unwrap the angle along the string
    turns, prev = 0.0, None
    for p in pts:
        ang = math.atan2(p[2] - cz, p[0] - cx)
        if prev is not None:
            d = (ang - prev + math.pi) % math.tau - math.pi
            turns += d / math.tau
        prev = ang
    direction = 1.0 if turns >= 0 else -1.0
    rise = abs(pts[-1][1] - pts[0][1])
    pitch = rise / abs(turns) if abs(turns) >= 1 else (y_hi - y_lo) / 8 or 0.1
    return cx, cz, a, b, y_lo, apex, pitch, direction


def _helix(n: int, cone, y0: float, y1: float, phase: float) -> list[tuple[float, float, float]]:
    """n LEDs evenly spaced along a conical helix from y0 up to y1."""
    cx, cz, a, b, _, _, pitch, direction = cone
    steps = 4000
    turns = max(1.0, (y1 - y0) / pitch)
    path, length, last = [], [0.0], None
    for k in range(steps + 1):
        f = k / steps
        y = y0 + (y1 - y0) * f
        r = max(0.0, a + b * y)
        ang = phase + direction * math.tau * turns * f
        p = (cx + r * math.cos(ang), y, cz + r * math.sin(ang))
        if last is not None:
            length.append(length[-1] + math.dist(p, last))
        path.append(p)
        last = p
    total = length[-1] or 1.0
    out, j = [], 0
    for i in range(n):
        target = total * (i + 0.5) / n
        while j < steps and length[j + 1] < target:
            j += 1
        out.append(path[j])
    return out


def pixel_maps(devs, heights: dict[str, list[float]], angles: dict[str, list[float] | None]):
    """Pixelblaze world units (0..1 per axis, 'fill') for every LED, per string.
    Uses the Twinkly 3D layout (y up). A string without one (Gen1 can't store a
    layout) is wound as a helix on the cone fitted to the mapped strings: from the
    bottom of the mapped LEDs up to the apex, interleaved with their winding."""
    raw: dict[str, list[tuple[float, float, float]]] = {}
    mapped = [p for d in devs if d.coords for p in
              [(c.get("x", 0.0), c.get("y", 0.0), c.get("z", 0.0)) for c in d.coords]]
    cone = _fit_cone(mapped) if len(mapped) >= 20 else None
    for d in devs:
        if d.coords:
            raw[d.host] = [(c.get("x", 0.0), c.get("y", 0.0), c.get("z", 0.0)) for c in d.coords]
        elif cone is not None:
            y0, apex = cone[4], cone[5]
            raw[d.host] = _helix(d.n, cone, y0, y0 + (apex - y0) * 0.97, math.pi)
        else:
            hs, an = heights[d.host], angles.get(d.host) or heights[d.host]
            raw[d.host] = [
                ((1 - h) * math.cos(math.tau * a), h, (1 - h) * math.sin(math.tau * a))
                for h, a in zip(hs, an)
            ]
    pts = [p for v in raw.values() for p in v]
    if not pts:
        return raw
    lo = [min(p[k] for p in pts) for k in range(3)]
    span = [(max(p[k] for p in pts) - lo[k]) or 1.0 for k in range(3)]
    # 0..1 exclusive, like a Pixelblaze
    s = 1 - 1e-6
    return {
        k: [tuple((p[a] - lo[a]) / span[a] * s for a in range(3)) for p in v] for k, v in raw.items()
    }
