"""Google Drive authorization and upload of completed Web downloads only."""

import json
import os
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from app import gdrive, secure_store
from . import files


class Cloud:
    def __init__(self, downloads):
        self.downloads = downloads
        self.settings = downloads.settings
        self.lock = threading.RLock()
        self.auth_thread = None
        self.remote = {}
        self.drive = gdrive.Drive(lambda: self.settings.proxy)
        self.drive.identity = lambda path: files.fingerprint(files.inspect_file(downloads.folder, path))
        self.drive.open_file = lambda path, mark: files.open_file(downloads.folder, path, mark)
        self.uploader = gdrive.Uploader(self.drive)
        self.index = os.path.join(gdrive.DIR, 'completed.bin')
        self.records = secure_store.read_json(self.index, {})
        self.flags = os.path.join(gdrive.DIR, 'batches.bin')
        self.batches = set(secure_store.read_json(self.flags, []))
        self.generation = os.path.join(gdrive.DIR, 'generation.bin')
        self.owner = secure_store.read_json(self.generation, None) or secrets.token_urlsafe()
        secure_store.write_json(self.generation, self.owner)

    def status(self):
        return {'configured': gdrive.available(), 'connected': self.drive.auth.logged_in,
                'email': self.drive.auth.email, 'automatic': self.settings.cloud_upload,
                'keep': self.settings.cloud_keep_local, 'root': self.drive.folder_link([gdrive.ROOT_NAME])}

    def close(self):
        if self.auth_thread:
            self.remote.get('cancel', lambda: None)()
            self.auth_thread.join()
        self.uploader.close()

    def authorize(self):
        if not gdrive.available():
            raise ValueError('请先导入桌面应用的 OAuth 客户端文件')
        if self.drive.auth.logged_in:
            raise ValueError('请先断开已连接的谷歌账号')
        ready = threading.Event()
        done = threading.Event()
        remote = self.remote = {'flow': secrets.token_urlsafe(), 'done': done, 'cancel': done.set}

        def opened(url):
            remote['url'] = url
            ready.set()

        def work():
            from .accounts import public_error
            try:
                self.drive.auth.login(open_browser=opened, remote=remote)
                user = self.drive.account().get('user') or {}
                self.drive.auth.set_email(user.get('emailAddress') or user.get('displayName') or '')
                self.uploader.wake()
            except Exception as exc:
                remote['error'] = public_error(exc)
            finally:
                ready.set()

        self.auth_thread = threading.Thread(target=work, daemon=True, name='drive-login')
        self.auth_thread.start()
        if not ready.wait(10) or 'url' not in remote:
            done.set()  # The login thread may still be creating its listener.
            raise ValueError(remote.get('error') or '无法启动谷歌授权')
        return {'url': remote['url'], 'flow': remote['flow']}

    def handle(self, action, body):
        from .accounts import public_error, text
        if action == 'cloudQueue':
            with self.uploader._lock:
                return {'jobs': [{**{k: j[k] for k in ('id', 'title', 'state', 'size', 'done')},
                                  'error': public_error(j['error']) if j['error'] else '',
                                  'link': gdrive.file_link(j['file_id']) if j['file_id'] else ''}
                                 for j in reversed(self.uploader.jobs.values())]}
        if action == 'cloudSettings':
            with self.downloads.lock:
                self.settings.cloud_upload = body.get('automatic') is True
                self.settings.cloud_keep_local = body.get('keep') is not False
                self.settings.save()
            return self.status()
        if action == 'cloudAccount':
            return self.drive.account()
        if action == 'cloudList':
            with self.lock:
                return {'items': [{'id': key, 'title': record['title'], 'count': len(record['files'])}
                                  for key, record in reversed(self.records.items())]}
        with self.lock:
            if action in ('cloudCallback', 'cloudPoll', 'cloudCancelLogin'):
                if not self.remote or body.get('flow') != self.remote['flow']:
                    raise ValueError('授权已结束')
                if action == 'cloudCallback':
                    url = text(body, 'callback', 16384)
                    if url.split('?')[0] != self.remote['redirect'] or not self.remote['receive'](urlsplit(url).query):
                        raise ValueError('回调地址不匹配或授权未完成')
                if action == 'cloudCancelLogin':
                    self.remote['cancel']()
                if self.remote.get('error'):
                    raise ValueError(self.remote['error'])
                return {'waiting': self.auth_thread.is_alive()}
            if self.auth_thread and self.auth_thread.is_alive():
                raise ValueError('正在等待谷歌授权，请先完成或取消')
            if action == 'cloudLogin':
                return self.authorize()
            if action in ('cloudImport', 'cloudLogout'):
                if self.uploader.pending():
                    raise ValueError('请先完成或取消正在上传的任务')
                if action == 'cloudImport':
                    error = gdrive.import_client_data(json.loads(text(body, 'client', 65536)))
                    if error:
                        raise ValueError(error)
                self.owner = secrets.token_urlsafe()
                secure_store.write_json(self.generation, self.owner)
                self.drive.auth.logout()
                self.drive.auth = gdrive.Auth(self.drive.session)
                # Never reuse another account's upload sessions, folder IDs or deduplication cache.
                with self.uploader._lock:
                    self.uploader.jobs.clear()
                    self.uploader.uploaded.clear()
                    self.uploader._persist()
                self.batches.clear()
                self.drive._folders.clear()
                for path in (gdrive.FOLDERS_PATH, gdrive.UPLOADED_PATH, self.flags):
                    secure_store.remove(path)
                return self.status()
            if action in ('cloudCancel', 'cloudRetry'):
                job_id = body.get('id')
                if type(job_id) is not int or job_id not in self.uploader.jobs:
                    raise ValueError('找不到上传任务')
                (self.uploader.retry if action == 'cloudRetry' else self.uploader.cancel)(job_id)
                return {}
            if action == 'cloudUpload':
                return {'added': self.upload(text(body, 'id'))}
        raise ValueError('未知的云盘操作')

    def wanted(self):
        return self.owner if self.drive.auth.logged_in and self.settings.cloud_upload else None

    def track(self, added):
        if not self.wanted():
            return
        with self.lock:
            for item in added:
                key = 'pan:' + item['id']
                if key in self.records:  # A small file can complete before addShareTasks returns.
                    self.upload(key)
                else:
                    self.batches.add(key)
            secure_store.write_json(self.flags, sorted(self.batches))

    def upload(self, key, items=None):
        if not self.drive.auth.logged_in:
            raise ValueError('请先连接谷歌账号')
        if key not in self.records:
            raise ValueError('没有可上传的成品')
        record = self.records[key]
        added = 0
        for path, mark, folder in (items if items is not None else record['files']):
            if self.drive.identity(path) != mark:
                raise ValueError('成品已变化，请重新下载')
            if self.uploader.add(path, folder, record['title'], key, self.settings.cloud_keep_local, identity=mark):
                added += 1
        return added

    def completed(self, key, filename, title, platform, automatic=False, outputs=()):
        """Record only engine completion events, never client-supplied paths."""
        if not filename and not outputs:
            return
        path = Path(filename) if filename else self.downloads.folder
        pan = key.startswith('pan:')
        # Output paths come from the completed task's manifest only. A folder
        # can contain unrelated, older files and files selected by another job.
        candidates = dict.fromkeys([path, *map(Path, filter(None, outputs))])
        items = []
        now = time.time()
        for candidate in candidates:
            try:
                mark = self.drive.identity(candidate)
            except (ValueError, OSError):
                continue
            relative = candidate.parent.relative_to(self.downloads.folder)
            folder = (gdrive.pan_folder(platform, now, '/'.join(relative.parts[1:])) if pan
                      else gdrive.video_folder(platform, now))
            if not pan and path.is_dir():
                folder.append(path.name)
            items.append((str(candidate), mark, folder))
        if not items:
            return
        with self.lock:
            # Adding more slides reuses the gallery history row. Retain earlier
            # verified outputs for manual upload, but auto-upload this batch only.
            combined = {}
            if not pan and path.is_dir():
                for entry in self.records.get(key, {}).get('files', ()):
                    try:
                        if self.drive.identity(entry[0]) == entry[1]:
                            combined[entry[0]] = entry
                    except (ValueError, OSError):
                        continue
            combined.update((item[0], item) for item in items)
            self.records[key] = {'title': title, 'files': list(combined.values())}
            secure_store.write_json(self.index, self.records)
            if key in self.batches:
                self.batches.remove(key)
                secure_store.write_json(self.flags, sorted(self.batches))
                automatic = self.owner
            if automatic == self.owner and self.drive.auth.logged_in:
                self.upload(key, items)
