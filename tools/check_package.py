"""Validate a downloaded portable archive in a new directory, not the build tree."""
import hashlib
import http.server
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import test_web_offline as web_test
from app import APP_NAME, APP_VERSION


def check_notices(text):
    # Check each module separately. Other modules also carry the MPL.
    mpl_digest = '1f256ecad192880510e84ad60474eab7589218784b9a50bc7ceee34c2b91f1d5'
    header_digest = 'df5a12abc9a72248b95d1f1476fe48302d848fa2ca893737131bf2e1a71919c9'
    for module in ('multiless', 'sync', 'upnp'):
        marker = f'===== github.com/anacrolix/{module} '
        section = text.partition(marker)[2].partition('\n===== ')[0].partition('\n\n')[2]
        licence, _, header = section.partition('\n// Copyright')
        if hashlib.sha256((licence.rstrip('\n') + '\n').encode()).hexdigest() != mpl_digest:
            raise ValueError(f'Missing or changed {module} LICENCE')
        if module == 'upnp':
            # Exact 31 lines of upnp.go v0.1.4: both credits, conditions and disclaimer.
            notice = '// Copyright' + header.rstrip('\n') + '\n'
            if hashlib.sha256(notice.encode()).hexdigest() != header_digest:
                raise ValueError('Missing or changed upnp.go license header')


