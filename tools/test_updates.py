"""Offline release selection, same-origin update requests and clean core restarts."""
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_state = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_state.cleanup)
os.environ['TIDEHAUL_DATA_ROOT'] = _state.name

from app import app_update as app, core_update as core
from app.config import Settings
from web.server import Handler, LoopbackServer
from web.updates import Updates


PAYLOAD = b'checked package bytes'
VERSION = '9999.10.1'


def asset(suffix):
    return {'name': f'TideHaul-{VERSION}-{suffix}', 'state': 'uploaded', 'size': len(PAYLOAD),
            'digest': 'sha256:' + hashlib.sha256(PAYLOAD).hexdigest(),
            'browser_download_url': 'https://example.invalid/ignored'}


RELEASE = {'tag_name': 'v' + VERSION, 'assets': [asset(suffix) for suffix in (
    'linux-x64.tar.gz', 'macos-arm64.tar.gz', 'windows-x64.zip', 'source.zip', 'windows-setup.exe')]}


class ReleaseTest(unittest.TestCase):
    def test_targets_and_numeric_versions(self):
        for system, machine, suffix in [('darwin', 'arm64', 'macos-arm64.tar.gz'),
                                        ('win32', 'AMD64', 'windows-x64.zip'), ('linux', 'x86_64', 'linux-x64.tar.gz'),
                                        ('linux', 'aarch64', None), ('darwin', 'x86_64', None)]:
            with patch.object(sys, 'platform', system), patch.object(app.platform, 'machine', return_value=machine), \
                    patch.object(app.platform, 'libc_ver', return_value=('glibc', '2.35')):
                release = app.parse_release(RELEASE, '9999.9.9')
                expected = [asset(end)['name'] for end in (suffix, 'source.zip') if end]
                self.assertEqual([a['name'] for a in release['assets']], expected)
        self.assertFalse(app.parse_release(RELEASE, VERSION)['newer'])
        self.assertFalse(app.parse_release(RELEASE, '9999.11.1')['assets'])
        for fields in ({'draft': True}, {'prerelease': True}, {'tag_name': 'v1.0.2-rc1'}):
            with self.assertRaises(ValueError):
                app.parse_release({**RELEASE, **fields})
        for fields in ({'digest': None}, {'name': 'TideHaul-1.1.2-source.zip'}, {'size': -1}):
            self.assertFalse(app.parse_release({**RELEASE, 'assets': [{**asset('source.zip'), **fields}]})['assets'])

    def test_platform_release_notes_and_date(self):
        notes = ("## 更新内容\r\n### 改进\r\n- **共同**更新 `说明`\n- [Windows] 更新安装提示\n"
                 "- [Linux] 适用性提示\n### 修复\n- [详情](https://example.invalid)\n## 其他\n不要显示")
        with patch.object(sys, 'platform', 'win32'):
            rel = app.parse_release({**RELEASE, 'body': notes, 'published_at': '2026-12-05T01:02:03Z'})
        self.assertEqual(rel['published'], '2026-12-05')
        self.assertEqual(rel['sections'], [{'title': '改进', 'items': ['共同更新 说明', '更新安装提示']},
                                           {'title': '修复', 'items': ['详情']}])
        self.assertEqual(app.parse_notes('摘要\n### 下载\n| 文件 | 说明 |'), [{'title': '', 'items': ['摘要']}])

    def test_no_browser_startup_cadence_and_manual_override(self):
        updates = Updates()
        updates.settings = Settings(check_app_update=True, check_core_update=True, auto_core_update=False,
                                    skip_app_version=VERSION)
        updates.update_lock = threading.Lock()
        stop = threading.Event()
        finished = threading.Event()
        waits = []

        def wait(delay):
            waits.append(delay)
            if len(waits) == 3:
                stop.set()
                finished.set()
            return stop.is_set()

        rel = app.parse_release(RELEASE)
        with patch.object(stop, 'wait', side_effect=wait), patch('web.updates.time.monotonic', return_value=0) as clock, \
                patch.object(app, 'check', return_value=rel) as check, \
                patch.object(core, 'latest_version', return_value=(VERSION, [])) as parser:
            close = updates.start_update_checks(stop, supervised=True)
            try:
                self.assertTrue(finished.wait(timeout=5))
            finally:
                close()
            self.assertEqual(waits, [5, 3, 180])
            self.assertIsNone(updates.release)
            self.assertTrue(updates.update_status()['supervised'])
            updates.app_action({'action': 'automatic'})
            check.assert_called_once()
            parser.assert_called_once()
            clock.return_value = 12 * 3600
            updates.app_action({'action': 'automatic'})
            self.assertEqual(check.call_count, 2)
            parser.assert_called_once()
            clock.return_value = 20 * 3600
            updates.app_action({'action': 'automatic'})
            self.assertEqual(parser.call_count, 2)
            self.assertEqual(updates.app_action({'action': 'check'})['release'], rel)
            self.assertEqual(updates.settings.skip_app_version, VERSION)
            check.side_effect = OSError('offline')
            with self.assertRaisesRegex(OSError, 'offline'):
                updates.app_action({'action': 'check'})
            clock.return_value = 48 * 3600
            updates.app_action({'action': 'automatic'})  # Silent app failure cannot block the other check.
            self.assertEqual(parser.call_count, 3)

    def test_no_network_without_opt_in(self):
        updates = Updates()
        updates.settings = Settings()
        updates.update_lock = threading.Lock()
        with patch.object(app, 'check') as app_check, patch.object(updates, '_core_action') as parser:
            updates.app_action({'action': 'automatic'})
            app_check.assert_not_called()
            parser.assert_not_called()

    def test_local_and_lan_download_and_settings(self):
        for shared in (False, True):
            with self.subTest(shared=shared), LoopbackServer(('127.0.0.1', 0), Handler) as server:
                base = f'http://127.0.0.1:{server.server_port}'
                server.shared = shared
                server.origin = 'https://media.example' if shared else base
                updates = server.downloads = Updates()
                updates.settings = Settings()
                updates.lock = threading.RLock()
                updates.update_lock = threading.Lock()
                threading.Thread(target=server.serve_forever, daemon=True).start()

                def post(path, data, expected=200, origin=server.origin):
                    headers = {'X-TideHaul': '1', 'Origin': origin, 'Host': server.origin.split('://')[1],
                               'Content-Type': 'application/json'}
                    req = urllib.request.Request(base + '/api/' + path, json.dumps(data).encode(), headers)
                    try:
                        response = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5)
                    except urllib.error.HTTPError as exc:
                        response = exc
                    with response:
                        self.assertEqual(response.status, expected)
                        return response.read()
                try:
                    for endpoint in ('core', 'updates', 'update-package'):
                        post(endpoint, {}, 403, 'https://elsewhere.example')
                    post('core', {'action': 'invalid'}, 400)
                    post('updates', {'action': 'settings', 'channel': 'nightly', 'checkApp': True,
                                     'checkCore': False, 'autoCore': False})
                    self.assertEqual(Settings.load().core_channel, 'nightly')
                    with patch.object(app, '_open', return_value=io.BytesIO(json.dumps(RELEASE).encode())):
                        result = json.loads(post('updates', {'action': 'check'}))
                    name = result['release']['assets'][0]['name']
                    post('update-package', {'name': '../bad'}, 400)
                    with patch.object(app, '_open', return_value=io.BytesIO(b'bad')):
                        post('update-package', {'name': name}, 400)
                    with patch.object(app, '_open', return_value=io.BytesIO(PAYLOAD)) as remote:
                        self.assertEqual(post('update-package', {'name': name}), PAYLOAD)
                        self.assertEqual(remote.call_args.args[0], f'{app.RELEASES}/download/v{VERSION}/{name}')
                    post('updates', {'action': 'skip', 'version': VERSION})
                    self.assertEqual(Settings.load().skip_app_version, VERSION)
                    with patch.object(app, 'check', return_value=app.parse_release(RELEASE)) as check:
                        for _ in range(2):
                            self.assertIsNone(json.loads(post('updates', {'action': 'automatic'}))['release'])
                        check.assert_called_once()
                finally:
                    server.shutdown()


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name, suffix in [('OVERRIDE_DIR', ''), ('PENDING_DIR', '.next'), ('RESET_MARK', '.reset')]:
            self.enterContext(patch.object(core, name, str(self.root / ('core_update' + suffix))))

    def boot(self, reset=False):
        code = '''from app import core_update as c
c.install_override()
import json
print(json.dumps([c.override_active(), c.current_version(), c.startup_message]))
'''
        if reset:
            code += 'c.reset_frozen()\n'
        return json.loads(subprocess.check_output(
            [sys.executable, '-c', code], cwd=ROOT, env={**os.environ, 'TIDEHAUL_DATA_ROOT': str(self.root)},
            text=True, timeout=30))

    def test_wheel_stage_restart_integrity_and_reset(self):
        import yt_dlp
        import yt_dlp_ejs
        wheels = {}
        for module in (yt_dlp, yt_dlp_ejs):
            root = Path(module.__file__).parent
            data = io.BytesIO()
            with zipfile.ZipFile(data, 'w') as archive:
                for path in root.rglob('*'):
                    if path.is_file() and '__pycache__' not in path.parts:
                        if path == root / 'version.py' and module is yt_dlp:
                            archive.writestr('yt_dlp/version.py', path.read_text().replace(core.current_version(), VERSION))
                        else:
                            archive.write(path, path.relative_to(root.parent))
            wheels[module.__name__] = data.getvalue()
        override = self.root / 'core_update'
        pending = self.root / 'core_update.next'
        version = core.current_version()
        pin = yt_dlp_ejs.version

        def release(name, *args, **kwargs):
            key = name.replace('-', '_')
            requirements = [f'yt-dlp-ejs=={pin}'] if name == 'yt-dlp' else []
            digest = hashlib.sha256(wheels[key]).hexdigest()
            return VERSION if name == 'yt-dlp' else pin, requirements, 'https://files.pythonhosted.org/' + key, digest

        def fetch(url, timeout):
            stream = io.BytesIO(wheels[url.rsplit('/', 1)[1]])
            stream.headers = {}
            return stream

        self.enterContext(patch.object(core, '_pypi_release', side_effect=release))
        self.enterContext(patch.object(core, '_open', side_effect=fetch))
        self.assertEqual(core.update_frozen(), (version, VERSION, True))
        self.assertFalse(override.exists())
        self.assertTrue((pending / 'yt_dlp_ejs/__init__.py').is_file())
        self.assertEqual(self.boot()[:2], [True, VERSION])
        shutil.copytree(override, pending)
        (pending / 'yt_dlp/version.py').write_text('broken')
        active, current, message = self.boot(reset=True)
        self.assertEqual((active, current), (True, VERSION))
        self.assertIn('自检', message)
        self.assertTrue(override.exists())
        self.assertEqual(self.boot()[:2], [False, version])
        self.assertFalse(override.exists())

    def test_frozen_version_during_lazy_import(self):
        with patch.dict(sys.modules, {'yt_dlp': None, 'yt_dlp.version': None}), \
                patch.object(core, '_version_from_file', return_value=None), \
                patch.object(core, 'bundled_version', return_value='2026.12.12'):
            self.assertEqual(core.current_version(block=False), '2026.12.12')

    def test_reject_wrong_digest_and_dependency_mismatch(self):
        release = (VERSION, [], 'https://files.pythonhosted.org/sample.whl', '0' * 64)
        payload = io.BytesIO(b'corrupt')
        payload.headers = {}
        with patch.object(core, '_pypi_release', return_value=release), patch.object(core, '_open', return_value=payload):
            with self.assertRaisesRegex(RuntimeError, '校验'):
                core.update_frozen()
        self.assertFalse(Path(core.PENDING_DIR).exists())
        with patch.object(core, '_pypi_release', return_value=(VERSION, ['requests>=9999'], *release[2:])):
            with self.assertRaises(core.NeedsNewApp):
                core.update_frozen()
        self.assertFalse(Path(core.PENDING_DIR).exists())

    def test_failed_import_and_missing_manifest(self):
        root = Path(core.PENDING_DIR)
        for manifest in (False, True):
            (root / 'yt_dlp').mkdir(parents=True)
            (root / 'yt_dlp/version.py').write_text(f"__version__ = '{VERSION}'\n")
            (root / 'yt_dlp/__init__.py').write_text('raise ImportError()')
            if manifest:
                core._write_manifest(root)
            active, version, message = self.boot()
            self.assertFalse(active)
            self.assertEqual(version, core.current_version())
            self.assertIn('加载失败' if manifest else '自检', message)


if __name__ == '__main__':
    unittest.main()
