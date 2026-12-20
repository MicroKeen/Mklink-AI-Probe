"""Separate preview and bidirectional operation sessions. No shared traffic keys."""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class RelayError(Exception):
    """Only fixed error codes may cross the local API."""


def require(condition, error="invalid_state"):
    if not condition:
        raise RelayError(error)


def streams_for(value):
    require(isinstance(value, list) and 1 <= len(value) <= 3 and "status" in value
            and all(s in ("status", "rtt", "superwatch") for s in value)
            and len(set(value)) == len(value), "invalid_streams")
    return list(value)


def public_key(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "invalid_verification")
    return bytes.fromhex(value)


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _counter(value):
    return type(value) is int and 0 <= value < 2**53


def validate_sample(data, streams):
    require(isinstance(data, dict) and data.keys() == {"ts", *streams} and _counter(data["ts"]))
    status = data["status"]
    require(isinstance(status, dict) and status.keys() == {"connected", "model", "mcu"}
            and status["connected"] is True and status["model"] in ("MKLink", "HPMLINK")
            and isinstance(status["mcu"], str) and re.fullmatch("[A-Za-z0-9_-]{0,48}", status["mcu"]))
    for name, field in (("rtt", "text"), ("superwatch", "values")):
        if name not in streams:
            continue
        row = data[name]
        require(isinstance(row, dict) and row.keys() == {"running", field, "dropped"}
                and type(row["running"]) is bool and _counter(row["dropped"]))
        if name == "rtt":
            require(isinstance(row[field], str) and len(row[field].encode()) <= 8192)
        else:
            values = row[field]
            require(isinstance(values, list) and len(values) <= 16 and all(
                v is None or (type(v) in (int, float) and math.isfinite(v)) for v in values))
    return data


class PreviewKeys:
    """The site commits before the engineer discloses its ephemeral public key.

    Both parties compare a separate short authentication string out of band.
    Each key has exactly one writer. Reconnecting always creates a new key.
    """

    def __init__(self, site):
        self.site = site
        self._private = X25519PrivateKey.generate()
        self.public = self._private.public_key().public_bytes_raw()
        self.commitment = hashlib.sha256(self.public).hexdigest()
        self._seq = 0
        self._cipher = None

    def pair(self, sid, site, engineer, streams, other, commitment=None, *, lan_only=False):
        require(self._cipher is None)
        remote = public_key(other)
        if not self.site:
            require(hashlib.sha256(remote).hexdigest() == commitment, "invalid_verification")
        ordered = (self.public, remote) if self.site else (remote, self.public)
        control = streams == ["control"]
        version = ["mklink-relay/control/v2", lan_only] if control else ["mklink-relay/v1"]
        self._context = _json([*version, sid, site, engineer, streams]) + b"".join(ordered)
        secret = self._private.exchange(X25519PublicKey.from_public_bytes(remote))
        self._private = None
        material = HKDF(algorithm=hashes.SHA256(), length=40, salt=None,
                        info=self._context).derive(secret)
        self._cipher = AESGCM(material[:32])
        self._streams = tuple(streams)
        if control:
            self.channel = ControlKeys(secret, self._context, self.site)
        return f"{int.from_bytes(material[32:], 'big') % 1_000_000:06d}"

    def seal(self, data):
        require(self.site and self._cipher is not None and "status" in self._streams)
        raw = _json(validate_sample(data, self._streams))
        require(0 < len(raw) <= 16384)
        self._seq += 1
        encrypted = self._cipher.encrypt(self._seq.to_bytes(12, "big"), raw, self._context)
        return self._seq.to_bytes(8, "big") + encrypted

    def read(self, frame):
        require(not self.site and self._cipher is not None and "status" in self._streams
                and 24 < len(frame) <= 16384 + 24)
        seq = int.from_bytes(frame[:8], "big")
        require(seq == self._seq + 1)
        raw = self._cipher.decrypt(seq.to_bytes(12, "big"), frame[8:], self._context)
        data = validate_sample(json.loads(raw.decode()), self._streams)
        self._seq = seq
        return seq, data


class ControlKeys:
    """One traffic key per sender and purpose. Counters are checked in order."""

    def __init__(self, shared, context, site):
        self._keys = {}
        self._seqs = {}
        self._site = site
        for purpose in ("signal", "lan", "relay", "proof"):
            for sender in (True, False):
                info = context + _json([purpose, sender])
                key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(shared)
                self._keys[purpose, sender] = key if purpose == "proof" else AESGCM(key)
                self._seqs[purpose, sender] = 0

    def proof(self, nonce, sender):
        return hmac.digest(self._keys["proof", sender], nonce, "sha256")

    def pack(self, kind, payload):
        slot = kind, self._site
        self._seqs[slot] += 1
        seq = self._seqs[slot].to_bytes(8, "big")
        return seq + self._keys[slot].encrypt(bytes(4) + seq, payload, None)

    def unpack(self, kind, packet):
        slot = kind, not self._site
        seq = int.from_bytes(packet[:8], "big")
        require(len(packet) > 24 and seq == self._seqs[slot] + 1)
        raw = self._keys[slot].decrypt(bytes(4) + packet[:8], packet[8:], None)
        self._seqs[slot] = seq
        return seq, raw
