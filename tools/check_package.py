"""Validate a downloaded portable archive in a new directory, not the build tree."""
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import test_web_offline as web_test
from app import APP_NAME, APP_VERSION


class PortableTest(web_test.WebTest):
    @classmethod
    def command(cls, data, port):
        return [str(cls.binary), '--port', str(port), '--data-dir', str(data), '--download-dir', str(cls.downloads)]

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
            page.click('#tab-history')
            page.locator('#history article').first.wait_for()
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
        if not (bundle / 'THIRD-PARTY.txt').stat().st_size:
            sys.exit('Missing dependency notices')
        output = subprocess.check_output([PortableTest.binary, '--version'], cwd=root, text=True, timeout=60)
        if output.strip() != f'{APP_NAME} {APP_VERSION}':
            sys.exit('Unexpected executable version')
        suite = unittest.TestSuite(PortableTest(name) for name in (
            'test_startup_and_static_assets', 'test_browser_download', 'test_browser_request_checks', 'test_loopback_download_and_history'))
        if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
            sys.exit(1)


if __name__ == '__main__':
    main(Path(sys.argv[1]))
