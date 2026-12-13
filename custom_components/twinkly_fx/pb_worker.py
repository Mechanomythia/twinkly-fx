"""Pixelblaze pattern worker: runs in its own process, so a runaway pattern
(endless loop, huge allocation) can be killed without touching Home Assistant.

Protocol: one JSON object per line on stdin, one JSON reply per line on stdout.
  {"op": "load", "src": str, "x": [...], "y": [...], "z": [...]}
      -> {"ok": true, "controls": [...]} | {"ok": false, "error": str}
  {"op": "frame", "t": s, "delta": ms, "vars": {name: number}}
      -> {"ok": true, "rgb": hex} | {"ok": false, "error": str}
  {"op": "control", "name": str, "args": [...]}  -> {"ok": true, "value": any}
"""

from __future__ import annotations

import json
import os
import re
import sys

import dukpy
from dukpy.babel import _BABEL_COMPILER

HERE = os.path.dirname(os.path.abspath(__file__))
CONTROL = re.compile(
    r"\bexport\s+function\s+((slider|toggle|hsvPicker|rgbPicker|trigger|inputNumber|showNumber|gauge)\w*)\s*\(",
)
EXPORT = re.compile(r"\bexport\s+(?=(var|let|const|function)\b)")

with open(os.path.join(HERE, "pb_runtime.js"), encoding="utf-8") as f:
    RUNTIME = f.read()

_babel = None


def transpile(src: str) -> str:
    """Pixelblaze (ES6 subset) -> ES5 for Duktape. No modules, no strict mode,
    so implicit globals keep working like on a Pixelblaze."""
    global _babel
    if _babel is None:
        _babel = dukpy.JSInterpreter()
        with open(_BABEL_COMPILER, encoding="utf-8") as f:
            _babel.evaljs(f.read() + "\n;null")
    es6 = EXPORT.sub("", src)
    return _babel.evaljs(
        "Babel.transform(dukpy.src, {presets: [['es2015', {modules: false}]], sourceType: 'script',"
        " compact: false, comments: false}).code",
        src=es6,
    )


class Worker:
    def __init__(self) -> None:
        self.js: dukpy.JSInterpreter | None = None
        self.controls: list[dict] = []

    def load(self, msg: dict) -> dict:
        src = msg["src"]
        code = transpile(src)
        js = dukpy.JSInterpreter()
        js.evaljs(RUNTIME + "\n;null")
        js.evaljs("__setMap(dukpy.x, dukpy.y, dukpy.z); null", x=msg["x"], y=msg["y"], z=msg["z"])
        js.evaljs(code + "\n;null")
        self.js = js
        self.controls = [{"name": m.group(1), "kind": m.group(2)} for m in CONTROL.finditer(src)]
        return {"ok": True, "controls": self.controls}

    def frame(self, msg: dict) -> dict:
        if self.js is None:
            return {"ok": False, "error": "no pattern loaded"}
        out = self.js.evaljs(
            "__frame(dukpy.t, dukpy.d, dukpy.v)", t=msg["t"], d=msg["delta"], v=msg.get("vars") or {}
        )
        return {"ok": True, "rgb": bytes(max(0, min(255, int(c or 0))) for c in out).hex()}

    def control(self, msg: dict) -> dict:
        if self.js is None:
            return {"ok": False, "error": "no pattern loaded"}
        name = msg["name"]
        if not any(c["name"] == name for c in self.controls):
            return {"ok": False, "error": f"unknown control {name}"}
        value = self.js.evaljs(
            "(function(f,a){return typeof f==='function'?f.apply(null,a):null})(this[dukpy.n], dukpy.a)",
            n=name, a=list(msg.get("args") or []),
        )
        return {"ok": True, "value": value}


def main() -> None:
    w = Worker()
    out = sys.stdout
    for line in sys.stdin:
        try:
            msg = json.loads(line)
            reply = getattr(w, msg["op"])(msg) if msg.get("op") in ("load", "frame", "control") else {
                "ok": False, "error": "bad op"}
        except dukpy.JSRuntimeError as err:
            reply = {"ok": False, "error": str(err).strip().splitlines()[0][:300]}
        except Exception as err:  # noqa: BLE001 - report everything to the parent
            reply = {"ok": False, "error": f"{type(err).__name__}: {err}"[:300]}
        out.write(json.dumps(reply) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
