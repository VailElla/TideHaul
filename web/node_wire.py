"""Authenticated, bounded binary messages. No URLs, paths or commands in job manifests."""
import hashlib
import json
import os
import tempfile
from pathlib import Path

from Cryptodome.Cipher import AES

CHUNK = 768 * 1024  # leave room below the usual 1 MiB proxy request limit
LIMIT = CHUNK + 8192
PATH = '/node/v1'


def store(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, allow_nan=False)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def seal(secret, aad, meta, body=b''):
    cipher = AES.new(hashlib.sha256(secret.encode()).digest(), AES.MODE_GCM)
    cipher.update(aad)
    head = json.dumps(meta, allow_nan=False, separators=(',', ':')).encode()
    if len(head) > 8000 or len(body) > CHUNK:
        raise ValueError('message too large')
    payload, tag = cipher.encrypt_and_digest(head + b'\n' + body)
    return cipher.nonce + tag + payload


def unseal(secret, aad, packet):
    if not 32 < len(packet) <= LIMIT:
        raise ValueError('invalid length')
    cipher = AES.new(hashlib.sha256(secret.encode()).digest(), AES.MODE_GCM, nonce=packet[:16])
    cipher.update(aad)
    head, sep, body = cipher.decrypt_and_verify(packet[32:], packet[16:32]).partition(b'\n')
    if not sep or len(head) > 8000 or len(body) > CHUNK:
        raise ValueError('invalid packet')
    data = json.loads(head)
    if not isinstance(data, dict):
        raise ValueError('invalid header')
    return data, body
