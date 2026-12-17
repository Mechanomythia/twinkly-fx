# Twinkly FX

Realtime effects for Twinkly lights in Home Assistant, on top of the core Twinkly integration.
Streams an effect over UDP (realtime mode), then puts each string back in its previous mode.

Works with Gen1 (old RT protocol) and Gen2+ strings, and uses the 3D layout from the Twinkly app when a string has one.

## Install

1. HACS → three dots → Custom repositories → `Mechanomythia/twinkly-fx`, category Integration → Download.
2. Restart Home Assistant.
3. Settings → Devices & services → Add integration → **Twinkly FX**. Nothing to configure: hosts come from your Twinkly integration.

## Use

```yaml
action: twinkly_fx.play
target:
  entity_id: [light.gen1, light.gen2]
data:
  effect: sparkle_wave
  only_if_on: true   # skip strings that are off
  linger: 300        # seconds the tree stays live after the last input
```

## Live tree

`sparkle_wave` and `dial` are inputs to one live scene, not canned animations. Every
`sparkle_wave` call launches one more wave that rolls up the tree on its own; click twice and
two waves travel up together, overlapping where they meet. Turning the dial meanwhile moves
the comet through the same scene. The tree stays live (streaming the base twinkle) for
`linger` seconds after the last input, default 5 minutes, then crossfades back to the movie.
If all strings are switched off meanwhile, the session ends at once. (`duration` only
applies to `warm_twinkle`.)

## Dial swoosh

```yaml
action: twinkly_fx.dial
target:
  entity_id: [light.gen1, light.gen2]
data:
  position: 0.25   # turns: 1.0 = one lap around the tree, keeps counting past 1
  hold: 4          # seconds after the last call before the comet fades out
  linger: 300      # seconds the tree stays live after that
```

A comet of light that swooshes around the tree to the given position and stays there.
Call it as often as the input changes (an M5 Dial sends up to 20 calls/s): the first call
switches the strings to realtime mode, later calls only move the target, so they cost no
HTTP. The head follows on a critically damped spring, so sparse updates still look smooth
and it lands exactly on the position; the tail grows with speed. Uses the angle around the
trunk from the 3D layout; strings without a layout use height instead.

## Palette

`play`, `dial` and `upload_movie` take an optional `palette`: base colours, comma separated
(`"red, green, gold"`, `"#c81e1e, #1e8c3c"` or `"255 0 0"`). Each LED gets one colour and keeps
the subtle warm-twinkle breathing and glints. Without it the base is warm yellow. Use the same
palette as the tree's own movie so the hand-back after an effect is seamless.

`twinkly_fx.stop` ends the running effect and restores the previous mode.
Calling `play` again during an effect takes over without flashing back in between.

## Base movie

```yaml
action: twinkly_fx.upload_movie
target:
  entity_id: [light.gen1, light.gen2]
data:
  movie: warm_twinkle
```

Renders a seamless 20 s loop and stores it on the strings, so the base look runs on the
devices themselves (no streaming, works without HA). Gen1 strings have a single movie slot,
which gets overwritten; Gen2+ add it to their movie list (re-uploading adds another copy).
After an effect, strings return to movie mode, i.e. this loop.

### Handover

Every effect ends with a fade instead of a snap:

- **Back to this movie** (Gen1, or Gen2 whose current movie is "Warm twinkle"): the last 1.2 s
  crossfade into the movie's final second, so the last streamed frame *is* movie frame 0.
  Switching to movie mode, which starts the movie at frame 0, is then invisible. Upload the
  movie with the same `palette` you play effects with, or the colours will not line up.
- **Anything else** (another movie, a colour, an effect): fade to black in 0.6 s, switch mode
  at brightness 0, then fade the brightness back up in 1 s.

## Tokens and groups

A Twinkly keeps one login token: whoever logs in last invalidates the other, and realtime
frames sent with a dead token are dropped without an error (the string just stops). So
Twinkly FX borrows the token of Home Assistant's own Twinkly integration for the same host,
and while an effect streams it checks every 1.5 s that each string is still in realtime mode
with a valid token (re-logging in, or putting a string that a sync group or timeout pulled
out of realtime back in). Strings are switched back together, so a sync group (master +
slave) restarts its movie at the same moment.

## Patterns (Pixelblaze language)

