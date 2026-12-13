"""Hue Entertainment: stream colours to a Hue entertainment area at 50 fps.

Home Assistant's Hue integration can't stream (it only has the app key, and
streaming needs the client key the bridge hands out once, at pairing). So we
pair our own app with the bridge (press the link button), keep its keys in
.storage/twinkly_fx.hue, and talk to the bridge directly:

  CLIP v2 REST  -> list entertainment areas, start/stop streaming on one
  DTLS 1.2 PSK  -> 'HueStream' v2 frames on UDP 2100 (see dtls_psk.py)
"""

from __future__ import annotations

import asyncio
import logging
import math
import struct

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .dtls_psk import DtlsError, DtlsPskClient

_LOGGER = logging.getLogger(__name__)
STORAGE_KEY = "twinkly_fx.hue"
PORT = 2100


def bridge_host(hass: HomeAssistant) -> str | None:
    """The bridge Home Assistant's Hue integration talks to."""
    for entry in hass.config_entries.async_entries("hue"):
        host = entry.data.get("host")
        if host:
            return host
    return None


class HueEntertainment:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.store = Store(hass, 1, STORAGE_KEY)
        self.creds: dict = {}
        self.dtls: DtlsPskClient | None = None
        self.config_id: str | None = None
        self.channels: list[dict] = []
        self.seq = 0
        self.pairing = False

    async def async_load(self) -> None:
        self.creds = await self.store.async_load() or {}

    @property
    def paired(self) -> bool:
        return bool(self.creds.get("app_key") and self.creds.get("client_key"))

    def _session(self):
        return async_get_clientsession(self.hass, verify_ssl=False)  # bridge cert is self-signed

    def _host(self) -> str:
        host = self.creds.get("host") or bridge_host(self.hass)
        if not host:
            raise HomeAssistantError("No Hue bridge found (set up the Hue integration first)")
        return host

    # ---------- pairing ----------
    async def pair(self, host: str | None = None, timeout: float = 90.0) -> bool:
        """Ask the bridge for keys until someone presses its link button."""
        host = host or self._host()
        self.pairing = True
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        try:
            while loop.time() < end:
                try:
                    async with self._session().post(
                        f"https://{host}/api",
                        json={"devicetype": "twinkly_fx#home_assistant", "generateclientkey": True},
                        timeout=5,
                    ) as resp:
                        data = await resp.json(content_type=None)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug("hue pair: %s", err)
                    data = []
                ok = next((d["success"] for d in data if isinstance(d, dict) and "success" in d), None)
                if ok and ok.get("clientkey"):
                    self.creds = {"host": host, "app_key": ok["username"], "client_key": ok["clientkey"]}
                    await self.store.async_save(self.creds)
                    return True
                await asyncio.sleep(2)
            return False
        finally:
            self.pairing = False

    # ---------- REST ----------
    async def _get(self, path: str) -> list[dict]:
        if not self.paired:
            raise HomeAssistantError("Hue Entertainment is not paired yet (run twinkly_fx.hue_pair)")
        async with self._session().get(
            f"https://{self._host()}/clip/v2/resource/{path}",
            headers={"hue-application-key": self.creds["app_key"]}, timeout=8,
        ) as resp:
            if resp.status == 403:
                raise HomeAssistantError("The Hue bridge no longer accepts our key; pair again")
            data = await resp.json(content_type=None)
        return data.get("data", [])

    async def _action(self, config_id: str, action: str) -> None:
        async with self._session().put(
            f"https://{self._host()}/clip/v2/resource/entertainment_configuration/{config_id}",
            headers={"hue-application-key": self.creds["app_key"]},
            json={"action": action}, timeout=8,
        ) as resp:
            body = await resp.json(content_type=None)
            if resp.status >= 400 or body.get("errors"):
                raise HomeAssistantError(f"Hue {action}: {body.get('errors') or resp.status}")

    async def areas(self) -> list[dict]:
        """Entertainment areas, each with channels: id, position and light names."""
        configs, ents, devices = await asyncio.gather(
            self._get("entertainment_configuration"), self._get("entertainment"), self._get("device")
        )
        dev_name = {d["id"]: d.get("metadata", {}).get("name", "?") for d in devices}
        ent_owner = {e["id"]: dev_name.get(e.get("owner", {}).get("rid"), "?") for e in ents}
        out = []
        for c in configs:
            chans = []
            for ch in c.get("channels", []):
                names = [ent_owner.get(m["service"]["rid"], "?") for m in ch.get("members", [])]
                p = ch.get("position", {})
                chans.append({
                    "id": ch["channel_id"], "x": p.get("x", 0.0), "y": p.get("y", 0.0), "z": p.get("z", 0.0),
                    "name": ", ".join(dict.fromkeys(names)),
                })
            out.append({
                "id": c["id"], "name": c.get("metadata", {}).get("name", c["id"]),
                "status": c.get("status"), "channels": chans,
            })
        return out

    async def find_area(self, name_or_id: str) -> dict:
        areas = await self.areas()
        for a in areas:
            if name_or_id in (a["id"], a["name"]) or a["name"].lower() == name_or_id.lower():
                return a
        raise HomeAssistantError(
            f"Hue entertainment area '{name_or_id}' not found; have: {', '.join(a['name'] for a in areas)}"
        )

    # ---------- streaming ----------
    async def start(self, area: str) -> list[dict]:
        a = await self.find_area(area)
        await self.stop()
        await self._action(a["id"], "start")
        client = DtlsPskClient(
            self._host(), PORT, self.creds["app_key"].encode(), bytes.fromhex(self.creds["client_key"])
        )
        try:
            await client.connect()
        except DtlsError as err:
            await self._action(a["id"], "stop")
            raise HomeAssistantError(f"Hue streaming: {err}") from err
        self.dtls, self.config_id, self.channels = client, a["id"], a["channels"]
        return self.channels

    def send(self, colors: dict[int, tuple[float, float, float]]) -> None:
        """colors: channel id -> (r, g, b) in 0..255 (floats ok)."""
        if not self.dtls:
            return
        msg = bytearray(b"HueStream\x02\x00")
        msg += bytes([self.seq & 0xFF, 0, 0, 0, 0])  # seq, reserved x2, RGB, reserved
        msg += self.config_id.encode()
        for cid, (r, g, b) in colors.items():
            msg += struct.pack(
                ">BHHH", cid,
                _u16(r), _u16(g), _u16(b),
            )
        self.seq += 1
        try:
            self.dtls.send(bytes(msg))
        except (OSError, DtlsError) as err:
            _LOGGER.debug("hue send: %s", err)

    async def stop(self) -> None:
        if self.dtls:
            self.dtls.close()
            self.dtls = None
        if self.config_id:
            cid, self.config_id = self.config_id, None
            try:
                await self._action(cid, "stop")
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("hue stop: %s", err)


def _u16(v: float) -> int:
    if math.isnan(v):
        return 0
    return int(round(max(0.0, min(255.0, float(v))) / 255.0 * 65535))
