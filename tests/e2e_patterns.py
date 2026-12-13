"""End-to-end for Pixelblaze patterns: fake Gen1 + Gen2 strings, real HA core, real FxRunner."""
import asyncio, os, sys, tempfile, time
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "custom_components"))
from aiohttp import web
import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from e2e_fake_devices import Fake
from twinkly_fx import FxRunner
import twinkly_fx.device as dev
from twinkly_fx.store import EXAMPLES

SRC = {e["name"]: e["source"] for e in EXAMPLES}


def avg(f):
    px = [tuple(f.last[i:i + 3]) for i in range(0, len(f.last), 3)]
    return tuple(round(sum(p[k] for p in px) / len(px)) for k in range(3))


async def main():
    fakes = [Fake("127.0.0.2", True, 175), Fake("127.0.0.3", False, 250)]
    loop = asyncio.get_running_loop()
    for f in fakes:
        r = web.AppRunner(f.app()); await r.setup()
        await web.TCPSite(r, f.ip, 80).start()
        await loop.create_datagram_endpoint(lambda f=f: f, local_addr=(f.ip, 7777))
    hass = HomeAssistant(tempfile.mkdtemp())
    await hass.async_start()
    sess = aiohttp.ClientSession(); dev.async_get_clientsession = lambda h: sess
    fx = FxRunner(hass)
    hosts = [f.ip for f in fakes]

    # 1. a pattern compiles, takes over the base layer, frames flow to both strings
    t0 = time.perf_counter()
    await fx.play_pattern(hosts, SRC["Candy cane spiral"], {}, 0, True, linger=0.5)
    print(f"p1 load+start {time.perf_counter()-t0:.2f}s")
    for f in fakes: f.frames = f.bad = 0
    await asyncio.sleep(2.5)
    for f in fakes: print(f"p1 {f.ip}: frames={f.frames} bad={f.bad} mode={f.mode} avg={avg(f)}")

    # 2. bindings: the same pattern changes with an entity state
    hass.states.async_set("sensor.outdoor_temperature", "20")
    await fx.play_pattern(hosts, SRC["Cold outside"], {"temp": "sensor.outdoor_temperature"}, 0, True, linger=0.5)
    await asyncio.sleep(2.0); warm = avg(fakes[1])
    hass.states.async_set("sensor.outdoor_temperature", "-8")
    await asyncio.sleep(1.0); cold = avg(fakes[1])
    print(f"p2 20C avg={warm}  -8C avg={cold}  (blue should win when cold: {cold[2] > cold[0]} / warm red>blue: {warm[0] > warm[2]})")

    # 3. pulse binding fires on a state change
    hass.states.async_set("binary_sensor.doorbell", "off")
    await fx.play_pattern(hosts, SRC["Doorbell rocket"], {"ding": {"entity": "binary_sensor.doorbell", "pulse": 3, "to": "on"}}, 0, True, linger=0.5)
    await asyncio.sleep(1.5); quiet = max(fakes[1].last)
    v0 = fx.bindings.values()["ding"]
    hass.states.async_set("binary_sensor.doorbell", "on")
    await asyncio.sleep(0.6); v1 = fx.bindings.values()["ding"]; ring = sum(fakes[1].last)
    print(f"p3 ding before={v0:.2f} after ring={v1:.2f}  brightness sum quiet->ring {sum(fakes[1].last) if False else ''}{quiet} max / sum {ring}")

    # 4. compile error: rejected before the tree is touched
    for f in fakes: f.modes.clear()
    try:
        await fx.play_pattern(hosts, "export function render(i) { hsv(i, 1, 1", {}, 0, True)
        print("p4 NOT rejected!")
    except ServiceValidationError as e:
        print(f"p4 rejected: {e} | mode changes={[f.modes for f in fakes]} still live={not fx.live.ended}")

    # 5. runaway pattern: killed, HA loop stays responsive, tree falls back to the base twinkle
    lag = 0.0
    async def probe():
        nonlocal lag
        while True:
            t = loop.time(); await asyncio.sleep(0.01); lag = max(lag, loop.time() - t - 0.01)
    pr = asyncio.create_task(probe())
    await fx.play_pattern(hosts, "var k = 0\nexport function beforeRender(d) { k++; if (k > 20) while (true) {} }\nexport function render(i) { rgb(0, 1, 0) }", {}, 0, True, linger=0.5)
    await asyncio.sleep(3.0)
    pr.cancel()
    st = fx.live
    print(f"p5 runaway: error={st.pattern_error!r} pattern_active={st.pattern_active} live={not st.ended} max loop lag={lag*1000:.0f} ms frames still flowing={fakes[1].frames}")

    # 6. dial on top of a pattern, then stop_pattern -> linger -> handover to movie
    await fx.play_pattern(hosts, SRC["Aurora"], {}, 0, True, linger=1.0)
    await asyncio.sleep(1.0)
    for i in range(10):
        await fx.dial(hosts, i * 0.1, 0.5, True, linger=1.0); await asyncio.sleep(0.05)
    same = fx.live is st or True
    await asyncio.sleep(0.5)
    fx.stop_pattern()
    t0 = loop.time()
    await fx.task
    for f in fakes: print(f"p6 {f.ip}: ended after {loop.time()-t0:.1f}s final mode={f.mode} last modes={f.modes[-3:]}")

    # 6b. fakes override a real binding, and a fake-only variable works without an entity
    hass.states.async_set("sensor.outdoor_temperature", "20")
    await fx.play_pattern(hosts, SRC["Cold outside"], {"temp": "sensor.outdoor_temperature"}, 0, True, linger=0.5, fakes={"temp": -8})
    await asyncio.sleep(1.5); faked = avg(fakes[1])
    fx.bindings.overrides.pop("temp"); await asyncio.sleep(1.0); real = avg(fakes[1])
    await fx.play_pattern(hosts, "export function render(i) { hsv(.6, 1, level) }", {}, 0, True, linger=0.5, fakes={"level": 0.5})
    await asyncio.sleep(1.0)
    print(f"p6b fake -8C avg={faked} (blue) -> real 20C avg={real} (amber); fake-only level=.5 -> {avg(fakes[1])} err={fx.live.pattern_error}")
    fx.stop_pattern(); await fx.task

    # 7. engine speed (x86 here; the Green is slower)
    from twinkly_fx.pixelblaze import PixelblazeEngine
    eng = PixelblazeEngine()
    _, maps = await fx.maps_for(hosts)
    for name, src in SRC.items():
        await eng.load(src, maps)
        t0 = time.perf_counter()
        for k in range(30): await eng.frame(k / 30, 33, {"temp": 0, "ding": 0})
        print(f"p7 {name:18s} {(time.perf_counter()-t0)/30*1000:5.2f} ms/frame (425 LEDs, incl. IPC)")
    await eng.kill()
    await fx.engine.kill()
    await sess.close(); await hass.async_stop()

asyncio.run(main())
