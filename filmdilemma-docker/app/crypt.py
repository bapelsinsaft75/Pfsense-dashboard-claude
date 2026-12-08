"""Kryptering av hemligheter som måste sparas i databasen (användarnas Plex-token).

AES-GCM med en nyckel som härleds från config.secret_key(), som inte ligger i databasen. En kopia av
databasen avslöjar alltså inte tokens. Okrypterade värden (från före krypteringen) läses som de är och
krypteras vid start (seal_stored)."""
import base64
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import config

PREFIX = "enc1:"
_AAD = b"filmkvall-token"
_cache = {}


def _aes():
    secret = config.secret_key()
    a = _cache.get(secret)
    if a is None:
        a = AESGCM(hashlib.sha256(b"filmkvall-token-key-v1:" + secret.encode()).digest())
        _cache.clear()
        _cache[secret] = a
    return a


def seal(value):
    if not value or str(value).startswith(PREFIX):
        return value
    nonce = os.urandom(12)
    ct = _aes().encrypt(nonce, str(value).encode(), _AAD)
    return PREFIX + base64.urlsafe_b64encode(nonce + ct).decode()


def unseal(value):
    """Klartext, eller None om värdet inte går att dekryptera (t.ex. om SECRET_KEY har bytts –
    då får personen logga in med Plex igen)."""
    if not value:
        return value
    value = str(value)
    if not value.startswith(PREFIX):
        return value
    try:
        raw = base64.urlsafe_b64decode(value[len(PREFIX):])
        return _aes().decrypt(raw[:12], raw[12:], _AAD).decode()
    except (InvalidTag, ValueError):
        return None
