"""Offline share-tree, batch, finished files and same-origin preview regression tests."""
import base64
import hashlib
import http.client
import io
import itertools
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ENGINE = Path(os.environ.get('TIDEHAUL_TEST_ENGINE', ROOT / 'build' / ('pan-engine.exe' if os.name == 'nt' else 'pan-engine')))
_state = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_state.cleanup)
os.environ['TIDEHAUL_DATA_ROOT'] = _state.name

from app import config
from app.history import History
from web.pan import PanEngine
from web.server import Downloads, Handler, LoopbackServer


def entry(key, path, size=-1):
    return {'id': key, 'path': path, 'name': path.rsplit('/', 1)[-1], 'size': size, 'isDir': size < 0}


class ShareTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        d = self.d = Downloads.__new__(Downloads)
        d.folder = self.root / 'downloads'
        d.folder.mkdir()
        d.settings = config.Settings(subfolder='none')
        self.db = self.root / 'state' / 'core' / 'history.db'
        self.db.parent.mkdir(parents=True)
        d.history = History(self.db)
        self.addCleanup(lambda: d.history.conn.close())
        d.manager = SimpleNamespace(tasks=[])
        d.pan_version, d.pan_error, d.ffmpeg = 'test', '', False
        d.pan, d.accounts = Mock(), Mock()
        d.jobs, d.sequence, d.lock = {}, itertools.count(1), threading.RLock()
        self.tree = {'': [entry('a', 'a'), entry('b', 'b'), entry('root', 'root.txt', 4)],
                     'a': [entry('f', 'a/song.mp3', 6)], 'b': [entry('g', 'b/song.mp3', 9), entry('c', 'b/c')]}
        self.task = {'id': 'ABC', 'name': 'group (1)', 'provider': 'torrent', 'files': 2, 'status': 'completed',
                     'phase': '', 'size': 10, 'downloaded': 10, 'speed': 0, 'error': '', 'finishedAt': 3000,
                     'filePath': str(d.folder / 'group (1)'), 'verified': 'BT 分块哈希'}
        self.rootfile = Path(self.task['filePath']) / 'root.txt'
        self.media = self.rootfile.parent / 'a' / 'song.mp3'
        self.media.parent.mkdir(parents=True)
        self.rootfile.write_bytes(b'root')
        self.media.write_bytes(b'abcdef')
        (self.rootfile.parent / 'unrelated.txt').write_bytes(b'secret')
        self.manifest = [{'path': 'root.txt', 'size': 4}, {'path': 'a/song.mp3', 'size': 6}]
        self.d.pan.call.return_value = [self.task]

    def complete(self):
        engine = PanEngine('unused', self.root, self.d.folder, 'test', self.d.pan_completed)
        event = {'event': 'tasks', 'data': {'updated': [dict(self.task, manifest=self.manifest)]}}
        engine.read(Mock(stdout=io.StringIO(json.dumps(event) + '\n')))

    def start_http(self):
        server = LoopbackServer(('127.0.0.1', 0), Handler)
        server.downloads, server.shared = self.d, True
        server.origin = f'http://127.0.0.1:{server.server_port}'
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def get(self, url, status=200, **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request('GET', url, headers=headers)
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            return response.read(), response.headers
        finally:
            conn.close()

    def test_retrieval_after_restart_and_preview(self):
        self.assertEqual(self.d.overview()['history'][0]['outputs'], [])
        self.complete()
        self.assertEqual(self.d.accounts.cloud.completed.call_args.kwargs['outputs'], [str(self.rootfile), str(self.media)])
        self.d.history.conn.close()
        self.d.history = History(self.db)
        self.start_http()
        result = json.loads(self.get('/api/overview')[0])
        outputs = result['tasks'][0]['outputs']
        self.assertEqual(outputs, result['history'][0]['outputs'])
        self.assertEqual([f['name'] for f in outputs], ['a/song.mp3', 'root.txt'])
        media, text = [f['download'] for f in outputs]
        data, headers = self.get(media)
        self.assertEqual(data, b'abcdef')
        self.assertTrue(headers['Content-Disposition'].startswith('attachment'))
        self.assertEqual(self.get(text)[0], b'root')
        preview = media.replace('/files/', '/preview/')
        data, headers = self.get(preview, 206, Range='bytes=1-3')
        self.assertEqual(data, b'bcd')
        self.assertEqual(headers['Content-Range'], 'bytes 1-3/6')
        self.assertEqual(headers['Content-Type'], 'audio/mpeg')
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertIn('sandbox', headers['Content-Security-Policy'])
        self.assertEqual(self.get(preview, 206, Range='bytes=-2')[0], b'ef')
        self.assertEqual(self.get(preview, 206, Range='bytes=3-')[0], b'def')
        self.get(preview, 416, Range='bytes=6-')
        self.get(preview, 403, Origin='https://example.invalid')
        self.get('/api/files/output/' + media.split('/')[-1], 404)
        self.get(media.replace('ABC', 'XYZ'), 404)
        self.media.write_bytes(b'xxxxxx')
        self.complete()  # event replay cannot re-authorize replacement bytes
        self.get(media, 404)
        self.get(preview, 404)
        self.assertEqual(len(self.d.overview()['tasks'][0]['outputs']), 1)
        self.d.pan.call.return_value = []
        self.assertEqual(self.get(text)[0], b'root')
        self.d.library({'action': 'delete', 'id': 'pan:ABC'})
        self.get(text, 404)

    def test_remove_queue_then_restart_service_without_engine(self):
        from tools.test_web_offline import wait_for_web
        d = self.d
        single = d.folder / 'plain.txt'
        single.write_bytes(b'plain')
        task = dict(self.task, id='one', provider='quark', filePath=str(single), name=single.name, files=0,
                    size=5, downloaded=5, verified='MD5')
        self.complete()
        d.pan_completed(task)
        tasks = [self.task, task]

        def call(method, **params):
            if method == 'listTasks':
                return tasks
            self.assertEqual(method, 'removeMany')
            self.assertFalse(params['deleteFile'])
            tasks[:] = [t for t in tasks if t['id'] not in params['ids']]

        d.pan.call.side_effect = call
        self.start_http()
        # Download history edits affect display only; media still uses the original path and identity.
        task_id = task["id"]
        collection = d.history.create_section('Series', kind='pan')
        d.library({'action':'rename', 'id':'pan:'+task_id, 'title':'Renamed'})
        d.library({'action':'move', 'id':'pan:'+task_id, 'section':collection})
        expected = json.loads(self.get('/api/overview')[0])['history']
        changed = next(r for r in expected if r['id'] == 'pan:'+task_id)
        self.assertEqual((changed['title'], changed['section_id']), ('Renamed', collection))
        for item in expected:
            conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
            try:
                conn.request('POST', '/api/task-action', json.dumps({'task': item['id'], 'action': 'remove'}),
                             {'Origin': f'http://127.0.0.1:{self.port}', 'Content-Type': 'application/json',
                              'X-TideHaul': '1'})
                self.assertEqual(conn.getresponse().status, 200)
            finally:
                conn.close()
        self.assertFalse(tasks)

        def check():
            result = json.loads(self.get('/api/overview')[0])
            self.assertEqual(result['tasks'], [])
            self.assertCountEqual(result['history'], expected)
            rows = {r['id']: r for r in result['history']}
            paths = [rows['pan:one']['download'], *[o['download'] for o in rows['pan:ABC']['outputs']]]
            digests = [hashlib.sha256(self.get(path)[0]).hexdigest() for path in paths]
            self.assertEqual(digests, [hashlib.sha256(p.read_bytes()).hexdigest()
                                       for p in (single, self.media, self.rootfile)])

        check()
        d.history.conn.close()
        log = self.root / 'server.log'
        with log.open('wb') as out:
            child = subprocess.Popen([sys.executable, '-m', 'web.server', '--data-dir', str(self.root / 'state'),
                                      '--download-dir', str(d.folder), '--pan-engine', str(self.root / 'missing'),
                                      '--port', '0', '--exit-on-stdin-eof'], stdin=subprocess.PIPE, stdout=out,
                                     stderr=subprocess.STDOUT, cwd=ROOT)
        try:
            self.port = wait_for_web(child, log)
            check()
        finally:
            child.stdin.close()
            try:
                self.assertEqual(child.wait(timeout=15), 0)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
        d.history = History(self.db)
        d.library({'action':'clear'})
        self.assertEqual(d.overview()['history'], [])
        self.assertTrue(single.exists())
        self.assertTrue(self.media.exists())

    def test_no_directory_scans_or_active_preview(self):
        outside = self.d.folder / 'outside'
        outside.write_bytes(b'1234')
        page = self.rootfile.with_suffix('.html')
        page.write_bytes(b'<html>')
        self.manifest = [{'path': '../outside', 'size': 4}, {'path': page.name, 'size': 6}]
        self.complete()
        outputs = self.d.overview()['tasks'][0]['outputs']
        self.assertEqual([f['name'] for f in outputs], ['root.html'])
        self.assertIsNone(outputs[0]['preview'])
        self.start_http()
        self.get(outputs[0]['download'].replace('/files/', '/preview/'), 404)
        self.task['status'] = 'paused'
        self.get(outputs[0]['download'], 404)

    def test_local_navigation_search_stage_batch_and_login(self):
        d = self.d
        job = d.new_job('share', 'url', link={'provider':'quark', 'id':'share', 'url':'url'})
        d.jobs[job].update(session='sid', entries={'': self.tree['']})
        d.update(job, state='ready', dirs=[], entries=self.tree[''], platform='夸克网盘', title='Group', note='登录')
        d.pan.call.return_value = self.tree['a']
        self.assertEqual(d.share_dir(dict(job=job, directory='a', local=True))['entries'], self.tree['a'])
        self.assertEqual(d.jobs[job]['view']['dirs'], [])
        with self.assertRaises(ValueError):
            d.share_dir(dict(job=job, directory='forged', local=True))
        d.pan.call.return_value = {'dirs': {'b':self.tree['b']}, 'failed':1}
        self.assertEqual(d.share_tree({'job':job})['failed'], 1)
        d.pan.call.assert_called_with('listTree', sessionId='sid', ids=['b'], timeout=240)
        body = {'job':job, 'entries':['root', 'a', 'f', 'b', 'f']}
        with self.assertRaises(ValueError):
            d.download_share(dict(body, entries=['forged']))
        d.download_share(dict(body, check=True))
        args = d.pan.call.call_args.kwargs
        self.assertEqual(sorted(args['sizes']), [4, 6, 9])
        self.assertEqual(args['folders'], 1)
        tasks = [dict(self.task, id=k, provider='quark', status='failed', needLogin=(k == '1')) for k in '123']
        d.pan.call.return_value = {'added': tasks[:2], 'errors': []}
        self.assertEqual(d.download_share(body)['added'], 2)
        self.assertEqual([e['id'] for e in d.pan.call.call_args.kwargs['entries']], ['a','b','root'])
        batch = d.pan_batches(tasks)['1']
        self.assertEqual(batch['failed'], 2)
        d.pan.call.return_value = tasks
        d.task_action({'task':'batch:' + str(batch['id']), 'action':'resume'})
        d.pan.call.assert_called_with('resumeMany', ids=['1','2'])
        d.pan.call.side_effect = ['', tasks, None]
        d.refresh_shares('quark')
        self.assertEqual(d.jobs[job]['view']['note'], '')
        d.pan.call.assert_called_with('resumeMany', ids=['1'])

    @unittest.skipUnless(ENGINE.is_file(), 'build pan-engine for torrent import test')
    def test_engine_import_and_reopen(self):
        # A local torrent with two entries, never added to the download queue.
        data = (b'd4:infod5:filesld6:lengthi4e4:pathl4:rooteed6:lengthi6e4:pathl3:sub4:songeee'
                b'4:name4:test12:piece lengthi16384e6:pieces20:' + hashlib.sha1(b'rootabcdef').digest() + b'ee')
        d = self.d
        d.pan = PanEngine(ENGINE, self.root / 'engine', d.folder, 'test', key='cd' * 32)
        self.addCleanup(d.pan.close)
        d.workers = Mock()
        d.workers.submit.side_effect = lambda fn, *args: fn(*args)
        with patch.object(config, 'DATA', str(self.root)):
            job = d.import_file({'kind':'torrent', 'data':base64.b64encode(data).decode()})['ids'][0]
            view = d.jobs[job]['view']
            self.assertEqual(view['state'], 'ready', view)
            self.assertEqual(len(view['entries']), 2)
            self.assertEqual(d.share_tree({'job':job})['dirs']['d:sub'][0]['name'], 'song')
            row = d.history.parses()[0]
            again = d.library({'action':'torrent', 'id':row['id']})['ids'][0]
            self.assertEqual(d.jobs[again]['view']['state'], 'ready')
            Path(row['url']).write_bytes(b'changed')
            with self.assertRaises(ValueError):
                d.library({'action':'torrent', 'id':row['id']})


if __name__ == '__main__':
    unittest.main()