class PortableTest(web_test.WebTest):
    @classmethod
    def command(cls, data, port):
        return [str(cls.binary), '--port', str(port), '--data-dir', str(data), '--download-dir', str(cls.downloads)]

    @staticmethod
    def stop(process, data):
        web_test.WebTest.stop(process, data)
        if os.name == 'nt':
            # The engine opens this file without sharing. Both the default and
            # shared instances must release it before we remove their state.
            with (data / 'core' / 'pan' / 'engine.lock').open('rb'):
                pass

    @unittest.skipUnless(os.name == 'posix', 'POSIX foreground process group')
    def test_terminal_interrupt(self):
        for supervised in (False, True):
            with self.subTest(supervised=supervised):
                command = self.command(self.root / f'interrupt-{supervised}', 0)
                if supervised:
                    command.append('--exit-on-stdin-eof')
                log = self.root / 'interrupt.log'
                with log.open('wb') as output:
                    child = subprocess.Popen(command, env=self.env, start_new_session=True,
                                             stdin=subprocess.PIPE, stdout=output, stderr=subprocess.STDOUT)
                try:
                    port = web_test.wait_for_web(child, log)
                    self.origin = f'http://127.0.0.1:{port}'
                    self.assertTrue(json.loads(self.request('/api/overview'))['pan'])
                    os.killpg(child.pid, signal.SIGINT)
                    self.assertEqual(child.wait(timeout=15), 0)
                finally:
                    child.stdin.close()
                    if child.poll() is None:
                        child.kill()
                        child.wait()

    def test_missing_notices_are_rejected(self):
        text = (self.binary.parent / 'THIRD-PARTY.txt').read_text(encoding='utf-8')
        for fragment in ('===== github.com/anacrolix/multiless ', '===== github.com/anacrolix/sync ',
                         '===== github.com/anacrolix/upnp ', 'The Syncthing Authors.',
                         'Copyright (c) 2010 Jack Palevich', '//    * Redistributions in binary form',
                         '// OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.'):
            with self.subTest(fragment=fragment), self.assertRaises(ValueError):
                check_notices(text.replace(fragment, ''))

    def test_browser_local_first_recommendation(self):
        from playwright.sync_api import sync_playwright, expect

        snapshot = json.loads(self.request('/api/overview'))
        snapshot['display'].update(save_danmaku=True, burn_danmaku=True, danmaku_fps=0)
        video = dict(title='Movie', platform='Web', duration=10, danmaku=True, gallery=[], subtitles=[],
                     options=[dict(label='720p', format='mp4', kind='video', codec='av1', size=1024)])
        snapshot['jobs'] = [dict(id='1', kind='video', state='ready', videos=[video, video])]
        devices = dict(codecs={'libx264_superfast':'h264', 'hevc_videotoolbox':'hevc', 'h264_videotoolbox':'h264', 'av1_nvenc':'av1'}, nodes=[
            dict(id='local', name='Host', system='Darwin', online=True, last={}, matched=True,
                 speeds={'libx264_superfast':80, 'hevc_videotoolbox':100, 'h264_videotoolbox':0},
                 recommended='libx264_superfast', hardware='hevc_videotoolbox'),
            dict(id='peer', name='Worker', system='Windows', online=True, last={}, matched=True,
                 speeds={'av1_nvenc':900}, recommended='av1_nvenc', rate=1000000)])
        requests = []
        def record(route):
            body = route.request.post_data_json
            requests.append(tuple(body[key] for key in ('video', 'device', 'burnCodec', 'encoder', 'fps')))
            route.fulfill(json={})
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width':375, 'height':768})
            page.route('**/api/overview', lambda r: r.fulfill(json=snapshot))
            page.route('**/api/nodes', lambda r: r.fulfill(json=devices))
            page.route('**/api/download-video', record)
            page.goto(self.origin)
            first, second = (page.locator('.variant').nth(i) for i in range(2))
            expect(first.get_by_label('弹幕编码器')).to_have_value('libx264_superfast')
            expect(first.locator('.burn-devices p')).to_contain_text('CPU 占用高')
            first.get_by_role('button', name='低 CPU 硬编推荐').click()
            expect(first.get_by_label('弹幕编码器')).to_have_value('hevc_videotoolbox')
            expect(first).to_contain_text('请确认播放器支持 HEVC')
            first.get_by_role('button', name='本机性能推荐').click()
            first.get_by_role('button', name='下载', exact=True).click()
            expect(page.locator('#tab-tasks')).to_have_attribute('aria-selected', 'true')
            page.click('#tab-results')
            first.get_by_label('弹幕版输出编码').select_option('h264')
            first.get_by_label('弹幕编码器').select_option('h264_videotoolbox')
            with page.expect_response('**/api/nodes'):
                first.get_by_role('button', name='刷新设备').click()
            expect(first).to_contain_text('已验证可用，未测速')
            second.get_by_label('处理设备').select_option('peer')
            expect(second).to_contain_text('请确认播放器支持 AV1')
            page.get_by_role('button', name='全部下载', exact=True).click()
            expect(page.locator('#tab-tasks')).to_have_attribute('aria-selected', 'true')
            self.assertEqual(requests, [(0, 'local', 'h264', 'libx264_superfast', 0),
                                        (0, 'local', 'h264', 'h264_videotoolbox', 0),
                                        (1, 'peer', 'av1', 'av1_nvenc', 0)])
            browser.close()

    def test_browser_pause_and_retry_routes(self):
        from playwright.sync_api import sync_playwright

        # Use actual page handlers, but no active recordings or physical devices.
        snapshot = json.loads(self.request('/api/overview'))
        snapshot['tasks'] = [dict(id='video:1', title='Live', state='running', live=True),
                             dict(id='video:2', title='Movie', state='running'),
                             dict(id='video:3', title='Render', state='failed', rendering=True,
                                  burnCodec='hevc', burnEncoder='hevc_qsv')]
        devices = dict(codecs={'hevc_qsv':'hevc', 'hevc_nvenc':'hevc', 'h264_qsv':'h264'}, nodes=[
            dict(id=name, name=name, online=True, speeds={name: 20})
            for name in ('hevc_qsv', 'hevc_nvenc', 'h264_qsv')])
        actions = []
        def record(route):
            actions.append(route.request.post_data_json)
            route.fulfill(json={})
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': 375, 'height': 768})
            page.route('**/api/overview', lambda r: r.fulfill(json=snapshot))
            page.route('**/api/nodes', lambda r: r.fulfill(json=devices))
            page.route('**/api/task-action', record)
            page.goto(self.origin)
            page.click('#tab-tasks')
            page.get_by_role('button', name='全部暂停', exact=True).click()
            page.get_by_text('已跳过 1 项', exact=False).wait_for()
            self.assertEqual(actions, [{'task':'video:2', 'action':'pause'}])
            page.get_by_role('button', name='更换处理设备', exact=True).click()
            page.get_by_role('button', name='hevc_qsv').wait_for()
            for name in ('hevc_nvenc', 'h264_qsv'):
                self.assertEqual(page.get_by_role('button', name=name).count(), 0)
            page.once('dialog', lambda dialog: dialog.accept())
            with page.expect_response('**/api/task-action'):
                page.get_by_role('button', name='hevc_qsv').click()
            self.assertEqual(actions[-1], {'task':'video:3', 'action':'resume', 'device':'hevc_qsv'})
            browser.close()

    def test_browser_download(self):
        from playwright.sync_api import sync_playwright

        payload = b'\x00\x00\x00\x18ftypmp42' + bytes(range(256)) * 16384

        class Media(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'video/mp4')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                try:
                    for i in range(0, len(payload), 32768):
                        self.wfile.write(payload[i:i + 32768])
                        time.sleep(.04)
                except ConnectionError:
                    pass  # Pausing closes the current connection.

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Media)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            page = browser.new_page()
            page.goto(self.origin)
            page.fill('#source', f'http://127.0.0.1:{server.server_port}/browser.mp4')
            page.click('#parse')
            for label in ('下载', '暂停', '继续'):
                page.get_by_role('button', name=label, exact=True).click()
            page.locator('#tasks .finished').first.wait_for()
            page.set_viewport_size({'width': 320, 'height': 640})
            page.locator('#tasks a[download]').first.wait_for()
            self.assertTrue(page.evaluate('document.documentElement.scrollWidth <= innerWidth'))
            page.click('#tab-history')
            with page.expect_download() as saved:
                page.locator('#history a[download]').first.click()
            self.assertEqual(saved.value.path().read_bytes(), payload)
            self.assertTrue(saved.value.suggested_filename.endswith('.mp4'))
            browser.close()
        task = json.loads(self.request('/api/overview'))['tasks'][0]
        self.assertEqual((self.downloads / task['file']).read_bytes(), payload)

    def test_startup_and_static_assets(self):
        self.assertEqual(json.loads(self.request('/health')), {'ok': True})
        for url, path in [('/', 'web/static/index.html'), ('/app.js', 'web/static/app.js'),
                          ('/style.css', 'web/static/style.css'), ('/LICENSE', 'LICENSE')]:
            self.assertEqual(self.request(url), (web_test.ROOT / path).read_bytes())
        overview = json.loads(self.request('/api/overview'))
        self.assertEqual(overview['version'], APP_VERSION)
        self.assertTrue(overview['pan'])
        self.assertFalse(overview['panError'])
        self.assertEqual(Path(overview['directory']), self.downloads)


