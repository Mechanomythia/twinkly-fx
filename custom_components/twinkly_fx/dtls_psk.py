"""Minimal DTLS 1.2 PSK client for Hue Entertainment streaming.

Hue bridges only speak DTLS 1.2 with TLS_PSK_WITH_AES_128_GCM_SHA256 on UDP 2100.
Python's ssl module has no DTLS, and native DTLS wheels are a gamble on HA OS, so
this is the handshake written out with `cryptography` (already in HA core):

  ClientHello -> HelloVerifyRequest -> ClientHello(cookie)
  <- ServerHello [ServerKeyExchange(hint)] ServerHelloDone
  ClientKeyExchange(identity) ChangeCipherSpec Finished ->
  <- ChangeCipherSpec Finished

After that, `send()` encrypts one application-data record per call. No
renegotiation, no resumption, no fragmentation on send (our messages are tiny).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import struct

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SUITE = 0x00A8  # TLS_PSK_WITH_AES_128_GCM_SHA256
VER = b"\xfe\xfd"  # DTLS 1.2

CT_CCS, CT_ALERT, CT_HS, CT_APP = 20, 21, 22, 23
HS_CLIENT_HELLO, HS_SERVER_HELLO, HS_HVR = 1, 2, 3
HS_SKE, HS_SHD, HS_CKE, HS_FIN = 12, 14, 16, 20


class DtlsError(Exception):
    pass


def _prf(secret: bytes, label: bytes, seed: bytes, n: int) -> bytes:
    """TLS 1.2 PRF (P_SHA256)."""
    seed = label + seed
    out, a = b"", seed
    while len(out) < n:
        a = hmac.new(secret, a, hashlib.sha256).digest()
        out += hmac.new(secret, a + seed, hashlib.sha256).digest()
    return out[:n]


class _Proto(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.error: Exception | None = None

    def datagram_received(self, data: bytes, addr) -> None:
        self.queue.put_nowait(data)

    def error_received(self, exc: Exception) -> None:
        self.error = exc


class DtlsPskClient:
    def __init__(self, host: str, port: int, identity: bytes, psk: bytes) -> None:
        self.host, self.port = host, port
        self.identity, self.psk = identity, psk
        self.transport: asyncio.DatagramTransport | None = None
        self.proto: _Proto | None = None
        self.epoch = 0
        self.seq = 0
        self.msg_seq = 0
        self.transcript = b""
        self._buf: list[tuple[int, int, bytes]] = []   # parsed but unconsumed records
        self.key_w = self.iv_w = self.key_r = self.iv_r = b""

    # ---------- records ----------
    def _record(self, ctype: int, payload: bytes) -> bytes:
        hdr_seq = struct.pack(">H", self.epoch) + self.seq.to_bytes(6, "big")
        if self.epoch > 0:
            explicit = hdr_seq  # epoch+seq is a unique 8-byte nonce
            aad = hdr_seq + bytes([ctype]) + VER + struct.pack(">H", len(payload))
            ct = AESGCM(self.key_w).encrypt(self.iv_w + explicit, payload, aad)
            payload = explicit + ct
        self.seq += 1
        return bytes([ctype]) + VER + hdr_seq + struct.pack(">H", len(payload)) + payload

    def _hs(self, mtype: int, body: bytes, in_transcript: bool = True) -> bytes:
        msg = (
            bytes([mtype]) + len(body).to_bytes(3, "big") + struct.pack(">H", self.msg_seq)
            + b"\x00\x00\x00" + len(body).to_bytes(3, "big") + body
        )
        self.msg_seq += 1
        if in_transcript:
            self.transcript += msg
        return msg

    def _parse(self, dgram: bytes) -> None:
        i = 0
        while i + 13 <= len(dgram):
            ctype = dgram[i]
            epoch = struct.unpack(">H", dgram[i + 3:i + 5])[0]
            seqb = dgram[i + 3:i + 11]
            ln = struct.unpack(">H", dgram[i + 11:i + 13])[0]
            frag = dgram[i + 13:i + 13 + ln]
            i += 13 + ln
            if epoch > 0:
                if not self.key_r:
                    continue
                explicit, ct = frag[:8], frag[8:]
                aad = seqb + bytes([ctype]) + VER + struct.pack(">H", len(ct) - 16)
                try:
                    frag = AESGCM(self.key_r).decrypt(self.iv_r + explicit, ct, aad)
                except Exception:  # noqa: BLE001 - bad record: drop it, like DTLS says
                    continue
            if ctype == CT_ALERT and len(frag) >= 2 and frag[0] == 2:
                raise DtlsError(f"bridge sent fatal alert {frag[1]}")
            self._buf.append((ctype, epoch, frag))

    async def _recv(self, timeout: float) -> None:
        assert self.proto
        data = await asyncio.wait_for(self.proto.queue.get(), timeout)
        self._parse(data)

    def _take_handshakes(self) -> list[tuple[int, bytes, bytes]]:
        """(type, body, full message) for every handshake message in the buffer,
        reassembling fragments. Leaves other record types in place."""
        msgs: dict[int, dict] = {}
        rest = []
        for ctype, epoch, frag in self._buf:
            if ctype != CT_HS or epoch > 0:
                rest.append((ctype, epoch, frag))
                continue
            j = 0
            while j + 12 <= len(frag):
                mtype = frag[j]
                total = int.from_bytes(frag[j + 1:j + 4], "big")
                mseq = struct.unpack(">H", frag[j + 4:j + 6])[0]
                off = int.from_bytes(frag[j + 6:j + 9], "big")
                flen = int.from_bytes(frag[j + 9:j + 12], "big")
                body = frag[j + 12:j + 12 + flen]
                j += 12 + flen
                m = msgs.setdefault(mseq, {"type": mtype, "total": total, "data": bytearray(total), "have": set(), "epoch": epoch})
                m["data"][off:off + len(body)] = body
                m["have"].update(range(off, off + len(body)))
        self._buf = rest
        out = []
        for mseq in sorted(msgs):
            m = msgs[mseq]
            if len(m["have"]) < m["total"]:
                # incomplete: keep the raw pieces for the next datagram
                self._buf.append((CT_HS, m["epoch"], self._frag(m, mseq)))
                continue
            body = bytes(m["data"])
            full = (
                bytes([m["type"]]) + m["total"].to_bytes(3, "big") + struct.pack(">H", mseq)
                + b"\x00\x00\x00" + m["total"].to_bytes(3, "big") + body
            )
            out.append((m["type"], body, full, mseq))
        return out

    @staticmethod
    def _frag(m, mseq) -> bytes:
        # re-emit what we have as one fragment per contiguous run (simplified: whole buffer
        # with have-mask isn't representable, so keep known bytes from offset 0 if contiguous)
        n = 0
        while n in m["have"]:
            n += 1
        return (
            bytes([m["type"]]) + m["total"].to_bytes(3, "big") + struct.pack(">H", mseq)
            + b"\x00\x00\x00" + n.to_bytes(3, "big") + bytes(m["data"][:n])
        )

    # ---------- handshake ----------
    async def connect(self, timeout: float = 6.0) -> None:
        loop = asyncio.get_running_loop()
        self.transport, self.proto = await loop.create_datagram_endpoint(
            _Proto, remote_addr=(self.host, self.port)
        )
        try:
            await asyncio.wait_for(self._handshake(), timeout)
        except asyncio.TimeoutError as err:
            self.close()
            raise DtlsError("DTLS handshake timed out") from err
        except Exception:
            self.close()
            raise

    def _client_hello(self, cookie: bytes) -> bytes:
        body = (
            VER + self.c_random + b"\x00" + bytes([len(cookie)]) + cookie
            + struct.pack(">HH", 2, SUITE) + b"\x01\x00"
        )
        return body

    async def _flight(self, records: list[bytes], want: set[int], seen_seq: set[int]) -> dict:
        """Send a flight, retransmit until all wanted handshake types arrived."""
        got: dict[int, tuple[bytes, bytes]] = {}
        wait = 0.5
        while True:
            for r in records:
                self.transport.sendto(r)
            deadline = asyncio.get_running_loop().time() + wait
            while True:
                left = deadline - asyncio.get_running_loop().time()
                if left <= 0:
                    break
                try:
                    await self._recv(left)
                except asyncio.TimeoutError:
                    break
                for mtype, body, full, mseq in self._take_handshakes():
                    if mseq in seen_seq:
                        continue   # retransmission of something we already handled
                    seen_seq.add(mseq)
                    got[mtype] = (body, full)
                if want <= set(got):
                    return got
            wait = min(wait * 2, 2.0)

    async def _handshake(self) -> None:
        self.c_random = os.urandom(32)
        seen: set[int] = set()

        # flight 1: ClientHello without cookie (not part of the transcript)
        ch1 = self._hs(HS_CLIENT_HELLO, self._client_hello(b""), in_transcript=False)
        got = await self._flight([self._record(CT_HS, ch1)], {HS_HVR}, seen)
        if HS_HVR in got:
            body = got[HS_HVR][0]
            cookie = body[3:3 + body[2]]
            ch2 = self._hs(HS_CLIENT_HELLO, self._client_hello(cookie))
            flight2 = [self._record(CT_HS, ch2)]
            got = await self._flight(flight2, {HS_SERVER_HELLO, HS_SHD}, seen)
        else:  # pragma: no cover - server skipped the cookie exchange
            raise DtlsError("unexpected handshake")

        sh, sh_full = got[HS_SERVER_HELLO]
        self.s_random = sh[2:34]
        sid_len = sh[34]
        suite = struct.unpack(">H", sh[35 + sid_len:37 + sid_len])[0]
        if suite != SUITE:
            raise DtlsError(f"bridge picked cipher suite {suite:#06x}")
        for t in (HS_SERVER_HELLO, HS_SKE, HS_SHD):
            if t in got:
                self.transcript += got[t][1]

        # flight 3: ClientKeyExchange, CCS, Finished
        cke = self._hs(HS_CKE, struct.pack(">H", len(self.identity)) + self.identity)
        n = len(self.psk)
        premaster = struct.pack(">H", n) + b"\x00" * n + struct.pack(">H", n) + self.psk
        master = _prf(premaster, b"master secret", self.c_random + self.s_random, 48)
        kb = _prf(master, b"key expansion", self.s_random + self.c_random, 40)
        self.key_w, self.key_r, self.iv_w, self.iv_r = kb[0:16], kb[16:32], kb[32:36], kb[36:40]
        rec_cke = self._record(CT_HS, cke)
        rec_ccs = self._record(CT_CCS, b"\x01")
        self.epoch, self.seq = 1, 0
        vd = _prf(master, b"client finished", hashlib.sha256(self.transcript).digest(), 12)
        fin = self._hs(HS_FIN, vd)
        rec_fin = self._record(CT_HS, fin)
        expect_server = _prf(master, b"server finished", hashlib.sha256(self.transcript).digest(), 12)

        # wait for the server's encrypted Finished (retransmit our flight if needed)
        wait = 0.5
        while True:
            for r in (rec_cke, rec_ccs, rec_fin):
                self.transport.sendto(r)
            deadline = asyncio.get_running_loop().time() + wait
            while asyncio.get_running_loop().time() < deadline:
                try:
                    await self._recv(deadline - asyncio.get_running_loop().time())
                except asyncio.TimeoutError:
                    break
                for ctype, epoch, frag in list(self._buf):
                    if ctype == CT_HS and epoch == 1 and frag[:1] == bytes([HS_FIN]):
                        if frag[12:24] != expect_server:
                            raise DtlsError("bridge Finished did not verify (wrong client key?)")
                        self._buf.clear()
                        return
                self._buf = [b for b in self._buf if b[1] == 0 and b[0] != CT_HS]
            wait = min(wait * 2, 2.0)

    # ---------- data ----------
    def send(self, data: bytes) -> None:
        if self.transport is None:
            raise DtlsError("not connected")
        self.transport.sendto(self._record(CT_APP, data))

    def drain(self) -> list[bytes]:
        """Application data the server sent (used by tests)."""
        out = []
        while self.proto and not self.proto.queue.empty():
            self._parse(self.proto.queue.get_nowait())
        for ctype, epoch, frag in self._buf:
            if ctype == CT_APP:
                out.append(frag)
        self._buf = [b for b in self._buf if b[0] != CT_APP]
        return out

    def close(self) -> None:
        if self.transport is not None:
            try:
                if self.epoch > 0:
                    self.transport.sendto(self._record(CT_ALERT, b"\x01\x00"))  # close_notify
            except Exception:  # noqa: BLE001
                pass
            self.transport.close()
            self.transport = None
