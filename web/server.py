"""Loopback Web UI for the upstream video and PanDL download cores."""

import argparse
import json
import logging
import os
import re
import signal
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path

from app import APP_NAME, APP_VERSION
from app.danmaku_encoders import CODECS, ENCODER_CODEC
from . import files
from .features import Features
from .shares import Shares, selection
from .access import public_origin
from .pan import PanEngine, PanError


ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).with_name('static')
BARE_PAN_HOSTS = r'(?:pan|yun)\.baidu\.com|pan\.quark\.cn|mega\.(?:nz|co\.nz|io)|(?:www\.)?mypikpak\.(?:com|net)'
LINK_TEXT = re.compile(
    rf'''(?:https?://|magnet:\?|\b(?:{BARE_PAN_HOSTS})/)[^\s"'<>，。；！？、（）【】《》「」]+''', re.I)
PAN_LINK = re.compile(
    rf'magnet:\?|(?:https?://)?(?:{BARE_PAN_HOSTS})/|https?://(?:[\w-]+\.)*'
    r'(?:123pan\.(?:com|cn)|123(?:684|865|912|592)\.com)/|https?://[^?#]+\.torrent(?:[?#]|$)', re.I)
CONTENT = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/accounts.js': ('accounts.js', 'text/javascript; charset=utf-8'),
    '/accounts.css': ('accounts.css', 'text/css; charset=utf-8'),
    '/nodes.js': ('nodes.js', 'text/javascript; charset=utf-8'),
    '/features.js': ('features.js', 'text/javascript; charset=utf-8'),
    '/shares.js': ('shares.js', 'text/javascript; charset=utf-8'),
    '/updates.js': ('updates.js', 'text/javascript; charset=utf-8'),
    '/app.js': ('app.js', 'text/javascript; charset=utf-8'),
    '/style.css': ('style.css', 'text/css; charset=utf-8'),
}
log = logging.getLogger('tidehaul')


def default_data_dir():
    if os.name == 'nt':
        local = os.environ.get('LOCALAPPDATA')
        return (Path(local) if local else Path.home() / 'AppData' / 'Local') / 'TideHaul'
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'TideHaul'
    xdg_state = Path(os.environ.get('XDG_STATE_HOME', ''))
    state = xdg_state if xdg_state.is_absolute() else Path.home() / '.local' / 'state'
    return state / 'tidehaul'


@contextmanager
def data_lock(path):
    with path.open('ab') as lock:
        if os.name == 'nt':
            import msvcrt

            # Lock the first byte even when the lock file is empty. Closing the handle
            # releases the lock, including after an unclean exit or across sessions.
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class LoopbackServer(ThreadingHTTPServer):
    daemon_threads = False  # Join request handlers before releasing the data lock.

    def server_bind(self):
        if os.name == 'nt':
            # SO_REUSEADDR on Windows lets another listener take over the same port.
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class InputError(ValueError):
    pass


