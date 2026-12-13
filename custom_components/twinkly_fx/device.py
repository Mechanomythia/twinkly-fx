"""Minimal async Twinkly client: auth, mode, layout and realtime UDP frames."""

from __future__ import annotations

import base64
import logging
import os
import socket
import time
import uuid

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import RT_PORT

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=5)


class TwinklyFxError(Exception):
    """Talking to a Twinkly failed."""


class TwinklyDevice:
    """One Twinkly string."""

    def __init__(self, hass: HomeAssistant, host: str) -> None:
        self.host = host
        self._session = async_get_clientsession(hass)
        self._token: str | None = None
        self._raw_token = b""
        self._expires = 0.0
        self.info: dict = {}
        self.name = host
        self.n = 0
        self.bpl = 3
        self.proto = 3
        self.coords: list[dict] | None = None
        self._ready = False
        # The core Twinkly integration's ttls client for this host, if any. A string
        # keeps one valid token: whoever logs in last kills the other's token, and a
        # dead token makes realtime frames vanish silently. So we share theirs.
        self.shared = None

    # ---------- HTTP ----------
    async def _http(self, method: str, path: str, body=None, token: str | None = None):
        headers = {"X-Auth-Token": token} if token else {}
        try:
            async with self._session.request(
                method,
                f"http://{self.host}/xled/v1/{path}",
                json=body,
                headers=headers,
                timeout=TIMEOUT,
            ) as resp:
                status = resp.status
                data = await resp.json(content_type=None) if status == 200 else None
        except (aiohttp.ClientError, TimeoutError) as err:
            raise TwinklyFxError(f"{self.host} {path}: {err}") from err
        return status, data or {}

    def _sync_shared(self) -> None:
        """Adopt the core integration's token when it has a different one."""
        tok = getattr(self.shared, "_token", None)
        if tok and tok != self._token:
            self._token = tok
            self._raw_token = base64.b64decode(tok)
            exp = getattr(self.shared, "_expires", None)
            left = (exp - time.time()) if exp else 14400.0
            self._expires = time.monotonic() + left

    async def _login(self) -> None:
        if self.shared is not None:
            try:
                await self.shared.refresh_token()
            except Exception as err:  # noqa: BLE001 - ttls raises its own and aiohttp errors
                _LOGGER.debug("%s: shared login failed (%s), using our own", self.host, err)
            else:
                self._token = None
                self._sync_shared()
                if self._token:
                    return
        challenge = base64.b64encode(os.urandom(32)).decode()
        status, data = await self._http("POST", "login", {"challenge": challenge})
        if status != 200 or "authentication_token" not in data:
            raise TwinklyFxError(f"{self.host}: login failed (HTTP {status})")
        token = data["authentication_token"]
        status, _ = await self._http(
            "POST", "verify", {"challenge-response": data.get("challenge-response")}, token
        )
        if status != 200:
            raise TwinklyFxError(f"{self.host}: verify failed (HTTP {status})")
        self._token = token
        self._raw_token = base64.b64decode(token)
        self._expires = time.monotonic() + float(data.get("authentication_token_expires_in", 14400))

    async def _req(self, method: str, path: str, body=None):
        """Authenticated request; re-login once on 401 (the core Twinkly integration
        logging in can invalidate our token)."""
        for attempt in (1, 2):
            self._sync_shared()
            if not self._token or time.monotonic() > self._expires - 60:
                await self._login()
            status, data = await self._http(method, path, body, self._token)
            if status == 401 and attempt == 1:
                self._token = None
                continue
            if status != 200:
                raise TwinklyFxError(f"{self.host} {path}: HTTP {status}")
            return data
        raise TwinklyFxError(f"{self.host} {path}: unauthorized")

    # ---------- setup ----------
    async def async_prepare(self) -> None:
        if self._ready:
            await self._req("GET", "led/mode")  # cheap token check / refresh
            return
        status, info = await self._http("GET", "gestalt")
        if status != 200:
            raise TwinklyFxError(f"{self.host}: gestalt failed (HTTP {status})")
        self.info = info
        self.name = info.get("device_name", self.host)
        self.n = int(info["number_of_led"])
        self.bpl = int(info.get("bytes_per_led", 3))
        # Gen2+ reports fw_family; Gen1 speaks the old v1 RT protocol (max 255 LEDs)
        self.proto = 1 if "fw_family" not in info else 3
        try:
            layout = await self._req("GET", "led/layout/full")
            coords = layout.get("coordinates") or []
            self.coords = coords if len(coords) == self.n else None
        except TwinklyFxError:
            self.coords = None
        _LOGGER.debug(
            "%s @ %s: %s LEDs, RT v%s, layout=%s",
            self.name, self.host, self.n, self.proto, "yes" if self.coords else "index",
        )
        self._ready = True

    async def _post_bytes(self, path: str, payload: bytes):
        for attempt in (1, 2):
            self._sync_shared()
            if not self._token or time.monotonic() > self._expires - 60:
                await self._login()
            try:
                async with self._session.post(
                    f"http://{self.host}/xled/v1/{path}",
                    data=payload,
                    headers={
                        "X-Auth-Token": self._token,
                        "Content-Type": "application/octet-stream",
                    },
                    timeout=aiohttp.ClientTimeout(total=60),
                ) as resp:
                    status = resp.status
                    data = await resp.json(content_type=None) if status == 200 else None
            except (aiohttp.ClientError, TimeoutError) as err:
                raise TwinklyFxError(f"{self.host} {path}: {err}") from err
            if status == 401 and attempt == 1:
                self._token = None
                continue
            if status != 200:
                raise TwinklyFxError(f"{self.host} {path}: HTTP {status}")
            return data or {}
        raise TwinklyFxError(f"{self.host} {path}: unauthorized")

    async def upload_movie(self, name: str, frames: list[bytes], fps: int) -> None:
        """Upload a looping movie and make it the one that plays in movie mode.
        Gen1 has a single movie slot (overwritten); Gen2+ adds it to the movie list."""
        payload = b"".join(frames)
        was_off = (await self.get_mode()) == "off"
        await self.set_mode("off")
        if self.proto == 1:
            await self._post_bytes("led/movie/full", payload)
            await self._req(
                "POST",
                "led/movie/config",
                {
                    "frame_delay": round(1000 / fps),
                    "leds_number": self.n,
                    "frames_number": len(frames),
                },
            )
        else:
            movie = await self._req(
                "POST",
                "movies/new",
                {
                    "name": name,
                    "unique_id": str(uuid.uuid4()).upper(),
                    "descriptor_type": "rgb_raw",
                    "leds_per_frame": self.n,
                    "frames_number": len(frames),
                    "fps": fps,
                },
            )
            await self._post_bytes("movies/full", payload)
            movie_id = movie.get("id")
            if movie_id is None:  # some firmwares don't echo the id: look it up
                movies = (await self._req("GET", "movies")).get("movies", [])
                movie_id = next((m["id"] for m in reversed(movies) if m.get("name") == name), None)
            if movie_id is not None:
                await self._req("POST", "movies/current", {"id": movie_id})
        if not was_off:  # a string that was off stays off
            await self.set_mode("movie")
        _LOGGER.info("%s: uploaded movie '%s' (%s frames)", self.name, name, len(frames))

    async def current_movie_name(self) -> str | None:
        """Name of the movie that plays in movie mode. Gen1 has one unnamed slot: None."""
        if self.proto == 1:
            return None
        try:
            return (await self._req("GET", "movies/current")).get("name")
        except TwinklyFxError:
            return None

    async def get_brightness(self) -> int:
        data = await self._req("GET", "led/out/brightness")
        return int(data.get("value", 100)) if data.get("mode", "enabled") == "enabled" else 100

    async def set_brightness(self, value: int) -> None:
        await self._req(
            "POST", "led/out/brightness", {"mode": "enabled", "type": "A", "value": max(0, min(100, int(value)))}
        )

    async def get_mode(self) -> str:
        return (await self._req("GET", "led/mode")).get("mode", "movie")

    async def set_mode(self, mode: str) -> None:
        await self._req("POST", "led/mode", {"mode": mode})

    # ---------- realtime ----------
    def send(self, sock: socket.socket, pixels: list[tuple[int, int, int]]) -> None:
        self._sync_shared()
        pad = b"\x00" * (self.bpl - 3)
        frame = b"".join(bytes(p) + pad for p in pixels)
        try:
            if self.proto == 1:
                sock.sendto(b"\x01" + self._raw_token + bytes([self.n]) + frame, (self.host, RT_PORT))
            else:
                for i in range(0, len(frame), 900):
                    hdr = b"\x03" + self._raw_token + b"\x00\x00" + bytes([i // 900])
                    sock.sendto(hdr + frame[i : i + 900], (self.host, RT_PORT))
        except OSError as err:  # dropped frame; next one will follow
            _LOGGER.debug("%s: frame send failed: %s", self.host, err)
