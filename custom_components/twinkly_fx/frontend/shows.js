// Tree FX · Shows: a timeline editor for music-synced light shows.
// Three lanes (tree, Hue, LEDs) of cues on top of the song's waveform, beat grid and markers.
// Preview plays the song in the browser and draws the lights here; "Play on lights"
// runs the real show (speaker + tree + Hue) from the cursor. Edits apply live.

const CSS = `
:host { position:absolute; inset:0; display:flex; flex-direction:column; background:var(--primary-background-color);
  color:var(--primary-text-color); font-family:var(--paper-font-body1_-_font-family, Roboto, sans-serif); z-index:5; }
:host([hidden]) { display:none; }
header { display:flex; align-items:center; gap:8px; padding:8px 12px; flex-wrap:wrap;
  background:var(--app-header-background-color, var(--primary-color)); color:var(--app-header-text-color, #fff); }
header h1 { font-size:20px; font-weight:400; margin:0 8px 0 0; }
header select, header input { font-size:14px; padding:4px 6px; border-radius:4px; border:0; }
header input.name { width:220px; }
header input.num { width:64px; }
header label { font-size:13px; opacity:.85; }
button { cursor:pointer; border:0; border-radius:4px; padding:6px 11px; font-size:14px;
  background:var(--secondary-background-color); color:var(--primary-text-color); }
header button { background:rgba(255,255,255,.18); color:inherit; }
button.primary { background:var(--primary-color); color:var(--text-primary-color,#fff); }
button.on { background:#c62828; color:#fff; }
.main { flex:1; display:grid; grid-template-columns: 1fr 340px; min-height:0; }
.left { display:flex; flex-direction:column; min-width:0; min-height:0; }
.tl { position:relative; flex:0 0 auto; border-bottom:1px solid var(--divider-color); }
#tl { width:100%; display:block; cursor:crosshair; }
.stage { flex:1; display:grid; grid-template-columns: 1fr 1fr; min-height:0; background:#05070c; }
.stage canvas { width:100%; height:100%; display:block; }
.right { border-left:1px solid var(--divider-color); overflow:auto; padding:8px 10px; font-size:13px; }
.right h3 { font-size:12px; text-transform:uppercase; opacity:.6; margin:12px 0 6px; font-weight:500; }
.f { display:flex; align-items:center; gap:6px; margin:4px 0; }
.f > label { width:96px; flex:none; opacity:.85; }
.f input, .f select { flex:1; min-width:0; padding:3px 5px; background:var(--card-background-color); color:var(--primary-text-color);
  border:1px solid var(--divider-color); border-radius:3px; }
.f input[type=color] { flex:none; width:34px; height:26px; padding:0; }
.cols { display:flex; gap:4px; flex-wrap:wrap; flex:1; align-items:center; }
.hint { font-size:12px; opacity:.6; line-height:1.45; }
.status { font:12px ui-monospace, monospace; opacity:.85; margin-left:auto; }
.err { color:#ff8a80; }
`;

const LANES = ["tree", "hue", "leds"];
const LANE_COL = { tree: "#2e7d32", hue: "#6a1b9a", leds: "#00838f" };
const LANE_NAME = { tree: "TREE", hue: "HUE", leds: "LEDS" };
const ROW = 22;

