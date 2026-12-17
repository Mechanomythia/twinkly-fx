"""End-to-end for shows: fake Gen1 + Gen2 strings, a fake Hue bridge (HTTPS REST +
a real DTLS PSK endpoint from `openssl s_server`), a fake speaker, real HA core."""
import asyncio, json, os, ssl, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "custom_components"))
from aiohttp import web
import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from e2e_fake_devices import Fake
from twinkly_fx import FxRunner
import twinkly_fx.device as dev
import twinkly_fx.hue_ent as hue_ent
from twinkly_fx.show_manager import ShowManager

HUE_IP, APP, CK = "127.0.0.4", "appkey-abc", "00112233445566778899aabbccddeeff"
CFG = "1a2b3c4d-0000-1111-2222-333344445555"
ok = []


def check(name, cond, info=""):
    ok.append(bool(cond))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{info}]" if info else ""))


class FakeBridge:
    def __init__(self):
        self.pair_calls, self.actions, self.status = 0, [], "inactive"

    def app(self):
        a = web.Application()
        async def pair(r):
            self.pair_calls += 1
            if self.pair_calls < 3:
                return web.json_response([{"error": {"type": 101, "description": "link button not pressed"}}])
            return web.json_response([{"success": {"username": APP, "clientkey": CK.upper()}}])
        def auth(r): return r.headers.get("hue-application-key") == APP
        async def configs(r):
            if not auth(r): return web.Response(status=403)
            chans = [{"channel_id": i, "position": {"x": x, "y": y, "z": z},
                      "members": [{"service": {"rid": f"ent{i}", "rtype": "entertainment"}, "index": 0}]}
                     for i, (x, y, z) in enumerate([(-0.8, 0.8, -0.5), (0.8, 0.8, -0.5), (-0.8, -0.8, 0.6), (0.8, -0.8, 0.6), (0, 0, 1)])]
            return web.json_response({"errors": [], "data": [
                {"id": CFG, "metadata": {"name": "Christmas show"}, "status": self.status, "channels": chans},
                {"id": "other", "metadata": {"name": "TV area"}, "status": "inactive", "channels": []}]})
        async def ents(r):
            return web.json_response({"errors": [], "data": [{"id": f"ent{i}", "owner": {"rid": f"dev{i}"}} for i in range(5)]})
        async def devs(r):
            return web.json_response({"errors": [], "data": [{"id": f"dev{i}", "metadata": {"name": f"Lamp {i}"}} for i in range(5)]})
        async def action(r):
            if not auth(r): return web.Response(status=403)
            body = await r.json(); self.actions.append(body["action"])
            self.status = "active" if body["action"] == "start" else "inactive"
            return web.json_response({"errors": [], "data": [{"rid": r.match_info["id"]}]})
        a.router.add_post("/api", pair)
        a.router.add_get("/clip/v2/resource/entertainment_configuration", configs)
        a.router.add_get("/clip/v2/resource/entertainment", ents)
        a.router.add_get("/clip/v2/resource/device", devs)
        a.router.add_put("/clip/v2/resource/entertainment_configuration/{id}", action)
        return a


class DtlsServer:
    """openssl s_server as the bridge's streaming endpoint; what it decrypts goes to a file."""

    def __init__(self):
        self.path = tempfile.mktemp()
        self.f = open(self.path, "wb")
        self.p = subprocess.Popen(
            ["openssl", "s_server", "-dtls1_2", "-accept", f"{HUE_IP}:2100", "-nocert", "-psk", CK,
             "-psk_identity", APP, "-cipher", "PSK-AES128-GCM-SHA256", "-quiet"],
            stdout=self.f, stderr=subprocess.DEVNULL, stdin=subprocess.PIPE)

    def data(self) -> bytes:
        self.f.flush()
        return open(self.path, "rb").read()

    def close(self) -> bytes:
        self.p.terminate(); self.p.wait(3); self.f.close()
        return open(self.path, "rb").read()


