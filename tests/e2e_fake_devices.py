"""End-to-end: fake Gen1 + Gen2 Twinkly (HTTP + UDP) on loopback, real HA core, real FxRunner."""
import asyncio, base64, sys, json, tempfile
import os; sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "custom_components"))
from aiohttp import web
from homeassistant.core import HomeAssistant
from twinkly_fx import FxRunner
import aiohttp, twinkly_fx.device as dev

class Fake:
    def __init__(self, ip, gen1, n):
        self.ip, self.gen1, self.n = ip, gen1, n
        self.mode, self.modes, self.frames, self.bad = "movie", [], 0, 0
        self.movie_name, self.bright, self.brights, self.last = "2 Warm twinkle", 100, [], b""
        self.token = base64.b64encode(b"T" + ip.encode()[-7:].rjust(7, b"0")).decode()
        self.mode_fails = []   # one entry per GET led/mode: True answers HTTP 500
    def app(self):
        a = web.Application()
        info = {"device_name": "Gen1" if self.gen1 else "Gen2", "number_of_led": self.n, "code": 1000}
        if not self.gen1: info.update(fw_family="F", bytes_per_led=3)
        auth = lambda r: r.headers.get("X-Auth-Token") == self.token
        async def gestalt(r): return web.json_response(info)
        async def login(r): return web.json_response({"authentication_token": self.token, "challenge-response": "x", "authentication_token_expires_in": 14400})
        async def verify(r): return web.json_response({"code": 1000}) if auth(r) else web.Response(status=401)
        async def mode(r):
            if not auth(r): return web.Response(status=401)
            if r.method == "GET" and self.mode_fails and self.mode_fails.pop(0):
                return web.Response(status=500)
            if r.method == "POST":
                self.mode = (await r.json())["mode"]; self.modes.append(self.mode)
            return web.json_response({"mode": self.mode, "code": 1000})
        async def layout(r):
            if not auth(r): return web.Response(status=401)
            if self.gen1: return web.json_response({"source": None, "coordinates": []})
            return web.json_response({"source": "3d", "coordinates": [{"x": 0, "y": 0.234 + i/self.n*0.766, "z": 0} for i in range(self.n)]})
        a.router.add_get("/xled/v1/gestalt", gestalt); a.router.add_post("/xled/v1/login", login)
        a.router.add_post("/xled/v1/verify", verify); a.router.add_route("*", "/xled/v1/led/mode", mode)
        a.router.add_get("/xled/v1/led/layout/full", layout)
        async def bright(r):
            if not auth(r): return web.Response(status=401)
            if r.method == "POST":
                self.bright = (await r.json())["value"]; self.brights.append(self.bright)
            return web.json_response({"mode": "enabled", "value": self.bright, "code": 1000})
        a.router.add_route("*", "/xled/v1/led/out/brightness", bright)
        async def current(r):
            if not auth(r): return web.Response(status=401)
            if r.method == "GET": return web.json_response({"id": 1, "name": self.movie_name, "code": 1000})
            body = await r.json(); self.uploads.append(("json", r.path, body))
            return web.json_response({"code": 1000})
        self.uploads = []
        async def movie_full(r):
            if not auth(r): return web.Response(status=401)
            body = await r.read(); self.uploads.append(("full", r.path, len(body), self.mode))
            return web.json_response({"code": 1000, "frames_number": len(body) // (self.n * 3)})
        async def movie_json(r):
            if not auth(r): return web.Response(status=401)
            if r.method == "GET": return web.json_response({"movies": [{"id": 0, "name": "Merle"}], "code": 1000})
            body = await r.json(); self.uploads.append(("json", r.path, body))
            return web.json_response({"id": 7, "code": 1000} if r.path.endswith("new") else {"code": 1000})
        if self.gen1:
            a.router.add_post("/xled/v1/led/movie/full", movie_full)
            a.router.add_post("/xled/v1/led/movie/config", movie_json)
        else:
            a.router.add_post("/xled/v1/movies/full", movie_full)
            a.router.add_route("*", "/xled/v1/movies", movie_json)
            a.router.add_post("/xled/v1/movies/new", movie_json)
            a.router.add_route("*", "/xled/v1/movies/current", current)
        return a
    def datagram_received(self, data, addr):
        raw = base64.b64decode(self.token)
        if self.gen1:
            ok = data[0] == 1 and data[1:9] == raw and data[9] == self.n and len(data) == 10 + self.n * 3
        else:
            ok = data[0] == 3 and data[1:9] == raw and data[9:11] == b"\0\0" and len(data) == 12 + self.n * 3
        self.frames += ok; self.bad += not ok
        if ok: self.last = data[10:] if self.gen1 else data[12:]
    def connection_made(self, t): pass
    def error_received(self, e): pass
    def connection_lost(self, e): pass

async def main():
    fakes = [Fake("127.0.0.2", True, 175), Fake("127.0.0.3", False, 250)]
    loop = asyncio.get_running_loop()
    for f in fakes:
        runner = web.AppRunner(f.app()); await runner.setup()
        await web.TCPSite(runner, f.ip, 80).start()
        await loop.create_datagram_endpoint(lambda f=f: f, local_addr=(f.ip, 7777))
    hass = HomeAssistant(tempfile.mkdtemp())
    await hass.async_start()
    sess = aiohttp.ClientSession(); dev.async_get_clientsession = lambda h: sess
    fx = FxRunner(hass)

    # 1. normal run
    await fx.play([f.ip for f in fakes], "sparkle_wave", 2.0, True, linger=0.5)
    await fx.task
    for f in fakes: print(f"run1 {f.ip}: frames={f.frames} bad={f.bad} modes={f.modes}")

    # 2. supersede mid-run, then stop
    for f in fakes: f.modes.clear(); f.frames = 0
    await fx.play([f.ip for f in fakes], "sparkle_wave", 5.0, True, linger=0.5)
    await asyncio.sleep(1)
    await fx.play([f.ip for f in fakes], "sparkle_wave", 5.0, True, linger=0.5)
    await asyncio.sleep(1)
    await fx.stop()
    for f in fakes: print(f"run2 {f.ip}: frames={f.frames} modes={f.modes} final={f.mode}")

    # 3. only_if_on skips an off string
    fakes[0].mode = "off"; [f.modes.clear() for f in fakes]
    await fx.play([f.ip for f in fakes], "sparkle_wave", 1.0, True, linger=0.5); await fx.task
    for f in fakes: print(f"run3 {f.ip}: modes={f.modes} final={f.mode}")

    # 4. token invalidated (core integration re-logged in) -> re-login
    fakes[1].token = base64.b64encode(b"NEWTOKEN").decode(); fakes[0].mode = "movie"
    [f.modes.clear() for f in fakes]
    await fx.play([f.ip for f in fakes], "sparkle_wave", 1.0, True, linger=0.5); await fx.task
    for f in fakes: print(f"run4 {f.ip}: modes={f.modes} final={f.mode}")
    # 5. upload the warm twinkle movie
    [f.modes.clear() for f in fakes]
    await fx.upload_movie([f.ip for f in fakes], "warm_twinkle")
    for f in fakes: print(f"run5 {f.ip}: uploads={f.uploads} modes={f.modes} final={f.mode}")
    # 6. dial: first call starts a session, later calls only move it (no HTTP)
    [f.modes.clear() for f in fakes]
    for f in fakes: f.frames = 0
    hosts = [f.ip for f in fakes]
    await fx.dial(hosts, 0.0, 0.8, True, linger=0.0)
    task = fx.task
    for i in range(1, 11):
        await asyncio.sleep(0.05)
        await fx.dial(hosts, i * 0.1, 0.8, True, linger=0.0)
    same = fx.task is task
    await fx.task
    print(f"run6 dial: same_session={same} head={fx.fx.head:.2f} target={fx.fx.state.target:.2f}")
    for f in fakes: print(f"run6 {f.ip}: frames={f.frames} bad={f.bad} modes={f.modes} final={f.mode}")

    # 7. NFC sparkle takes over a dial session, then dialing again starts a new one
    [f.modes.clear() for f in fakes]
    await fx.dial(hosts, 0.0, 5, True, [(255,0,0),(0,180,0),(255,215,0)], linger=0.0)
    await asyncio.sleep(0.3)
    await fx.play(hosts, "sparkle_wave", 1.0, True, linger=0.5)
    await asyncio.sleep(0.2)
    await fx.dial(hosts, 0.5, 0.5, True, linger=0.0)
    await fx.task
    for f in fakes: print(f"run7 {f.ip}: modes={f.modes} final={f.mode}")

    # 8. handover: Gen2 shows our movie -> last RT frame must equal movie frame 0;
    #    Gen1 in "color" mode -> fade to black, then brightness fade-in
    from twinkly_fx.effects import WarmTwinkle
    from twinkly_fx import _heights
    fakes[0].mode = "color"; fakes[1].mode = "movie"
    for f in fakes: f.modes.clear(); f.brights.clear()
    pal = [(122,108,255),(255,110,186)]
    await fx.play(hosts, "sparkle_wave", 1.0, True, pal, linger=0.5); await fx.task
    devs = [fx.devices[h] for h in hosts]
    movie0 = WarmTwinkle(_heights(devs), 0.0, pal).render(0.0)[fakes[1].ip]
    want = b"".join(bytes(p) for p in movie0)
    diff = max(abs(a - b) for a, b in zip(fakes[1].last, want))
    print(f"run8 gen2: modes={fakes[1].modes} last-frame vs movie frame0 max diff={diff} brights={fakes[1].brights}")
    print(f"run8 gen1: modes={fakes[0].modes} last-frame max={max(fakes[0].last)} brights={fakes[0].brights}")
    # 9. other movie on Gen2 (Merle's) -> black + fade-in there too
    fakes[1].movie_name = "Merle"; fakes[1].modes.clear(); fakes[1].brights.clear()
    await fx.play([fakes[1].ip], "sparkle_wave", 0.5, True, linger=0.5); await fx.task
    print(f"run9 gen2 merle: modes={fakes[1].modes} max={max(fakes[1].last)} brights={fakes[1].brights}")

    # 10. token killed mid-stream (another client logged in): watchdog re-logs in, frames recover
    fakes[1].movie_name = "Warm twinkle"
    for f in fakes: f.frames = 0; f.bad = 0
    await fx.play(hosts, "sparkle_wave", 5.0, True, linger=0.5)
    await asyncio.sleep(1.0)
    fakes[1].token = base64.b64encode(b"OTHERAPP").decode()
    await asyncio.sleep(1.0); bad_mid = fakes[1].bad
    await asyncio.sleep(2.5); good_late = fakes[1].frames
    await fx.task
    print(f"run10 gen2: bad frames while token dead={bad_mid}, good frames total={good_late}, bad after recovery={fakes[1].bad - bad_mid}")
    # 11. shared core client: we use its token and log in through it
    import time as _t
    class Core:
        def __init__(s, f): s.f, s._token, s._expires, s.logins = f, f.token, _t.time() + 1000, 0
        async def refresh_token(s): s.logins += 1; s._token = s.f.token; s._expires = _t.time() + 1000
    core = Core(fakes[1]); fx._core_client = lambda h: core if h == fakes[1].ip else None
    fakes[1].token = base64.b64encode(b"COREAPP1").decode(); core._token = fakes[1].token
    fakes[1].frames = fakes[1].bad = 0
    await fx.play(hosts, "sparkle_wave", 1.0, True, linger=0.5); await fx.task
    print(f"run11 shared: frames={fakes[1].frames} bad={fakes[1].bad} core logins={core.logins} our token==core={fx.devices[fakes[1].ip]._token == core._token}")

    # 12. waves are a simulation: each click its own wave, running at the same time
    fx._core_client = lambda h: None
    await fx.play(hosts, "sparkle_wave", 1.0, True, linger=0.3)
    await asyncio.sleep(0.5)
    await fx.play(hosts, "sparkle_wave", 1.0, True, linger=0.3)
    st = fx.live; n_mid = len(st.waves); same = fx.fx.state is st
    await asyncio.sleep(0.4)
    await fx.play(hosts, "sparkle_wave", 1.0, True, linger=0.3)
    n3 = len(st.waves)
    t0 = asyncio.get_running_loop().time(); await fx.task
    print(f"run12 waves: after 2 clicks={n_mid} after 3={n3} one session={same} lasted {asyncio.get_running_loop().time()-t0:.1f}s more")
    # 13. linger: stays live after the last wave, then hands over
    t0 = asyncio.get_running_loop().time()
    await fx.play(hosts, "sparkle_wave", 1.0, True, linger=4.0); await fx.task
    print(f"run13 linger=4: session {asyncio.get_running_loop().time()-t0:.1f}s, modes={fakes[1].modes[-2:]}")

    # 14. one string fails while the session starts: the other still plays,
    #     and the next click is not swallowed by a half-started session
    for f in fakes: f.modes.clear(); f.frames = 0
    fakes[0].mode_fails = [False, True]   # prepare's check passes, get_mode fails
    await fx.play(hosts, "sparkle_wave", 1.0, True, linger=0.3)
    started = fx.task is not None and not fx.task.done()
    await fx.task
    print(f"run14 one dead: session ran={started} gen1 modes={fakes[0].modes} gen2 frames>0={fakes[1].frames > 0} live after={bool(fx.live and not fx.live.ended)}")
    # 15. every string fails: the call errors, but no stuck "live" session is left
    fakes[0].mode_fails = [True]; fakes[1].mode_fails = [True]
    try:
        await fx.play(hosts, "sparkle_wave", 1.0, True, linger=0.3); err = None
    except Exception as e: err = type(e).__name__
    stuck = bool(fx.live and not fx.live.ended)
    for f in fakes: f.modes.clear(); f.frames = 0
    await fx.play(hosts, "sparkle_wave", 1.0, True, linger=0.3)
    recovered = fx.task is not None and not fx.task.done()
    await fx.task
    print(f"run15 all dead: error={err} stuck={stuck} next click streams={recovered} frames={[f.frames > 0 for f in fakes]}")
    # 16. a stale session (task gone, never marked ended) heals on the next input
    from twinkly_fx.effects import LiveState
    fx.live = LiveState(hosts, asyncio.get_running_loop().time(), 0.3)
    await fx.dial(hosts, 0.2, 0.3, True, linger=0.0)
    healed = fx.task is not None and not fx.task.done()
    await fx.task
    fx.live = LiveState(hosts, asyncio.get_running_loop().time(), 0.3)
    await fx.stop()
    print(f"run16 stale: next dial streams={healed} stop clears={fx.live.ended}")
    # 17. a start that takes over a running effect, then fails before streaming:
    #     the strings the old effect left in realtime go back, nothing stays saved
    await fx.play([fakes[1].ip], "sparkle_wave", 5.0, True, linger=0.5)
    await asyncio.sleep(0.5)
    for f in fakes: f.modes.clear()
    def boom(devs): raise RuntimeError("make_fx failed")
    try:
        await fx._start(hosts, True, boom, "test"); err = None
    except RuntimeError as e: err = str(e)
    print(f"run17 failed takeover: error={err} gen2 modes={fakes[1].modes} final={fakes[1].mode} gen1 final={fakes[0].mode} saved={fx.saved_modes}")
    await sess.close(); await hass.async_stop()

if __name__ == "__main__":
    asyncio.run(main())