class TwinklyFxShows extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.show = null;
    this.sel = null;
    this.cursor = 0;
    this.x0 = 0;          // seconds at the left edge
    this.pps = 0;         // pixels per second (0 = fit)
    this.playing = null;  // "preview" | "live" | null
    this.dirty = false;
    this.points = null;
    this.frame = null;
    this.rects = [];
    this.drag = null;
  }

  set hass(h) { const first = !this._hass; this._hass = h; if (first) this._init(); }
  get hass() { return this._hass; }

  async _init() {
    this.shadowRoot.innerHTML = `<style>${CSS}</style>
      <header>
        <button id="back" title="Back to patterns">← Patterns</button>
        <h1>Shows</h1>
        <select id="pick"></select>
        <input class="name" id="name" placeholder="Show name">
        <button id="save">Save</button>
        <button id="prev" class="primary" title="Space">▶ Preview</button>
        <button id="live" title="Speaker + tree + Hue, from the cursor">▶ Play on lights</button>
        <label>Latency <input class="num" id="lat" type="number" step="0.02"></label>
        <label>Snap <input id="snap" type="checkbox" checked></label>
        <span class="status" id="st"></span>
      </header>
      <div class="main">
        <div class="left">
          <div class="tl"><canvas id="tl" height="300"></canvas></div>
          <div class="stage"><canvas id="tree"></canvas><canvas id="room"></canvas></div>
        </div>
        <div class="right" id="insp"></div>
      </div>
      <audio id="audio" preload="auto"></audio>`;
    const $ = (id) => this.shadowRoot.getElementById(id);
    this.$ = $;
    $("back").onclick = () => this.dispatchEvent(new CustomEvent("close"));
    $("save").onclick = () => this._save();
    $("prev").onclick = () => this._togglePreview();
    $("live").onclick = () => this._toggleLive();
    $("pick").onchange = () => this._load($("pick").value);
    $("name").oninput = () => { this.show.name = $("name").value; this._changed(); };
    $("lat").oninput = () => { this.show.latency = parseFloat($("lat").value) || 0; this._changed(); };
    this._tlEvents($("tl"));
    this.addEventListener("keydown", (e) => this._key(e));
    this.tabIndex = 0;
    new ResizeObserver(() => this._draw()).observe($("tl"));
    const info = await this.hass.callWS({ type: "twinkly_fx/show_list" });
    this.info = info;
    $("pick").innerHTML = info.shows.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("");
    if (info.shows.length) await this._load(info.shows[0].id);
    this._tick();
  }

  async _load(id) {
    this._stopAll();
    this.show = await this.hass.callWS({ type: "twinkly_fx/show_get", show_id: id });
    this.sel = null; this.cursor = 0; this.x0 = 0; this.pps = 0; this.dirty = false;
    this.$("pick").value = id;
    this.$("name").value = this.show.name || "";
    this.$("lat").value = this.show.latency || 0;
    this._inspector();
    this._draw();
    this.hass.callWS({ type: "twinkly_fx/show_draft", show: this.show });
    try {
      this.points = await this.hass.callWS({ type: "twinkly_fx/show_points", area: (this.show.hue || {}).area || null });
    } catch (e) { this.points = { tree: {}, hue: [] }; this._status(String(e.message || e), true); }
    this._audio();
  }

  async _audio() {
    const a = this.$("audio");
    const id = (this.show.media || {}).content_id;
    this.audioOk = false;
    if (!id) return;
    try {
      const r = await this.hass.callWS({ type: "media_source/resolve_media", media_content_id: id });
      a.src = this.hass.hassUrl(r.url);
      this.audioOk = true;
    } catch (e) {
      this._status("Song not found in HA media (upload it under Media → My media). Preview runs silent.", true);
    }
  }

  _changed() {
    this.dirty = true;
    this.$("save").textContent = "Save •";
    clearTimeout(this._dt);
    this._dt = setTimeout(() => this.hass.callWS({ type: "twinkly_fx/show_draft", show: this.show }), 120);
    this._draw();
  }

  async _save() {
    const s = await this.hass.callWS({ type: "twinkly_fx/show_save", show: this.show });
    this.show.id = s.id;
    this.dirty = false;
    this.$("save").textContent = "Save";
    this._status("Saved");
  }

  _status(msg, err = false) {
    const st = this.$("st");
    st.textContent = msg; st.className = "status" + (err ? " err" : "");
  }

  // ------------------------------------------------------------ playback
  _togglePreview() {
    if (this.playing) { this._stopAll(); return; }
    this.playing = "preview";
    this.$("prev").classList.add("on"); this.$("prev").textContent = "■ Stop";
    const a = this.$("audio");
    this.t0 = performance.now() / 1000 - this.cursor;
    if (this.audioOk) { a.currentTime = this.cursor; a.play().catch(() => { this.audioOk = false; }); }
  }

  async _toggleLive() {
    if (this.playing) { this._stopAll(); return; }
    if (this.dirty) await this._save();
    this.playing = "live";
    this.$("live").classList.add("on"); this.$("live").textContent = "■ Stop lights";
    this._status("Starting… (lights go dark, then the music starts)");
    try {
      await this.hass.callWS({ type: "twinkly_fx/show_play", show_id: this.show.id, start: this.cursor });
    } catch (e) { this._status(String(e.message || e), true); this._stopAll(); }
  }

  _stopAll() {
    const was = this.playing;
    this.playing = null;
    const a = this.$ && this.$("audio");
    if (a) a.pause();
    if (this.$) {
      this.$("prev").classList.remove("on"); this.$("prev").textContent = "▶ Preview";
      this.$("live").classList.remove("on"); this.$("live").textContent = "▶ Play on lights";
    }
    if (was === "live") this.hass.callWS({ type: "twinkly_fx/show_stop" });
  }

  async _tick() {
    if (!this.isConnected && this._started) return;
    this._started = true;
    if (this.hidden && !this.playing) { setTimeout(() => this._tick(), 500); return; }
    try {
      if (this.playing === "preview") {
        const a = this.$("audio");
        this.cursor = this.audioOk && !a.paused ? a.currentTime - (this.show.latency || 0) : performance.now() / 1000 - this.t0;
        if (this.cursor >= (this.show.duration || 0)) { this._stopAll(); }
        this._follow();
      } else if (this.playing === "live") {
        const st = await this.hass.callWS({ type: "twinkly_fx/show_status" });
        if (st.t != null) { this.cursor = st.t; this._follow(); this._status(st.error ? "Running · " + st.error : "Running on the lights", !!st.error); }
        else if (this._liveSeen) { this._liveSeen = false; this._stopAll(); this._status("Show ended"); }
        if (st.playing) this._liveSeen = true;
      }
      if (this.points) this.frame = await this.hass.callWS({ type: "twinkly_fx/show_frame", t: this.cursor });
      this._draw();
      this._stage();
    } catch (e) { /* keep ticking */ }
    setTimeout(() => this._tick(), this.playing ? 50 : 200);
  }

  _follow() {
    const w = this.$("tl").clientWidth, pps = this._pps();
    if ((this.cursor - this.x0) * pps > w * 0.85) this.x0 = Math.max(0, this.cursor - (w * 0.15) / pps);
  }

  // ------------------------------------------------------------ timeline
  _pps() {
    const w = this.$("tl").clientWidth || 800;
    return this.pps || w / Math.max(1, this.show ? this.show.duration : 60);
  }
  _x(t) { return (t - this.x0) * this._pps(); }
  _t(x) { return this.x0 + x / this._pps(); }

  _layout() {
    // stack overlapping cues of a lane into rows
    const rows = {};
    for (const lane of LANES) {
      const cues = this.show.cues.filter((c) => c.lane === lane).sort((a, b) => a.start - b.start);
      const ends = [];
      for (const c of cues) {
        let r = ends.findIndex((e) => e <= c.start + 1e-6);
        if (r < 0) { r = ends.length; ends.push(0); }
        ends[r] = c.end; c._row = r;
      }
      rows[lane] = Math.max(1, ends.length);
    }
    return rows;
  }

  _tracks() { return Object.keys(this.show.tracks || {}).concat(["beat", "bar"]); }

  _draw() {
    const cv = this.$("tl");
    if (!this.show || !cv) return;
    const rows = this._layout();
    const tracks = this._tracks();
    const H = 18 + 16 + 56 + tracks.length * 11 + 6 + LANES.reduce((s, l) => s + rows[l] * ROW + 18, 0);
    const dpr = window.devicePixelRatio || 1, W = cv.clientWidth;
    if (cv.width !== W * dpr || cv.height !== H * dpr) { cv.width = W * dpr; cv.height = H * dpr; cv.style.height = H + "px"; }
    const g = cv.getContext("2d");
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, W, H);
    g.fillStyle = "#11151c"; g.fillRect(0, 0, W, H);
    const pps = this._pps(), t1 = this._t(W);
    g.font = "11px sans-serif"; g.textBaseline = "middle";
    // ruler
    const step = pps > 60 ? 1 : pps > 20 ? 2 : pps > 8 ? 5 : 10;
    g.fillStyle = "#8a93a3";
    for (let s = Math.ceil(this.x0 / step) * step; s < t1; s += step) {
      const x = this._x(s); g.fillRect(x, 12, 1, 6);
      g.fillText(fmt(s), x + 3, 8);
    }
    let y = 18;
    // sections
    const secs = this.show.sections || [];
    secs.forEach((s, i) => {
      const x = this._x(s.t), x2 = this._x(i + 1 < secs.length ? secs[i + 1].t : this.show.duration);
      g.fillStyle = i % 2 ? "#1d2430" : "#252d3b"; g.fillRect(x, y, x2 - x, 16);
      g.fillStyle = "#c9d1dd"; g.fillText(s.name, x + 4, y + 8);
    });
    y += 16;
    // waveform (envelopes)
    const env = this.show.env || {};
    const wf = (arr, col, scale) => {
      if (!arr) return;
      g.fillStyle = col;
      for (let x = 0; x < W; x++) {
        const i = Math.floor(this._t(x) * 20);
        if (i < 0 || i >= arr.length) continue;
        const v = arr[i] * scale * 26;
        g.fillRect(x, y + 28 - v, 1, v * 2);
      }
    };
    wf(env.all, "#3b4a63", 1); wf(env.low, "rgba(255,120,60,.45)", 0.8); wf(env.high, "rgba(120,200,255,.35)", 0.6);
    // beat grid
    const gr = this.show.grid || {};
    if (gr.bar > 0) {
      for (let b = gr.start; b < t1; b += gr.bar) {
        if (b < this.x0) continue;
        g.fillStyle = "rgba(255,255,255,.07)"; g.fillRect(this._x(b), y, 1, H - y);
      }
    }
    y += 56;
    // marker tracks
    const tl = this._trackTimes();
    for (const name of tracks) {
      g.fillStyle = "#6b7587"; g.font = "9px sans-serif"; g.fillText(name, 4, y + 5); g.font = "11px sans-serif";
      g.fillStyle = "#e0b050";
      for (const m of tl[name] || []) { if (m >= this.x0 && m <= t1) g.fillRect(this._x(m), y + 1, 2, 8); }
      y += 11;
    }
    y += 6;
    // lanes
    this.rects = [];
    this.laneY = {};
    for (const lane of LANES) {
      g.fillStyle = "#9aa4b5"; g.fillText(LANE_NAME[lane] || lane.toUpperCase(), 4, y + 8);
      y += 16;
      this.laneY[lane] = [y, y + rows[lane] * ROW];
      g.fillStyle = "rgba(255,255,255,.03)"; g.fillRect(0, y, W, rows[lane] * ROW);
      for (const c of this.show.cues.filter((c) => c.lane === lane)) {
        const x = this._x(c.start), x2 = this._x(c.end), yy = y + c._row * ROW;
        if (x2 < 0 || x > W) continue;
        const sel = c === this.sel;
        const col = ((c.params || {}).colors || [])[0] || "#888";
        g.fillStyle = sel ? "#fff" : LANE_COL[lane];
        g.fillRect(x, yy + 1, Math.max(2, x2 - x), ROW - 3);
        g.fillStyle = col; g.fillRect(x, yy + 1, 4, ROW - 3);
        g.fillStyle = sel ? "#000" : "#fff";
        g.save(); g.beginPath(); g.rect(x, yy, x2 - x, ROW); g.clip();
        g.fillText(`${c.label || c.effect}`, x + 7, yy + ROW / 2);
        g.restore();
        this.rects.push({ c, x, x2, y: yy, y2: yy + ROW });
      }
      y += rows[lane] * ROW + 2;
    }
    // cursor
    g.fillStyle = this.playing ? "#ff5252" : "#ffffff";
    g.fillRect(this._x(this.cursor), 0, 1.5, H);
  }

  _trackTimes() {
    const out = { ...(this.show.tracks || {}) };
    const gr = this.show.grid || {};
    if (gr.bar > 0) {
      const beat = gr.bar / (gr.beats || 4), b = [], bars = [];
      for (let t = gr.start; t < this.show.duration; t += beat) b.push(t);
      for (let t = gr.start; t < this.show.duration; t += gr.bar) bars.push(t);
      out.beat = out.beat || b; out.bar = out.bar || bars;
    }
    return out;
  }

  _snap(t) {
    if (!this.$("snap").checked) return Math.max(0, t);
    const tol = 8 / this._pps();
    let best = t, bd = tol;
    const tt = this._trackTimes();
    for (const k in tt) for (const m of tt[k]) { const d = Math.abs(m - t); if (d < bd) { bd = d; best = m; } }
    for (const s of this.show.sections || []) { const d = Math.abs(s.t - t); if (d < bd) { bd = d; best = s.t; } }
    return Math.max(0, Math.round(best * 1000) / 1000);
  }

  _hit(x, y) {
    for (const r of this.rects) if (x >= r.x - 4 && x <= r.x2 + 4 && y >= r.y && y <= r.y2) {
      const edge = x - r.x < 6 ? "start" : r.x2 - x < 6 ? "end" : "move";
      return { ...r, edge };
    }
    return null;
  }

  _tlEvents(cv) {
    const pos = (e) => { const b = cv.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
    cv.addEventListener("mousedown", (e) => {
      this.focus();
      const [x, y] = pos(e);
      const h = this._hit(x, y);
      if (h) {
        this.sel = h.c; this._inspector();
        this.drag = { c: h.c, edge: h.edge, t: this._t(x), s: h.c.start, e: h.c.end };
      } else {
        this.cursor = Math.max(0, this._t(x));
        if (this.playing === "preview") this._seekPreview();
        this.drag = { scrub: true };
      }
      this._draw();
    });
    cv.addEventListener("mousemove", (e) => {
      const [x, y] = pos(e);
      if (!this.drag) {
        const h = this._hit(x, y);
        cv.style.cursor = h ? (h.edge === "move" ? "grab" : "ew-resize") : "crosshair";
        return;
      }
      const t = this._t(x);
      if (this.drag.scrub) { this.cursor = Math.max(0, t); this._draw(); return; }
      const d = this.drag, c = d.c, dt = t - d.t;
      if (d.edge === "move") {
        const len = d.e - d.s; c.start = this._snap(d.s + dt); c.end = Math.round((c.start + len) * 1000) / 1000;
      } else if (d.edge === "start") c.start = Math.min(this._snap(d.s + dt), c.end - 0.05);
      else c.end = Math.max(this._snap(d.e + dt), c.start + 0.05);
      d.moved = true;
      this._draw(); this._inspector(true);
    });
    window.addEventListener("mouseup", () => {
      if (this.drag && this.drag.moved) this._changed();
      if (this.drag && this.drag.scrub && this.playing === "preview") this._seekPreview();
      this.drag = null;
    });
    cv.addEventListener("dblclick", (e) => {
      const [x, y] = pos(e);
      if (this._hit(x, y)) return;
      const lane = LANES.find((l) => y >= this.laneY[l][0] - 16 && y <= this.laneY[l][1] + 6);
      if (!lane) return;
      const t = this._snap(this._t(x));
      const c = { id: lane[0] + Math.random().toString(36).slice(2, 8), lane, start: t, end: t + 2, effect: "sparkle",
        label: "", params: { ...this.info.effects.sparkle } };
      this.show.cues.push(c); this.sel = c; this._inspector(); this._changed();
    });
    cv.addEventListener("wheel", (e) => {
      e.preventDefault();
      const [x] = pos(e);
      if (e.ctrlKey || e.metaKey || e.altKey) {
        const t = this._t(x), pps = this._pps() * (e.deltaY < 0 ? 1.25 : 0.8);
        this.pps = Math.max(2, Math.min(600, pps));
        this.x0 = Math.max(0, t - x / this.pps);
      } else {
        this.x0 = Math.max(0, this.x0 + (e.deltaX || e.deltaY) / this._pps());
      }
      this._draw();
    }, { passive: false });
  }

  _seekPreview() {
    const a = this.$("audio");
    this.t0 = performance.now() / 1000 - this.cursor;
    if (this.audioOk) a.currentTime = this.cursor + (this.show.latency || 0);
  }

  _key(e) {
    const tag = (e.composedPath()[0].tagName || "").toLowerCase();
    if (tag === "input" || tag === "select" || tag === "textarea") return;
    if (e.key === " ") { e.preventDefault(); this._togglePreview(); }
    else if ((e.key === "Delete" || e.key === "Backspace") && this.sel) {
      this.show.cues = this.show.cues.filter((c) => c !== this.sel); this.sel = null; this._inspector(); this._changed();
    } else if (e.key === "d" && (e.ctrlKey || e.metaKey) && this.sel) {
      e.preventDefault();
      const c = JSON.parse(JSON.stringify(this.sel)); const len = c.end - c.start;
      c.id = c.lane[0] + Math.random().toString(36).slice(2, 8); c.start = this.sel.end; c.end = c.start + len;
      this.show.cues.push(c); this.sel = c; this._inspector(); this._changed();
    } else if (e.key === "s" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); this._save(); }
    else if (e.key === "Home") { this.cursor = 0; this.x0 = 0; this._draw(); }
  }

  // ------------------------------------------------------------ inspector
  _inspector(timesOnly = false) {
    const el = this.$("insp"), c = this.sel;
    if (timesOnly && c && this._inspFor === c) {
      el.querySelector("#cs").value = c.start.toFixed(3); el.querySelector("#ce").value = c.end.toFixed(3); return;
    }
    this._inspFor = c;
    if (!c) {
      el.innerHTML = `<h3>Show</h3>
        <div class="f"><label>Speaker</label><select id="mp">${(this.info?.media_players || []).map((m) => `<option ${m === (this.show?.media || {}).entity_id ? "selected" : ""}>${m}</option>`).join("")}</select></div>
        <div class="f"><label>Song</label><input id="song" value="${esc((this.show?.media || {}).content_id || "")}"></div>
        <div class="f"><label>Volume</label><input id="vol" type="number" step="0.05" min="0" max="1" value="${(this.show?.media || {}).volume ?? ""}"></div>
        <div class="f"><label>Hue area</label><input id="area" value="${esc((this.show?.hue || {}).area || "")}"></div>
        <div class="f"><label>Hue: leave dark</label><input id="skip" placeholder="channel names or ids, comma separated" value="${esc(((this.show?.hue || {}).skip || []).join(", "))}"></div>
        <div class="f"><label>LED lights</label><input id="leds" placeholder="light.a, light.b, …" value="${esc(((this.show?.leds || {}).entities || []).join(", "))}"></div>
        <div class="f"><label>LEDs: switch off</label><input id="ledoff" placeholder="lights to switch off during the show" value="${esc(((this.show?.leds || {}).off || []).join(", "))}"></div>
        <h3>Order of the lights in the room</h3>
        <div class="hint">One line per place, in physical order. Refs: <code>tree</code>, <code>hue:&lt;channel name or id&gt;</code>,
        <code>leds:&lt;n or entity&gt;</code>; several refs on one line (comma separated) share a place. Used by <b>walk</b> and <b>step</b>.</div>
        <textarea id="order" rows="7" style="width:100%;box-sizing:border-box;font:12px ui-monospace,monospace;background:var(--card-background-color);color:var(--primary-text-color);border:1px solid var(--divider-color)">${esc((this.show?.order || []).map((s) => (Array.isArray(s) ? s : [s]).join(", ")).join("\n"))}</textarea>
        <h3>How to</h3>
        <div class="hint">Click a cue to edit it · drag to move, drag its ends to trim (snaps to markers and beats, untick Snap for free) ·
        double-click an empty lane to add a cue · Del removes · Ctrl+D duplicates after itself · Space previews from the cursor ·
        Ctrl/Alt+wheel zooms, wheel scrolls.<br><br>
        <b>Latency</b>: if the lights are early compared with what you hear on the speaker, raise it (in seconds). <br><br>
        Effects in the same lane add up. Each effect works on both lanes: on the tree height is up the tree, for Hue it's the
        height you gave each light in the entertainment area; "around" is around the trunk vs. around the middle of the room.</div>`;
      const bind = (id, fn) => { el.querySelector(id).onchange = (e) => { fn(e.target.value); this._changed(); if (id === "#song") this._audio(); }; };
      bind("#mp", (v) => (this.show.media = { ...(this.show.media || {}), entity_id: v }));
      bind("#song", (v) => (this.show.media = { ...(this.show.media || {}), content_id: v }));
      bind("#vol", (v) => (this.show.media = { ...(this.show.media || {}), volume: v === "" ? null : parseFloat(v) }));
      const list = (v) => v.split(",").map((x) => x.trim()).filter(Boolean);
      bind("#skip", (v) => (this.show.hue = { ...(this.show.hue || {}), skip: list(v) }));
      bind("#leds", (v) => (this.show.leds = { ...(this.show.leds || {}), entities: list(v) }));
      bind("#ledoff", (v) => (this.show.leds = { ...(this.show.leds || {}), off: list(v) }));
      bind("#order", (v) => (this.show.order = v.split("\n").map(list).filter((l) => l.length)));
      bind("#area", async (v) => { this.show.hue = { ...(this.show.hue || {}), area: v };
        this.points = await this.hass.callWS({ type: "twinkly_fx/show_points", area: v }).catch(() => this.points); });
      return;
    }
    const fx = this.info.effects, defs = { ...(fx[c.effect] || {}), ...this.info.common };
    c.params = c.params || {};
    const tracks = this._tracks();
    let h = `<h3>${LANE_NAME[c.lane] || c.lane} cue</h3>
      <div class="f"><label>Label</label><input id="lb" value="${esc(c.label || "")}"></div>
      <div class="f"><label>Effect</label><select id="ef">${Object.keys(fx).map((k) => `<option ${k === c.effect ? "selected" : ""}>${k}</option>`).join("")}</select></div>
      <div class="f"><label>Lane</label><select id="ln">${LANES.map((l) => `<option ${l === c.lane ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="f"><label>Start</label><input id="cs" type="number" step="0.01" value="${c.start.toFixed(3)}"></div>
      <div class="f"><label>End</label><input id="ce" type="number" step="0.01" value="${c.end.toFixed(3)}"></div>
      <h3>Parameters</h3>`;
    for (const [k, dv] of Object.entries(defs)) {
      const v = c.params[k] ?? dv;
      if (k === "colors") {
        const cols = Array.isArray(v) ? v : [v];
        h += `<div class="f"><label>colors</label><div class="cols">${cols.map((col, i) => `<input type="color" data-ci="${i}" value="${col}">`).join("")}
          <button id="cadd" title="Add colour">+</button><button id="cdel" title="Remove last">−</button></div></div>`;
      } else if (k === "on") {
        h += `<div class="f"><label>on (track)</label><select data-k="on"><option value="">—</option>${tracks.map((t) => `<option ${t === v ? "selected" : ""}>${t}</option>`).join("")}</select></div>`;
      } else if (k === "along") {
        h += `<div class="f"><label>along</label><select data-k="along">${["lane", "all"].map((b) => `<option ${b === v ? "selected" : ""}>${b}</option>`).join("")}</select></div>`;
      } else if (k === "react") {
        h += `<div class="f"><label>react to</label><select data-k="react">${["", "all", "low", "mid", "high"].map((b) => `<option value="${b}" ${b === v ? "selected" : ""}>${b || "—"}</option>`).join("")}</select></div>`;
      } else if (typeof dv === "boolean") {
        h += `<div class="f"><label>${k}</label><input type="checkbox" data-k="${k}" ${v ? "checked" : ""} style="flex:none"></div>`;
      } else {
        h += `<div class="f"><label>${k}</label><input type="number" step="any" data-k="${k}" value="${v}"></div>`;
      }
    }
    h += `<div class="hint" style="margin-top:10px">${HELP[c.effect] || ""}</div>`;
    el.innerHTML = h;
    const q = (s) => el.querySelector(s);
    q("#lb").oninput = (e) => { c.label = e.target.value; this._changed(); };
    q("#ef").onchange = (e) => {
      c.effect = e.target.value;
      const keep = { colors: c.params.colors };
      for (const k of Object.keys(this.info.common)) if (k in c.params) keep[k] = c.params[k];
      c.params = { ...fx[c.effect], ...keep };
      this._inspector(); this._changed();
    };
    q("#ln").onchange = (e) => { c.lane = e.target.value; this._inspector(); this._changed(); };
    q("#cs").onchange = (e) => { c.start = Math.min(parseFloat(e.target.value) || 0, c.end - 0.05); this._changed(); };
    q("#ce").onchange = (e) => { c.end = Math.max(parseFloat(e.target.value) || 0, c.start + 0.05); this._changed(); };
    el.querySelectorAll("[data-ci]").forEach((inp) => inp.oninput = () => {
      const cols = Array.isArray(c.params.colors) ? [...c.params.colors] : [...(defs.colors || [])];
      cols[+inp.dataset.ci] = inp.value; c.params.colors = cols; this._changed();
    });
    const cadd = q("#cadd"), cdel = q("#cdel");
    if (cadd) cadd.onclick = () => { const cols = [...(c.params.colors || defs.colors || [])]; cols.push(cols[cols.length - 1] || "#ffffff"); c.params.colors = cols; this._inspector(); this._changed(); };
    if (cdel) cdel.onclick = () => { const cols = [...(c.params.colors || defs.colors || [])]; if (cols.length > 1) cols.pop(); c.params.colors = cols; this._inspector(); this._changed(); };
    el.querySelectorAll("[data-k]").forEach((inp) => inp.onchange = () => {
      const k = inp.dataset.k;
      c.params[k] = inp.type === "checkbox" ? inp.checked : inp.tagName === "SELECT" ? inp.value : parseFloat(inp.value);
      this._changed();
    });
  }

  // ------------------------------------------------------------ light preview
  _stage() {
    if (!this.points || !this.frame) return;
    const draw = (cv, fn) => {
      const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, H = cv.clientHeight;
      if (!W || !H) return;
      if (cv.width !== W * dpr) { cv.width = W * dpr; cv.height = H * dpr; }
      const g = cv.getContext("2d"); g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.fillStyle = "#05070c"; g.fillRect(0, 0, W, H);
      g.globalCompositeOperation = "lighter";
      fn(g, W, H);
      g.globalCompositeOperation = "source-over";
    };
    // tree: front view, slowly turning
    const rot = performance.now() / 9000;
    draw(this.$("tree"), (g, W, H) => {
      const s = Math.min(W, H) * 0.9, ox = W / 2, oy = H * 0.95;
      for (const [k, pts] of Object.entries(this.points.tree)) {
        const hex = (this.frame.tree || {})[k]; if (!hex) continue;
        pts.forEach((p, i) => {
          const c = hex.substr(i * 6, 6); if (c === "000000") return;
          const dx = p[0] - 0.5, dz = p[2] - 0.5;
          const x = dx * Math.cos(rot) - dz * Math.sin(rot), z = dx * Math.sin(rot) + dz * Math.cos(rot);
          const k2 = 0.55 + 0.45 * (z + 0.5);
          g.fillStyle = "#" + c; g.globalAlpha = k2;
          g.beginPath(); g.arc(ox + x * s * 0.8, oy - p[1] * s, 2.4, 0, 7); g.fill();
        });
      }
      g.globalAlpha = 1;
    });
    // room: Hue lights on a floor plan, size = height
    draw(this.$("room"), (g, W, H) => {
      const hue = this.points.hue || [], cols = this.frame.hue || [];
      g.fillStyle = "#8a93a3"; g.font = "11px sans-serif";
      if (!hue.length) g.fillText("No Hue area (pair the bridge and set the area in the show settings)", 10, 20);
      hue.forEach((ch, i) => {
        const x = W / 2 + ch.x * W * 0.42, y = H / 2 - ch.y * H * 0.42, r = 16 + (ch.z + 1) * 8;
        const c = "#" + (cols[i] || "000000");
        const grd = g.createRadialGradient(x, y, 0, x, y, r * 2.2);
        grd.addColorStop(0, c); grd.addColorStop(1, "rgba(0,0,0,0)");
        g.fillStyle = grd; g.beginPath(); g.arc(x, y, r * 2.2, 0, 7); g.fill();
        g.fillStyle = "#8a93a3"; g.fillText(ch.name || `#${ch.id}`, x - 20, y + r * 2.2 + 10);
      });
      const leds = (this.show.leds || {}).entities || [], lc = this.frame.leds || [];
      if (leds.length) {
        g.fillStyle = "#8a93a3"; g.fillText("LEDs", 10, H - 14);
        leds.forEach((e, i) => {
          const x = 50 + i * 26, y = H - 18, c = "#" + (lc[i] || "000000");
          const grd = g.createRadialGradient(x, y, 0, x, y, 14);
          grd.addColorStop(0, c); grd.addColorStop(1, "rgba(0,0,0,0)");
          g.fillStyle = grd; g.beginPath(); g.arc(x, y, 14, 0, 7); g.fill();
          g.strokeStyle = "#333a46"; g.beginPath(); g.arc(x, y, 5, 0, 7); g.stroke();
        });
      }
    });
  }
}