async def main():
    tmp = tempfile.mkdtemp()
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=hue",
                    "-keyout", f"{tmp}/k.pem", "-out", f"{tmp}/c.pem"], check=True, capture_output=True)
    sctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH); sctx.load_cert_chain(f"{tmp}/c.pem", f"{tmp}/k.pem")

    fakes = [Fake("127.0.0.2", True, 175), Fake("127.0.0.3", False, 250)]
    loop = asyncio.get_running_loop()
    for f in fakes:
        r = web.AppRunner(f.app()); await r.setup()
        await web.TCPSite(r, f.ip, 80).start()
        await loop.create_datagram_endpoint(lambda f=f: f, local_addr=(f.ip, 7777))
    bridge = FakeBridge()
    r = web.AppRunner(bridge.app()); await r.setup(); await web.TCPSite(r, HUE_IP, 443, ssl_context=sctx).start()

    hass = HomeAssistant(tmp)
    await hass.async_start()
    sess = aiohttp.ClientSession(); dev.async_get_clientsession = lambda h: sess
    hue_sess = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False))
    hue_ent.async_get_clientsession = lambda h, verify_ssl=True: hue_sess
    hue_ent.bridge_host = lambda h: HUE_IP

    # fake speaker
    sp = "media_player.fake_speaker"
    calls = []
    hass.states.async_set(sp, "idle")
    async def mp(call):
        calls.append((call.service, dict(call.data)))
        if call.service == "play_media":
            async def later():
                await asyncio.sleep(0.4)
                hass.states.async_set(sp, "playing", {"media_position": 0.0, "media_position_updated_at": dt_util.utcnow()})
            hass.async_create_task(later())
        elif call.service == "media_seek":
            hass.states.async_set(sp, "playing", {"media_position": call.data["seek_position"], "media_position_updated_at": dt_util.utcnow()})
        elif call.service == "media_stop":
            hass.states.async_set(sp, "idle")
    for s in ("play_media", "volume_set", "media_stop", "media_seek"):
        hass.services.async_register("media_player", s, mp)

    fx = FxRunner(hass)
    mgr = ShowManager(hass, fx)
    await mgr.async_load()
    hosts = [f.ip for f in fakes]
    show = mgr.store.find("Christmas Eve / Sarajevo")
    check("bundled show loaded", show and len(show["cues"]) >= 20, f"{len(show['cues'])} cues")
    show["media"]["entity_id"] = sp
    await mgr.store.save(show)

    # 1. pairing: keeps asking until the link button is pressed (3rd call here)
    t0 = time.perf_counter()
    paired = await mgr.hue.pair(timeout=20)
    check("hue pairing waits for the link button", paired and bridge.pair_calls == 3 and mgr.hue.creds["client_key"] == CK.upper(),
          f"calls={bridge.pair_calls} {time.perf_counter()-t0:.1f}s")
    mgr2 = ShowManager(hass, fx); await mgr2.async_load()
    check("hue keys survive a restart", mgr2.hue.paired)

    areas = await mgr.hue.areas()
    check("entertainment areas with light names", areas[0]["name"] == "Christmas show" and areas[0]["channels"][4]["name"] == "Lamp 4")

    # 2. play the end of the show with music: seek, tree + Hue stream, ends by itself
    srv = DtlsServer(); await asyncio.sleep(0.6)
    for f in fakes: f.modes.clear(); f.frames = f.bad = 0
    t0 = time.perf_counter()
    await mgr.play(show["id"], hosts, start=88.0, media=True)
    started = time.perf_counter() - t0
    st = mgr.status()
    check("show running after play()", st["playing"] and st["t"] is not None and 87.5 < st["t"] < 89, f"t={st['t']} startup={started:.2f}s")
    check("music started, volume set and seeked", [c[0] for c in calls] == ["volume_set", "play_media", "media_seek"], str([c[0] for c in calls]))
    await asyncio.sleep(1.0)
    hue_mid = list(mgr.player.hue_last)
    mid_bytes = len(srv.data())
    await asyncio.wait_for(mgr.task, 10)
    dur = time.perf_counter() - t0
    await asyncio.sleep(2.0)   # tree handover into the movie
    out = srv.close()
    check("Hue frames arrive while streaming (not only at the end)", mid_bytes > 0, f"{mid_bytes} bytes after 1 s")
    n_msgs = out.count(b"HueStream")
    check("show ends at the end of the song", 5.0 < dur < 8.5, f"{dur:.1f}s")
    check("tree streamed and went back to its movie", all(f.frames > 100 and f.bad == 0 and f.mode == "movie" for f in fakes),
          str([(f.frames, f.bad, f.modes) for f in fakes]))
    check("Hue streamed ~50 fps over DTLS", n_msgs > 200, f"{n_msgs} msgs")
    i = out.find(b"HueStream")
    msg = out[i:i + 16 + 36 + 5 * 7]
    check("HueStream v2 header + area id + 5 channels", msg[9:11] == b"\x02\x00" and msg[16:52] == CFG.encode() and msg[52] == 0 and msg[59] == 1)
    check("Hue lights lit mid-finale", max(max(c) for c in hue_mid) > 30, str([tuple(int(v) for v in c) for c in hue_mid]))
    check("entertainment started then stopped", bridge.actions[-2:] == ["start", "stop"], str(bridge.actions))

    # 3. stop mid-show: music stops, lights hand back
    srv = DtlsServer(); await asyncio.sleep(0.6); calls.clear()
    await mgr.play(show["id"], hosts, start=40.0, media=True)
    await asyncio.sleep(1.5)
    await mgr.stop()
    await asyncio.sleep(2.0)
    srv.close()
    check("stop_show stops music, Hue and tree", calls[-1][0] == "media_stop" and not mgr.status()["playing"]
          and bridge.actions[-1] == "stop" and all(f.mode == "movie" for f in fakes), f"{calls[-1][0]} {bridge.actions[-2:]} {[f.mode for f in fakes]}")

    # 4. someone stops the music on the speaker: the show ends too
    srv = DtlsServer(); await asyncio.sleep(0.6)
    await mgr.play(show["id"], hosts, start=10.0, media=True)
    await asyncio.sleep(3.5)
    hass.states.async_set(sp, "paused")
    await asyncio.sleep(0.5)
    check("pausing the speaker ends the show", not mgr.status()["playing"])
    await asyncio.sleep(2.0); srv.close()

    # 5. Hue area missing: tree-only show, error reported
    show["hue"]["area"] = "Nope"; await mgr.store.save(show)
    await mgr.play(show["id"], hosts, start=91.0, media=False)
    st = mgr.status()
    check("missing Hue area -> tree-only show with a clear error", st["playing"] and "Nope" in (st["error"] or ""), st["error"])
    await asyncio.wait_for(mgr.task, 6); await asyncio.sleep(2.0)

    # 6. editor preview: points, draft, frames (no devices touched)
    show["hue"]["area"] = "Christmas show"
    pts = await mgr.preview_setup(hosts, "Christmas show")
    mgr.preview_draft(show)
    fr = mgr.preview_frame(64.0)
    check("preview frames for tree strings + Hue", len(fr["tree"][fakes[1].ip]) == 250 * 6 and len(fr["hue"]) == 5
          and fr["tree"][fakes[1].ip] != "0" * 1500, f"hue={fr['hue']}")
    t0 = time.perf_counter()
    for k in range(60): mgr.preview_frame(60 + k / 20)
    check("preview frame cost", (time.perf_counter() - t0) / 60 < 0.02, f"{(time.perf_counter()-t0)/60*1000:.1f} ms/frame")

    # 7. leds lane (Carol of the Bells): saved, switched off, one LED per note, restored
    lc = []
    async def lightsvc(call):
        lc.append((call.domain, call.service, dict(call.data), round(mgr.player.clock.t() or -1, 3) if mgr.player else None))
    for d, sv in (("light", "turn_on"), ("light", "turn_off"), ("scene", "create"), ("scene", "turn_on")):
        hass.services.async_register(d, sv, lightsvc)
    carol = mgr.store.find("Carol of the Bells")
    check("Carol of the Bells bundled", carol and carol["leds"]["entities"][0] == "light.nfc_reader_nfc_led_1")
    srv = DtlsServer(); await asyncio.sleep(0.6)
    await mgr.play(carol["id"], [], start=0.0, media=False)
    await asyncio.sleep(3.3)
    await mgr.stop()
    await asyncio.sleep(0.2); srv.close()
    kinds = [(c[0], c[1]) for c in lc]
    check("leds: state saved in a scene first, everything off, restored at the end",
          kinds[0] == ("scene", "create") and kinds[1] == ("light", "turn_off") and kinds[-1] == ("scene", "turn_on")
          and "light.nfc_reader_nfc_shimmer" in lc[0][2]["snapshot_entities"], kinds[:2] + kinds[-1:])
    ons = [(c[2]["entity_id"], c[3]) for c in lc if c[1] == "turn_on" and c[0] == "light" and c[2].get("brightness", 0) > 120]
    firsts = []
    for e, t in ons:
        if t is not None and t < 1.0 and (not firsts or firsts[-1][0] != e):
            firsts.append((e, t))
    check("leds: one LED per staccato note, in order, on time",
          [e[-1] for e, _ in firsts[:4]] == ["1", "2", "3", "4"]
          and all(abs(t - m) < 0.1 for (_, t), m in zip(firsts, [0.291, 0.469, 0.648, 0.826])), firsts[:4])
    n_calls = sum(1 for c in lc if c[0] == "light")
    check("leds: calls only when something changes", n_calls < 120, f"{n_calls} light calls in 3.3 s")

    await sess.close(); await hue_sess.close()
    await hass.async_stop()
    print(f"\n{sum(ok)}/{len(ok)} passed")
    sys.exit(0 if all(ok) else 1)


asyncio.run(main())
