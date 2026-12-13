// Tree FX: Pixelblaze-style pattern editor for Twinkly FX.
// No build step, no external downloads: one web component.

const CSS = `
:host { display:block; position:relative; height:100%; background:var(--primary-background-color); color:var(--primary-text-color);
  font-family:var(--paper-font-body1_-_font-family, Roboto, sans-serif); }
.wrap { display:grid; grid-template-columns: 220px minmax(320px, 1fr) minmax(320px, 1fr); grid-template-rows: auto 1fr;
  height:100%; box-sizing:border-box; }
header { grid-column:1/4; display:flex; align-items:center; gap:10px; padding:8px 12px;
  background:var(--app-header-background-color, var(--primary-color)); color:var(--app-header-text-color, #fff); }
header h1 { font-size:20px; font-weight:400; margin:0 12px 0 0; }
header input.name { flex:1; max-width:320px; font-size:15px; padding:4px 8px; border-radius:4px; border:0; }
button { cursor:pointer; border:0; border-radius:4px; padding:6px 12px; font-size:14px;
  background:var(--secondary-background-color); color:var(--primary-text-color); }
header button { background:rgba(255,255,255,.18); color:inherit; }
button.primary { background:var(--primary-color); color:var(--text-primary-color, #fff); }
button.on { background:#c62828; color:#fff; }
.side { border-right:1px solid var(--divider-color); overflow:auto; padding:8px; }
.side .item { padding:6px 8px; border-radius:4px; cursor:pointer; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
.side .item.sel { background:var(--primary-color); color:var(--text-primary-color, #fff); }
.side .item:hover:not(.sel) { background:var(--secondary-background-color); }
.side h3, .right h3 { font-size:12px; text-transform:uppercase; opacity:.6; margin:14px 4px 6px; font-weight:500; }
.editor { display:flex; flex-direction:column; min-width:0; border-right:1px solid var(--divider-color); }
.code { position:relative; flex:1; display:flex; min-height:0; }
.gutter { padding:10px 6px 10px 10px; text-align:right; opacity:.4; font:13px/1.5 ui-monospace, Menlo, Consolas, monospace;
  user-select:none; overflow:hidden; white-space:pre; }
textarea { flex:1; resize:none; border:0; outline:0; padding:10px; tab-size:2; white-space:pre; overflow:auto;
  font:13px/1.5 ui-monospace, Menlo, Consolas, monospace; background:var(--card-background-color); color:var(--primary-text-color); }
.err { background:#b71c1c; color:#fff; padding:6px 10px; font:12px ui-monospace, monospace; white-space:pre-wrap; }
.hint { padding:6px 10px; font-size:12px; opacity:.6; }
.right { overflow:auto; display:flex; flex-direction:column; }
canvas { width:100%; aspect-ratio: 1 / 1.1; background:#05070c; cursor:grab; display:block; }
.stats { font:12px ui-monospace, monospace; opacity:.7; padding:4px 10px; }
.row { display:flex; align-items:center; gap:8px; padding:4px 10px; }
.row label { min-width:110px; font-size:13px; }
.row input[type=range] { flex:1; }
table { width:calc(100% - 20px); margin:0 10px; border-collapse:collapse; font-size:13px; }
td { padding:2px 3px; }
td input { width:100%; box-sizing:border-box; padding:3px 5px; background:var(--card-background-color);
  color:var(--primary-text-color); border:1px solid var(--divider-color); border-radius:3px; }
td.val { font-family:ui-monospace, monospace; width:52px; text-align:right; opacity:.8; }
.lights label { display:block; font-size:13px; padding:2px 4px; }
`;

const TEMPLATE = `// New pattern. Same language as a Pixelblaze.
// x, y, z run 0..1 over the tree (y = up). Bindings become variables.
export function beforeRender(delta) {
  t1 = time(.1)
}

export function render3D(index, x, y, z) {
  hsv(t1 + y, 1, wave(y * 2 - t1 * 3))
}
`;

class TwinklyFxPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._patterns = [];
    this._sel = null;
    this._lights = [];
    this._chosen = null;
    this._unsub = null;
    this._map = null;
    this._rgb = null;
    this._rot = 0.6;
    this._spin = true;
    this._live = false;
    this._controls = [];
    this._ctlVals = {};
    this._vars = {};
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this._init();
  }
  get hass() { return this._hass; }

  async _init() {
    this.shadowRoot.innerHTML = `<style>${CSS}</style>
      <div class="wrap">
        <header>
          <h1>Tree FX</h1>
          <input class="name" id="name" placeholder="Pattern name">
          <button id="run" class="primary" title="Ctrl+Enter">▶ Preview</button>
          <button id="save" title="Ctrl+S">Save</button>
          <button id="live" title="Put this pattern on the tree">Broadcast to tree</button>
          <button id="shows" title="Music-synced light shows">🎵 Shows</button>
        </header>
        <div class="side">
          <button id="new" style="width:100%">+ New pattern</button>
          <h3>Patterns</h3><div id="list"></div>
          <h3>Lights</h3><div id="lights" class="lights"></div>
          <button id="del" style="width:100%;margin-top:18px">Delete pattern</button>
        </div>
        <div class="editor">
          <div class="code"><div class="gutter" id="gutter"></div><textarea id="src" spellcheck="false"></textarea></div>
          <div class="err" id="err" hidden></div>
          <div class="hint">Ctrl+Enter preview · Ctrl+S save · render3D(index, x, y, z), beforeRender(delta), hsv, rgb, wave, time, perlin… (Pixelblaze API)</div>
        </div>
        <div class="right">
          <canvas id="cv" width="640" height="704"></canvas>
          <div class="stats" id="stats">not running</div>
          <h3>Controls</h3><div id="controls"><div class="hint">Export sliderX / toggleX / triggerX / hsvPickerX functions to get controls here.</div></div>
          <h3>Home Assistant bindings</h3>
          <table id="binds"></table>
          <div class="row"><button id="addb">+ Binding</button>
            <span class="hint">Pulse (s) empty = the state as a number; set = fades 1→0 on each change. Fake = test value; a row without an entity is a fake-only variable.</span></div>
          <datalist id="ents"></datalist>
        </div>
      </div>`;
    const $ = (id) => this.shadowRoot.getElementById(id);
    this.$ = $;
    const ta = $("src");
    ta.addEventListener("keydown", (e) => {
      if (e.key === "Tab") {
        e.preventDefault();
        const s = ta.selectionStart;
        ta.setRangeText("  ", s, ta.selectionEnd, "end");
        this._gutter();
      } else if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault(); this._run();
      } else if (e.key === "s" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault(); this._save();
      }
    });
    ta.addEventListener("input", () => this._gutter());
    ta.addEventListener("scroll", () => { $("gutter").scrollTop = ta.scrollTop; });
    $("run").onclick = () => this._run();
    $("save").onclick = () => this._save();
    $("live").onclick = () => this._toggleLive();
    $("new").onclick = () => this._open({ id: null, name: "New pattern", source: TEMPLATE, bindings: {}, controls: {} });
    $("del").onclick = () => this._delete();
    $("shows").onclick = () => this._openShows();
    $("addb").onclick = () => { const rows = this._bindRows(); rows.push(["", "", "", "", ""]); this._renderBinds(rows); };
    this._canvas();
    const info = await this.hass.callWS({ type: "twinkly_fx/info" });
    this._patterns = info.patterns;
    this._lights = info.lights;
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem("twinkly_fx.lights")); } catch (e) { /* none */ }
    const keep = Array.isArray(saved) ? saved.filter((e) => info.lights.includes(e)) : [];
    this._chosen = new Set(keep.length ? keep : info.lights);
    this._live = info.status.pattern_live;
    this._liveBtn();
    this._renderLights();
    this._renderList();
    $("ents").innerHTML = Object.keys(this.hass.states).sort().map((e) => `<option value="${e}">`).join("");
    const cur = info.status.source && this._patterns.find((p) => p.source === info.status.source);
    this._open(cur || this._patterns[0] || { id: null, name: "New pattern", source: TEMPLATE, bindings: {}, controls: {} });
  }

  disconnectedCallback() { this._stopPreview(); cancelAnimationFrame(this._raf); this._hass && (this._dead = true); }
  connectedCallback() { if (this._dead) { this._dead = false; this._canvas(); this._run(); } }

  // ---------- patterns
  _renderList() {
    const list = this.$("list");
    list.innerHTML = "";
    for (const p of this._patterns) {
      const d = document.createElement("div");
      d.className = "item" + (this._sel && p.id === this._sel.id ? " sel" : "");
      d.textContent = p.name;
      d.onclick = () => this._open(p);
      list.appendChild(d);
    }
  }

  _open(p) {
    this._sel = { ...p, bindings: { ...(p.bindings || {}) }, controls: { ...(p.controls || {}) } };
    this._ctlVals = { ...this._sel.controls };
    this.$("name").value = p.name;
    this.$("src").value = p.source;
    this._gutter();
    this._renderBinds(this._toRows(this._sel.bindings));
    this._renderList();
    this._run();
  }

  _current() {
    return {
      pattern_id: this._sel && this._sel.id,
      name: this.$("name").value.trim() || "Untitled",
      source: this.$("src").value,
      bindings: this._readBinds(),
      controls: this._ctlVals,
    };
  }

  async _save() {
    try {
      const p = await this.hass.callWS({ type: "twinkly_fx/save", ...this._current() });
      const i = this._patterns.findIndex((q) => q.id === p.id);
      if (i >= 0) this._patterns[i] = p; else this._patterns.push(p);
      this._patterns.sort((a, b) => a.name.localeCompare(b.name));
      this._sel = { ...p };
      this._renderList();
      this._flash("Saved");
    } catch (e) { this._error(e.message || String(e)); }
  }

  async _delete() {
    if (!this._sel || !this._sel.id) return;
    if (!confirm(`Delete "${this._sel.name}"?`)) return;
    await this.hass.callWS({ type: "twinkly_fx/delete", pattern_id: this._sel.id });
    this._patterns = this._patterns.filter((p) => p.id !== this._sel.id);
    this._open(this._patterns[0] || { id: null, name: "New pattern", source: TEMPLATE, bindings: {}, controls: {} });
  }

  // ---------- bindings
  _toRows(b) {
    return Object.entries(b).map(([k, v]) => typeof v === "string"
      ? [k, v, "", "", ""] : [k, v.entity || "", v.pulse != null ? String(v.pulse) : "", v.to || "", ""]);
  }
  _bindRows() {
    return [...this.$("binds").querySelectorAll("tr.b")].map((tr) => [...tr.querySelectorAll("input")].map((i) => i.value.trim()));
  }
  _fakes() {
    const out = {};
    for (const [name, , , , fake] of this._bindRows()) {
      if (name && fake !== "" && fake != null && !isNaN(parseFloat(fake))) out[name] = parseFloat(fake);
    }
    return out;
  }
  _readBinds() {
    const out = {};
    for (const [name, ent, pulse, to] of this._bindRows()) {
      if (!name || !ent) continue;
      if (pulse) { out[name] = { entity: ent, pulse: parseFloat(pulse) }; if (to) out[name].to = to; }
      else out[name] = ent;
    }
    return out;
  }
  _renderBinds(rows) {
    const t = this.$("binds");
    t.innerHTML = `<tr style="opacity:.6;font-size:11px"><td>name</td><td>entity</td><td>pulse s</td><td>to</td><td>fake</td><td>value</td><td></td></tr>`;
    rows.forEach((r, idx) => {
      const tr = document.createElement("tr");
      tr.className = "b";
      tr.innerHTML = `<td style="width:70px"><input value="${r[0]}" placeholder="temp"></td>
        <td><input value="${r[1]}" list="ents" placeholder="sensor.…"></td>
        <td style="width:52px"><input value="${r[2]}" placeholder=""></td>
        <td style="width:46px"><input value="${r[3]}" placeholder="any"></td>
        <td style="width:58px"><input class="fake" type="number" step="any" value="${r[4] || ""}" placeholder="real" title="Fake this value in the preview (and on the tree while broadcasting). Empty = the real entity."></td>
        <td class="val" data-n="${r[0]}">–</td>
        <td style="width:56px"></td>`;
      const act = tr.lastElementChild;
      const fk = tr.querySelector("input.fake");
      fk.oninput = () => {
        const name = tr.querySelector("input").value.trim();
        if (!name) return;
        const v = fk.value === "" ? null : parseFloat(fk.value);
        this.hass.callWS({ type: "twinkly_fx/fake", name, value: v, live: this._live });
      };
      if (r[2]) {
        const b = document.createElement("button");
        b.textContent = "fire"; b.title = "Fire this pulse now";
        b.onclick = () => this.hass.callWS({ type: "twinkly_fx/pulse", name: r[0] });
        act.appendChild(b);
      }
      const x = document.createElement("button");
      x.textContent = "✕";
      x.onclick = () => { const rr = this._bindRows(); rr.splice(idx, 1); this._renderBinds(rr); };
      act.appendChild(x);
      t.appendChild(tr);
    });
  }

  // ---------- lights
  _renderLights() {
    const d = this.$("lights");
    d.innerHTML = "";
    for (const e of this._lights) {
      const l = document.createElement("label");
      const st = this.hass.states[e];
      l.innerHTML = `<input type="checkbox" ${this._chosen.has(e) ? "checked" : ""}> ${(st && st.attributes.friendly_name) || e}`;
      l.querySelector("input").onchange = (ev) => {
        ev.target.checked ? this._chosen.add(e) : this._chosen.delete(e);
        localStorage.setItem("twinkly_fx.lights", JSON.stringify([...this._chosen]));
        this._run();
      };
      d.appendChild(l);
    }
  }

  // ---------- preview
  async _stopPreview() {
    if (this._unsub) { const u = this._unsub; this._unsub = null; try { (await u)(); } catch (e) { /* gone */ } }
  }

  async _run() {
    this._error(null);
    await this._stopPreview();
    const cur = this._current();
    this._map = null;
    this.$("stats").textContent = "compiling…";
    this._unsub = this.hass.connection.subscribeMessage((m) => this._onPreview(m), {
      type: "twinkly_fx/preview", source: cur.source, bindings: cur.bindings, controls: cur.controls, fakes: this._fakes(),
      entity_id: [...this._chosen],
    });
    this._unsub.catch((e) => this._error(e.message || String(e)));
    if (this._live) this._broadcast(true);
  }

  _onPreview(m) {
    if (m.error) { this._error(m.error); this.$("stats").textContent = "stopped"; return; }
    if (m.map) {
      const pts = [];
      for (const k of m.order) for (const p of m.map[k]) pts.push(p);
      this._map = pts;
      this._rgb = new Uint8Array(pts.length * 3);
      this._renderControls(m.controls);
      return;
    }
    if (m.rgb && this._map) {
      const h = m.rgb, a = this._rgb;
      for (let i = 0; i < a.length; i++) a[i] = parseInt(h.substr(i * 2, 2), 16);
      this._frames = (this._frames || 0) + 1;
      const now = performance.now();
      if (!this._fpsT || now - this._fpsT > 1000) {
        const fps = this._fpsT ? (this._frames * 1000 / (now - this._fpsT)) : 0;
        this.$("stats").textContent = `${this._map.length} LEDs · ${fps.toFixed(0)} fps preview · ${m.ms} ms/frame on HA` +
          (this._live ? " · ● on the tree" : "");
        this._fpsT = now; this._frames = 0;
      }
      for (const td of this.$("binds").querySelectorAll("td.val")) {
        const v = m.vars[td.dataset.n];
        td.textContent = v == null ? "–" : (Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(2));
      }
    }
  }

  _renderControls(ctls) {
    const box = this.$("controls");
    box.innerHTML = "";
    if (!ctls.length) { box.innerHTML = `<div class="hint">No controls. Export sliderX / toggleX / triggerX / hsvPickerX / rgbPickerX / inputNumberX.</div>`; return; }
    const send = (name, args) => {
      this._ctlVals[name] = args.length === 1 ? args[0] : args;
      this.hass.callWS({ type: "twinkly_fx/control", name, args, live: this._live });
    };
    for (const c of ctls) {
      const row = document.createElement("div");
      row.className = "row";
      const label = c.name.replace(/^(slider|toggle|hsvPicker|rgbPicker|trigger|inputNumber|showNumber|gauge)/, "")
        .replace(/([a-z])([A-Z])/g, "$1 $2").replace(/_/g, " ");
      const v = this._ctlVals[c.name];
      if (c.kind === "slider") {
        row.innerHTML = `<label>${label}</label><input type="range" min="0" max="1" step="0.001" value="${v ?? 0.5}">`;
        row.querySelector("input").oninput = (e) => send(c.name, [parseFloat(e.target.value)]);
      } else if (c.kind === "toggle") {
        row.innerHTML = `<label>${label}</label><input type="checkbox" ${v ? "checked" : ""}>`;
        row.querySelector("input").onchange = (e) => send(c.name, [e.target.checked ? 1 : 0]);
      } else if (c.kind === "trigger") {
        row.innerHTML = `<button>${label}</button>`;
        row.querySelector("button").onclick = () => this.hass.callWS({ type: "twinkly_fx/control", name: c.name, args: [], live: this._live });
      } else if (c.kind === "inputNumber") {
        row.innerHTML = `<label>${label}</label><input type="number" step="any" value="${v ?? 0}">`;
        row.querySelector("input").onchange = (e) => send(c.name, [parseFloat(e.target.value)]);
      } else if (c.kind === "hsvPicker" || c.kind === "rgbPicker") {
        row.innerHTML = `<label>${label}</label><input type="color" value="${v ? this._hex(c.kind, v) : "#ff8800"}">`;
        row.querySelector("input").oninput = (e) => {
          const h = e.target.value, r = parseInt(h.substr(1, 2), 16) / 255, g = parseInt(h.substr(3, 2), 16) / 255, b = parseInt(h.substr(5, 2), 16) / 255;
          send(c.name, c.kind === "rgbPicker" ? [r, g, b] : this._toHsv(r, g, b));
        };
      } else {
        row.innerHTML = `<label>${label}</label><span class="hint">${c.kind} isn't shown yet</span>`;
      }
      box.appendChild(row);
    }
  }
  _toHsv(r, g, b) {
    const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn;
    let h = 0;
    if (d) h = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4;
    return [((h / 6) + 1) % 1, mx ? d / mx : 0, mx];
  }
  _hex(kind, v) {
    let [r, g, b] = v;
    if (kind === "hsvPicker") {
      const [h, s, vv] = v, f = (n) => { const k = (n + h * 6) % 6; return vv - vv * s * Math.max(0, Math.min(k, 4 - k, 1)); };
      [r, g, b] = [f(5), f(3), f(1)];
    }
    return "#" + [r, g, b].map((c) => Math.round(c * 255).toString(16).padStart(2, "0")).join("");
  }

  // ---------- broadcast
  _liveBtn() {
    const b = this.$("live");
    b.classList.toggle("on", this._live);
    b.textContent = this._live ? "● On the tree: stop" : "Broadcast to tree";
  }
  async _toggleLive() {
    this._live = !this._live;
    this._liveBtn();
    await this._broadcast(this._live);
  }
  async _broadcast(on) {
    const cur = this._current();
    try {
      await this.hass.callWS(on
        ? { type: "twinkly_fx/broadcast", on: true, source: cur.source, bindings: cur.bindings, controls: cur.controls, fakes: this._fakes(), entity_id: [...this._chosen] }
        : { type: "twinkly_fx/broadcast", on: false });
    } catch (e) {
      this._live = false; this._liveBtn();
      this._error(e.message || String(e));
    }
  }

  // ---------- canvas
  _canvas() {
    const cv = this.$("cv");
    const ctx = cv.getContext("2d");
    let drag = null;
    cv.onpointerdown = (e) => { drag = e.clientX; this._spin = false; cv.setPointerCapture(e.pointerId); };
    cv.onpointermove = (e) => { if (drag !== null) { this._rot += (e.clientX - drag) * 0.01; drag = e.clientX; } };
    cv.onpointerup = () => { drag = null; };
    cv.ondblclick = () => { this._spin = !this._spin; };
    const draw = () => {
      this._raf = requestAnimationFrame(draw);
      const W = cv.width, H = cv.height;
      ctx.globalCompositeOperation = "source-over";
      ctx.fillStyle = "#05070c";
      ctx.fillRect(0, 0, W, H);
      if (!this._map) return;
      if (this._spin) this._rot += 0.004;
      const c = Math.cos(this._rot), s = Math.sin(this._rot), sc = W * 0.8;
      const pts = this._map, a = this._rgb, order = [];
      for (let i = 0; i < pts.length; i++) {
        const x = pts[i][0] - 0.5, z = pts[i][2] - 0.5;
        order.push([x * s + z * c, i, x * c - z * s]);
      }
      order.sort((p, q) => p[0] - q[0]);
      ctx.globalCompositeOperation = "lighter";
      for (const [depth, i, px] of order) {
        const r = a[i * 3], g = a[i * 3 + 1], b = a[i * 3 + 2];
        if (r + g + b < 4) continue;
        const X = W / 2 + px * sc, Y = H * 0.95 - pts[i][1] * H * 0.88, k = 0.55 + 0.45 * (depth + 0.5);
        ctx.fillStyle = `rgba(${r},${g},${b},${0.18 * k})`;
        ctx.beginPath(); ctx.arc(X, Y, 9, 0, 6.283); ctx.fill();
        ctx.fillStyle = `rgba(${r},${g},${b},${k})`;
        ctx.beginPath(); ctx.arc(X, Y, 2.6, 0, 6.283); ctx.fill();
      }
    };
    cancelAnimationFrame(this._raf);
    draw();
  }

  // ---------- ui bits
  _gutter() {
    const n = this.$("src").value.split("\n").length;
    this.$("gutter").textContent = Array.from({ length: n }, (_, i) => i + 1).join("\n");
  }
  _error(msg) {
    const e = this.$("err");
    e.hidden = !msg;
    e.textContent = msg || "";
  }
  _flash(t) {
    const s = this.$("stats"), old = s.textContent;
    s.textContent = t;
    setTimeout(() => { if (s.textContent === t) s.textContent = old; }, 1200);
  }
}

TwinklyFxPanel.prototype._openShows = async function () {
  await import(new URL("./shows.js" + new URL(import.meta.url).search, import.meta.url).href);
  if (!this._shows) {
    this._shows = document.createElement("twinkly-fx-shows");
    this._shows.addEventListener("close", () => { this._shows.hidden = true; });
    this.shadowRoot.appendChild(this._shows);
  }
  this._shows.hidden = false;
  this._shows.hass = this.hass;
};

customElements.define("twinkly-fx-panel", TwinklyFxPanel);
