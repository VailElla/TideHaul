"""Outbound-only TideHaul danmaku worker. No web listener, download engine or browser state."""
import argparse
import getpass
import http.client
import json
import os
import platform
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from app import danmaku, danmaku_encoders
from .access import public_origin
from .node_wire import PATH, LIMIT, CHUNK, seal, unseal, store


class Disconnected(RuntimeError):
    pass


class Client:
    def __init__(self, origin, node, key):
        self.origin, self.node, self.key = urlsplit(origin), node, key

    def call(self, action, data=b'', **params):
        token = self.node.encode('ascii')
        packet = seal(self.key, b'request:' + token, dict(action=action, ts=int(time.time()), **params), data)
        cls = http.client.HTTPSConnection if self.origin.scheme == 'https' else http.client.HTTPConnection
        conn = cls(self.origin.hostname, self.origin.port, timeout=10)
        try:
            conn.request('POST', PATH, packet, {'Content-Type': 'application/octet-stream', 'X-Node': self.node})
            response = conn.getresponse()
            if response.status != 200:
                raise Disconnected(f'节点认证或连接失败 HTTP {response.status}')
            meta, body = unseal(self.key, b'reply:' + packet[:16], response.read(LIMIT + 1))
            if meta.get('stop'):
                raise InterruptedError('任务已终止')
            return meta, body
        finally:
            conn.close()


def process(client, spec, ffmpeg, folder, speeds):
    job = spec['job']
    def call(action, data=b'', **kwargs):
        return client.call(action, data, job=job, **kwargs)

    with tempfile.TemporaryDirectory(dir=folder, prefix='burn-') as tmp:
        video, ass, out = [Path(tmp, name) for name in ('input.media', 'dm.ass', 'done.mp4')]
        for index, path in enumerate((video, ass)):
            size = spec['sizes'][index]
            with path.open('xb') as stream:
                while stream.tell() < size:
                    _, chunk = call('get', index=index, offset=stream.tell())
                    if not chunk or len(chunk) > size - stream.tell():
                        raise ValueError('传输不完整')
                    stream.write(chunk)
        state = {'progress': 0}
        stop = threading.Event()
        def heartbeat():
            while not stop.wait(.8):
                try:
                    call('progress', **state)
                except Exception:
                    stop.set()
        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            if spec['encoder'] not in speeds or spec['fps'] not in (0, 60, 120):
                raise ValueError('不支持的编码参数')
            danmaku.burn(str(ffmpeg), str(video), str(ass), str(out), fps=spec['fps'],
                         duration=spec['duration'], encoder=spec['encoder'], should_stop=stop.is_set,
                         on_progress=lambda p: state.update(progress=p))
            if stop.is_set():
                raise InterruptedError('节点断开')
        finally:
            stop.set()
            thread.join()
        size = out.stat().st_size
        with out.open('rb') as stream:
            while chunk := stream.read(CHUNK):
                call('put', chunk, size=size, offset=stream.tell() - len(chunk))
        call('done')


def run(args):
    state = args.state.expanduser().resolve()
    if args.pair or args.pair_stdin:
        code = (sys.stdin.readline().strip() if args.pair_stdin else getpass.getpass('一次性配对码：').strip())
        if not code or not args.name:
            raise ValueError('需要设备名称和配对码')
        auth, _ = Client(args.server, 'pair', code).call('pair', name=args.name, system=platform.system())
        store(state, dict(auth, origin=args.server))
        if args.pair_only:
            return
    auth = json.loads(state.read_text(encoding='utf-8'))
    if args.server != auth['origin']:
        raise ValueError('服务地址与配对记录不符')
    client = Client(args.server, auth['id'], auth['key'])
    speeds, preferred = danmaku_encoders.capabilities(args.ffmpeg)
    print('实测试编能力 (fps，0 表示仅验证可用):', speeds, flush=True)
    measured = 0
    while True:
        try:
            if time.monotonic() >= measured:
                start = time.monotonic()
                _, echo = client.call('ping', bytes(CHUNK))
                rate = int(2 * len(echo) / (time.monotonic() - start))
                measured = time.monotonic() + 300
            job, _ = client.call('poll', speeds=speeds, rate=rate, preferred=preferred)
            if not job:
                time.sleep(2)
                continue
            try:
                process(client, job, args.ffmpeg, args.work_dir or state.parent, speeds)
            except Exception:
                client.call('failed', job=job['job'])
                raise
            print('已回传弹幕版', flush=True)
            if args.once:
                return
        except (OSError, http.client.HTTPException, RuntimeError, ValueError) as exc:
            if args.once:
                raise
            print('任务已终止或连接中断，稍后重连：', type(exc).__name__, flush=True)
            time.sleep(3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server', required=True, type=public_origin)
    parser.add_argument('--name')
    parser.add_argument('--state', type=Path, default=Path.home() / '.tidehaul-node' / 'pair.json')
    parser.add_argument('--work-dir', type=Path, help='已有的私有工作目录，默认使用配对文件所在目录')
    parser.add_argument('--ffmpeg', default=shutil.which('ffmpeg'))
    parser.add_argument('--pair-only', action='store_true')
    parser.add_argument('--once', action='store_true')
    pairing = parser.add_mutually_exclusive_group()
    pairing.add_argument('--pair', action='store_true')
    pairing.add_argument('--pair-stdin', action='store_true')
    args = parser.parse_args()
    if args.pair_only and not (args.pair or args.pair_stdin):
        parser.error('--pair-only requires --pair or --pair-stdin')
    ffprobe = 'ffprobe.exe' if os.name == 'nt' else 'ffprobe'
    if not args.pair_only and (not args.ffmpeg or not Path(args.ffmpeg).is_file()
                               or not Path(args.ffmpeg).with_name(ffprobe).is_file()):
        parser.error('需要带 libass 的 FFmpeg 和同目录 ffprobe')
    if not args.pair_only:
        args.ffmpeg = str(Path(args.ffmpeg).absolute())
    if args.work_dir:
        args.work_dir = args.work_dir.expanduser().resolve()
        if not args.work_dir.is_dir():
            parser.error('--work-dir 需要已存在的目录')
    os.umask(0o077)
    run(args)


if __name__ == '__main__':
    main()
