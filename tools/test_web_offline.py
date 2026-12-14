"""Offline Web UI startup and HTTP boundary tests on Unix and Windows."""

import http.client
import http.server
import json
import os
import re
import select
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_state = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_state.cleanup)
os.environ['TIDEHAUL_DATA_ROOT'] = _state.name

from app import APP_VERSION, core, task_store
from web.server import Downloads


class DownloadTest(unittest.TestCase):
    def test_paused_video_is_reused(self):
        option = SimpleNamespace(format='mp4', tag='720p', size=1024)
        video = core.ParsedVideo('https://example.invalid/video.mp4', {}, 'Test video', 'Web', 1, '', [option])
        task = core.DownloadTask(video, option, 'unused')
        task.status = core.PAUSED
        downloads = Downloads.__new__(Downloads)
        downloads.lock = threading.RLock()
        downloads.core, downloads.store = core, task_store
        downloads.settings = SimpleNamespace(danmaku_area=75, download_dir='unused')
        downloads.manager = Mock(tasks=[task])
        downloads.jobs = {'1': {'view': {'kind': 'video', 'state': 'ready'}, 'videos': [video]}}
        body = {'job': '1', 'video': 0, 'quality': 0}
        self.assertEqual(downloads.download_video(body), {'task': f'video:{task.id}', 'existing': core.PAUSED})
        downloads.manager.add.assert_not_called()
        downloads.manager.tasks.clear()
        with self.assertRaises(ValueError):
            downloads.download_video(dict(body, danmakuArea=33))
        for area in (0, 10, 25, 50, 75, 100):
            downloads.download_video(dict(body, danmakuArea=area))
            added = downloads.manager.add.call_args.args[0]
            self.assertEqual(added.save_danmaku, area != 0)
            self.assertEqual(added.danmaku_area, area or None)

    def test_shutdown_waits_for_final_callback_and_leaves_queue_paused(self):
        started, saving, release, closed = (threading.Event() for _ in range(4))
        option = SimpleNamespace(format='mp4', tag='720p', size=1024)
        video = core.ParsedVideo('https://example.invalid/video.mp4', {}, 'Test video', 'Web', 1, '', [option])
        running = core.DownloadTask(video, option, 'unused')
        queued = core.DownloadTask(video, option, 'unused')

        def on_update(task):
            if task is running and task.status == core.PAUSED:
                saving.set()
                release.wait(5)

        manager = core.DownloadManager(lambda: SimpleNamespace(max_concurrent=1), on_update, Mock())

        def download(task):
            started.set()
            if manager._wait(task, 3):
                task.status = core.PAUSED

        def shutdown():
            manager.shutdown()
            closed.set()

        manager._download = Mock(side_effect=download)
        manager.add(running)
        self.assertTrue(started.wait(3))
        manager.add(queued)
        closer = threading.Thread(target=shutdown, daemon=True)
        closer.start()
        try:
            self.assertTrue(saving.wait(5))
            self.assertFalse(closed.is_set())
        finally:
            release.set()
            closer.join(5)
        self.assertTrue(closed.is_set())
        self.assertEqual(queued.status, core.PAUSED)
        manager._download.assert_called_once_with(running)