const HELP = {
  solid: "One colour, or a gradient from bottom to top if you give several.",
  sparkle: "Random sparkles that fade. density: new sparkles per second per 100 lights. With <b>on</b>, every marker of that track sets off <b>burst</b> sparkles.",
  rise: "Light fills up from the bottom over the cue's length, from <b>from</b> to <b>to</b> (heights 0–1). Colours run bottom to top.",
  flash: "Flashes on every marker of the <b>on</b> track (beat, bar, or your own), then decays. Colours cycle per flash; every=2 takes every other marker.",
  spiral: "Stripes spiralling around the centre, <b>turns</b> per bar (follows the beat grid). arms = number of stripes, twist = turns bottom→top.",
  wave: "A band of light rolls up on every marker of the <b>on</b> track; each wave runs on its own.",
  chase: "Lights split into <b>groups</b> slices around the centre; each marker lights the next slice.",
  strobe: "Hard on/off at <b>rate</b> Hz. Use sparingly.",
  twinkle: "Calm breathing twinkle per light.",
  step: "Every marker of the <b>on</b> track lights the next light. <b>along</b>=lane: this lane's lights (grouped by their place in the room order, else one by one); =all: the room order across all lanes, so the k-th note lights the k-th place wherever it is. <b>hold</b> keeps them on, otherwise each fades over <b>fade</b> s. <b>reverse</b> goes backwards.",
  walk: "A pulse walks through the room order (the show settings) on every marker, <b>travel</b> s from the first place to the last. Put the same cue on every lane to walk across all of them. width is in places.",
  fill: "Fills from the bottom (or the top with <b>down</b>) in hard steps, one per marker, until full. steps 0 = one step per marker in the cue. <b>sparkle</b> makes the lit part glitter.",
  swoosh: "Comets swirl around the trunk while they climb, one swoosh per marker. arms = comets side by side, turns = times around bottom to top, tail = length.",
  cluster: "Every marker lights a small cluster around a random spot, fading over <b>fade</b> s. radius in tree heights.",
};

function esc(s) { return String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
function fmt(s) { const m = Math.floor(s / 60); return `${m}:${String(Math.floor(s % 60)).padStart(2, "0")}`; }

customElements.define("twinkly-fx-shows", TwinklyFxShows);
