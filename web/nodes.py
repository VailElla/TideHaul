"""Server-side danmaku dispatcher. A pair key grants only a single leased job at a time."""
import json
import math
import platform
import secrets
import threading
import time
from contextlib import ExitStack
from pathlib import Path

from app import danmaku, danmaku_encoders
from app.danmaku_encoders import SOFTWARE, SUPERFAST
from . import files
from .node_wire import CHUNK, seal, unseal, store

LEASE = 20
ENCODERS = frozenset(danmaku_encoders.ENCODER_CODEC)


def ranking(nodes, target, encoder, frames, size, codec='h264'):
    """Estimate seconds from comparable 720p frames and both directions of network IO."""
    scores = []
    for node in nodes:
        if not node['online'] or target not in ('auto', node['id']):
            continue
        for name, speed in node['speeds'].items():
            if danmaku_encoders.ENCODER_CODEC.get(name) != codec:
                continue
            if encoder == 'hardware' and name in SOFTWARE:
                continue
            if encoder not in ('auto', 'hardware', name):
                continue
            last = node.get('last', {}).get(name, {})
            fps = last.get('speed', speed)
            encode = frames / fps if fps else math.inf
            transfer = 0
            if node['id'] != 'local':
                rate = last.get('rate', node['rate'])
                transfer = size * (1 + last.get('ratio', 1)) / rate
            scores.append((encode + transfer, node['id'], name, transfer))
    return sorted(scores, key=lambda r: (r[0], r[2] in SOFTWARE, r[3], r[1], r[2]))


