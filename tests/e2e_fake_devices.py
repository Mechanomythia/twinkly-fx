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
        self.token = base64.b64encode(b"T" + ip.encode()[-7:].rjust(7, b"0")).decode()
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
            a.router.add_post("/xled/v1/movies/current", movie_json)
        return a
    def datagram_received(self, data, addr):
        raw = base64.b64decode(self.token)
        if self.gen1:
            ok = data[0] == 1 and data[1:9] == raw and data[9] == self.n and len(data) == 10 + self.n * 3
        else:
            ok = data[0] == 3 and data[1:9] == raw and data[9:11] == b"\0\0" and len(data) == 12 + self.n * 3
        self.frames += ok; self.bad += not ok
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
    await fx.play([f.ip for f in fakes], "sparkle_wave", 2.0, True)
    await fx.task
    for f in fakes: print(f"run1 {f.ip}: frames={f.frames} bad={f.bad} modes={f.modes}")

    # 2. supersede mid-run, then stop
    for f in fakes: f.modes.clear(); f.frames = 0
    await fx.play([f.ip for f in fakes], "sparkle_wave", 5.0, True)
    await asyncio.sleep(1)
    await fx.play([f.ip for f in fakes], "sparkle_wave", 5.0, True)
    await asyncio.sleep(1)
    await fx.stop()
    for f in fakes: print(f"run2 {f.ip}: frames={f.frames} modes={f.modes} final={f.mode}")

    # 3. only_if_on skips an off string
    fakes[0].mode = "off"; [f.modes.clear() for f in fakes]
    await fx.play([f.ip for f in fakes], "sparkle_wave", 1.0, True); await fx.task
    for f in fakes: print(f"run3 {f.ip}: modes={f.modes} final={f.mode}")

    # 4. token invalidated (core integration re-logged in) -> re-login
    fakes[1].token = base64.b64encode(b"NEWTOKEN").decode(); fakes[0].mode = "movie"
    [f.modes.clear() for f in fakes]
    await fx.play([f.ip for f in fakes], "sparkle_wave", 1.0, True); await fx.task
    for f in fakes: print(f"run4 {f.ip}: modes={f.modes} final={f.mode}")
    # 5. upload the warm twinkle movie
    [f.modes.clear() for f in fakes]
    await fx.upload_movie([f.ip for f in fakes], "warm_twinkle")
    for f in fakes: print(f"run5 {f.ip}: uploads={f.uploads} modes={f.modes} final={f.mode}")
    # 6. dial: first call starts a session, later calls only move it (no HTTP)
    [f.modes.clear() for f in fakes]
    for f in fakes: f.frames = 0
    hosts = [f.ip for f in fakes]
    await fx.dial(hosts, 0.0, 0.8, True)
    task = fx.task
    for i in range(1, 11):
        await asyncio.sleep(0.05)
        await fx.dial(hosts, i * 0.1, 0.8, True)
    same = fx.task is task
    await fx.task
    print(f"run6 dial: same_session={same} head={fx.fx.head:.2f} target={fx.fx.state.target:.2f}")
    for f in fakes: print(f"run6 {f.ip}: frames={f.frames} bad={f.bad} modes={f.modes} final={f.mode}")

    # 7. NFC sparkle takes over a dial session, then dialing again starts a new one
    [f.modes.clear() for f in fakes]
    await fx.dial(hosts, 0.0, 5, True, [(255,0,0),(0,180,0),(255,215,0)])
    await asyncio.sleep(0.3)
    await fx.play(hosts, "sparkle_wave", 1.0, True)
    await asyncio.sleep(0.2)
    await fx.dial(hosts, 0.5, 0.5, True)
    await fx.task
    for f in fakes: print(f"run7 {f.ip}: modes={f.modes} final={f.mode}")
    await sess.close(); await hass.async_stop()

asyncio.run(main())
