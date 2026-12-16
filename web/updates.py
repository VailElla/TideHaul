"""Same-origin update controls. Configuration is instance-local; do not import config before main()."""
import json
import os
import sys
import threading
import time
from pathlib import Path

from app import APP_VERSION, app_update


class Updates:
    release = None
    core_latest = None
    app_checked = core_checked = None
    supervised = False

    def start_update_checks(self, stop, supervised):
        """A single scheduler per service; no browser tab is required or owns its lifetime."""
        self.supervised = supervised

        def scheduler():
            if stop.wait(5):
                return
            with self.update_lock:
                self._automatic(app_only=True)
            if stop.wait(3):
                return
            while not stop.is_set():
                with self.update_lock:
                    if not stop.is_set():
                        self._automatic()
                stop.wait(180)

        worker = threading.Thread(target=scheduler, name='update-checks', daemon=True)
        worker.start()

        def close():
            stop.set()
            worker.join()  # Finish any staging before releasing the instance lock.

        return close

    def _automatic(self, app_only=False):
        from app import core_update as core
        now = time.monotonic()
        settings = self.settings
        if settings.check_app_update and (self.app_checked is None or now - self.app_checked >= 12 * 3600):
            self.app_checked = now
            try:
                rel = app_update.check(settings.proxy)
                self.release = rel if rel['version'] != settings.skip_app_version else None
            except Exception:
                pass  # Don't disturb the user or block the independent core check.
        if (not app_only and settings.check_core_update and not core.startup_message
                and not core.pending_version() and not os.path.exists(core.RESET_MARK)
                and (self.core_checked is None or now - self.core_checked >= 20 * 3600)):
            self.core_checked = now
            try:
                self._core_action({'action': 'update' if settings.auto_core_update else 'check'})
            except Exception:
                pass  # The manual action reports errors, automatic checks are silent.

    def update_status(self):
        from app import core_update as core
        settings = self.settings
        current = core.current_version(block=False)
        return {'portable': bool(getattr(sys, 'frozen', False)), 'supervised': self.supervised,
                'version': APP_VERSION, 'release': self.release, 'current': current,
                'available': core._norm(self.core_latest) > core._norm(current),
                'latest': self.core_latest, 'pending': core.pending_version(), 'active': core.override_active(),
                'reset': os.path.exists(core.RESET_MARK), 'startup': core.startup_message,
                'channel': settings.core_channel, 'checkApp': settings.check_app_update,
                'checkCore': settings.check_core_update, 'autoCore': settings.auto_core_update}

    def app_action(self, body):
        from app import core_update as core
        cmd = body.get('action')
        if cmd == 'status':
            return self.update_status()
        with self.update_lock:
            settings = self.settings
            if cmd == 'settings':
                if (body.get('channel') not in core.CHANNELS or
                        not all(type(body.get(k)) is bool for k in ('checkApp', 'checkCore', 'autoCore'))):
                    raise ValueError('更新设置无效')
                with self.lock:
                    if settings.core_channel != body['channel']:
                        if core.pending_version():
                            raise ValueError('请先取消待生效的内核或重启服务，再切换通道')
                        self.core_latest = None
                    settings.core_channel = body['channel']
                    self.app_checked = self.core_checked = None
                    settings.check_app_update = body['checkApp']
                    settings.check_core_update = body['checkCore']
                    settings.auto_core_update = body['autoCore']
                    settings.save()
            elif cmd == 'check':
                self.release = app_update.check(settings.proxy)
            elif cmd == 'skip':
                if not self.release or not self.release['newer'] or body.get('version') != self.release['version']:
                    raise ValueError('请先检查更新')
                with self.lock:
                    settings.skip_app_version = self.release['version']
                    settings.save()
                self.release = None
            elif cmd == 'automatic':
                self._automatic()
            else:
                raise ValueError('更新操作无效')
            return self.update_status()

    def app_package(self, body, stream):
        with self.update_lock:
            if not self.release:
                raise ValueError('请先检查更新')
            return app_update.download(self.release, body.get('name'), stream, self.settings.proxy)

    def core_action(self, body):
        with self.update_lock:
            message = self._core_action(body)
            return dict(self.update_status(), message=message)

    def _core_action(self, body):
        from app import core_update as core
        channel = self.settings.core_channel
        cmd = body.get('action')
        if cmd == 'reset':
            core.reset_frozen()
            self.retry_path.unlink(missing_ok=True)
            return '重启服务后恢复内置版本' if core.override_active() else '已取消待生效的更新'
        if cmd == 'check':
            self.core_latest = core.latest_version(channel=channel)[0]
            return '最新解析内核：' + self.core_latest
        if cmd != 'update':
            raise ValueError('内核更新操作无效')
        if os.path.exists(core.RESET_MARK):
            raise ValueError('已安排恢复内置版本，请先重启服务')
        url = ''
        if 'retry' in body:
            view = self.jobs[body['retry']]['view']
            if not view.get('outdated') or view['state'] != 'error':
                raise ValueError('请选择解析内核可能过期的失败任务')
            url = view['url']
        old, new, restart = core.update_frozen(channel=channel)
        self.core_latest = new
        if not restart:
            return '当前内核不低于此通道最新版本'
        if url:
            self.retry_path.write_text(json.dumps({'version': core.pending_version(), 'url': url}), encoding='utf-8')
        return f'{old} → {new}，重启服务后生效' + ('并重新解析' if url else '')

    @property
    def retry_path(self):
        from app.config import DATA
        return Path(DATA) / 'core-retry.json'

    def resume_core_retry(self):
        from app import core_update as core
        if not self.retry_path.is_file():
            return
        try:
            retry = json.loads(self.retry_path.read_text(encoding='utf-8'))
            self.retry_path.unlink()
            if core.override_active() and retry['version'] == core.current_version():
                self.submit({'text': retry['url']})
        except Exception:
            core.startup_message += ' 自动重试失败，请重新提交链接。'
