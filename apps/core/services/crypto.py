"""Cryptographic helpers for secrets and tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

from django.conf import settings

from apps.core.models import EncryptedSecret

"""Dependency-free authenticated field encryption (HMAC-SHA256 keystream +
encrypt-then-MAC). Real deployments should swap this for `cryptography`/Fernet
backed by a KMS — the SecretVault interface stays the same."""


def _root_key() -> bytes:
    return (getattr(settings, "FIELD_ENCRYPTION_KEY", "") or settings.SECRET_KEY).encode()


def _subkey(label: bytes) -> bytes:
    """Derive an independent subkey per purpose so the keystream key and the MAC
    key are never the same secret (HKDF-style domain separation)."""
    return hmac.new(_root_key(), label, hashlib.sha256).digest()


def _keystream(nonce: bytes, length: int) -> bytes:
    enc_key = _subkey(b"enc")
    out, counter = b"", 0
    while len(out) < length:
        out += hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        counter += 1
    return out[:length]


def _mac(nonce: bytes, ct: bytes) -> bytes:
    return hmac.new(_subkey(b"mac"), nonce + ct, hashlib.sha256).digest()[:16]


def encrypt(plaintext: str) -> str:
    data = plaintext.encode()
    nonce = secrets.token_bytes(16)
    ct = bytes(a ^ b for a, b in zip(data, _keystream(nonce, len(data))))
    tag = _mac(nonce, ct)
    return base64.b64encode(nonce + tag + ct).decode()


def decrypt(token: str) -> str:
    raw = base64.b64decode(token)
    nonce, tag, ct = raw[:16], raw[16:32], raw[32:]
    if not hmac.compare_digest(tag, _mac(nonce, ct)):
        raise ValueError("Ciphertext failed authentication (tampered or wrong key).")
    return bytes(a ^ b for a, b in zip(ct, _keystream(nonce, len(ct)))).decode()


def put_secret(owner_type: str, owner_id, name: str, plaintext: str) -> EncryptedSecret:
    obj, _ = EncryptedSecret.objects.update_or_create(
        owner_type=owner_type, owner_id=str(owner_id), name=name, defaults={"ciphertext": encrypt(plaintext)}
    )
    return obj


def get_secret(owner_type: str, owner_id, name: str) -> str | None:
    obj = EncryptedSecret.objects.filter(owner_type=owner_type, owner_id=str(owner_id), name=name).first()
    return decrypt(obj.ciphertext) if obj else None