def main(archive):
    checksum = archive.with_name(archive.name + '.sha256').read_text(encoding='ascii').strip()
    with archive.open('rb') as f:
        if checksum != hashlib.file_digest(f, 'sha256').hexdigest() + '  ' + archive.name:
            sys.exit('Bad package checksum or filename')
    with tempfile.TemporaryDirectory(prefix='portable test ') as root:
        shutil.unpack_archive(archive, root, **({} if archive.suffix == '.zip' else {'filter': 'data'}))
        bundle = Path(root) / APP_NAME
        PortableTest.binary = bundle / (APP_NAME + ('.exe' if os.name == 'nt' else ''))
        check_notices((bundle / 'THIRD-PARTY.txt').read_text(encoding='utf-8'))
        output = subprocess.check_output([PortableTest.binary, '--version'], cwd=root, text=True, timeout=60)
        if output.strip() != f'{APP_NAME} {APP_VERSION}':
            sys.exit('Unexpected executable version')
        suite = unittest.TestSuite(PortableTest(name) for name in (
            'test_missing_notices_are_rejected', 'test_startup_and_static_assets', 'test_browser_download',
            'test_browser_pause_and_retry_routes', 'test_browser_local_first_recommendation',
            'test_browser_request_checks', 'test_loopback_download_and_history', 'test_shared_origin_and_retrieval',
            'test_terminal_interrupt'))
        if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
            sys.exit(1)


if __name__ == '__main__':
    main(Path(sys.argv[1]))
