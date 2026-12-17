"""Offline check of the show engine (no Home Assistant needed): renders every bundled
show on fake points and checks the Carol of the Bells cues land on the right lights.

    python3 tests/show_effects_check.py
"""
import importlib.util
import json
import math
import os
import random
import sys
import time
import types

ROOT = os.path.join(os.path.dirname(__file__), "..", "custom_components", "twinkly_fx")
pkg = types.ModuleType("tfx")
pkg.__path__ = [ROOT]
sys.modules["tfx"] = pkg
for name in ("effects", "show"):
    spec = importlib.util.spec_from_file_location(f"tfx.{name}", os.path.join(ROOT, f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"tfx.{name}"] = mod
    spec.loader.exec_module(mod)
S = sys.modules["tfx.show"]

ok = []


def check(name, cond, info=""):
    ok.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))


def fake_tree(n, seed):
    rng = random.Random(seed)
    pts = []
    for i in range(n):
        y = i / n
        a = rng.random() * math.tau
        r = (1 - y) * 0.45
        pts.append((0.5 + r * math.cos(a), y, 0.5 + r * math.sin(a)))
    return pts


HUE = [  # the "Christmas show" area
    {"id": 0, "x": -0.9, "y": 0.7, "z": -0.39, "name": "Kitchen Cabinets"},
    {"id": 1, "x": -0.42, "y": -0.25, "z": 0.1, "name": "Dinner room table down"},
    {"id": 2, "x": -0.39, "y": -0.34, "z": 1, "name": "Dinner room table up"},
    {"id": 3, "x": 0.4, "y": 0.8, "z": -0.4, "name": "Signe couch "},
    {"id": 4, "x": 0.4, "y": 0.8, "z": 0, "name": "Signe couch "},
    {"id": 5, "x": 0.4, "y": 0.8, "z": 0.4, "name": "Signe couch "},
    {"id": 6, "x": 1, "y": 0.19, "z": -0.86, "name": "Beneath the coach"},
    {"id": 7, "x": 0.11, "y": 0.19, "z": -1, "name": "Linkeroog waar is deze?"},
    {"id": 8, "x": 0.4, "y": 0.49, "z": 0.56, "name": "Overhead Living room "},
]


def lanes(show):
    tl = S.Timeline(show)
    strings = S.order_tree(show, S.tree_points({"gen1": fake_tree(175, 1), "gen2": fake_tree(250, 2)}))
    tree = {k: S.LaneRenderer(show, "tree", v, tl, k) for k, v in strings.items()}
    hue = S.LaneRenderer(show, "hue", S.hue_points(HUE, show), tl, "hue")
    dark = S.hue_skip(show, HUE)
    _render = hue.render
    hue.render = lambda t: [(0.0, 0.0, 0.0) if ch["id"] in dark else c for ch, c in zip(HUE, _render(t))]
    leds = S.LaneRenderer(show, "leds", S.led_points(show), tl, "leds")
    return tl, strings, tree, hue, leds


def lit(cols, th=40):
    return [i for i, c in enumerate(cols) if max(c) > th]


for f in sorted(os.listdir(os.path.join(ROOT, "shows"))):
    show = json.load(open(os.path.join(ROOT, "shows", f)))
    tl, strings, tree, hue, leds = lanes(show)
    t0, n = time.time(), 0
    t = 0.0
    while t < show["duration"]:
        for r in tree.values():
            r.render(t)
        hue.render(t)
        leds.render(t)
        t += 1 / 30
        n += 1
    ms = (time.time() - t0) / n * 1000
    check(f"{f}: renders every frame", True, f"{ms:.1f} ms/frame for tree+hue+leds")
    check(f"{f}: fast enough for 30 fps", ms < 25, f"{ms:.1f} ms")

show = json.load(open(os.path.join(ROOT, "shows", "carol_of_the_bells.json")))
tl, strings, tree, hue, leds = lanes(show)
notes = tl.tracks["notes"]


def at(t):
    """Render all lanes at t (fresh renderers: stateless effects only)."""
    _, _, tr, h, l = lanes(show)
    return {k: r.render(t) for k, r in tr.items()}, h.render(t), l.render(t)


# staccato: one LED per note, in order
first = [m for m in notes if 0.2 <= m < 1.5]
check("intro has 5 staccato notes", len(first) == 5, first)
for i, m in enumerate(first[:4]):
    _, _, l = at(m + 0.03)
    check(f"note {i + 1} at {m:.2f}s lights LED {i + 1} only", lit(l) == [i], lit(l))
