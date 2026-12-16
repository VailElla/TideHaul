"""Loopback Web UI for the upstream video and PanDL download cores."""

import argparse
import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path

from app import APP_NAME, APP_VERSION
from . import files
from .access import public_origin
from .pan import PanEngine, PanError


ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).with_name('static')
BARE_PAN_HOSTS = r'(?:pan|yun)\.baidu\.com|pan\.quark\.cn|mega\.(?:nz|co\.nz|io)'
LINK_TEXT = re.compile(
    rf'''(?:https?://|magnet:\?|\b(?:{BARE_PAN_HOSTS})/)[^\s"'<>，。；！？、（）【】《》「」]+''', re.I)
PAN_LINK = re.compile(
    rf'magnet:\?|(?:https?://)?(?:{BARE_PAN_HOSTS})/|https?://(?:[\w-]+\.)*'
    r'(?:123pan\.(?:com|cn)|123(?:684|865|912|592)\.com)/|https?://[^?#]+\.torrent(?:[?#]|$)', re.I)
CONTENT = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/accounts.js': ('accounts.js', 'text/javascript; charset=utf-8'),
    '/accounts.css': ('accounts.css', 'text/css; charset=utf-8'),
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


class Downloads:
    def __init__(self, download_dir, pan_binary):
        from app import core, task_store
        from app.config import DATA, Settings, ffmpeg_dir
        from app.history import History

        from .accounts import Accounts
        from .vault import configure

        key = configure(DATA)
        self.core = core
        self.store = task_store
        self.settings = Settings.load()
        self.settings.download_dir = str(download_dir)
        self.folder = download_dir
        self.ffmpeg = bool(ffmpeg_dir())
        self.history = History()
        self.pan = PanEngine(pan_binary, Path(DATA) / 'pan', self.folder / '网盘', APP_VERSION,
                             on_completed=self.pan_completed, key=key)
        self.pan_error = ''
        try:
            self.pan_version = self.pan.call('ping', timeout=4)
        except PanError as exc:
            self.pan_version = ''
            self.pan_error = str(exc)
        self.lock = threading.RLock()
        self.sequence = count(1)
        self.jobs = {}
        self.task_status = {}
        self.records = {}
        self.workers = ThreadPoolExecutor(max_workers=3, thread_name_prefix='share')
        self.parser = core.Parser(lambda: self.settings, self.core_log, workers=3)
        self.manager = core.DownloadManager(lambda: self.settings, self.task_changed, self.core_log)
        self.accounts = Accounts(self)
        for task in task_store.load():
            self.manager.restore(task)

    def account_action(self, body):
        return self.accounts.handle(body)

    @staticmethod
    def core_log(level, message):
        # The upstream diagnostic strings can contain temporary source URLs.
        if level == 'error':
            log.error('Video core reported a download error')

    def task_changed(self, task):
        with self.lock:
            if self.task_status.get(task.id) == task.status:
                return
            self.task_status[task.id] = task.status
            if task.status in (self.core.DONE, self.core.EXISTS) and task.filepath:
                mark = files.identity(self.folder, task.filepath, task.total)
                self.records[task.id] = self.history.add(task, artifact=mark, existing=task.status == self.core.EXISTS)
                if task.status == self.core.DONE:
                    try:
                        self.accounts.cloud.completed(f'video:{self.records[task.id]}', task.burned_path or task.filepath,
                                                      task.video.title, task.video.platform, getattr(task, 'cloud', False))
                    except (ValueError, OSError):
                        log.error('Cannot register completed video for backup')
            self.store.save_async(list(self.manager.tasks))

    def overview(self):
        with self.lock:
            jobs = [job['view'] for job in reversed(self.jobs.values())]
            history = self.history.recent(limit=100)
            links = {}
            for row in history:
                mark = row.pop('artifact')
                if mark and mark == files.identity(self.folder, row['filepath'], row['size']):
                    links[row['id']] = row['download'] = f"/api/files/video/{row['id']}"
            tasks = []
            for task in reversed(self.manager.tasks):
                view = self.video_task(task)
                row_id = self.records.get(task.id)
                if task.status in (self.core.DONE, self.core.EXISTS) and row_id in links:
                    view['download'] = links[row_id]
                tasks.append(view)
        if self.pan_version:
            try:
                pan_tasks = self.pan.call('listTasks', timeout=2) or []
                for item in pan_tasks:
                    view = self.pan_task(item)
                    tasks.append(view)
                    if item['status'] == 'completed':
                        row = {'id': view['id'], 'title': item['name'], 'platform': item['provider'],
                               'quality': '网盘 / 种子', 'size': item['size'], 'ts': item['finishedAt'] / 1000}
                        if self.pan_identity(item):
                            view['download'] = row['download'] = f"/api/files/pan/{item['id']}"
                        history.append(row)
            except PanError as exc:
                self.pan_error = str(exc)
            else:
                self.pan_error = ''
        history.sort(key=lambda item: item['ts'], reverse=True)
        return {'version': APP_VERSION, 'jobs': jobs, 'tasks': tasks, 'history': history[:100], 'directory': str(self.folder),
                'ffmpeg': self.ffmpeg, 'pan': self.pan_version, 'panError': self.pan_error}

    def pan_completed(self, item):
        # Only the engine's completion event can register a new file. Never
        # backfill from listTasks: paths in old snapshots may have been reused.
        mark = files.identity(self.folder, item['filePath'], item['size'])
        if mark:
            self.history.record_pan_artifact(item['id'], item['filePath'], mark)

        if hasattr(self, 'accounts'):
            self.accounts.cloud.completed('pan:' + item['id'], item['filePath'], item['name'], item['provider'])

    def pan_identity(self, item):
        if item['status'] == 'completed':
            mark = self.history.pan_artifact(item['id'], item['filePath'])
            if mark and mark == files.identity(self.folder, item['filePath'], item['size']):
                return mark
        return None

    def artifact(self, path):
        video = re.fullmatch(r'/api/files/video/([1-9][0-9]{0,17})', path)
        if video:
            return self.history.artifact(video[1])
        pan = re.fullmatch(r'/api/files/pan/([a-zA-Z0-9_-]{1,64})', path)
        if pan and self.pan_version:
            for item in self.pan.call('listTasks', timeout=2) or []:
                if item['id'] == pan[1] and (mark := self.pan_identity(item)):
                    return item['filePath'], mark
        return None

    @staticmethod
    def video_task(task):
        return {'id': f'video:{task.id}', 'title': task.video.title, 'detail': task.option.label,
                'platform': task.video.platform, 'state': task.status, 'stage': task.stage,
                'downloaded': task.downloaded, 'size': task.total, 'speed': task.speed,
                'progress': task.progress, 'error': task.error, 'file': Path(task.filepath).name}

    @staticmethod
    def pan_task(task):
        return {'id': 'pan:' + task['id'], 'title': task['name'], 'detail': '网盘 / 种子',
                'platform': task['provider'], 'state': task['status'], 'stage': task['phase'],
                'downloaded': task['downloaded'], 'size': task['size'], 'speed': task['speed'],
                'error': task['error'], 'file': Path(task['filePath']).name}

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
                text = '\n'.join(entries[i]['url'] for i in picked)
        if not isinstance(text, str) or not text.strip():
            raise InputError('请粘贴要解析的链接')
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
                urls = detected['direct']
        if not (urls or shares or unknown):
            raise InputError('没有找到可识别的链接')
        with self.lock:
            ids = []
            for url in urls:
                job_id = self.new_job('video', url)
                ids.append(job_id)
                self.submit_video(job_id, url)
            for link in shares:
                job_id = self.new_job('share', link['url'], link=link)
                ids.append(job_id)
                self.workers.submit(self.open_share, job_id)
            for url in unknown:
                job_id = self.new_job('share', url)
                ids.append(job_id)
                self.update(job_id, state='error', error=share_error)
            return {'ids': ids}

    def new_job(self, kind, url, **data):
        job_id = str(next(self.sequence))
        self.jobs[job_id] = {'view': {'id': job_id, 'kind': kind, 'url': url, 'state': 'pending'},
                             'videos': [], **data}
        return job_id

    def update(self, job_id, **fields):
        with self.lock:
            job = self.jobs[job_id]
            job['view'] = dict(job['view'], **fields)

    def submit_video(self, job_id, source):
        def on_result(_url, video):
            with self.lock:
                job = self.jobs[job_id]
                videos = job['videos']
                videos.append(video)
                result = {'title': video.title, 'platform': video.platform, 'duration': video.duration,
                          'uploader': video.uploader, 'locked': video.locked,
                          'danmaku': self.core.has_danmaku(video.info) and self.settings.save_danmaku,
                          'options': [{'label': opt.label, 'size': opt.size} for opt in video.options]}
                self.update(job_id, videos=[*job['view'].get('videos', []), result])

        def on_expand(_url, collection):
            entries = [{'url': item['url'], 'title': item.get('title') or item['url']}
                       for item in collection.get('entries') or []]
            self.update(job_id, playlist={'title': collection.get('title') or '播放列表', 'entries': entries})

        def on_error(_url, message, _raw):
            self.update(job_id, error=message)

        def on_done(future):
            if future.cancelled():
                return
            with self.lock:
                result = self.jobs[job_id]['view']
                if future.exception():
                    log.error('Unexpected error outside video parser callbacks')
                    self.update(job_id, state='error', error=str(future.exception()))
                elif result.get('videos') or result.get('playlist'):
                    self.update(job_id, state='ready')
                else:
                    self.update(job_id, state='error', error=result.get('error') or '没有找到可下载的格式')

        future = self.parser.submit(source, on_result, on_error, on_expand, probe=False,
                                    on_status=lambda _url, status: self.update(job_id, status=status))
        future.add_done_callback(on_done)

    def open_share(self, job_id, password=''):
        with self.lock:
            link = self.jobs[job_id]['link']
        try:
            result = self.pan.call('openShare', link=link, pwd=password)
            if result['needPassword']:
                self.update(job_id, state='password', label=result['passwordLabel'] or '提取码',
                            error='提取码错误' if result['wrongPassword'] else '')
            else:
                with self.lock:
                    self.jobs[job_id].update(session=result['sessionId'], entries={'': result['entries'] or []})
                    note = result['downloadNote']
                    self.update(job_id, state='ready', title=result['title'], platform=result['providerName'],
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
            if directory is None:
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
            if self.jobs.get(job['view']['id']) is not job:
                raise InputError('解析结果已过期，请重新解析')
            job['entries'][target] = entries or []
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
            picked = body.get('entries')
            if not isinstance(picked, list) or not picked or not all(isinstance(i, str) for i in picked):
                raise InputError('请先勾选文件或文件夹')
            ids = set(picked)
            entries = [entry for entry in job['view']['entries'] if entry['id'] in ids]
            if len(entries) != len(ids):
                raise InputError('文件列表已经变化，请重新勾选')
            session = job['session']
        result = self.pan.call('addShareTasks', timeout=90, sessionId=session, entries=entries,
                               saveDir=str(self.folder / '网盘'))
        self.accounts.cloud.track(result['added'] or [])
        return {'added': len(result['added']), 'errors': result['errors']}

    def download_video(self, body):
        from app.config import DANMAKU_AREAS

        area = body.get('danmakuArea', self.settings.danmaku_area)
        if type(area) is not int or area not in (0, *DANMAKU_AREAS):
            raise InputError('请选择有效的弹幕范围')
        with self.lock:
            job = self.get_job(body, 'video', ready=True)
            index, quality = body.get('video'), body.get('quality')
            if type(index) is not int or not 0 <= index < len(job['videos']):
                raise InputError('请选择一个视频')
            video = job['videos'][index]
            if type(quality) is not int or not 0 <= quality < len(video.options):
                raise InputError('请选择要下载的格式')
            option = video.options[quality]
            duplicate = next((task for task in self.manager.tasks if task.status in self.store.UNFINISHED
                              and task.video.url == video.url and task.video.title == video.title
                              and task.option.format == option.format and task.option.tag == option.tag), None)
            if duplicate:
                return {'task': f'video:{duplicate.id}', 'existing': duplicate.status}
            task = self.core.DownloadTask(video, option, self.settings.download_dir)
            task.save_danmaku = area != 0
            task.danmaku_area = area or None
            task.cloud = self.accounts.cloud.wanted() if hasattr(self, 'accounts') else False
            self.manager.add(task)
            return {'task': f'video:{task.id}'}

    def task_action(self, body):
        actions = {'pause', 'resume', 'cancel'}
        action, identifier = body.get('action'), body.get('task')
        if not isinstance(action, str) or action not in actions or not isinstance(identifier, str):
            raise InputError('下载任务操作无效')
        kind, _, task_id = identifier.partition(':')
        if kind == 'pan':
            if action == 'cancel':
                self.pan.call('removeMany', ids=[task_id], deleteFile=False)
            else:
                self.pan.call(action, id=task_id)
        else:
            task = next((task for task in self.manager.tasks if str(task.id) == task_id), None)
            if kind != 'video' or task is None:
                raise InputError('下载任务不存在')
            with self.lock:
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
            self.workers.shutdown(cancel_futures=True)
            self.manager.shutdown()
            self.parser.pool.shutdown(cancel_futures=True)
            self.store.save(list(self.manager.tasks))
            self.accounts.close()


class Handler(BaseHTTPRequestHandler):
    server_version = f'{APP_NAME}/{APP_VERSION}'
    timeout = 5  # Bound idle sockets while the server waits for request handlers to exit.
    post_routes = {
        '/api/accounts': 'account_action',
        '/api/parse': 'submit',
        '/api/share-password': 'share_password',
        '/api/share-dir': 'share_dir',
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

    def send_artifact(self):
        with ExitStack() as stack:
            try:
                downloads = self.server.downloads
                record = downloads.artifact(self.path)
                if not record:
                    raise ValueError
                filename, mark = record
                stream, size = stack.enter_context(files.open_file(downloads.folder, filename, mark))
            except (OSError, ValueError, PanError):
                self.respond(404, {'error': '成品不可用，请刷新下载列表'})
                return
            self.response_headers(200, 'application/octet-stream', size)
            self.send_header('Content-Disposition', files.attachment(filename))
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
        elif self.path.startswith('/api/files/'):
            self.send_artifact()
        elif self.path == '/health':
            self.respond(200, {'ok': True})
        else:
            self.respond(404, {'error': '页面不存在'})

    def do_POST(self):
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
            data = getattr(self.server.downloads, route)(body)
        except InputError as exc:
            self.respond(400, {'error': str(exc)})
        except (PanError, ValueError, RecursionError) as exc:
            self.respond(400, {'error': str(exc)})
        except (OSError, subprocess.SubprocessError) as exc:
            log.exception('Local operation failed')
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
            server.timeout = 0.5
            log.info('Web UI listening on http://127.0.0.1:%s', server.server_port)
            while not shutdown_event.is_set():
                server.handle_request()


if __name__ == '__main__':
    main()
