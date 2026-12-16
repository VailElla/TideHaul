"""Install a state-local backend for Web on platforms without DPAPI."""

import hashlib
import hmac
import os
import stat
from pathlib import Path


def configure(data):
    if os.name == 'nt':
        return None  # Python and PanDL both use the current user's DPAPI.
    from Cryptodome.Cipher import AES
    from app import secure_store

    # The service holds an exclusive state lock. Never use an environment key
    # shared by other programs, nor put it in argv or the browser environment.
    path = Path(data) / 'account.key'
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
                raise PermissionError('账号密钥文件必须仅服务用户可读写')
            key = f.read(33)
            if len(key) != 32:
                raise ValueError('账号密钥文件已损坏')
    else:
        key = os.urandom(32)
        with os.fdopen(fd, 'wb') as f:
            f.write(key)

    def protect(data):
        cipher = AES.new(key, AES.MODE_GCM)
        ciphertext, tag = cipher.encrypt_and_digest(data)
        return cipher.nonce + tag + ciphertext

    def unprotect(blob):
        return AES.new(key, AES.MODE_GCM, nonce=blob[:16]).decrypt_and_verify(blob[32:], blob[16:32])

    secure_store.set_backend(protect, unprotect)
    return hmac.new(key, b'TideHaul PanDL', hashlib.sha256).hexdigest()
