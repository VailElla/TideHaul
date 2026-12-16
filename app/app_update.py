"""TideHaul portable/source releases. Never run an installer or replace the running tree."""
import hashlib
import json
import platform
import re
import sys
import urllib.request

from . import APP_NAME, APP_VERSION

REPO = 'VailElla/TideHaul'
RELEASES = f'https://github.com/{REPO}/releases'
_API = f'https://api.github.com/repos/{REPO}/releases/latest'
_TARGETS = {'win32': 'windows-x64.zip', 'darwin': 'macos-arm64.tar.gz', 'linux': 'linux-x64.tar.gz'}


def platform_suffix():
    arch = platform.machine().lower()
    supported = ('arm64', 'aarch64') if sys.platform == 'darwin' else ('amd64', 'x86_64')
    if arch in supported and sys.maxsize > 2**32 and not (
            sys.platform == 'linux' and platform.libc_ver()[0] != 'glibc'):
        return _TARGETS.get(sys.platform)


def parse_notes(body):
    """Group the release's changelog, not the portable package table or other platforms' notes."""
    section = re.split(r'(?m)^##[ \t]+更新内容[ \t]*$', body.replace('\r\n', '\n'), maxsplit=1)
    text = re.split(r'(?m)^##[ \t]+', section[1], maxsplit=1)[0] if len(section) > 1 else section[0]
    platforms = {'windows': 'win32', 'macos': 'darwin', 'linux': 'linux', 'android': 'android', '安卓版': 'android'}
    groups = [{'title': '', 'items': []}]
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('|'):
            continue
        title = re.match(r'^#{1,3}\s+(.+)', line)
        if title:
            groups.append({'title': title[1], 'items': []})
            continue
        line = re.sub(r'^(?:[-*+•]|\d+[.、])\s+', '', line)
        tag = re.match(r'^[\[【]([^\]】]+)[\]】][:：]?\s*(.*)', line)
        if tag and tag[1].lower() in platforms:
            if platforms[tag[1].lower()] != sys.platform:
                continue
            line = tag[2]
        # UI uses textContent, never HTML from a release. Link to the complete release separately.
        line = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', line).replace('**', '').replace('`', '')
        if line:
            groups[-1]['items'].append(line)
    return [group for group in groups if group['items']]


def parse_release(data, current=APP_VERSION):
    tag = data.get('tag_name') or ''
    if (not re.fullmatch(r'v\d+\.\d+\.\d+', tag) or data.get('draft') or data.get('prerelease')):
        raise ValueError('没有有效的 TideHaul 正式版信息')
    version = tag[1:]
    newer = tuple(map(int, version.split('.'))) > tuple(map(int, current.split('.')))
    assets = []
    for suffix in (platform_suffix(), 'source.zip'):
        if not suffix:
            continue
        name = f'{APP_NAME}-{version}-{suffix}'
        asset = next((a for a in data.get('assets', []) if a.get('name') == name), None)
        if not asset or asset.get('state') != 'uploaded':
            continue
        digest = asset.get('digest') or ''
        size = int(asset.get('size') or 0)
        if re.fullmatch(r'sha256:[0-9a-fA-F]{64}', digest) and 0 < size <= 512 * 1024**2:
            assets.append({'name': name, 'size': size, 'sha256': digest[7:].lower()})
    notes = (data.get('body') or '')[:4000]
    return {'version': version, 'newer': newer, 'page': f'{RELEASES}/tag/{tag}',
            'published': (data.get('published_at') or '')[:10], 'notes': notes,
            'sections': parse_notes(notes), 'assets': assets if newer else []}


def _open(url, proxy):
    handlers = []
    if proxy.startswith(('https://', 'http://')):
        handlers.append(urllib.request.ProxyHandler({'https': proxy}))
    req = urllib.request.Request(url, headers={'User-Agent': f'{APP_NAME}/{APP_VERSION}'})
    return urllib.request.build_opener(*handlers).open(req, timeout=20)


def check(proxy=''):
    with _open(_API, proxy) as response:
        return parse_release(json.load(response))


def download(release, name, stream, proxy=''):
    """Only use a server-selected asset and URL; verify before sending any package bytes."""
    asset = next((a for a in release['assets'] if a['name'] == name), None)
    if not asset:
        raise ValueError('请先重新检查 TideHaul 更新并选择有校验值的发布包')
    url = f"{RELEASES}/download/v{release['version']}/{asset['name']}"
    with _open(url, proxy) as response:
        while chunk := response.read(256 * 1024):
            if stream.tell() + len(chunk) > asset['size']:
                raise ValueError('发布包大小不符，请重试')
            stream.write(chunk)
    stream.seek(0)
    if hashlib.file_digest(stream, 'sha256').hexdigest() != asset['sha256'] or stream.seek(0, 2) != asset['size']:
        raise ValueError('发布包 SHA-256 或大小校验失败，已丢弃，请重新检查更新')
    stream.seek(0)
    return asset
