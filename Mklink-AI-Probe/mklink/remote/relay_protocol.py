"""Authenticated pairing and bidirectional transport for remote assistance."""

from __future__ import annotations

import hashlib
import hmac
import json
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


def public_key(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "invalid_verification")
    return bytes.fromhex(value)


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class PairingKeys:
    """The site commits before the engineer discloses its ephemeral public key.

    Both parties compare a separate short authentication string out of band.
    Each key has exactly one writer. Reconnecting always creates a new key.
    """

    def __init__(self, site):
        self.site = site
        self._private = X25519PrivateKey.generate()
        self.public = self._private.public_key().public_bytes_raw()
        self.commitment = hashlib.sha256(self.public).hexdigest()

    def pair(self, sid, site, engineer, streams, other, commitment=None, *, lan_only=False):
        require(self._private is not None and type(lan_only) is bool)
        require(streams == ["control"], "invalid_streams")
        remote = public_key(other)
        if not self.site:
            require(hashlib.sha256(remote).hexdigest() == commitment, "invalid_verification")
        ordered = (self.public, remote) if self.site else (remote, self.public)
        context = _json(["mklink-relay/control/v2", lan_only, sid, site, engineer, streams]) + b"".join(ordered)
        secret = self._private.exchange(X25519PublicKey.from_public_bytes(remote))
        self._private = None
        material = HKDF(algorithm=hashes.SHA256(), length=40, salt=None,
                        info=context).derive(secret)
        self.channel = ControlKeys(secret, context, self.site)
        return f"{int.from_bytes(material[32:], 'big') % 1_000_000:06d}"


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
