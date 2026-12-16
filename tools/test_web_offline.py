"""Offline Web UI startup and HTTP boundary tests on Unix and Windows."""

import argparse
import http.client
import http.server
import io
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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_state = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_state.cleanup)
os.environ['TIDEHAUL_DATA_ROOT'] = _state.name
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost,::1"

from app import APP_VERSION, core, task_store
from app.history import History
from web import files
from web.access import public_origin
from web.pan import PanEngine, PanError
from web.server import Downloads


class DownloadTest(unittest.TestCase):
    def test_done_and_links_are_published_together(self):
        from app.config import Settings
        with tempfile.TemporaryDirectory() as folder:
            d = Downloads.__new__(Downloads)
            d.lock, d.folder, d.core = threading.RLock(), Path(folder), core
            d.history, d.settings = History(':memory:'), Settings()
            self.addCleanup(d.history.conn.close)
            d.pan_version, d.pan_error, d.ffmpeg = '', '', False
            d.jobs, d.records, d.originals, d.task_status = {}, {}, {}, {}
            d.accounts, d.store = Mock(), Mock()
            opt = core.QualityOption('Video', '720p', 'mp4', 'video')
            task = core.DownloadTask(core.ParsedVideo('https://example.invalid/movie', {}, 'movie', 'Web', 5, '', [opt]), opt, folder)
            d.manager = Mock(tasks=[task])
            task.filepath = str(d.folder / 'movie.mp4')
            Path(task.filepath).write_bytes(b'owned video')
            task.status = core.RUNNING
            d.task_changed(task)
            core.DownloadManager._finish(task)
            self.assertEqual(d.overview()['tasks'][0]['state'], core.MERGING)
            d.task_changed(task)
            snapshot = d.overview()
            self.assertEqual(snapshot['tasks'][0]['state'], core.DONE)
            for key in ['tasks', 'history']:
                record = d.artifact(snapshot[key][0]['download'])
                self.assertEqual(Path(record[0]).read_bytes(), b'owned video')

    def test_paused_video_is_reused(self):
        from app.config import Settings
        option = core.QualityOption('720p', '720p', 'mp4', 'video', size=1024)
        video = core.ParsedVideo('https://example.invalid/video.mp4', {}, 'Test video', 'Web', 1, '', [option])
        task = core.DownloadTask(video, option, 'unused')
        task.status = core.PAUSED
        downloads = Downloads.__new__(Downloads)
        downloads.lock = threading.RLock()
        downloads.core, downloads.store = core, task_store
        downloads.settings = Settings(danmaku_area=75, save_danmaku=False, save_cover=False,
                                             save_subs=True, download_dir='unused')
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
        option = core.QualityOption('720p', '720p', 'mp4', 'video', size=1024)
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


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / 'downloads'
        self.folder.mkdir()
        self.file = self.folder / '成品 #1.html'
        self.file.write_bytes(b'original')

    def test_renamed_completion_matches_open_handle(self):
        # A finished download is renamed after being written, so creation and
        # metadata change time need not coincide on Windows.
        partial = self.folder / 'media.part'
        partial.write_bytes(b'media')
        os.utime(partial, (1_600_000_000, 1_600_000_000))
        final = partial.rename(self.folder / 'media.mp4')
        mark = files.identity(self.folder, final, 5)
        self.assertTrue(mark)
        with files.open_file(self.folder, final, mark) as (stream, size):
            self.assertEqual(stream.read(size), b'media')

    def test_reject_unfinished_or_replaced_files(self):
        mark = files.identity(self.folder, self.file, 8)
        self.assertTrue(mark)
        with files.open_file(self.folder, self.file, mark) as (stream, size):
            self.assertEqual(stream.read(size), b'original')
        for suffix in ('.part', '.pandl', '.tmp', '.ytdl'):
            path = self.file.with_suffix(suffix)
            path.write_bytes(b'original')
            self.assertIsNone(files.identity(self.folder, path, 8))
        outside = self.root / 'private'
        outside.write_bytes(b'original')
        for path in (outside, self.folder / '..' / 'private', self.folder, self.folder / 'missing'):
            self.assertIsNone(files.identity(self.folder, path, 8))
        self.assertIsNone(files.identity(self.folder, self.file, 100))
        outside.replace(self.file)
        with self.assertRaises(ValueError), files.open_file(self.folder, self.file, mark):
            self.fail('replaced file was opened')

    @unittest.skipIf(os.name == 'nt', 'symlinks may require elevated privileges on Windows')
    def test_links_and_fifo_are_not_files(self):
        outside = self.root / 'outside'
        outside.mkdir()
        target = outside / 'secret'
        target.write_bytes(b'private')
        link = self.folder / 'link'
        link.symlink_to(target)
        directory = self.folder / 'directory'
        directory.symlink_to(outside, target_is_directory=True)
        fifo = self.folder / 'fifo'
        os.mkfifo(fifo)
        hard = self.folder / 'hard'
        hard.hardlink_to(target)
        for path in (link, directory / 'secret', hard, fifo):
            self.assertIsNone(files.identity(self.folder, path, 7))
            with self.assertRaises(ValueError), files.open_file(self.folder, path, 'invalid'):
                self.fail('unsafe file was opened')

    def test_pan_requires_completed_current_file(self):
        downloads = Downloads.__new__(Downloads)
        downloads.folder = self.folder
        downloads.pan_version = 'test'
        downloads.history = History(self.root / 'history.db')
        self.addCleanup(downloads.history.conn.close)
        item = {'filePath': str(self.file), 'status': 'completed', 'size': 8, 'id': 'abc',
                'finishedAt': time.time_ns() // 1_000_000 + 1000}
        downloads.pan = Mock()
        downloads.pan.call.return_value = [item]
        self.assertIsNone(downloads.pan_identity(item))
        engine = PanEngine('unused', self.root, self.folder, APP_VERSION, on_completed=downloads.pan_completed)
        event = {'event': 'tasks', 'data': {'updated': [item], 'removed': []}}
        engine.read(Mock(stdout=io.StringIO(json.dumps(event) + '\n')))
        mark = downloads.pan_identity(item)
        self.assertTrue(mark)
        url = '/api/files/pan/abc'
        self.assertEqual(downloads.artifact(url), (str(self.file), mark))
        for change in ({'status': 'paused'}, {'id': 'other'}, {'size': 7}):
            downloads.pan.call.return_value = [{**item, **change}]
            self.assertIsNone(downloads.artifact(url))

        downloads.pan.call.return_value = [item]
        replacement = self.folder / 'replacement'
        replacement.write_bytes(b'replaced')
        os.utime(replacement, (1, 1))
        replacement.replace(self.file)
        downloads.pan_completed(item)
        self.assertIsNone(downloads.artifact(url))

    def test_unverified_history_has_no_artifact(self):
        db = self.root / 'history.db'
        history = History(db)
        old = history.add_record('old', 'old', '', '', '', '', str(self.file), 8)
        self.assertIsNone(history.artifact(old))
        mark = files.identity(self.folder, self.file, 8)
        new = history.add_record('new', 'new', '', '', '', '', str(self.file), 8, artifact=mark)
        duplicate = history.add_record('new', 'new', '', '', '', '', str(self.file), 8, artifact=mark, existing=True)
        self.assertEqual(duplicate, new)
        unverified = history.add_record('other', 'other', '', '', '', '', str(self.file), 8, artifact=mark, existing=True)
        self.assertIsNone(history.artifact(unverified))
        history.conn.close()
        reopened = History(db)
        self.addCleanup(reopened.conn.close)
        self.assertEqual(reopened.artifact(new), (str(self.file), mark))

    def test_shared_state_cannot_overlap_output(self):
        for data in (self.folder, self.folder / 'state', self.root):
            result = subprocess.run([sys.executable, '-m', 'web.server', '--public-origin', 'https://media.example',
                                     '--download-dir', str(self.folder), '--data-dir', str(data)],
                                    cwd=ROOT, capture_output=True, timeout=8)
            self.assertEqual(result.returncode, 2)

    def test_origin_validation(self):
        self.assertEqual(public_origin('https://Media.Example:443'), 'https://media.example')
        for value in ('', '*', 'http://*.example', 'http://user@host', 'http://host/', 'http://host?',
                      'http://host#token', 'http://host:0', 'http://host:65536', 'file://host', 'http://a,b'):
            with self.assertRaises(argparse.ArgumentTypeError):
                public_origin(value)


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


def probe_health(port, deadline, host=None):
    with ProbeSocket(deadline) as sock:
        sock.set_remaining_timeout()
        sock.connect(('127.0.0.1', port))
        sock.set_remaining_timeout()
        host = host or f'127.0.0.1:{port}'
        sock.sendall(f'GET /health HTTP/1.0\r\nHost: {host}\r\n\r\n'.encode('ascii'))
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            if response.status != 200:
                return f'HTTP {response.status}'
            payload = json.loads(response.read(256))
            if isinstance(payload, dict) and payload.get('ok') is True:
                return 'ready'
            return 'invalid response'


def wait_for_web(process, log, timeout=60, host=None):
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
                probe = probe_health(port, min(deadline, time.monotonic() + 1), host)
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
                if child.poll() is None:
                    child.kill()
                    child.wait()

    def test_unexpected_exit_or_forced_stop_fails_acceptance(self):
        for code in (0, 1):
            child = Mock()
            child.poll.return_value = code
            child.wait.return_value = code
            with self.assertRaises(AssertionError):
                WebTest.stop(child, Path('unused'))
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = [subprocess.TimeoutExpired('web', 15), 1]
        with self.assertRaises(AssertionError):
            WebTest.stop(child, Path('unused'))
        child.stdin.close.assert_called_once()
        child.kill.assert_called_once()

    def test_engine_shutdown_errors_propagate(self):
        for early, outcomes in ((0, [0]), (None, [2]), (None, [subprocess.TimeoutExpired('pan', 5), 1])):
            engine = PanEngine('unused', '.', '.', APP_VERSION)
            child = engine.process = Mock()
            child.poll.return_value = early
            child.wait.side_effect = outcomes
            with self.assertRaises(PanError):
                engine.close()
            child.stdin.close.assert_called_once()
            if len(outcomes) > 1:
                child.terminate.assert_called_once()

    def test_engine_close_drains_last_completion(self):
        entered, release, saved = (threading.Event() for _ in range(3))

        def save(item):
            entered.set()
            if release.wait(8):
                saved.set()

        engine = PanEngine('unused', '.', '.', APP_VERSION, on_completed=save)
        event = {'event': 'tasks', 'data': {'updated': [{'status': 'completed'}]}}
        engine.command = [sys.executable, '-c',
                          'import json, sys; assert json.loads(sys.stdin.readline())["method"] == "shutdown"; '
                          f'print({json.dumps(event)!r}, flush=True)']
        process = engine.start()
        with ThreadPoolExecutor(max_workers=1) as pool:
            closing = pool.submit(engine.close)
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(process.wait(timeout=5), 0)
                self.assertFalse(closing.done())
            finally:
                release.set()
            closing.result(timeout=5)
        self.assertTrue(saved.is_set())
        self.assertFalse(engine.readers)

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
        cls.port = cls.start(cls.data, cls.root / 'server.log', cls.addClassCleanup)
        cls.origin = f'http://127.0.0.1:{cls.port}'

    @classmethod
    def start(cls, data, log, register_cleanup, host=None):
        command = cls.command(data, 0) + ['--exit-on-stdin-eof']
        if host:
            command.extend(['--public-origin', 'http://' + host])
        with log.open('wb') as output:
            child = subprocess.Popen(command, cwd=ROOT, env=cls.env, stdin=subprocess.PIPE,
                                     stdout=output, stderr=subprocess.STDOUT)
        register_cleanup(cls.stop, child, data)
        return wait_for_web(child, log, host=host)

    @staticmethod
    def stop(process, data):
        early = process.poll() is not None
        process.stdin.close()
        try:
            code = process.wait(timeout=15)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.wait()
            raise AssertionError('Web shutdown timed out; forced termination') from exc
        if early or code != 0:
            raise AssertionError(f'Unexpected Web exit: early={early}, code={code}')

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
        headers = {'Origin': self.origin, 'X-TideHaul': '1', 'Content-Type': 'application/json'}
        self.exercise_download(headers, 'fixture')

    def exercise_download(self, headers, name, shared=False):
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
        url = f'http://127.0.0.1:{server.server_port}/{name}.mp4?token=private-sentinel'

        def overview():
            result = self.request('/api/overview', headers=headers)
            return json.loads(result)

        def wait_for(key, identifier, states):
            for _ in range(300):
                result = overview()
                for item in result[key]:
                    if item['id'] == identifier and item['state'] in states:
                        return item
                time.sleep(.1)
            self.fail(f'{key} did not reach {states}')

        parsed = self.request('/api/parse', data={'text': url}, headers=headers)
        job = wait_for('jobs', json.loads(parsed)['ids'][0], {'ready', 'error'})
        self.assertEqual(job['state'], 'ready', job)
        self.assertEqual(job['url'], url)
        body = {'job': job['id'], 'video': 0, 'quality': 0}
        added = self.request('/api/download-video', data=body, headers=headers)
        task = wait_for('tasks', json.loads(added)['task'], {'done', 'failed'})
        self.assertEqual(task['state'], 'done', task)
        self.assertIn('download', task)
        if not shared:
            self.assertEqual((self.downloads / task['file']).read_bytes(), payload)
        for _ in range(50):
            current = overview()
            task = next(t for t in current['tasks'] if t['id'] == task['id'])
            if task.get('download'):
                path = task['download']
                self.assertIn(path, [row.get('download') for row in current['history']])
                request = urllib.request.Request(self.origin + path, headers=headers)
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as response:
                    self.assertEqual(response.headers.get_content_type(), 'application/octet-stream')
                    self.assertEqual(response.headers.get_content_disposition(), 'attachment')
                    self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
                    self.assertIn('sandbox', response.headers['Content-Security-Policy'])
                    self.assertEqual(response.read(), payload)
                self.request(path, 403, headers={**headers, 'Sec-Fetch-Site': 'cross-site'})
                if shared:
                    next(self.downloads.glob('shared*.mp4')).unlink()
                    self.request(path, 404, headers=headers)
                return
            time.sleep(.1)
        self.fail('missing download history')

    def test_shared_origin_and_retrieval(self):
        host = 'media.example:9876'
        origin = 'http://' + host
        port = self.start(self.root / 'shared-state', self.root / 'shared.log', self.addCleanup, host)
        self.origin = f'http://127.0.0.1:{port}'
        self.request('/health', 403)
        self.request('/health', 403, headers={'X-Forwarded-Host': host})
        headers = {'Host': host, 'Origin': origin, 'Content-Type': 'application/json', 'X-TideHaul': '1'}
        self.request('/api/open-folder', 403, data={}, headers=headers)
        portal = {'Host': host, 'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate',
                  'Sec-Fetch-Dest': 'document'}
        self.request('/', headers=portal)
        self.request('/api/overview', 403, headers=portal)
        for overrides in ({'Origin': 'null'}, {'Origin': self.origin}, {'Sec-Fetch-Site': 'same-site'},
                          {'Origin': 'https://' + host}, {'Host': 'elsewhere.example'}):
            self.request('/api/overview', 403, headers={**headers, **overrides})
            self.request('/api/parse', 403, data={}, headers={**headers, **overrides})
        self.request('/api/parse', 403, data={}, headers={**headers, 'X-TideHaul': '0'})
        self.request('/api/parse', 400, data={}, headers=headers)
        for path in ('../state', 'video/../../secret', 'video/%2fetc', 'video/0', 'video/1?a', 'pan/1'):
            self.request('/api/files/' + path, 404, headers=headers)
        overview = json.loads(self.request('/api/overview', headers=headers))
        self.assertTrue(overview['shared'])
        self.assertEqual(Path(overview['directory']), self.downloads.resolve())
        self.exercise_download(headers, 'shared', shared=True)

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