**Tree FX** in the sidebar (admins only) is an editor for patterns written in the
[Pixelblaze](https://github.com/simap/pixelblaze/blob/master/README.expressions.md) language:
`render3D(index, x, y, z)` / `render2D` / `render`, `beforeRender(delta)`, `hsv`, `rgb`, `wave`,
`time`, `perlin*`, palettes, transforms, arrays and UI controls (`sliderX`, `toggleX`, `triggerX`,
`hsvPickerX`, `rgbPickerX`, `inputNumberX`). `x, y, z` are 0..1 over the tree from the Twinkly 3D
layout, `y` up. Numbers are floats, not 16.16 fixed point, so bit tricks can differ.

The preview is rendered by the same engine as the tree and streamed to the browser.
**Broadcast to tree** puts the pattern into the live scene: it replaces the base twinkle,
while the dial swoosh and click waves still run on top; the hand-back to the movie is unchanged.

Patterns run in Duktape (`dukpy`) in a separate process, so pattern code never runs in Home
Assistant's event loop; a frame slower than 0.5 s (endless loop) kills the worker and the tree
falls back to the base twinkle.

### Home Assistant bindings

A binding turns an entity into a global variable of the pattern, updated every frame:

```yaml
action: twinkly_fx.play_pattern
target:
  entity_id: [light.gen1, light.gen2]
data:
  pattern: Cold outside            # a saved pattern's name, or the source itself
  bindings:
    temp: sensor.outdoor_temperature                                   # state as a number
    ding: {entity: binary_sensor.doorbell, pulse: 3, to: "on"}         # 1 -> 0 over 3 s per ring
  controls: {sliderStripes: 0.4}
  duration: 0                      # 0 = until twinkly_fx.stop_pattern
```

States become numbers: numeric states as is, `on/open/playing/home/...` = 1, other text = 0.
`twinkly_fx.pulse` fires a pulse binding by hand; `twinkly_fx.stop_pattern` fades back to the
base twinkle (then the usual linger and handover).

## Effects

Effects live in `custom_components/twinkly_fx/effects.py`. Each gets per-string LED heights
(0 = bottom, 1 = top) and returns RGB pixels per frame. Register new ones in `EFFECTS`
(and add them to the `effect` options in `services.yaml`).

## Tools

- `tools/twinkly_mvp.py` — standalone test script (stdlib only), run on the same network.
- `tests/e2e_fake_devices.py` — end-to-end test against fake Gen1/Gen2 devices on loopback.

## Shows (music-synced light shows)

Tree FX → **🎵 Shows** is a timeline editor: three lanes of cues (the tree, a Hue entertainment
area, and any other Home Assistant lights as **LEDs**) on top of the song's waveform, beat grid and markers. Drag cues to move them, drag their
ends to trim (snaps to markers), double-click a lane to add one. **Preview** plays the song in the
browser and draws the lights in the panel; **Play on lights** runs the real thing from the cursor.
Edits apply live while a show plays.

```yaml
action: twinkly_fx.play_show
data:
  show: "Christmas Eve / Sarajevo"
  palette: "{{ states('input_text.tree_palette') }}"  # so the end crossfades into the tree's movie
  wait: true          # in a script: continue when the show is over
```

`twinkly_fx.stop_show` stops it (and the music). The show also ends when the music stops.

**Which show a button plays:** `select.twinkly_fx_show` is either **Cycle** or one show.
`twinkly_fx.play_selected_show` (same fields as `play_show`, minus `show`) plays the picked show;
in Cycle it plays the next one (Carol of the Bells first, then the rest by name) and moves on.
If the last cycle play is more than an hour ago, the cycle starts over. `sensor.twinkly_fx_next_show`
says what a press plays now (handy on a display). New and deleted shows update the options.

Bundled shows are copied into Home Assistant once. A newer bundled `rev` replaces that copy only
while it is untouched (its content hash is listed in `supersedes`); a show you edited stays yours.

Every effect works on both lanes: each light is a point with a height and an angle around the
centre (the trunk for the tree, the middle of the room for Hue, from the positions you gave the
lights in the entertainment area). Effects: solid, sparkle, rise, flash, spiral, wave, chase,
strobe, twinkle, step, walk, fill, swoosh, cluster. Effects that follow the music fire on marker
tracks (`beat`, `bar`, or your own) and can react to the song's loudness (`react`: low / mid / high / all).

**Room order:** in the show settings, list where the lights are, one place per line in physical
order (`tree`, `hue:<channel name or id>`, `leds:<n>`). **walk** sends a pulse through that order
on every marker (put it on the tree and Hue lanes to walk across both); **step** lights the next
place per note (`along: all`, `reverse` to go back) or the next light of its own lane. Hue channels
listed under *leave dark* stay off for the whole show.

**LEDs lane:** any Home Assistant lights (e.g. an ESPHome reader's LEDs), driven with ordinary
light calls at 25 fps, sent only when a light changes. Before the show their state is saved in a
scene and restored afterwards; lights under *switch off* (an idle effect on the same strip) are
off during the show. Fine for a handful of LEDs, not for a strip of hundreds.

**New song:** `tools/analyze_song.py song.mp3` (needs librosa) gives loudness envelopes and every
eighth note with its onset strength, to build marker tracks from.

**Hue:** streaming needs its own key from the bridge. Run `twinkly_fx.hue_pair` and press the
bridge's link button within 90 s. Make an entertainment area in the Hue app with the lights you
want in the show and put its name in the show settings. Home Assistant's Hue integration can't
stream, so Twinkly FX talks DTLS to the bridge itself (no extra dependencies).

**Sync:** the show starts its clock when the speaker reports *playing*. If the lights run early or
late compared with what you hear, change **Latency** in the editor (seconds; positive = lights later).
