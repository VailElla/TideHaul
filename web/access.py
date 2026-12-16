"""Explicit reverse-proxy origin."""

import argparse
import re
from urllib.parse import urlsplit


def public_origin(value):
    error = argparse.ArgumentTypeError('请指定单一 http(s) 源（不含路径、账号、查询参数或片段）')
    if not re.fullmatch(r'https?://[a-zA-Z0-9.-]+(?::[1-9][0-9]{0,4})?', value):
        raise error
    parsed = urlsplit(value)
    host = parsed.hostname
    if len(host) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part)
                                  for part in host.split('.')):
        raise error
    try:
        port = parsed.port
    except ValueError:
        raise error from None
    if port == {'http': 80, 'https': 443}[parsed.scheme]:
        port = None
    return f'{parsed.scheme}://{host}' + (f':{port}' if port else '')
