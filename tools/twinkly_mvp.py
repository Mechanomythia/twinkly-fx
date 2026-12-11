#!/usr/bin/env python3
"""
Twinkly realtime MVP — tests the basics before we build the HA integration.

What it does:
  1. Discovers the tree strings on the LAN (Gen1 + Gen2 by default, skips Icicles)
  2. Logs in to each, prints hardware/firmware/mode
  3. Reads the LED layout (your shared tree mapping) and checks it lines up
  4. Switches both to realtime (rt) mode and streams 8 s:
       warm-yellow twinkle base -> sparkle wave rolling bottom->top across BOTH strings
  5. Restores each string's previous mode (also on Ctrl+C / errors)

Stdlib only. Run on a machine on the same network as the trees:
  python3 twinkly_mvp.py                 # auto-discover Gen1 + Gen2
  python3 twinkly_mvp.py 192.168.1.50 192.168.1.51
  python3 twinkly_mvp.py --flip          # wave goes the wrong way? flip vertical axis
  python3 twinkly_mvp.py --proto1=2      # force RT protocol for Gen1 (1 or 2) if v1 shows nothing
  python3 twinkly_mvp.py --axis=z        # use z as the height axis instead of y
  python3 twinkly_mvp.py --all           # include every Twinkly found (e.g. Icicles)
"""
import base64, json, math, os, random, socket, sys, time, urllib.request

TREE_NAMES = {"Gen1", "Gen2"}   # device_name as reported by the strings
# Known tree IPs (Gen1 = MAC ..3B3737, Gen2 = MAC ..6F7329). Used first; discovery only as fallback.
# Give them a DHCP reservation in your router so these never change.
DEFAULT_IPS = ["192.168.1.247", "192.168.1.86"]
RT_PORT = 7777
FPS = 25
DURATION = 8.0
WARM = (255, 150, 40)           # warm yellow base
SPARK = (255, 235, 190)         # white-gold sparkle