class ProbeSocket(socket.socket):
    """Apply one monotonic deadline to connect, send and every buffered HTTP read."""

    def __init__(self, deadline):
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.deadline = deadline

    def set_remaining_timeout(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        self.settimeout(remaining)

    def recv_into(self, *args, **kwargs):
        # HTTPResponse reads both headers and body through socket.makefile().
        # A fixed socket timeout would restart whenever a single byte arrives.
        self.set_remaining_timeout()
        return super().recv_into(*args, **kwargs)


def probe_health(port, deadline):
    with ProbeSocket(deadline) as sock:
        sock.set_remaining_timeout()
        sock.connect(('127.0.0.1', port))
        sock.set_remaining_timeout()
        sock.sendall(f'GET /health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n'.encode('ascii'))
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            if response.status != 200:
                return f'HTTP {response.status}'
            payload = json.loads(response.read(256))
            if isinstance(payload, dict) and payload.get('ok') is True:
                return 'ready'
            return 'invalid response'


def wait_for_web(process, log, timeout=60):
    start = time.monotonic()
    deadline = start + timeout
    probe = 'not attempted'
    while True:
        code = process.poll()
        text = log.read_text(encoding='utf-8', errors='replace')
        match = re.search(r'Web UI listening on http://127\.0\.0\.1:(\d+)', text)
        remaining = deadline - time.monotonic()
        if code is not None or remaining <= 0:
            # Allow-list markers only: stderr can contain paths, URLs and credentials.
            stages = re.findall(r'Web startup: (preparing state|loading downloads)', text)
            stage = 'health' if match else stages[-1] if stages else 'before startup markers'
            reason = 'early exit' if code is not None else 'timeout'
            raise AssertionError(
                f'Web startup {reason}: elapsed={time.monotonic() - start:.3f}s, '
                f'exit={code if code is not None else "running"}, stage={stage}, '
                f'health={probe}, log_lines={len(text.splitlines())}')
        if match:
            port = int(match[1])
            try:
                probe = probe_health(port, min(deadline, time.monotonic() + 1))
            except (OSError, http.client.HTTPException, ValueError) as exc:
                probe = type(exc).__name__
            if probe == 'ready' and process.poll() is None and time.monotonic() < deadline:
                return port
        time.sleep(max(0, min(.1, deadline - time.monotonic())))


class StartupTest(unittest.TestCase):
    def test_early_exit_redacts_output(self):
        with tempfile.TemporaryDirectory() as root:
            log = Path(root) / 'server.log'
            with log.open('wb') as output:
                child = subprocess.Popen([sys.executable, '-c',
                                          'print("Web startup: preparing state"); '
                                          'print("https://private.invalid/?token=secret"); raise SystemExit(23)'],
                                         stdout=output, stderr=subprocess.STDOUT)
            try:
                expected = r'early exit: elapsed=.*exit=23, stage=preparing state'
                with self.assertRaisesRegex(AssertionError, expected) as error:
                    wait_for_web(child, log)
                self.assertNotIn('secret', str(error.exception))
                self.assertNotIn('private', str(error.exception))
            finally:
                WebTest.stop(child)

    def test_timeout_without_output(self):
        with tempfile.TemporaryDirectory() as root:
            log = Path(root) / 'server.log'
            log.touch()
            with self.assertRaisesRegex(AssertionError, r'timeout: elapsed=.*exit=running, .*log_lines=0'):
                wait_for_web(Mock(poll=Mock(return_value=None)), log, timeout=.1)

    def test_health_deadline_and_connection_cleanup(self):
        for slow in ('body', 'headers', None):
            with self.subTest(slow=slow):
                self.check_probe(slow)

    def check_probe(self, slow):
        disconnected = threading.Event()
        completed = threading.Event()

        class Health(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"ok": true}  '
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                if slow == 'headers':
                    self.flush_headers()
                else:
                    self.end_headers()
                # Each byte arrives inside the socket idle timeout, but the
                # whole response takes longer than the startup budget.
                try:
                    if slow:
                        for byte in (b'X-Pad: abcdefghijklmno\r\n' if slow == 'headers' else body):
                            if select.select([self.connection], [], [], .08)[0]:
                                if not self.connection.recv(1):
                                    disconnected.set()
                                return
                            self.wfile.write(bytes([byte]))
                    if slow == 'headers':
                        self.end_headers()
                    if slow != 'body':
                        self.wfile.write(body)
                    completed.set()
                    self.connection.settimeout(2)
                    if not self.connection.recv(1):
                        disconnected.set()
                except ConnectionError:
                    disconnected.set()

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as root, socketserver.TCPServer(('127.0.0.1', 0), Health) as server:
            server.timeout = 3
            log = Path(root) / 'server.log'
            log.write_text(f'Web UI listening on http://127.0.0.1:{server.server_address[1]}')
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            process = Mock(poll=Mock(return_value=None))
            try:
                if slow:
                    start = time.monotonic()
                    with self.assertRaisesRegex(AssertionError, 'timeout: .*stage=health, health=TimeoutError'):
                        wait_for_web(process, log, timeout=.5)
                    elapsed = time.monotonic() - start
                    self.assertGreaterEqual(elapsed, .5)
                    self.assertLess(elapsed, .9)
                else:
                    self.assertEqual(wait_for_web(process, log, timeout=3), server.server_address[1])
            finally:
                worker.join(timeout=4)
            self.assertFalse(worker.is_alive())
            self.assertTrue(disconnected.is_set())
            self.assertEqual(completed.is_set(), not slow)

    def test_listener_without_healthy_response_is_not_ready(self):
        class Unhealthy(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(503)
                self.end_headers()

            def log_message(self, *args):
                pass

        with http.server.ThreadingHTTPServer(('127.0.0.1', 0), Unhealthy) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with tempfile.TemporaryDirectory() as root:
                    log = Path(root) / 'server.log'
                    log.write_text(f'Web UI listening on http://127.0.0.1:{server.server_port}')
                    with self.assertRaisesRegex(AssertionError, 'timeout: .*stage=health, health=HTTP 503'):
                        wait_for_web(Mock(poll=Mock(return_value=None)), log, timeout=.5)
            finally:
                server.shutdown()


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='tidehaul-web-test-')
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name).resolve()
        cls.data = cls.root / 'state'
        cls.downloads = cls.root / 'downloads'
        cls.env = {**os.environ, 'APPDATA': str(cls.root / 'desktop')}
        for key in ('DISPLAY', 'WAYLAND_DISPLAY'):
            cls.env.pop(key, None)
        legacy = cls.root / 'desktop' / 'VideoDownloader'
        legacy.mkdir(parents=True)
        (legacy / 'bilibili.txt').write_text('desktop login file sentinel', encoding='utf-8')
        log = cls.root / 'server.log'
        with log.open('wb') as output:
            running = subprocess.Popen(cls.command(cls.data, 0), cwd=ROOT, env=cls.env, stdout=output,
                                       stderr=subprocess.STDOUT)
        cls.addClassCleanup(cls.stop, running)
        cls.port = wait_for_web(running, log)
        cls.origin = f'http://127.0.0.1:{cls.port}'

    @staticmethod
    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    @classmethod
    def command(cls, data, port):
        return [sys.executable, '-X', 'utf8', '-m', 'web.server', '--port', str(port), '--data-dir',
                str(data), '--download-dir', str(cls.downloads), '--pan-engine', str(cls.root / 'absent')]

    def request(self, path, status=200, *, data=None, headers=None):
        body = json.dumps(data).encode() if data is not None else None
        request = urllib.request.Request(self.origin + path, data=body, headers=headers or {})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            response = opener.open(request, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            self.assertEqual(response.status, status)
            return response.read()

    def test_startup_and_static_assets(self):
        self.assertEqual(json.loads(self.request('/health')), {'ok': True})
        self.assertEqual(self.request('/LICENSE'), (ROOT / 'LICENSE').read_bytes())
        self.assertIn(b'TideHaul', self.request('/'))
        self.assertIn(b'/app.js', self.request('/'))
        self.assertTrue(self.request('/app.js'))
        self.assertTrue(self.request('/style.css'))
        overview = json.loads(self.request('/api/overview'))
        self.assertEqual(Path(overview['directory']), self.downloads)
        self.assertEqual(overview['version'], APP_VERSION)
        self.assertTrue(overview['panError'])
        self.assertTrue((self.data / 'core' / 'history.db').is_file())

    def test_loopback_download_and_history(self):
        payload = b'\x00\x00\x00\x18ftypmp42' + bytes(range(256)) * 64

        class Media(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'video/mp4')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Media)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f'http://127.0.0.1:{server.server_port}/fixture.mp4'
        headers = {'Origin': self.origin, 'X-TideHaul': '1', 'Content-Type': 'application/json'}

        def wait_for(key, identifier, states):
            for _ in range(300):
                result = json.loads(self.request('/api/overview'))
                for item in result[key]:
                    if item['id'] == identifier and item['state'] in states:
                        return item
                time.sleep(.1)
            self.fail(f'{key} did not reach {states}')

        parsed = self.request('/api/parse', data={'text': url}, headers=headers)
        job = wait_for('jobs', json.loads(parsed)['ids'][0], {'ready', 'error'})
        self.assertEqual(job['state'], 'ready', job)
        body = {'job': job['id'], 'video': 0, 'quality': 0}
        added = self.request('/api/download-video', data=body, headers=headers)
        task = wait_for('tasks', json.loads(added)['task'], {'done', 'failed'})
        self.assertEqual(task['state'], 'done', task)
        self.assertEqual((self.downloads / task['file']).read_bytes(), payload)
        for _ in range(50):
            if json.loads(self.request('/api/overview'))['history']:
                return
            time.sleep(.1)
        self.fail('missing download history')

    def test_distinct_ports_cannot_share_data(self):
        result = subprocess.run(self.command(self.data, 0), cwd=ROOT, env=self.env,
                                capture_output=True, encoding='utf-8', timeout=8)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('无法锁定 Web UI 数据', result.stderr)

    def test_distinct_data_cannot_replace_listener(self):
        result = subprocess.run(self.command(self.root / 'other-state', self.port), cwd=ROOT, env=self.env,
                                capture_output=True, encoding='utf-8', timeout=8)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('无法监听本机端口', result.stderr)
        self.request('/health')

    def test_browser_request_checks(self):
        self.request('/health', 403, headers={'Host': 'other.invalid'})
        self.request('/api/overview', 403, headers={'Sec-Fetch-Site': 'cross-site'})
        headers = {'Origin': self.origin, 'X-TideHaul': '1', 'Content-Type': 'application/json'}
        self.request('/api/parse', 403, data={'text': 'not a link'})
        self.request('/api/parse', 403, data={'text': 'not a link'}, headers={**headers, 'Origin': 'https://other.invalid'})
        self.request('/api/parse', 400, data={'text': 'not a link'}, headers=headers)

    def test_mixed_links_keep_video_without_pan_engine(self):
        headers = {'Origin': self.origin, 'X-TideHaul': '1', 'Content-Type': 'application/json'}
        share = 'pan.baidu.com/s/1Example'
        magnet = 'magnet:?xt=urn:btih:' + 'a' * 40 + '&tr=https://tracker.example.invalid/announce'
        video = self.origin + '/example.mp4'
        response = self.request('/api/parse', data={'text': f'{share}，{magnet}，{video}'}, headers=headers)
        ids = set(json.loads(response)['ids'])
        jobs = [job for job in json.loads(self.request('/api/overview'))['jobs'] if job['id'] in ids]
        self.assertEqual({job['url'] for job in jobs if job['kind'] == 'video'}, {video})
        self.assertEqual({job['url'] for job in jobs if job['kind'] == 'share' and job['state'] == 'error'},
                         {share, magnet})

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux XDG paths')
    def test_linux_state_directory(self):
        env = {**self.env, 'HOME': str(self.root / 'fake-home')}
        for state, base in ((str(self.root / 'xdg-state'), self.root / 'xdg-state'),
                            ('relative-state', self.root / 'fake-home' / '.local' / 'state'),
                            ('', self.root / 'fake-home' / '.local' / 'state')):
            with self.subTest(state=state):
                result = subprocess.run(
                    [sys.executable, '-c', 'from web.server import default_data_dir; print(default_data_dir())'],
                    cwd=ROOT, env={**env, 'XDG_STATE_HOME': state},
                    capture_output=True, text=True, timeout=8, check=True,
                )
                self.assertEqual(Path(result.stdout.strip()), base / 'tidehaul')

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux headless behavior')
    def test_linux_headless_open_folder(self):
        headers = {'Origin': self.origin, 'X-TideHaul': '1', 'Content-Type': 'application/json'}
        response = self.request('/api/open-folder', 400, data={}, headers=headers)
        self.assertIn('没有图形桌面', json.loads(response)['error'])
        self.request('/health')

    def test_bilibili_uses_isolated_data(self):
        isolated = self.data / 'core'
        result = subprocess.run(
            [sys.executable, '-X', 'utf8', '-c',
             'from app import bilibili; assert not bilibili.load_cookies(); print(bilibili.DATA_DIR)'],
            cwd=ROOT, env={**self.env, 'TIDEHAUL_DATA_ROOT': str(isolated)},
            capture_output=True, encoding='utf-8', timeout=8, check=True,
        )
        self.assertEqual(Path(result.stdout.strip()), isolated)
        self.assertEqual((Path(self.env['APPDATA']) / 'VideoDownloader' / 'bilibili.txt').read_text(encoding='utf-8'),
                         'desktop login file sentinel')


if __name__ == '__main__':
    unittest.main()