class Downloads(Features, Shares):
    def __init__(self, download_dir, pan_binary):
        from app import core_update
        core_update.install_override()
        from app import core, task_store
        from app.config import DATA, Settings, ffmpeg_dir
        from app.history import History

        from .accounts import Accounts
        from .vault import configure

        key = configure(DATA)
        self.core = core
        self.store = task_store
        self.settings = Settings.load()
        self.set_live_photos()
        self.settings.download_dir = str(download_dir)
        self.folder = download_dir
        self.ffmpeg = bool(ffmpeg_dir())
        self.history = History()
        self.pan = PanEngine(pan_binary, Path(DATA) / 'pan', self.folder / '网盘', APP_VERSION,
                             on_completed=self.pan_completed, key=key)
        self.pan_error = ''
        from .nodes import Nodes
        binary = 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg'
        self.nodes = Nodes(DATA, self.folder, os.path.join(ffmpeg_dir(), binary) if self.ffmpeg else None)
        self.accounts = Accounts(self)
        try:
            self.pan_version = self.pan.call('ping', timeout=4)
            self.accounts.proxy_changed()
        except PanError as exc:
            self.pan_version = ''
            self.pan_error = str(exc)
        self.lock = threading.RLock()
        self.update_lock = threading.Lock()
        self.sequence = count(1)
        self.jobs = {}
        self.task_status = {}
        self.records = {}
        self.originals = {}
        self.workers = ThreadPoolExecutor(max_workers=3, thread_name_prefix='share')
        self.parser = core.Parser(lambda: self.settings, self.core_log, workers=3)
        self.manager = core.DownloadManager(lambda: self.settings, self.task_changed, self.core_log)
        self.manager.renderer = self.nodes
        self.manager.gallery_completed = self.gallery_completed
        for task in task_store.load():
            self.manager.restore(task)
        self.resume_core_retry()

    def node_action(self, body):
        return self.nodes.manage(body)

    def account_action(self, body):
        return self.accounts.handle(body)

    @staticmethod
    def core_log(level, message):
        # The upstream diagnostic strings can contain temporary source URLs.
        if level == 'error':
            log.error('Video core reported a download error')

    def gallery_completed(self, task, path):
        # Save ownership at each completed slide, not just at the final task
        # transition. An existing file found on resume isn't proof of ownership.
        info = files.inspect_file(self.folder, path)
        with self.lock:
            task.gallery_marks[path] = (files.fingerprint(info), info.st_size)
            self.store.save_async(list(self.manager.tasks))

    def task_changed(self, task):
        with self.lock:
            if task.status == self.core.PAUSED and task.burn_pending and task.burn_pending.get('marks'):
                # Restoring a saved retry must not confer access to a replacement file.
                self.originals[task.id] = (task.burn_pending['video'], task.burn_pending['marks'][0])
            if task.status == self.core.MERGING and task.original_ready and task.id not in self.originals:
                try:
                    mark = files.fingerprint(files.inspect_file(self.folder, task.filepath))
                except (OSError, ValueError):
                    mark = None
                if mark:
                    self.originals[task.id] = (task.filepath, mark)
                    # The muxer and renderer share MERGING; persist the retry checkpoint even without a status change.
                    if task.burn_pending:
                        self.store.save_async(list(self.manager.tasks))
            if task.status != self.core.MERGING and not task.burn_pending:
                self.originals.pop(task.id, None)
            if self.task_status.get(task.id) == task.status:
                return
            if task.status in (self.core.DONE, self.core.EXISTS) and task.filepath:
                try:
                    self.register_video(task)
                except (sqlite3.Error, OSError, ValueError) as exc:
                    # Retry publication, not the download. Do not advance the committed status.
                    task.registration_error = str(exc)
                    return
                task.registration_error = ''
            self.task_status[task.id] = task.status
            self.store.save_async(list(self.manager.tasks))

    def register_video(self, task):
        gallery = task.option.kind == 'gallery'
        if not getattr(task, 'registration_error', ''):
            # Pin every artifact before writing history. A later retry cannot adopt a replacement.
            marks = {p: (m, n) for p, (m, n) in task.gallery_marks.items()
                     if m == files.identity(self.folder, p, n)}
            if not gallery:
                paths = [task.filepath, *task.sidecars, task.danmaku_xml, task.burned_path]
                if task.save_cover and task._covers is not None:
                    paths.extend(self.manager._cover_files(task) - task._covers)
                for path in set(filter(None, paths)):
                    try:
                        info = files.inspect_file(self.folder, path)
                    except (OSError, ValueError):
                        continue
                    if path != task.filepath or info.st_size == task.total:
                        marks[path] = files.fingerprint(info), info.st_size
            task.registration_marks = marks
        marks = task.registration_marks
        if getattr(task, 'registration_error', '') and any(
                m != files.identity(self.folder, p, n) for p, (m, n) in marks.items()):
            raise ValueError('成品已变更，不能重新登记')
        mark = marks.get(task.filepath, (None,))[0]
        existing = task.status == self.core.EXISTS and (not gallery or not marks)
        row = self.history.add(task, artifact=mark, existing=existing)
        if not existing and (marks or not gallery):
            paths = [p for p in marks if p != task.filepath]
            for path in paths:
                stamp, size = marks[path]
                self.history.add_output(f'video:{row}', path, stamp, size)
            if gallery and not mark:
                self.history.gallery_size(row, sum(f['size'] for f in self.outputs(f'video:{row}')))
            try:
                self.accounts.cloud.completed(f'video:{row}', task.filepath, task.video.title,
                                              task.video.platform, getattr(task, 'cloud', False), paths)
            except (ValueError, OSError, sqlite3.Error):
                log.error('Cannot register completed video for backup')
        self.records[task.id] = row
        del task.registration_marks

    def overview(self):
        with self.lock:
            jobs = [job['view'] for job in reversed(self.jobs.values()) if not job.get('discard')]
            history = self.history.recent(limit=-1)
            outputs = {}
            links = {}
            for row in history:
                mark = row.pop('artifact')
                row_id = row['id']
                outputs[row_id] = row['outputs'] = self.outputs(f'video:{row_id}')
                if mark and mark == files.identity(self.folder, row['filepath'], row['size']):
                    links[row['id']] = row['download'] = f"/api/files/video/{row['id']}"
            tasks = []
            for task in reversed(self.manager.tasks):
                view = self.video_task(task)
                row_id = self.records.get(task.id)
                view['outputs'] = outputs.get(row_id, [])
                if task.id in self.originals:
                    view['original'] = f'/api/files/original/{task.id}'
                if view['state'] in (self.core.DONE, self.core.EXISTS):
                    # _finish sets status before task_changed publishes history under this lock.
                    # Delay the Web completion signal, not the worker or the next poll.
                    if getattr(task, 'registration_error', ''):
                        view.update(state=self.core.FAILED, registration=True, error=task.registration_error)
                    elif self.task_status.get(task.id) != view['state']:
                        view.update(state=self.core.MERGING, stage='正在登记成品')
                    elif row_id in links:
                        view['download'] = links[row_id]
                tasks.append(view)
        saved = self.history.pan_downloads()
        if self.pan_version:
            try:
                pan_tasks = self.pan.call('listTasks', timeout=2) or []
                batches = self.pan_batches(pan_tasks)
                for item in pan_tasks:
                    view = self.pan_task(item)
                    if item['id'] in batches:
                        view['batch'] = batches[item['id']]
                    tasks.append(view)
                    stored = saved.pop(item['id'], None)
                    if item['status'] == 'completed':
                        row = self.pan_history_row(item, stored)
                        if not stored and (row.get('download') or row.get('outputs')):
                            self.history.retain_pan_details(item)
                        if not stored or not stored['hidden']:
                            history.append(row)
                        for key in ('download', 'outputs'):
                            if key in row:
                                view[key] = row[key]
            except PanError as exc:
                self.pan_error = str(exc)
            else:
                self.pan_error = ''
        history.extend(self.pan_history_row(item) for item in saved.values() if not item['hidden'])
        for item in [*tasks, *history]:
            if item.get('download'):
                item['preview'] = files.preview_type(item['filepath'])
            for output in item.get('outputs', []):
                output['preview'] = files.preview_type(output['name'])
        from app import comments
        parses = self.history.parses(limit=-1)
        for item in [*history, *parses]:
            if item.get('url') and comments.supported(item['url']):
                item['comments'] = True
        history.sort(key=lambda item: item['ts'], reverse=True)
        return {'version': APP_VERSION, 'jobs': jobs, 'tasks': tasks, 'history': history,
                'display': {k: getattr(self.settings, k) for k in ('preset','save_danmaku','danmaku_area','burn_danmaku','danmaku_fps','keep_original')},
                'parses': parses, 'sections': self.history.sections(), 'directory': str(self.folder),
                'ffmpeg': self.ffmpeg, 'pan': self.pan_version, 'panError': self.pan_error}

    def pan_completed(self, item):
        # Only the engine's completion event can register a new file. Never
        # backfill from listTasks: paths in old snapshots may have been reused.
        if item['status'] != 'completed':
            return
        paths = self.pan_members(item) if item.get('manifest') else []
        mark = files.identity(self.folder, item['filePath'], item['size']) if not item.get('manifest') else None
        if mark:
            self.history.record_pan_artifact(item, mark)

        if hasattr(self, 'accounts') and (mark or paths):
            self.accounts.cloud.completed('pan:' + item['id'], item['filePath'], item['name'], item['provider'],
                                          outputs=paths)

    def pan_identity(self, item):
        if item['status'] == 'completed':
            mark = self.history.pan_artifact(item['id'], item['filePath'])
            if mark and mark == files.identity(self.folder, item['filePath'], item['size']):
                return mark
        return None

    def artifact(self, path):
        original = re.fullmatch(r'/api/files/original/([0-9]+)', path)
        if original:
            return self.originals.get(int(original[1]))
        output = re.fullmatch(r'/api/files/output/([0-9]+)', path)
        if output:
            return self.history.output(output[1])
        video = re.fullmatch(r'/api/files/video/([1-9][0-9]{0,17})', path)
        if video:
            return self.history.artifact(video[1])
        pan = re.fullmatch(r'/api/files/pan/([a-zA-Z0-9_-]{1,64})(?:/([1-9][0-9]{0,17}))?', path)
        if pan and (item := self.pan_record(pan[1])):
            if pan[2]:
                record = self.history.output(pan[2], pan=pan[1])
                if record and Path(record[0]).is_relative_to(item['filePath']):
                    return record
                return None
            if mark := self.pan_identity(item):
                return item['filePath'], mark
        return None

    @staticmethod
    def video_task(task):
        detail = task.option.label
        if task.burn_danmaku:
            detail += ' · 弹幕版输出 ' + CODECS[task.burn_codec]
            if task.burn_encoder in ENCODER_CODEC:
                detail += ' · ' + task.burn_encoder
        return {'id': f'video:{task.id}', 'title': task.video.title, 'detail': detail,
                'burnCodec': task.burn_codec if task.burn_danmaku else None,
                'burnEncoder': task.burn_encoder if task.burn_danmaku else None,
                'platform': task.video.platform, 'state': task.status, 'stage': task.stage,
                'downloaded': task.downloaded, 'size': task.total, 'speed': task.speed,
                'progress': task.progress, 'error': task.error, 'raw': task.error_raw, 'file': Path(task.filepath).name,
                'rendering': bool(task.burn_pending), 'live': task.live, 'recorded': task.recorded, 'note': task.note, 'retry': task.retry,
                'url': task.video.url, 'format':task.option.format, 'keep':task.keep_original, 'filepath': task.filepath, 'eta': task.eta, 'extras': task.extras}

    @staticmethod
    def pan_task(task):
        return {'id': 'pan:' + task['id'], 'title': task['name'], 'detail': '网盘 / 种子',
                'platform': task['provider'], 'state': task['status'], 'stage': task['phase'],
                'downloaded': task['downloaded'], 'size': task['size'], 'speed': task['speed'],
                'error': task['error'], 'file': Path(task['filePath']).name, 'filepath': task['filePath'],
                'eta': max(0, task.get('eta', 0)), 'conns': task.get('conns'), 'verified': task.get('verified'),
                'needLogin': task.get('needLogin'), 'retryAt': task.get('retryAt'), 'files': task.get('files')}

    def submit(self, body):
        text = body.get('text')
        if 'playlist' in body:
            with self.lock:
                job = self.get_job(body, 'video', ready=True)
                entries = job['view'].get('playlist', {}).get('entries', [])
                picked = body['playlist']
                if (not isinstance(picked, list) or not picked or
                        not all(type(i) is int and 0 <= i < len(entries) for i in picked)):
                    raise InputError('请勾选播放列表中的视频')
                urls = [entries[i]['url'] for i in picked if not entries[i].get('invalid')]
                if 'urls' in body and urls != body['urls']:
                    raise InputError('列表已切换，请重新选择')
                text = '\n'.join(urls)
        if not isinstance(text, str) or not text.strip():
            raise InputError('请粘贴要解析的链接')
        text = self.core.unwrap_links(text)
        telegram, telegram_error = [], ''
        if re.search(r'(?i)(?:telegram|t)\.(?:me|dog)/|tg://', text):
            try:
                split = self.pan.call('tgSplit', text=text)
                telegram = [link['url'] for link in split['links'] or ()]
                text = split['rest']
                # A standalone BT hash can follow a channel in a single pasted
                # line. Reuse upstream's exact hash/base32 validation per token.
                if telegram:
                    text = re.sub(r'(?<!\S)[A-Za-z0-9]{32,40}(?!\S)',
                                  lambda m: self.core.unwrap_links(m.group()), text)
            except PanError as exc:
                telegram_error = str(exc)
        shares, unknown = [], []
        candidates = [match.group().rstrip('.,;:!?)]}>') for match in LINK_TEXT.finditer(text)]
        pan_urls = list(dict.fromkeys(url for url in candidates if PAN_LINK.match(url)))
        urls = self.core.extract_urls(LINK_TEXT.sub(
            lambda match: ' ' if match.group().lower().startswith('magnet:?') else match.group(), text))
        share_error = '无法识别这个网盘分享地址'
        if pan_urls:
            try:
                if not self.pan_version:
                    raise PanError(self.pan_error or '网盘引擎尚未启动')
                detected = self.pan.call('detect', text=text, timeout=3)
            except PanError as exc:
                urls = [url for url in urls if not PAN_LINK.match(url)]
                if not urls:
                    raise
                unknown, share_error = pan_urls, str(exc)
            else:
                shares = [link for link in detected['shares']
                          if (link['provider'], (link.get('extra') or {}).get('kind')) != ('torrent', 'file')]
                unknown = detected['unknown']
                urls = [u for u in urls if not PAN_LINK.match(u)]
        if not (urls or shares or unknown or telegram):
            if telegram_error:
                raise PanError(telegram_error)
            raise InputError(self.core.no_link_reason(text) or '没有找到可识别的链接')
        with self.lock:
            ids = []
            for url in urls:
                job_id = self.new_job('video', url)
                ids.append(job_id)
                self.submit_video(job_id, url, probe='playlist' not in body, auto=body.get('auto'))
            for link in shares:
                job_id = self.new_job('share', link['url'], link=link)
                ids.append(job_id)
                self.workers.submit(self.open_share, job_id)
            for url in unknown:
                job_id = self.new_job('share', url)
                ids.append(job_id)
                self.update(job_id, state='error', error=share_error)
            return {'ids': ids, 'telegram': telegram, 'telegramError': telegram_error}

    def new_job(self, kind, url, **data):
        job_id = str(next(self.sequence))
        self.jobs[job_id] = {'view': {'id': job_id, 'kind': kind, 'url': url, 'state': 'pending'},
                             'videos': [], **data}
        return job_id

    def update(self, job_id, **fields):
        with self.lock:
            job = self.jobs[job_id]
            job['view'] = dict(job['view'], **fields)

    def submit_video(self, job_id, source, probe=True, extra=None, auto=False):
        from app import comments, details, history, help_guide

        def on_result(_url, video):
            with self.lock:
                job = self.jobs[job_id]
                videos = job['videos']
                videos.append(video)
                url = video.info.get('webpage_url') or video.url
                result = {'title': video.title, 'platform': video.platform, 'duration': video.duration,
                          'url': url, 'uploader': video.uploader, 'locked': video.locked,
                          'live': bool(video.info.get('is_live')), 'cover': bool(video.info.get('thumbnail')),
                          'danmaku': self.core.has_danmaku(video.info), 'comments': comments.supported(url),
                          'gallery': [{k: item[k] for k in ('i', 'width', 'height', 'live')}
                                      for item in self.core.gallery_items(video.info)],
                          **self.video_options(video)}
                result['details'] = details.as_text(video.title, details.rows(result, details.collect(video.info)))
                self.history.add_parse('video', history.video_key(video.info), video.title, video.platform,
                                       video.uploader, url, self.core.short_summary(video.info, video.options))
                self.update(job_id, videos=[*job['view'].get('videos', []), result])
                if video.collection:
                    self.collection_view(job_id, video.collection)

        def on_expand(_url, collection):
            self.collection_view(job_id, collection)
            self.history.add_parse('video', collection.get('pkey') or 'list:' + source,
                                   collection.get('title') or source, collection.get('platform') or '',
                                   collection.get('uploader') or '', source, collection.get('kind', ''),
                                   len(collection.get('entries') or []))

        def on_error(_url, why, raw):
            self.update(job_id, error=why.text, raw=raw, outdated=self.core.looks_outdated(raw),
                        action=why.act, site=why.site,
                        help=help_guide.find(why.help, 'pc') if why.help else '')
            if why.act == 'sniff' and not extra:
                self.sniff({'url': source})

        def on_done(future):
            if future.cancelled():
                return
            pending = ()
            with self.lock:
                result = self.jobs[job_id]['view']
                if future.exception():
                    log.error('Unexpected error outside video parser callbacks')
                    self.update(job_id, state='error', error=str(future.exception()))
                elif result.get('videos') or result.get('playlist'):
                    self.update(job_id, state='ready')
                    if auto:
                        pending = tuple(self.jobs[job_id]['videos'])
                else:
                    self.update(job_id, state='error', error=result.get('error') or '没有找到可下载的格式')
            # A cold local probe must not block queue, progress or cancellation requests.
            for index, video in enumerate(pending):
                try:
                    self.auto_download(job_id, index, video)
                except Exception as exc:
                    with self.lock:
                        if job_id in self.jobs:
                            self.update(job_id, error=str(exc), state='error')
                    break

        future = self.parser.submit(source, on_result, on_error, on_expand, probe=probe, extra=extra,
                                    wanted=lambda: not self.jobs[job_id].get('discard'),
                                    on_status=lambda _url, status: self.update(job_id, status=status))
        future.add_done_callback(on_done)

    def open_share(self, job_id, password=''):
        with self.lock:
            link = self.jobs[job_id]['link']
        try:
            # Magnet metadata has its own three-minute timeout in the provider.
            timeout = 200 if link['provider'] == 'torrent' else 90
            result = self.pan.call('openShare', link=link, pwd=password, timeout=timeout)
            if result['needPassword']:
                self.update(job_id, state='password', label=result['passwordLabel'] or '提取码',
                            error='提取码错误' if result['wrongPassword'] else '')
            else:
                with self.lock:
                    self.jobs[job_id].update(session=result['sessionId'], entries={'': result['entries'] or []})
                    note = result['downloadNote']
                    self.history.add_parse('pan', f"{link['provider']}:{link['id']}", result['title'],
                                           result['providerName'], '', link['url'], count=len(result['entries'] or []))
                    self.update(job_id, state='ready', title=result['title'], platform=result['providerName'],
                                revision=self.jobs[job_id]['view'].get('revision', 0) + 1, provider=link['provider'],
                                dirs=[], entries=result['entries'] or [], note=note, error='')
        except PanError as exc:
            self.update(job_id, state='error', error=str(exc))

    def share_password(self, body):
        password = body.get('password')
        if not isinstance(password, str) or not password.strip():
            raise InputError('请输入有效的提取码或解密密钥')
        with self.lock:
            job = self.get_job(body, 'share')
            if job['view']['state'] != 'password':
                raise InputError('这个分享目前无需输入提取码')
            job_id = job['view']['id']
            self.update(job_id, state='pending', error='')
            self.workers.submit(self.open_share, job_id, password.strip())
        return {}

    def share_dir(self, body):
        with self.lock:
            job = self.get_job(body, 'share', ready=True)
            dirs = job['view']['dirs']
            directory = body.get('directory')
            if body.get('local'):
                # Each browser keeps its own breadcrumb. Accept only directories
                # previously returned by this share, never arbitrary provider IDs.
                item = next((e for items in job['entries'].values() for e in items
                             if e['isDir'] and e['id'] == directory), None)
                if not item:
                    raise InputError('请选择当前分享中的文件夹')
                dirs = [item]
            elif directory is None:
                dirs = dirs[:-1]
            else:
                item = next((entry for entry in job['view']['entries']
                             if entry['isDir'] and entry['id'] == directory), None)
                if item is None:
                    raise InputError('请选择当前分享中的文件夹')
                dirs = [*dirs, item]
            target = dirs[-1]['id'] if dirs else ''
            session = job['session']
            cached = job['entries'].get(target)
        entries = cached if cached is not None else self.pan.call('listDir', sessionId=session, dirId=target)
        with self.lock:
            if self.jobs.get(job['view']['id']) is not job or session != job['session']:
                raise InputError('解析结果已过期，请重新解析')
            job['entries'][target] = entries or []
            if body.get('local'):
                return {'entries': entries or []}
            self.update(job['view']['id'], dirs=dirs, entries=entries or [])
        return {}

    def get_job(self, body, kind, ready=False):
        job_id = body.get('job')
        job = self.jobs.get(job_id) if isinstance(job_id, str) else None
        if job is None or job['view']['kind'] != kind or (ready and job['view']['state'] != 'ready'):
            raise InputError('解析结果当前不可用，请重新解析')
        return job

    def download_share(self, body):
        with self.lock:
            job = self.get_job(body, 'share', ready=True)
            entries, sizes, folders = selection(job['entries'], body.get('entries'))
            session = job['session']
            link, title = job['link'], job['view']['title']
        if body.get('check'):
            return self.pan.call('stageNote', sessionId=session, sizes=sizes, folders=folders)
        subfolder = job['view']['platform'] if self.settings.subfolder != 'none' else '网盘'
        folder = str(self.folder / subfolder)
        result = self.pan.call('addShareTasks', timeout=240, sessionId=session, entries=entries, saveDir=folder)
        added = result['added'] or []
        if added:
            self.history.add_batch(link['provider'], link['id'], title or entries[0]['name'], link['url'],
                                   folder, [task['id'] for task in added])
            self.accounts.cloud.track(added)
        return {'added': len(added), 'errors': result['errors'] or []}

    def auto_download(self, job_id, index, video):
        preset = self.settings.preset
        choices = [o for o in video.options if not o.pinned_codec]
        if not choices:
            return
        opt = choices[0]
        if preset in ('audio', 'mp3'):
            target = 'mp3' if preset == 'mp3' else 'flac'
            opt = next((o for o in choices if o.convert == target), None) or next(
                (o for o in choices if o.tag == '音频'), next((o for o in choices if o.kind == 'audio'), opt))
        elif preset.isdecimal():
            videos = [o for o in choices if o.kind == 'video']
            if videos:
                opt = next((o for o in videos if o.res and o.res <= int(preset)), videos[-1])
        request = {'job': job_id, 'video': index, 'quality': video.options.index(opt)}
        if opt.kind != 'video' or not self.core.has_danmaku(video.info):
            request['danmakuArea'] = 0
        self.download_video(request)

    def download_video(self, body):
        from app.config import DANMAKU_AREAS

        area = body.get('danmakuArea', self.settings.danmaku_area if self.settings.save_danmaku else 0)
        if type(area) is not int or area not in (0, *DANMAKU_AREAS):
            raise InputError('请选择有效的弹幕范围')
        burn = bool(area and body.get('burn', self.settings.burn_danmaku))
        device = body.get('device', 'local') if burn else 'local'
        encoder = body.get('encoder', 'auto') if burn else 'auto'
        codec = body.get('burnCodec', 'h264') if burn else 'h264'
        if burn and device in ('local', 'auto'):
            self.nodes.probe()
        with self.lock:
            job = self.get_job(body, 'video', ready=True)
            index, quality = body.get('video'), body.get('quality')
            if type(index) is not int or not 0 <= index < len(job['videos']):
                raise InputError('请选择一个视频')
            video = job['videos'][index]
            if type(quality) is not int or not 0 <= quality < len(video.options):
                raise InputError('请选择要下载的格式')
            option = video.options[quality]
            if 'format' in body and (option.format != body['format'] or option.pinned_codec != body.get('pinned', '')):
                raise InputError('视频源格式已变化，请重新选择')
            section = body.get('section')
            if section is not None:
                start, end = map(float, section)
                if not 0 <= start < end or (video.duration and end > video.duration):
                    raise InputError('请填写有效的片段时间')
                section = (start, end)
            precise = bool(body.get('precise') and section)
            if option.pinned_codec and precise:
                raise InputError('精确剪切需要重新编码。保留原编码请选择快速剪切')
            fps = body.get('fps', self.settings.danmaku_fps) if burn else 0
            if fps not in (0, 60, 120):
                raise InputError('请选择原帧率、60 帧或 120 帧')
            # Resolve a default once, before duplicate detection and task persistence.
            # Explicit cross-machine auto keeps its format-scoped ranking at dispatch.
            if burn and device != 'auto' and 'burnCodec' not in body and 'encoder' not in body:
                encoder = next((n['recommended'] for n in self.nodes.list()
                                if n['id'] == device and n['online']), None)
                if not encoder:
                    raise InputError('所选设备离线或没有试编通过的编码器，不会自动换机')
                codec = ENCODER_CODEC[encoder]
            if not isinstance(codec, str) or codec not in CODECS:
                raise InputError('请选择弹幕版输出格式：H.264、AV1 或 HEVC')
            if (not isinstance(device, str) or not isinstance(encoder, str)
                    or (encoder not in ('auto', 'hardware') and ENCODER_CODEC.get(encoder) != codec)
                    or (device not in ('auto', 'local') and device not in self.nodes.devices)):
                raise InputError('设备不可用或编码器与输出格式不匹配')
            keep = bool(body.get('keep', self.settings.keep_original) or option.pinned_codec)
            pick = tuple(sorted(set(body['pick']))) if body.get('pick') else None
            duplicate = next((task for task in self.manager.tasks if (task.status in self.store.UNFINISHED or task.burn_pending)
                              and (task.danmaku_area or 0) == area
                              and (not area or (task.burn_danmaku, task.danmaku_fps) == (burn, fps))
                              and task.burn_codec == codec
                              and task.section == section and task.precise == precise and task.pick == pick
                              and task.video.url == video.url and task.video.title == video.title
                              and task.option.format == option.format and task.option.tag == option.tag), None)
            if duplicate:
                if burn and (duplicate.burn_device, duplicate.burn_encoder) != (device, encoder):
                    raise InputError('同名弹幕版已选择其他设备或编码器，请先完成或移出原任务')
                if duplicate.burn_pending and duplicate.status not in self.store.UNFINISHED:
                    raise InputError('同名弹幕版已保留原片，请在队列中重试或移出原任务')
                if burn and keep and not duplicate.keep_original:
                    if duplicate.status not in (self.core.QUEUED, self.core.PAUSED):
                        raise InputError('同一弹幕版正在处理且未选择保留原片，请取消后重新添加')
                    duplicate.keep_original = True
                    self.store.save_async(list(self.manager.tasks))
                return {'task': f'video:{duplicate.id}', 'existing': duplicate.status}
            if burn:
                from .nodes import ranking
                # Do not fetch a large source for an explicitly unsupported route.
                # Dispatch rechecks the live capabilities when the inputs are ready.
                if not ranking(self.nodes.list(), device, encoder, 0, 0, codec):
                    raise InputError(f'所选设备尚未试编通过 {CODECS[codec]}，请刷新设备或更换输出格式')
            from copy import copy
            task = self.core.DownloadTask(copy(video), option, self.settings.download_dir, self.settings.save_cover)
            task.section, task.precise, task.pick = section, precise, pick
            task.save_subs = self.settings.save_subs
            task.overwrite = bool(body.get('overwrite'))
            task.burn_device, task.burn_encoder = device, encoder
            task.burn_codec = codec
            task.save_danmaku = area != 0
            task.danmaku_area = area or None
            task.burn_danmaku, task.danmaku_fps, task.keep_original = burn, fps, keep
            task.cloud = self.accounts.cloud.wanted() if hasattr(self, 'accounts') else False
            self.manager.add(task)
            return {'task': f'video:{task.id}'}

    def task_action(self, body):
        actions = {'pause', 'resume', 'cancel', 'remove'}
        action, identifier = body.get('action'), body.get('task')
        if not isinstance(action, str) or action not in actions or not isinstance(identifier, str):
            raise InputError('下载任务操作无效')
        kind, _, task_id = identifier.partition(':')
        if kind == 'batch' and action == 'resume':
            return self.retry_pan(batch=task_id)
        if kind == 'pan':
            if action in ('remove', 'cancel'):
                if action == 'remove' and (item := self.pan_record(task_id)):
                    self.history.retain_pan_details(item)
                self.pan.call('removeMany', ids=[task_id], deleteFile=False)
            else:
                self.pan.call(action, id=task_id)
        else:
            with self.lock:
                task = next((task for task in self.manager.tasks if str(task.id) == task_id), None)
                if kind != 'video' or task is None:
                    raise InputError('下载任务不存在')
                if action == 'resume' and getattr(task, 'registration_error', ''):
                    self.task_changed(task)
                    return {}
                if action == 'resume' and 'device' in body:
                    target = body['device']
                    if not task.burn_pending or task.active or not isinstance(target, str) or (
                            target != 'local' and target not in self.nodes.devices):
                        raise InputError('请为待重试的弹幕版选择有效设备')
                    from .nodes import ranking
                    if not ranking(self.nodes.list(), target, task.burn_encoder, 0, 0, task.burn_codec):
                        raise InputError('设备离线或不支持原编码器和输出格式，未切换设备')
                    task.burn_device = target
                if action == 'remove':
                    if not self.manager.remove(task):
                        raise InputError('任务仍在运行，请先取消')
                    self.originals.pop(task.id, None)
                    self.task_status.pop(task.id, None)
                    self.store.save_async(list(self.manager.tasks))
                else:
                    getattr(self.manager, action)(task)
        return {}

    def open_folder(self, _body):
        self.folder.mkdir(parents=True, exist_ok=True)
        if os.name == 'nt':
            os.startfile(self.folder)
        elif sys.platform == 'darwin':
            subprocess.run(['/usr/bin/open', str(self.folder)], check=True, timeout=5)
        else:
            if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
                raise InputError('服务器没有图形桌面，请直接使用页面显示的下载目录')
            try:
                subprocess.run(['xdg-open', str(self.folder)], check=True, timeout=5)
            except FileNotFoundError as exc:
                raise InputError('系统未安装 xdg-open，请直接使用页面显示的下载目录') from exc
        return {}

    def close(self):
        # HTTP handlers have already finished. A closed bridge also wakes pending share calls.
        try:
            self.pan.close()
        finally:
            for job in list(self.jobs.values()):
                if 'stop' in job:
                    job['stop'].set()
            self.workers.shutdown(cancel_futures=True)
            self.nodes.closed = True
            self.manager.shutdown()
            self.parser.pool.shutdown(cancel_futures=True)
            self.parser.slow.shutdown(cancel_futures=True)
            from app import webpage
            webpage.shutdown()
            self.store.save(list(self.manager.tasks))
            self.accounts.close()


