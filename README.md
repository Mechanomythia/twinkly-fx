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
