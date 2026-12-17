"""Show picker (Cycle / one show) and bundled-show upgrades, on a real HA core. No devices."""
import asyncio, json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "custom_components"))
from homeassistant.core import HomeAssistant
from twinkly_fx.show_manager import ShowManager, show_hash
from twinkly_fx.picker import CYCLE, CYCLE_RESET, ShowPicker
from twinkly_fx.select import ShowSelect
from twinkly_fx.sensor import NextShowSensor

ROOT = os.path.join(os.path.dirname(__file__), "..")
ok = []


def check(name, cond, info=""):
    ok.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))


def old_sarajevo():
    try:
        out = subprocess.check_output(["git", "-C", ROOT, "show", "4fe4c1b:custom_components/twinkly_fx/shows/christmas_eve_sarajevo.json"])
        return json.loads(out)
    except Exception:
        return None


def seed(tmp, shows):
    os.makedirs(f"{tmp}/.storage", exist_ok=True)
    json.dump({"version": 1, "minor_version": 1, "key": "twinkly_fx.shows", "data": {"shows": shows}},
              open(f"{tmp}/.storage/twinkly_fx.shows", "w"))


async def load(tmp):
    hass = HomeAssistant(tmp)
    await hass.async_start()
    mgr = ShowManager(hass, None)
    await mgr.async_load()
    return hass, mgr


async def main():
    old = old_sarajevo()
    if old:
        # untouched old copy (saved once from the editor) -> upgraded
        tmp = tempfile.mkdtemp(); seed(tmp, {old["id"]: {**old, "updated": 1.0}})
        hass, mgr = await load(tmp)
        s = mgr.store.shows["christmas_eve_sarajevo"]
        check("untouched old bundled show is upgraded", s.get("rev") == 2 and s["grid"]["start"] == 32.762, s["grid"])
        await hass.async_stop()
        # edited copy -> kept
        tmp = tempfile.mkdtemp(); edited = {**old, "name": "My Sarajevo", "updated": 1.0}; seed(tmp, {old["id"]: edited})
        hass, mgr = await load(tmp)
        s = mgr.store.shows["christmas_eve_sarajevo"]
        check("edited show is never overwritten", s["name"] == "My Sarajevo" and s["grid"]["start"] == 32.67)
        await hass.async_stop()
    else:
        print("skip upgrade checks (no git history)")

    tmp = tempfile.mkdtemp()
    hass, mgr = await load(tmp)
    p = ShowPicker(hass, mgr.store); await p.async_load()
    sel, sen = ShowSelect(p), NextShowSensor(p)
    names = [p.name(s) for s in p.order()]
    check("cycle starts with Carol of the Bells", names[0] == "Carol of the Bells", names)
    check("select options: Cycle + every show", sel.options == [CYCLE] + names, sel.options)
    check("default mode is Cycle, next = Carol", sel.current_option == CYCLE and sen.native_value == "Carol of the Bells")
    t0 = 1_000_000.0
    a = p.take(t0); b = p.take(t0 + 600); c = p.take(t0 + 1200)
    check("each press plays the next show and wraps", [a, b, c] == [p.order()[0], p.order()[1], p.order()[0 if len(names) == 2 else 2]], [a, b, c])
    check("next show shown after a press", p.next_show(t0 + 1300) == p.order()[1 % len(names)])
    check("more than an hour later it starts at the beginning",
          p.next_show(t0 + 1200 + CYCLE_RESET + 1) == p.order()[0] and p.take(t0 + 1200 + CYCLE_RESET + 1) == p.order()[0])
    seen = []
    p.listeners.append(lambda: seen.append(1))
    await p.select("Christmas Eve / Sarajevo")
    check("picking one show: every press plays it, cycle untouched",
          p.take() == "christmas_eve_sarajevo" and p.take() == "christmas_eve_sarajevo" and sen.native_value == "Christmas Eve / Sarajevo")
    check("entities are told about changes", len(seen) >= 1)
    await mgr.store.save({"id": "test_show", "name": "Aaa test", "duration": 5, "cues": [], "tracks": {}})
    check("a new show appears in the options", "Aaa test" in sel.options and sel.options.index("Aaa test") == 2, sel.options)
    await p.select("Aaa test"); await mgr.store.delete("test_show")
    check("deleting the picked show falls back to Cycle", sel.current_option == CYCLE and "Aaa test" not in sel.options)
    await p.select("Christmas Eve / Sarajevo")
    await hass.async_block_till_done(); await asyncio.sleep(1.2)  # delayed save
    await hass.async_stop()
    hass2 = HomeAssistant(tmp); await hass2.async_start()
    mgr2 = ShowManager(hass2, None); await mgr2.async_load()
    p2 = ShowPicker(hass2, mgr2.store); await p2.async_load()
    check("choice survives a restart", p2.current_option == "Christmas Eve / Sarajevo")
    try:
        await p2.select("Nope"); bad = False
    except ValueError:
        bad = True
    check("unknown option refused", bad)
    p2.unload(); await hass2.async_stop()
    print(f"\n{sum(ok)}/{len(ok)} passed")
    sys.exit(0 if all(ok) else 1)


asyncio.run(main())
