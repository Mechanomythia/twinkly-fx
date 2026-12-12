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
  duration: 8
  only_if_on: true   # skip strings that are off
```

## Dial swoosh

```yaml
action: twinkly_fx.dial
target:
  entity_id: [light.gen1, light.gen2]
data:
  position: 0.25   # turns: 1.0 = one lap around the tree, keeps counting past 1
  hold: 4          # seconds after the last call before it fades out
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
After an effect, strings return to movie mode, i.e. this loop. `sparkle_wave` draws the same
base with the same per-LED parameters, so the handover is barely visible.

## Effects

Effects live in `custom_components/twinkly_fx/effects.py`. Each gets per-string LED heights
(0 = bottom, 1 = top) and returns RGB pixels per frame. Register new ones in `EFFECTS`
(and add them to the `effect` options in `services.yaml`).

## Tools

- `tools/twinkly_mvp.py` — standalone test script (stdlib only), run on the same network.
- `tests/e2e_fake_devices.py` — end-to-end test against fake Gen1/Gen2 devices on loopback.
