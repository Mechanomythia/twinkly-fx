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


def pixel_maps(devs, heights: dict[str, list[float]], angles: dict[str, list[float] | None]):
    """Pixelblaze world units (0..1 per axis, 'fill') for every LED, per string.
    Uses the Twinkly 3D layout (y up); strings without one get a cone from height/angle."""
    raw: dict[str, list[tuple[float, float, float]]] = {}
    for d in devs:
        if d.coords:
            raw[d.host] = [(c.get("x", 0.0), c.get("y", 0.0), c.get("z", 0.0)) for c in d.coords]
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