class Nodes:
    def __init__(self, data, root, ffmpeg):
        self.file = Path(data) / 'nodes.json'
        self.root, self.ffmpeg = root, ffmpeg
        self.lock = threading.RLock()
        self.devices = json.loads(self.file.read_text(encoding='utf-8')) if self.file.exists() else {}
        self.code, self.expires = '', 0
        self.seen, self.active, self.replays = {}, {}, {}
        self.local = None
        self.preferred = None
        self.probing = threading.Lock()
        self.closed = False

    def probe(self):
        with self.probing:
            if self.local is None:
                result = danmaku_encoders.capabilities(self.ffmpeg) if self.ffmpeg else ({}, None)
                with self.lock:
                    self.local, self.preferred = result

    def list(self):
        with self.lock:
            result = []
            for key, entry in [('local', {'name': '本机 · Web 主机', 'system': platform.system()}), *self.devices.items()]:
                seen = self.seen.get(key, {})
                local = key == 'local'
                speeds = (self.local or {}) if local else seen.get('speeds', {})
                preferred = self.preferred if local else seen.get('preferred')
                # Compare the same 720p workload across formats, not unrelated past jobs.
                matched = preferred in speeds and preferred in danmaku_encoders.MEASURED
                hardware = [name for name in speeds if name not in SOFTWARE]
                low_cpu = max(hardware, key=lambda name: (
                    name == preferred or (preferred == SUPERFAST and name == 'hevc_videotoolbox'),
                    speeds[name], danmaku_encoders.ENCODER_CODEC[name] == 'h264'), default=None)
                best = preferred if matched else low_cpu or next(iter(speeds), None)
                result.append(dict(id=key, name=entry['name'], system=entry['system'], busy=key in self.active,
                                   online=local or time.monotonic() - seen.get('time', -LEASE) < LEASE,
                                   speeds=speeds, recommended=best, hardware=low_cpu, matched=matched,
                                   rate=seen.get('rate', 0), last=seen.get('last', {})))
            return result

    def manage(self, body):
        action = body.get('action')
        if action == 'list':
            if self.local is None and not self.probing.locked():
                threading.Thread(target=self.probe, daemon=True).start()
            return {'nodes': self.list(), 'probing': self.local is None, 'codecs': danmaku_encoders.ENCODER_CODEC}
        with self.lock:
            if action == 'pair':
                self.code, self.expires = secrets.token_urlsafe(24), time.monotonic() + 180
                return {'code': self.code}
            if action == 'revoke' and body['id'] in self.devices:
                key = body['id']
                updated = dict(self.devices)
                del updated[key]
                store(self.file, updated)
                self.devices = updated
                self.seen.pop(key, None)
                if key in self.active:
                    self.active[key]['failure'] = '节点已解除配对'
                return {}
        raise ValueError('无效的节点操作')

    def packet(self, key, packet):
        with self.lock:
            secret = self.code if key == 'pair' else self.devices[key]['key']
            if not secret or (key == 'pair' and time.monotonic() >= self.expires):
                raise ValueError('expired')
            meta, data = unseal(secret, b'request:' + key.encode('ascii'), packet)
            now = time.time()
            if type(meta['ts']) is not int or abs(now - meta['ts']) > 300:
                raise ValueError('clock')
            nonce = packet[:16]
            if nonce in self.replays:
                raise ValueError('replay')
            self.replays[nonce] = now
            while self.replays and now - next(iter(self.replays.values())) > 601:
                del self.replays[next(iter(self.replays))]
            reply, output = self._request(key, meta, data)
            return seal(secret, b'reply:' + nonce, reply, output)

    def _request(self, key, meta, data):
        action = meta['action']
        if key == 'pair':
            name = meta['name'].strip() if isinstance(meta['name'], str) else ''
            if action != 'pair' or not name.isprintable() or not 1 <= len(name) <= 40:
                raise ValueError('invalid name')
            node, secret = secrets.token_hex(12), secrets.token_urlsafe(32)
            system = meta['system'] if meta['system'] in ('Darwin', 'Linux', 'Windows') else 'Other'
            updated = {**self.devices, node: dict(name=name, system=system, key=secret)}
            store(self.file, updated)
            self.devices = updated
            self.code = ''
            return {'id': node, 'key': secret}, b''
        if action == 'ping':
            return {}, data
        seen = self.seen.setdefault(key, {})
        job = self.active.get(key)
        if action == 'poll':
            if not isinstance(meta['speeds'], dict):
                raise ValueError('invalid capabilities')
            speeds = {k: v for k, v in meta['speeds'].items()
                      if k in ENCODERS and type(v) in (float, int) and 0 <= v < 100000
                      and (v or 'preferred' in meta)}
            if not 0 < meta['rate'] < 10**12:
                raise ValueError('invalid rate')
            preferred = meta.get('preferred')
            if preferred != SUPERFAST or self.devices[key]['system'] != 'Darwin':
                speeds.pop(SUPERFAST, None)
            seen.update(time=time.monotonic(), speeds=speeds, rate=meta['rate'],
                        preferred=preferred if isinstance(preferred, str) and preferred in speeds else None)
            if job and job['ready'] and not job['claimed'] and not job.get('failure'):
                if job['spec']['encoder'] not in speeds:
                    job['failure'] = '节点编码能力已变化，请刷新设备后重试'
                    return {}, b''
                job['claimed'] = True
                job['heartbeat'] = job['start'] = time.monotonic()
                return job['spec'], b''
            return {}, b''
        if not job or not job['ready'] or not job['claimed'] or job['spec']['job'] != meta['job'] or job['done'] or job.get('failure'):
            return {'stop': True}, b''
        seen['time'] = job['heartbeat'] = now = time.monotonic()
        if action == 'failed':
            job['failure'] = '节点执行失败，请检查编码器或重试'
        elif action == 'get':
            index = meta['index']
            if index not in (0, 1) or job['index'] != index:
                raise ValueError('invalid stream')
            source, size = job['inputs'][index]
            if source.tell() != meta['offset']:
                raise ValueError('invalid offset')
            payload = source.read(min(CHUNK, size - source.tell()))
            if not payload:
                raise ValueError('short read')
            job['stage'] = f'发送{("原片", "弹幕")[index]} {source.tell()/size:.0%}'
            if source.tell() == size:
                job['index'] += 1
                if index == 1:
                    job['sent'] = now
            return {}, payload
        elif action == 'progress' and job['index'] == 2:
            job['stage'] = f"烧录 {max(0, min(meta['progress'], 1)):.0%}"
        elif action == 'put' and job['index'] == 2:
            out = job['output']
            size = job.setdefault('size', meta['size'])
            if (not data or out.tell() != meta['offset'] or not out.tell() + len(data) <= size <= job['limit']
                    or size != meta['size']):
                raise ValueError('invalid result')
            job.setdefault('encoded', now)
            out.write(data)
            job['stage'] = f'回传 {out.tell()/size:.0%}'
        elif action == 'done' and job.get('size') == job['output'].tell():
            job['done'] = True
            job['returned'] = now
        else:
            raise ValueError('invalid action')
        return {}, b''

    def _remote(self, key, job, video, ass, out, marks, progress, stop):
        with ExitStack() as stack:
            job['inputs'] = [stack.enter_context(files.open_file(self.root, path, mark))
                             for path, mark in zip((video, ass), marks)]
            job['output'] = stack.enter_context(open(out, 'xb'))
            job['spec']['sizes'] = [n for _, n in job['inputs']]
            with self.lock:
                job['heartbeat'] = time.monotonic()
                job['ready'] = True
            try:
                while True:
                    if stop() or self.closed:
                        raise InterruptedError()
                    with self.lock:
                        if job.get('failure'):
                            raise RuntimeError(job['failure'])
                        if job['done']:
                            break
                        if time.monotonic() - job['heartbeat'] > LEASE:
                            raise RuntimeError('节点已断开，原片已保留，请在节点恢复后重试')
                        stage = job['stage']
                    progress(stage)
                    time.sleep(.2)
            finally:
                with self.lock:
                    job['ready'] = False
        return job['sent'] - job['start'] + job['returned'] - job['encoded']

    def check_inputs(self, task):
        pending = task.burn_pending
        marks = [files.fingerprint(files.inspect_file(self.root, pending[name])) for name in ('video', 'ass')]
        if pending.setdefault('marks', marks) != marks:
            raise ValueError('原片或弹幕已更改，不能继续处理')

    def render(self, task, ass, out, fps, update):
        target, encoder = task.burn_device, task.burn_encoder
        video = task.filepath
        self.check_inputs(task)
        marks = task.burn_pending['marks']
        width, height, rate, duration, _, _ = danmaku_encoders.media(self.ffmpeg, video)
        if not math.isfinite(duration) or duration <= 0 or not 0 < rate < 1000 or min(width, height) <= 0:
            raise ValueError('原片时长或帧率不可用')
        size = Path(video).stat().st_size
        frames = duration * (fps or rate) * width * height / (1280 * 720)
        if target in ('auto', 'local'):
            self.probe()
        job = dict(index=0, done=False, ready=False, claimed=False, stage='等待节点接收',
                   limit=int(32_000_000 + size + duration * 4_000_000))
        def stop():
            return self.closed or bool(task._stop)
        while not stop():
            with self.lock:
                nodes = self.list()
                if target not in ('local', 'auto') and target not in self.devices:
                    raise RuntimeError('所选节点已解除配对，未切换设备，请重新选择处理设备后重试')
                scores = ranking(nodes, target, encoder, frames, size, task.burn_codec)
                if not scores:
                    raise RuntimeError(f'所选节点离线或不支持 {danmaku_encoders.CODECS[task.burn_codec]}，未切换设备或格式')
                free = next((item for item in scores if item[1] not in self.active), None)
                if free:
                    estimate, key, actual, transfer = free
                    self.active[key] = job
                    break
            update('等待所选设备空闲')
            time.sleep(.3)
        else:
            raise InterruptedError()
        try:
            label = next(n['name'] for n in nodes if n['id'] == key) + ' · ' + actual
            label += ' · 输出 ' + danmaku_encoders.CODECS[task.burn_codec]
            def progress(text):
                eta = f'预计共 {estimate:.1f}s' if math.isfinite(estimate) else '暂无处理估时'
                update(f'{label} · {text} · {eta}（传输 {transfer:.1f}s）')
            start = time.monotonic()
            if key == 'local':
                progress('开始烧录')
                danmaku.burn(self.ffmpeg, video, ass, out, fps=fps, duration=duration, encoder=actual,
                             on_progress=lambda f: progress(f'烧录 {f:.0%}'), should_stop=stop)
                io = 0
            else:
                job['spec'] = dict(job=secrets.token_hex(16), duration=duration, fps=fps, encoder=actual)
                io = self._remote(key, job, video, ass, out, marks, progress, stop)
            w, h, r, length, codec, fmt = danmaku_encoders.media(self.ffmpeg, out)
            if ((width, height) != (w, h) or 'mp4' not in fmt or codec != task.burn_codec or not math.isfinite(length)
                    or abs(length - duration) > max(1, duration * .01) or abs(r - (fps or rate)) > max(1, (fps or rate) * .02)):
                raise RuntimeError('弹幕版格式、帧率或时长校验失败')
            danmaku_encoders.verify_subtitles(self.ffmpeg, video, out)
            if stop():
                raise InterruptedError()
            if marks != [files.fingerprint(files.inspect_file(self.root, p)) for p in (video, ass)]:
                raise ValueError('原片或弹幕已更改')
            total = time.monotonic() - start
            result = Path(out).stat().st_size
            record = dict(total=round(total, 2), transfer=round(io, 2), ratio=result/size,
                          speed=frames/max(.001, total-io), rate=(size+result)/max(.001, io))
            with self.lock:
                self.seen.setdefault(key, {}).setdefault('last', {})[actual] = record
            task.note = (task.note + ' · ' if task.note else '') + f'{label} · 总用时 {total:.1f}s（含双向传输 {io:.1f}s）'
        finally:
            with self.lock:
                self.active.pop(key, None)