class Handler(BaseHTTPRequestHandler):
    server_version = f'{APP_NAME}/{APP_VERSION}'
    timeout = 5  # Bound idle sockets while the server waits for request handlers to exit.
    post_routes = {
        '/api/nodes': 'node_action',
        '/api/accounts': 'account_action',
        '/api/thumbnail': 'thumbnail',
        '/api/preferences': 'preferences',
        '/api/updates': 'app_action',
        '/api/update-package': 'app_package',
        '/api/core': 'core_action',
        '/api/library': 'library',
        '/api/collection': 'collection',
        '/api/import': 'import_file',
        '/api/retry': 'retry_job',
        '/api/sniff': 'sniff',
        '/api/comments': 'export_comments',
        '/api/close': 'close_job',
        '/api/parse': 'submit',
        '/api/share-password': 'share_password',
        '/api/share-dir': 'share_dir',
        '/api/share-tree': 'share_tree',
        '/api/download-share': 'download_share',
        '/api/download-video': 'download_video',
        '/api/task-action': 'task_action',
        '/api/open-folder': 'open_folder',
    }

    def log_message(self, format, *args):
        pass

    def response_headers(self, status, content_type, length):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(length))
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')

    def respond(self, status, data, content_type='application/json; charset=utf-8'):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.response_headers(status, content_type, len(data))
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def authorized(self, mutation=False):
        origin = self.server.origin
        if self.headers.get_all('Host') != [origin.split('://')[1]]:
            return False
        if self.headers.get_all('Sec-Fetch-Site', []) not in ([], ['same-origin'], ['none']):
            # A bookmark portal may navigate to the public shell, never the API.
            if not (self.server.shared and not mutation and self.path == '/'
                    and self.headers.get_all('Sec-Fetch-Mode') == ['navigate']
                    and self.headers.get_all('Sec-Fetch-Dest') == ['document']):
                return False
        origins = self.headers.get_all('Origin', [])
        if not mutation:
            return origins in ([], [origin])
        return (origins == [origin] and self.headers.get_all('X-TideHaul') == ['1']
                and len(self.headers.get_all('Content-Type', [])) == 1
                and self.headers.get_content_type() == 'application/json'
                and len(self.headers.get_all('Content-Length', [])) == 1
                and 'Transfer-Encoding' not in self.headers)

    def send_artifact(self, preview=False):
        with ExitStack() as stack:
            try:
                downloads = self.server.downloads
                path = self.path.replace('/api/preview/', '/api/files/', 1) if preview else self.path
                record = downloads.artifact(path)
                if not record:
                    raise ValueError
                filename, mark = record
                content = files.preview_type(filename) if preview else 'application/octet-stream'
                if not content:
                    raise ValueError
                stream, size = stack.enter_context(files.open_file(downloads.folder, filename, mark))
            except (OSError, ValueError, PanError):
                self.respond(404, {'error': '成品不可用，请刷新下载列表'})
                return
            status, total = 200, size
            if preview and 'Range' in self.headers:
                try:
                    start, end = files.byte_range(self.headers['Range'], total)
                except ValueError:
                    self.response_headers(416, content, 0)
                    self.send_header('Content-Range', f'bytes */{total}')
                    self.end_headers()
                    return
                status, size = 206, end - start + 1
                stream.seek(start)
            self.response_headers(status, content, size)
            if preview:
                self.send_header('Accept-Ranges', 'bytes')
                if status == 206:
                    self.send_header('Content-Range', f'bytes {start}-{end}/{total}')
            self.send_header('Content-Disposition', 'inline' if preview else files.attachment(filename))
            self.send_header('Content-Security-Policy', "default-src 'none'; sandbox; frame-ancestors 'none'")
            self.end_headers()
            try:
                while size:
                    chunk = stream.read(min(size, 256 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    size -= len(chunk)
            except OSError:
                return  # Disconnected or file removed; don't append JSON to a partial file.

    def do_GET(self):
        if not self.authorized():
            self.respond(403, {'error': '仅接受同源 Web 界面的请求'})
        elif self.path == '/LICENSE':
            self.respond(200, (ROOT / 'LICENSE').read_bytes(), 'text/plain; charset=utf-8')
        elif self.path in CONTENT:
            filename, content_type = CONTENT[self.path]
            self.respond(200, (STATIC / filename).read_bytes(), content_type)
        elif self.path == '/api/overview':
            result = self.server.downloads.overview()
            result['shared'] = self.server.shared
            self.respond(200, result)
        elif self.path.startswith('/api/preview/'):
            self.send_artifact(preview=True)
        elif self.path.startswith('/api/files/'):
            self.send_artifact()
        elif self.path == '/health':
            self.respond(200, {'ok': True})
        else:
            self.respond(404, {'error': '页面不存在'})

    def node_rpc(self):
        from .node_wire import LIMIT
        try:
            lengths = self.headers.get_all('Content-Length', [])
            keys = self.headers.get_all('X-Node', [])
            if (not self.authorized() or 'Origin' in self.headers or 'Transfer-Encoding' in self.headers
                    or len(lengths) != 1 or len(keys) != 1 or not 32 < int(lengths[0]) <= LIMIT
                    or self.headers.get_all('Content-Type') != ['application/octet-stream']):
                raise ValueError()
            packet = self.rfile.read(int(lengths[0]))
            if len(packet) != int(lengths[0]):
                raise ValueError()
            result = self.server.downloads.nodes.packet(keys[0], packet)
        except (AttributeError, ValueError, TypeError, KeyError, IndexError, RecursionError, OSError):
            self.respond(403, {'error': '节点请求无效'})
            return
        self.respond(200, result, 'application/octet-stream')

    def do_POST(self):
        if self.path == '/node/v1':
            self.node_rpc()
            return
        if not self.authorized(mutation=True):
            self.respond(403, {'error': '仅接受同源 Web 界面的请求'})
            return
        route = self.post_routes.get(self.path)
        if self.server.shared and route == 'open_folder':
            self.respond(403, {'error': '共享模式不能打开主机目录'})
            return
        if route is None:
            self.respond(404, {'error': '操作不存在'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if length <= 0:
                raise InputError('请求为空')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise InputError('请求格式无效')
            if route == 'app_package':
                with tempfile.TemporaryFile() as stream:
                    asset = self.server.downloads.app_package(body, stream)
                    self.response_headers(200, 'application/octet-stream', asset['size'])
                    self.send_header('Content-Disposition', files.attachment(asset['name']))
                    self.end_headers()
                    try:
                        shutil.copyfileobj(stream, self.wfile)
                    except OSError:
                        pass  # Browser disconnected during transfer.
                return
            data = getattr(self.server.downloads, route)(body)
        except InputError as exc:
            self.respond(400, {'error': str(exc)})
        except (PanError, ValueError, RecursionError, KeyError, TypeError, IndexError) as exc:
            self.respond(400, {'error': str(exc)})
        except Exception as exc:
            log.error('Local operation failed (%s)', type(exc).__name__)
            self.respond(500, {'error': str(exc)})
        else:
            self.respond(200, data)


def watch_stdin(shutdown_event):
    # A supervisor can close its private pipe to request normal shutdown even
    # on Windows, where Popen.terminate() would skip all Python cleanup.
    try:
        while os.read(sys.stdin.fileno(), 4096):
            pass
    finally:
        shutdown_event.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', action='version', version=f'{APP_NAME} {APP_VERSION}')
    parser.add_argument('--public-origin', type=public_origin, metavar='ORIGIN',
                        help='enable a shared UI behind a trusted LAN reverse proxy; still bind loopback')
    parser.add_argument('--exit-on-stdin-eof', action='store_true',
                        help='shut down cleanly when a supervising process closes stdin')
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--data-dir', type=Path, default=default_data_dir())
    parser.add_argument('--download-dir', type=Path, default=Path.home() / 'Downloads' / 'TideHaul')
    engine = 'pan-engine.exe' if os.name == 'nt' else 'pan-engine'
    parser.add_argument('--pan-engine', type=Path, default=ROOT / 'build' / engine)
    parser.add_argument('--log-file', type=Path, help='append logs to this file instead of stderr')
    args = parser.parse_args()
    os.umask(0o077)
    data_dir = args.data_dir.expanduser().resolve()
    download_dir = args.download_dir.expanduser().resolve()
    if args.public_origin and (data_dir.is_relative_to(download_dir) or download_dir.is_relative_to(data_dir)):
        parser.error('共享模式需要分离的状态目录和下载目录')
    # Point only the application at this data, not APPDATA for the entire process.
    os.environ['TIDEHAUL_DATA_ROOT'] = str(data_dir / 'core')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
                        filename=args.log_file, encoding='utf-8')
    log.info('Web startup: preparing state')
    data_dir.mkdir(parents=True, exist_ok=True)
    download_dir.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        try:
            stack.enter_context(data_lock(data_dir / '.web.lock'))
        except (BlockingIOError, PermissionError) as exc:
            parser.exit(1, f'无法锁定 Web UI 数据（可能已被另一个实例使用）：{exc}\n')
        try:
            server = LoopbackServer(('127.0.0.1', args.port), Handler)
        except OSError as exc:
            parser.exit(1, f'无法监听本机端口 {args.port}：{exc}\n')
        with server:
            server.shared = bool(args.public_origin)
            server.origin = args.public_origin or f'http://127.0.0.1:{server.server_port}'
            if server.shared:
                log.warning('Shared queue enabled; restrict access at the reverse proxy')
            log.info('Web startup: loading downloads')
            server.downloads = Downloads(download_dir, args.pan_engine.expanduser().resolve())
            stack.callback(server.downloads.close)
            shutdown_event = threading.Event()
            for sig in (signal.SIGTERM, signal.SIGINT):
                signal.signal(sig, lambda *_: shutdown_event.set())
            if args.exit_on_stdin_eof:
                threading.Thread(target=watch_stdin, args=(shutdown_event,), daemon=True).start()
            stack.callback(server.downloads.start_update_checks(shutdown_event, args.exit_on_stdin_eof))
            server.timeout = 0.5
            log.info('Web UI listening on http://127.0.0.1:%s', server.server_port)
            while not shutdown_event.is_set():
                server.handle_request()


if __name__ == '__main__':
    main()
