"""Account workflows using disposable state and synthetic provider responses only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ENGINE = Path(os.environ.get('TIDEHAUL_TEST_ENGINE', ROOT / 'build' / ('pan-engine.exe' if os.name == 'nt' else 'pan-engine')))
_temp = tempfile.TemporaryDirectory()
STATE = Path(_temp.name).resolve()
os.environ['TIDEHAUL_DATA_ROOT'] = str(STATE)

from app import bilibili, browser, core, gdrive, login_check, secure_store, site_login
from app.config import DATA, Settings
from web import vault
from web.accounts import Accounts, AccountError
from web.pan import PanEngine, PanError


class TestAccounts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if Path(DATA).resolve() != STATE:
            raise AssertionError('Account tests require disposable app state')
        cls.key = vault.configure(STATE)

    def setUp(self):
        self.d = SimpleNamespace(folder=STATE / 'downloads', lock=threading.RLock(), settings=Settings(),
                                 pan=Mock(), pan_version='test', jobs={}, refresh_shares=Mock(),
                                 submit_video=Mock(), history=Mock())
        self.d.folder.mkdir(exist_ok=True)
        self.accounts = Accounts(self.d)
        self.addCleanup(self.accounts.close)
        self.pan = self.d.pan.call

    def call(self, action, **body):
        return self.accounts.handle(dict(action=action, **body))

    def test_provider_flows(self):
        for name in ('baidu', 'quark', 'pan123', 'pikpak'):
            with self.subTest(name=name):
                self.pan.side_effect = [{'id': 'engine-id', 'image': '', 'link': 'https://example.test/'},
                                        {'state': 'scanned'}, {'state': 'confirmed'}, {'nickname': 'demo'}, None]
                result = self.call('startQR', provider=name)
                self.assertNotIn('engine-id', json.dumps(result))
                args = dict(provider=name, flow=result['flow'])
                self.assertEqual(self.call('pollQR', **args)['state'], 'scanned')
                self.assertEqual(self.call('pollQR', **args)['state'], 'confirmed')
                self.pan.assert_called_with('pollQR', provider=name, qrId='engine-id')
                self.d.refresh_shares.assert_called_with(name)
                self.assertRaises(AccountError, self.call, 'pollQR', **args)
                self.assertEqual(self.call('refreshAccount', provider=name)['nickname'], 'demo')
                self.call('logout', provider=name)
                if name != 'pikpak':
                    self.pan.side_effect = [{'loggedIn': True}]
                    self.assertTrue(self.call('loginToken', provider=name, token='synthetic')['loggedIn'])
        self.assertRaises(AccountError, self.call, 'loginToken', provider='pikpak', token='synthetic')
        self.assertRaises(AccountError, self.call, 'startQR', provider='mega')

    def test_credential_error_and_captcha(self):
        self.pan.side_effect = PanError('凭证无效：demo-secret\n' + 'x' * 1000)
        with self.assertRaises(AccountError) as exc:
            self.call('loginToken', provider='baidu', token='demo-secret')
        self.assertEqual(str(exc.exception), '凭证无效：***\n' + 'x' * 1000)
        self.pan.side_effect = [[{'id': 'c', 'prompt': 'p'}], None, None, None]
        self.assertEqual(self.call('pendingCaptchas')['items'][0]['id'], 'c')
        self.call('submitCaptcha', id='c', code=' 2345 ')
        self.pan.assert_called_with('submitCaptcha', id='c', code='2345')
        self.call('refreshCaptcha', id='c')
        self.call('cancelCaptcha', id='c')
        self.assertRaises(AccountError, self.call, 'shutdown')

    def test_bili_qr_check_favorites_reparse(self):
        self.d.jobs['1'] = {'view': {'kind': 'video', 'url': 'https://www.bilibili.com/video/BV123', 'state': 'ready'}}
        self.d.jobs['2'] = {'view': {'kind': 'video', 'url': 'https://example.test/', 'state': 'error'}}
        for factory in ('TvQrLogin', 'QrLogin'):
            with patch.object(bilibili, factory) as fake:
                fake.return_value.generate.return_value = 'https://example.test/qr'
                fake.return_value.poll.return_value = bilibili.SUCCESS, 'ok'
                result = self.call('startQR', provider='bili', tv=factory.startswith('Tv'))
                self.assertTrue(result['image'].startswith('data:image/png;base64,'))
                self.assertEqual(self.call('pollQR', provider='bili', flow=result['flow'])['state'], 'confirmed')
        self.d.submit_video.assert_called_once_with('1', self.d.jobs['1']['view']['url'])
        with patch('app.bilibili.ensure_fresh', return_value={'name': 'demo', 'vip_label': '大会员'}):
            self.assertIn('大会员', self.call('checkSite', site='bilibili.com')['message'])
        with patch('app.bili_lists.my_sources', return_value=('demo', [{'key': 'watchlater'}])), \
                patch('app.bili_lists.load', return_value=[{'url': 'test'}]):
            self.assertEqual(self.call('biliLists')['name'], 'demo')
            self.assertEqual(self.call('biliLoad', key='watchlater')['entries'], [{'url': 'test'}])
            self.assertRaises(AccountError, self.call, 'biliLoad', key='someone-else')

    def test_site_login_persist_isolation_refresh_and_logout(self):
        cookies = [{'domain': '.x.com', 'name': 'auth_token', 'value': 'fixture-secret'},
                   {'domain': '.elsewhere.test', 'name': 'other', 'value': 'not-ours'}]
        self.d.jobs['3'] = {'view': {'kind': 'video', 'url': 'https://x.com/demo/status/1', 'state': 'error'}}
        with patch.object(browser, 'installed', return_value=[('Chrome', '/missing')]), \
                patch.object(browser, 'open_plain'), patch.object(browser, 'close_plain'), \
                patch.object(browser, 'read_cookies', return_value=cookies), \
                patch.object(browser, 'plain_open', return_value=False), \
                patch.object(login_check, 'check', return_value=login_check.Login('x.com', 'X', login_check.OK)):
            start = self.call('siteOpen', site='x.com', browser='Chrome')
            self.assertRaises(AccountError, self.call, 'siteSave', flow='stale')
            self.assertEqual(self.call('sitePoll', flow=start['flow'])['state'], login_check.OK)
        self.d.submit_video.assert_called_once()
        self.assertEqual([c.value for c in core.folder_cookies()], ['fixture-secret'])
        self.assertNotIn(b'fixture-secret', Path(site_login.path_of('x.com')).read_bytes())
        with patch.object(browser, 'clear_cookies', create=True), patch.object(browser, 'available', return_value=False):
            self.call('siteLogout', site='x.com')
        self.assertFalse(core.folder_cookies())

    def test_cookie_import_remove(self):
        self.pan.side_effect = [[], {}]
        record = '.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tfixture-secret\n'
        self.assertEqual(self.call('cookieImport', cookies=record)['count'], 1)
        self.accounts.bili_info = {'name': 'demo', 'refresh': 'failed: fixture-secret'}
        result = self.call('list')
        self.assertNotIn('fixture-secret', json.dumps(result))
        self.assertIn('tencent.com', {s['key'] for s in result['sites']})
        self.call('cookieRemove', name=result['imports'][0])
        self.assertRaises(AccountError, self.call, 'cookieRemove', name='../account')
        self.assertFalse(core.folder_cookies())

    def test_telegram_login_dialogs_media_and_history(self):
        self.pan.side_effect = [{'stage': 'qr', 'qr': 'raw-credential'}, {'stage': 'code'}, {'stage': 'password'},
                                {'stage': 'done'}, [{'url': 'tg://saved'}],
                                {'peerId': 12, 'post': 9, 'sessionId': 'session', 'title': 'fixture', 'counts': {'video': 2}},
                                {'items': [{'name': 'fixture.mp4', 'size': 3}]}, {'added': [{'id': 'download-id', 'name': 'fixture.mp4'}], 'errors': ['provider error']}, None]
        self.assertNotIn('qr', self.call('tgLoginQR'))
        self.call('tgSendCode', phone='+123')
        self.call('tgSignIn', code='1234')
        self.assertEqual(self.call('tgPassword', password='test')['stage'], 'done')
        self.assertEqual(self.call('tgDialogs')['items'][0]['url'], 'tg://saved')
        self.call('tgOpen', url='https://t.me/example/9')
        self.assertEqual(self.d.history.add_parse.call_args.args[1], 'tg:12/9')
        self.call('tgScan', sessionId='session', kind='video')
        job = self.call('tgDownload', sessionId='session', ids=['9'], saveDir='/irrelevant')
        self.assertEqual(job['errors'], ['provider error'])
        self.assertEqual(self.d.history.add_batch.call_args.args[-1], ['download-id'])
        self.assertEqual(Path(self.pan.call_args.kwargs['saveDir']).parent, self.d.folder / 'Telegram')
        self.call('tgClose', sessionId='session')
        self.assertRaises(AccountError, self.call, 'tgScan', sessionId='session', kind='file')

    def test_drive_oauth_loopback_get(self):
        client = json.dumps({'installed': {'client_id': 'client', 'client_secret': 'synthetic'}})
        self.call('cloudImport', client=client)
        drive = self.accounts.cloud.drive
        opener = build_opener(ProxyHandler({}))
        response = Mock(status_code=200, content=b'{}')
        response.json.return_value = {'refresh_token': 'fixture-refresh', 'access_token': 'fixture-access'}
        with patch.object(drive.auth, '_session') as session, patch.object(drive, 'account', return_value={}):
            session.return_value.post.return_value = response
            with patch('socket.getfqdn', side_effect=AssertionError('loopback must not wait on DNS')):
                start = self.call('cloudLogin')
            query = parse_qs(urlsplit(start['url']).query)
            redirect = query['redirect_uri'][0]
            with opener.open(redirect, timeout=3) as reply:
                self.assertEqual(reply.status, 204)
            with opener.open(redirect + '?code=test&state=stale', timeout=3) as reply:
                self.assertIn('没有完成授权', reply.read().decode())
            self.assertFalse(drive.auth.logged_in)
            with opener.open(redirect + '?code=test&state=' + query['state'][0], timeout=3) as reply:
                self.assertIn('已收到授权', reply.read().decode())
            self.accounts.cloud.auth_thread.join(3)
            self.assertTrue(drive.auth.logged_in)
            self.call('cloudLogout')

    def test_drive_cancel_before_callback_is_ready(self):
        client = json.dumps({'installed': {'client_id': 'client', 'client_secret': 'synthetic'}})
        self.call('cloudImport', client=client)
        done = threading.Event()
        done.set()
        remote = {'done': done}
        with self.assertRaisesRegex(gdrive.AuthError, '没有完成授权'):
            self.accounts.cloud.drive.auth.login(timeout=0, open_browser=Mock(), remote=remote)
        self.assertFalse(remote['receive']('code=late&state=stale'))

    def test_drive_oauth_state_and_fixed_endpoint(self):
        client = json.dumps({'installed': {'client_id': 'client', 'client_secret': 'fixture-secret',
                                            'token_uri': 'https://example.test/not-google'}})
        self.call('cloudImport', client=client)
        self.assertNotIn(b'fixture-secret', Path(gdrive.CLIENT_PATH).read_bytes())
        drive = self.accounts.cloud.drive
        self.assertTrue(drive.auth.client['token_uri'].startswith('https://oauth2.googleapis.com/'))
        response = Mock(status_code=200, content=b'{}')
        response.json.return_value = {'refresh_token': 'fixture-refresh', 'access_token': 'fixture-access'}
        with patch.object(drive.auth, '_session') as session, patch.object(drive, 'account', return_value={'user': {}}):
            session.return_value.post.return_value = response
            start = self.call('cloudLogin')
            query = parse_qs(urlsplit(start['url']).query)
            url = query['redirect_uri'][0] + '?code=ok&state='
            self.assertRaises(AccountError, self.call, 'cloudCallback', flow=start['flow'], callback=url + 'wrong')
            self.call('cloudCallback', flow=start['flow'], callback=url + query['state'][0])
            self.accounts.cloud.auth_thread.join(3)
            self.assertFalse(self.call('cloudPoll', flow=start['flow'])['waiting'])
            self.assertTrue(drive.auth.logged_in)
            self.assertNotIn(b'fixture-refresh', Path(gdrive.TOKEN_PATH).read_bytes())
            self.call('cloudLogout')
            self.assertFalse(drive.auth.logged_in)

    def test_gallery_additions_do_not_discard_earlier_verified_files(self):
        cloud = self.accounts.cloud
        gallery = self.d.folder / 'album'
        gallery.mkdir()
        a, b, c = [gallery / name for name in ('a', 'b', 'c')]
        for file in (a, b, c):
            file.write_bytes(b'one')
        cloud.completed('video:gallery', gallery, 'album', 'demo', outputs=[a])
        cloud.completed('video:gallery', gallery, 'album', 'demo', outputs=[b])
        self.assertEqual([e[0] for e in cloud.records['video:gallery']['files']], [str(a), str(b)])
        a.write_bytes(b'replaced')
        cloud.completed('video:gallery', gallery, 'album', 'demo', outputs=[c])
        self.assertEqual([e[0] for e in cloud.records['video:gallery']['files']], [str(b), str(c)])

    def test_backup_manifest_identity_and_resume(self):
        cloud = self.accounts.cloud
        folder = self.d.folder / 'gallery'
        folder.mkdir(exist_ok=True)
        selected = folder / 'one.jpg'
        selected.write_bytes(b'one')
        (folder / 'unrelated.jpg').write_bytes(b'two')
        cloud.completed('video:1', folder, 'fixture', 'test', outputs=[selected, selected])
        self.assertEqual(len(cloud.records['video:1']['files']), 1)
        cloud.uploader.close()
        cloud.drive.auth.refresh_token = 'fake'
        self.assertEqual(self.call('cloudUpload', id='video:1')['added'], 1)
        job = next(iter(cloud.uploader.jobs.values()))
        job.update(keep_local=False, session='sensitive-resume-uri')
        cloud.uploader._persist()
        self.assertNotIn(b'sensitive-resume-uri', Path(gdrive.QUEUE_PATH).read_bytes())
        restored = gdrive.Uploader(cloud.drive, workers=0)
        self.assertEqual(restored.jobs[job['id']]['session'], 'sensitive-resume-uri')
        with patch.object(cloud.drive, 'ensure_folder', return_value='folder'), \
                patch.object(cloud.drive, 'upload', side_effect=lambda *a, **kw: selected.write_bytes(b'changed')), \
                patch.object(gdrive, 'to_recycle_bin') as recycle:
            self.assertRaises(OSError, restored._run, restored.jobs[job['id']])
            recycle.assert_not_called()
        self.assertRaises(AccountError, self.call, 'cloudUpload', id='video:1')
        self.call('cloudCancel', id=job['id'])
        self.assertFalse(cloud.uploader.pending())
        before = cloud.owner
        with patch.object(cloud.drive.auth, '_session'):
            self.call('cloudLogout')
        self.assertNotEqual(cloud.owner, before)
        cloud.drive.auth.refresh_token = 'different-owner'
        with patch.object(cloud, 'upload') as upload:
            cloud.completed('video:2', selected, 'another-download', 'demo', before)
            upload.assert_not_called()

    def test_real_engine_isolated_status_and_detection(self):
        binary = ENGINE
        if not binary.is_file():
            self.skipTest('Build the engine first')
        self.accounts.pan = self.accounts.telegram.pan = engine = PanEngine(binary, STATE / 'engine', self.d.folder, 'test', key=self.key)
        self.addCleanup(engine.close)
        self.assertEqual({a['provider'] for a in self.call('list')['pan'] if a['canLogin']}, {'quark', 'baidu', 'pikpak', 'pan123'})
        self.assertEqual(len(self.call('tgDetect', text='tg://saved https://example.test https://t.me/example/42')['links']), 2)
        self.assertFalse(self.call('pendingCaptchas')['items'])
        from web.server import Downloads
        import itertools
        d = Downloads.__new__(Downloads)
        d.pan, d.pan_version, d.core = engine, 'test', core
        d.jobs, d.lock, d.sequence = {}, threading.RLock(), itertools.count(1)
        d.submit_video, d.workers = Mock(), Mock()
        mixed = d.submit({'text': 'tg://saved https://t.me/example/9 https://example.test/clip ' + 'abcd' * 10})
        self.assertEqual(mixed['telegram'], ['tg://saved', 'https://t.me/example/9'])
        self.assertEqual({d.jobs[k]['view']['kind'] for k in mixed['ids']}, {'video', 'share'})
        self.assertEqual(d.submit_video.call_count, 1)
        self.assertRaises(AccountError, self.call, 'tgLoginQR')


if __name__ == '__main__':
    unittest.main()