# stay on
hold = [m for m in notes if 2.33 <= m < 3.2]
for i, m in enumerate(hold):
    _, _, l = at(m + 0.03)
    check(f"hold note {i + 1} at {m:.2f}s: LEDs 1..{i + 1} on", lit(l) == list(range(i + 1)), lit(l))
_, _, l = at(6.6)
check("LEDs dark again before the repeat", lit(l, 10) == [], lit(l, 10))


# tree fill snaps per note
def frac_lit(tr, th=20):
    pts = sum(len(v) for v in tr.values())
    return sum(len(lit(v, th)) for v in tr.values()) / pts


fills = [m for m in notes if 3.2 <= m < 5.5]
lv = [frac_lit(at(m + 0.03)[0]) for m in fills]
check("tree fill grows with every note", all(b > a for a, b in zip(lv, lv[1:])), [round(x, 2) for x in lv])
check("tree full at the 8th note", lv[-1] > 0.97, round(lv[-1], 2))
check("tree doesn't move between notes (snaps)", abs(frac_lit(at(fills[2] + 0.15)[0]) - lv[2]) < 0.02)

# hue bulbs step through the room order, the unlisted lamp stays dark
order_of = {}
for i, h in enumerate(show["tracks"]["hits"][:5]):
    _, hcols, _ = at(h + 0.03)
    top = max(max(c) for c in hcols)
    order_of[i] = [j for j, c in enumerate(hcols) if max(c) >= top - 1]
check("bells: bulb per note in room order", order_of == {0: [1, 2], 1: [0], 2: [3, 4, 5], 3: [6], 4: [8]}, order_of)
check("the unlisted lamp never lights",
      all(max(at(t)[1][7]) == 0 for t in (17.5, 26.0, 30.0, 47.5)))

# walk: the tree first, then the lamps in order
bar = next(m for m in tl.tracks["bar"] if m > 30)
seq = []
for k in range(40):
    t = bar + k * 0.95 / 40
    tr, hcols, _ = at(t)
    tv = max(max(c) for v in tr.values() for c in v)
    vals = {"tree": tv, "dinner": max(hcols[1]), "kitchen": max(hcols[0]), "signe": max(hcols[4]),
            "couch": max(hcols[6]), "lamp": max(hcols[8])}
    seq.append(max(vals, key=vals.get))
peaks = [s for i, s in enumerate(seq) if i == 0 or s != seq[i - 1]]
check("walk goes tree → dinner → kitchen → signe → couch → lamp", peaks == ["tree", "dinner", "kitchen", "signe", "couch", "lamp"], peaks)

# reverse pulses: lamp first, tree last
rev = []
for m in show["tracks"]["reverse"]:
    tr, hcols, _ = at(m + 0.02)
    tv = max(max(c) for v in tr.values() for c in v)
    on = [n for n, v in (("tree", tv), ("dinner", max(hcols[1])), ("kitchen", max(hcols[0])),
                          ("signe", max(hcols[4])), ("couch", max(hcols[6])), ("lamp", max(hcols[8]))) if v > 200]
    rev.append(on)
check("reverse pulse: lamp, couch, signe, kitchen, dinner, tree",
      rev == [["lamp"], ["couch"], ["signe"], ["kitchen"], ["dinner"], ["tree"]], rev)


# top-down fill
def top_lit(tr):
    ys = [p.y for k, v in tr.items() for p, c in zip(strings[k], v) if max(c) > 20]
    return min(ys) if ys else 1.0


f2 = show["tracks"]["fill2"]
low = [top_lit(at(m + 0.03)[0]) for m in f2[2:]]   # the first notes overlap the reverse pulse
check("second fill grows from the top down", all(b < a for a, b in zip(low, low[1:])), [round(x, 2) for x in low[:5]])

# flash, then clusters
tr, hcols, l = at(47.45)
check("47.4 s: everything bright white", min(max(c) for i, c in enumerate(hcols) if i != 7) > 240 and min(max(c) for c in l) > 240)
tr, _, _ = at(show["tracks"]["outro"][0] + 0.03)
n_on = sum(len(lit(v)) for v in tr.values())
check("outro note lights a small cluster", 3 <= n_on <= 80, n_on)

print(f"\n{sum(ok)}/{len(ok)} passed")
sys.exit(0 if all(ok) else 1)
