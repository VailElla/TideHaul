"""Exercise the real node RPC over loopback; no remote sites or accounts."""
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import test_lan_features as fixture
from app import core, task_store, details
from web import node, nodes, node_wire, server


class NodesTest(unittest.TestCase):
    def setUp(self):
        fixture.LanFeatures.setUp(self)
        d = self.d
        d.accounts = Mock()
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        d.nodes = nodes.Nodes(self.work, d.folder, shutil.which('ffmpeg'))
        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.origin = http.origin = 'http://127.0.0.1:%s' % http.server_port
        http.downloads = d
        self.addCleanup(http.server_close)
        d.nodes.local = {}
        threading.Thread(target=http.serve_forever, args=(.03,), daemon=True).start()
        self.addCleanup(http.shutdown)
        code = d.node_action({'action':'pair'})['code']
        self.first = node.Client(self.origin, 'pair', code)
        auth, _ = self.first.call('pair', system='Windows', name='workstation')
        self.client = node.Client(self.origin, auth['id'], auth['key'])
        self.poll = dict(speeds={'libx264': 50}, rate=1000000)
        self.client.call('poll', **self.poll)

    def test_single_use_code_auth_replay_revoke(self):
        with self.assertRaises(node.Disconnected):
            self.first.call('pair', system='Darwin', name='another')
        n = self.client.node
        snapshot = self.d.node_action({'action':'list'})
        self.assertNotIn(self.client.key, str(snapshot))
        reloaded = nodes.Nodes(self.work, self.d.folder, None)
        self.assertFalse(reloaded.list()[1]['online'])
        packet = node_wire.seal(self.client.key, b'request:' + n.encode(),
                                dict(action='ping', ts=int(time.time())), b'test')
        self.assertNotIn(b'test' * 10, node_wire.seal(self.client.key, b'request', {}, b'test' * 10))
        with self.assertRaises(ValueError):
            reloaded.packet(n, packet[:-1] + bytes([packet[-1] ^ 1]))
        reloaded.packet(n, packet)
        with self.assertRaisesRegex(ValueError, 'replay'):
            reloaded.packet(n, packet)
        with self.assertRaises(InterruptedError):
            self.client.call('get', job='unknown', index=0, offset=0)
        self.d.node_action({'action':'revoke', 'id':n})
        with self.assertRaises(node.Disconnected):
            self.client.call('poll', **self.poll)
        self.assertEqual(len(nodes.Nodes(self.work, self.d.folder, None).list()), 1)

    def test_transfer_aware_ranking_and_manual_pin(self):
        self.d.nodes.local = {'libx264': 10}
        devices = self.d.nodes.list()
        self.assertEqual(nodes.ranking(devices, 'auto', 'auto', 1000, 100)[0][1], self.client.node)
        self.assertEqual(nodes.ranking(devices, 'auto', 'auto', 1000, 10**9)[0][1], 'local')
        self.assertEqual(nodes.ranking(devices, self.client.node, 'auto', 1000, 10**9)[0][1], self.client.node)
        self.assertFalse(nodes.ranking(devices, 'local', 'hardware', 1000, 100))
        self.assertFalse(nodes.ranking(devices, self.client.node, 'h264_nvenc', 1000, 100))

    def prepare(self):
        d = self.d
        d.download_video(dict(self.request, burn=True, fps=0, device=self.client.node, encoder='libx264', keep=True))
        t = d.manager.tasks[0]
        d.manager = core.DownloadManager(lambda:d.settings, d.task_changed, lambda *_: None)
        d.manager.renderer = d.nodes
        self.addCleanup(d.manager.shutdown)
        self.addCleanup(setattr, d.nodes, 'closed', True)
        base = str(d.folder / 'private-title')
        t.status, t.filepath = core.MERGING, base + '.mp4'
        d.manager.tasks.append(t)
        d.task_changed(t)
        with tempfile.TemporaryDirectory(dir=d.folder) as tmp:
            xml = Path(tmp) / 'dm.xml'
            xml.write_text('<i><d p="0.01,5,25,16777215,1,0,1,1">Text</d></i>')
            d.manager._convert_danmaku(t, base, d.settings, str(xml), str(xml.with_suffix('.ass')))
        return t

    def claim(self, task):
        task.status = core.PAUSED
        self.d.manager.resume(task)
        for _ in range(200):
            spec, _ = self.client.call('poll', **self.poll)
            if spec:
                self.assertEqual(set(spec), {'job', 'duration', 'fps', 'encoder', 'sizes'})
                return spec
            if not task.active:
                break
            time.sleep(.02)
        self.fail('did not receive job: ' + task.error)

    def finished(self, task, expected):
        with self.d.manager._lock:
            self.assertTrue(self.d.manager._lock.wait_for(lambda: self.d.manager._active == 0, 8))
        self.assertEqual(task.status, expected, task.error)
        self.assertFalse(self.d.nodes.active)
        self.assertFalse(list(self.d.folder.glob('.render-*')))

    def test_lease_disconnect_cancel_restart_and_changed_input(self):
        t = self.prepare()
        Path(t.filepath).write_bytes(b'a' * (node_wire.CHUNK + 7))
        with patch('app.core.ffmpeg_dir', return_value='/unused'), patch('app.core.os.path.isfile', return_value=True), \
                patch('app.danmaku_encoders.media', return_value=(320,240,30,1,'h264','mp4')):
            old = self.claim(t)
            _, first = self.client.call('get', job=old['job'], index=0, offset=0)
            self.assertEqual(first, b'a' * node_wire.CHUNK)
            with self.d.nodes.lock:
                self.d.nodes.active[self.client.node]['heartbeat'] -= nodes.LEASE + 1
            self.finished(t, core.FAILED)
            self.assertIn('断开', t.error)
            task_store.save([t])
            self.addCleanup(task_store.save, [])
            resumed, = task_store.load()
            self.assertEqual(resumed.burn_pending['marks'], t.burn_pending['marks'])
            self.assertEqual(resumed.burn_device, self.client.node)
            self.d.manager.tasks[:] = [resumed]
            new = self.claim(resumed)
            self.assertNotEqual(old['job'], new['job'])
            with self.assertRaises(InterruptedError):
                self.client.call('get', job=old['job'], index=0, offset=0)
            self.d.task_action({'action':'cancel', 'task':f'video:{resumed.id}'})
            self.finished(resumed, core.CANCELED)
            with self.assertRaises(InterruptedError):
                self.client.call('get', job=new['job'], index=0, offset=0)
            self.assertTrue(Path(resumed.filepath).exists())
            Path(resumed.burn_pending['ass']).write_bytes(b'replaced')
            self.d.manager.resume(resumed)
            self.finished(resumed, core.FAILED)
            self.assertIn('已更改', resumed.error)
            self.assertFalse(self.d.history.recent())

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg not installed')
    def test_real_encode_return_queue_history(self):
        if ' ass ' not in subprocess.check_output(['ffmpeg','-hide_banner','-filters'], text=True):
            self.skipTest('FFmpeg without libass')
        t = self.prepare()
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=320x240:r=30',
                        '-t','1','-c:v','libx264',t.filepath],check=True)
        spec = self.claim(t)
        node.process(self.client, spec, shutil.which('ffmpeg'), self.work, self.poll['speeds'])
        self.finished(t, core.DONE)
        self.assertIn('workstation · libx264', t.note)
        self.assertFalse(list(self.work.glob('burn-*')))
        row, = self.d.history.recent()
        outputs = self.d.outputs(f"video:{row['id']}")
        self.assertIn(Path(t.burned_path).name, [o['name'] for o in outputs])
        self.assertEqual(self.d.records[t.id], row['id'])
        meta = self.d.history.details([row['id']])[row['id']]
        self.assertIn(t.note, details.as_text('video', details.rows(row, meta)))
        self.assertTrue(Path(t.filepath).is_file())
        self.assertNotIn(t.id, self.d.originals)


if __name__ == '__main__':
    unittest.main()