# ---------- HTTP API ----------
def http(ip, method, path, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://{ip}/xled/v1/{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Auth-Token", token)
    with urllib.request.urlopen(req, timeout=5) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def discover(timeout=4.0, repeats=5):
    """UDP replies get lost easily (esp. on weak Wi-Fi): broadcast several times."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.3)
    found, start = {}, time.time()
    end, sent = start + timeout, 0
    while time.time() < end:
        if sent < repeats and time.time() >= start + sent * (timeout / repeats):
            s.sendto(b"\x01discover", ("255.255.255.255", 5555))
            sent += 1
        try:
            data, addr = s.recvfrom(1024)
        except socket.timeout:
            continue
        if len(data) > 6 and data[4:6] == b"OK":
            found[addr[0]] = data[6:].split(b"\x00")[0].decode(errors="replace")
    return found


class Twinkly:
    def __init__(self, ip, proto1):
        self.ip = ip
        self.info = http(ip, "GET", "gestalt")
        self.name = self.info.get("device_name", ip)
        self.n = int(self.info["number_of_led"])
        self.bpl = int(self.info.get("bytes_per_led", 3))
        self.fw = http(ip, "GET", "fw/version").get("version", "?")
        # Gen2+ reports fw_family; Gen1 doesn't and speaks the older RT protocol
        self.gen1 = "fw_family" not in self.info
        self.proto = proto1 if self.gen1 else 3
        self.login()

    def login(self):
        challenge = base64.b64encode(os.urandom(32)).decode()
        r = http(self.ip, "POST", "login", {"challenge": challenge})
        self.token = r["authentication_token"]
        http(self.ip, "POST", "verify", {"challenge-response": r["challenge-response"]}, self.token)
        self.raw_token = base64.b64decode(self.token)

    def get_mode(self):
        return http(self.ip, "GET", "led/mode", token=self.token).get("mode")

    def set_mode(self, mode):
        return http(self.ip, "POST", "led/mode", {"mode": mode}, self.token)

    def layout(self):
        try:
            return http(self.ip, "GET", "led/layout/full", token=self.token)
        except Exception as e:
            return {"error": str(e)}

    def send(self, sock, frame):
        if self.proto == 1:
            sock.sendto(b"\x01" + self.raw_token + bytes([self.n]) + frame, (self.ip, RT_PORT))
        elif self.proto == 2:
            sock.sendto(b"\x02" + self.raw_token + b"\x00" + frame, (self.ip, RT_PORT))
        else:  # v3: fragments of max 900 bytes
            for i in range(0, len(frame), 900):
                hdr = b"\x03" + self.raw_token + b"\x00\x00" + bytes([i // 900])
                sock.sendto(hdr + frame[i:i + 900], (self.ip, RT_PORT))


# ---------- effect ----------
def clamp(v):
    return max(0, min(255, int(v)))


def render(t, heights, phases, sparks):
    """Return list of (r,g,b) for one string at time t."""
    out = []
    wave_on = 1.0 <= t <= 3.8
    front = (t - 1.0) / 2.5 * 1.3 - 0.15          # sweeps -0.15 .. 1.15
    for i, h in enumerate(heights):
        # base: subtle warm twinkle
        b = 0.30 + 0.12 * math.sin(phases[i][0] + t * phases[i][1])
        r, g, bl = (c * b for c in WARM)
        # wave: bright band + spawn sparkles near the front
        if wave_on:
            band = math.exp(-((h - front) / 0.07) ** 2)
            r, g, bl = r + 120 * band, g + 90 * band, bl + 40 * band
            if random.random() < band * 0.35:
                sparks[i] = 1.0
        # lingering sparkles decay
        if sparks[i] > 0.02:
            s = sparks[i]
            r, g, bl = r + SPARK[0] * s, g + SPARK[1] * s, bl + SPARK[2] * s
            sparks[i] *= 0.82
        else:
            sparks[i] = 0.0
        out.append((clamp(r), clamp(g), clamp(bl)))
    return out


def to_bytes(pixels, bpl):
    pad = b"\x00" * (bpl - 3)
    return b"".join(bytes(p) + pad for p in pixels)


# ---------- main ----------
def main():
    argv = sys.argv[1:]
    flip = "--flip" in argv
    include_all = "--all" in argv
    proto1 = 1
    axis = "y"
    for a in argv:
        if a.startswith("--axis="):
            axis = a.split("=", 1)[1]
        if a.startswith("--proto1="):
            proto1 = int(a.split("=", 1)[1])
    ips = [a for a in argv if not a.startswith("--")]

    if not ips and "--discover" not in argv:
        for ip in DEFAULT_IPS:
            try:
                http(ip, "GET", "gestalt")
                ips.append(ip)
            except Exception as e:
                print(f"Default IP {ip} not reachable ({e})")
        if len(ips) < len(DEFAULT_IPS):
            print("Falling back to discovery ...")
            ips = []
    if not ips:
        found = discover()
        print("Discovered:", found or "nothing (try passing IPs)")
        # discovery returns the hostname (Twinkly_<MAC>); ask each device for its real name
        ips = []
        for ip in found:
            try:
                name = http(ip, "GET", "gestalt").get("device_name", "")
            except Exception as e:
                print(f"  {ip}: gestalt failed ({e})")
                continue
            print(f"  {ip} -> {name}")
            if include_all or name in TREE_NAMES:
                ips.append(ip)
    if not ips:
        sys.exit("No tree strings found.")

    devs = [Twinkly(ip, proto1) for ip in ips]
    for d in devs:
        print(f"\n== {d.name} @ {d.ip}")
        print(f"   product={d.info.get('product_code')} fw={d.fw} leds={d.n} "
              f"bytes/led={d.bpl} gen1={d.gen1} rt_proto=v{d.proto} mode={d.get_mode()}")

    # --- layout / mapping check ---
    layouts = {}
    for d in devs:
        lay = d.layout()
        coords = lay.get("coordinates") or []
        print(f"   layout source={lay.get('source')} coords={len(coords)} "
              f"{'OK' if len(coords) == d.n else 'MISMATCH -> fallback to LED index'}")
        if coords:
            for ax in "xyz":
                vals = [c.get(ax, 0) for c in coords]
                print(f"     {ax}: {min(vals):.3f} .. {max(vals):.3f}")
        layouts[d.ip] = coords if len(coords) == d.n else None

    # normalise height (y) over BOTH strings together so the wave crosses the whole tree
    all_y = [c.get(axis, 0) for cs in layouts.values() if cs for c in cs]
    y_min, y_max = (min(all_y), max(all_y)) if all_y else (0, 1)
    span = (y_max - y_min) or 1
    heights = {}
    for d in devs:
        cs = layouts[d.ip]
        hs = [(c.get(axis, 0) - y_min) / span for c in cs] if cs else [i / d.n for i in range(d.n)]
        heights[d.ip] = [1 - h for h in hs] if flip else hs

    phases = {d.ip: [(random.uniform(0, 6.3), random.uniform(1.5, 4.0)) for _ in range(d.n)] for d in devs}
    sparks = {d.ip: [0.0] * d.n for d in devs}

    prev = {d.ip: d.get_mode() for d in devs}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print(f"\nStreaming {DURATION}s at {FPS} fps ... (Ctrl+C to stop)")
    frames, start = 0, time.time()
    try:
        for d in devs:
            d.set_mode("rt")
        while (t := time.time() - start) < DURATION:
            for d in devs:
                d.send(sock, to_bytes(render(t, heights[d.ip], phases[d.ip], sparks[d.ip]), d.bpl))
            frames += 1
            time.sleep(max(0, start + frames / FPS - time.time()))
    except KeyboardInterrupt:
        print("stopped")
    finally:
        elapsed = time.time() - start
        print(f"Sent {frames} frames in {elapsed:.1f}s = {frames / elapsed:.1f} fps")
        for d in devs:
            back = prev[d.ip] if prev[d.ip] not in (None, "rt") else "movie"
            try:
                d.set_mode(back)
                print(f"Restored {d.name} -> {back}")
            except Exception as e:
                print(f"Could not restore {d.name}: {e}")


if __name__ == "__main__":
    main()
