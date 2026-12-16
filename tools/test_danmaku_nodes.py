"""Exercise the real node RPC over loopback; no remote sites or accounts."""
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from os import environ
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import test_lan_features as fixture
from app import core, task_store, details, danmaku_encoders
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

    def test_output_is_not_source_or_fastest_other_codec(self):
        self.d.nodes.local = {'libx264': 20, 'hevc_videotoolbox': 30}
        self.poll['speeds'].update(av1_nvenc=500, hevc_qsv=80, av1_untrusted=1000)
        self.client.call('poll', **self.poll)
        snapshot = self.d.node_action({'action': 'list'})
        devices = snapshot['nodes']
        self.assertEqual(snapshot['codecs']['hevc_videotoolbox'], 'hevc')
        self.assertNotIn('av1_untrusted', devices[1]['speeds'])
        for codec, expected in [('h264', 'libx264'), ('hevc', 'hevc_qsv'), ('av1', 'av1_nvenc')]:
            self.assertEqual(nodes.ranking(devices, 'auto', 'auto', 1000, 100, codec)[0][2], expected)
        self.assertEqual(nodes.ranking(devices, 'auto', 'auto', 1000, 10**9, 'hevc')[0][2], 'hevc_videotoolbox')
        self.video.options[0].pinned_codec = 'av1'
        request = dict(self.request, burn=True, device='auto')
        for extra in ({}, {'burnCodec': 'hevc'}, {'burnCodec': 'av1'}, {'burnCodec': 'h264'}):
            self.d.download_video({**request, **extra})
        tasks = self.d.manager.tasks
        self.assertEqual([t.burn_codec for t in tasks], ['h264', 'hevc', 'av1'])
        self.assertEqual(len({core.DownloadManager._outtmpl(t, self.d.settings) for t in tasks}), 3)
        task_store.save(tasks)
        self.addCleanup(task_store.save, [])
        for saved, current in zip(task_store.load(), tasks, strict=True):
            self.assertTrue(saved.keep_original)
            self.assertEqual(saved.option.pinned_codec, 'av1')
            self.assertEqual(saved.burn_codec, current.burn_codec)
            view = self.d.video_task(saved)
            self.assertEqual(view['burnCodec'], saved.burn_codec)
            self.assertIn(danmaku_encoders.CODECS[saved.burn_codec], view['detail'])
        for extra in ({'burnCodec': 'vp9'}, {'burnCodec': []}, {'encoder': 'av1_nvenc'},
                      {'burnCodec': 'av1', 'encoder': 'libx264'}, {'burnCodec': 'av1', 'device': 'local'}):
            with self.subTest(extra=extra), self.assertRaises(server.InputError):
                self.d.download_video({**request, **extra, 'fps': 60})

    def test_probe_checks_actual_output(self):
        sample = (1280, 720, 30, 2, 'h264', 'mp4')
        with patch.object(danmaku_encoders, 'candidates', return_value={'av1_qsv': [], 'libx264': []}), \
                patch.object(subprocess, 'run'), patch.object(danmaku_encoders, 'media', return_value=sample):
            self.assertEqual(set(danmaku_encoders.probe('ffmpeg')), {'libx264'})

    def prepare(self, codec='h264', encoder='libx264', local=False):
        d = self.d
        device = 'local' if local else self.client.node
        d.download_video(dict(self.request, burn=True, fps=0, device=device, burnCodec=codec, encoder=encoder, keep=True))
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

    def test_changed_capability_stops_before_transferring(self):
        key = self.client.node
        job = {'ready': True, 'claimed': False, 'spec': {'encoder': 'av1_nvenc'}}
        self.d.nodes.active[key] = job
        response, data = self.client.call('poll', **self.poll)
        self.assertFalse(response or data or job['claimed'])
        self.assertIn('能力已变化', job['failure'])

    def test_wrong_return_codec_not_published(self):
        self.poll['speeds']['av1_nvenc'] = 200
        self.client.call('poll', **self.poll)
        t = self.prepare('av1', 'auto')
        Path(t.filepath).write_bytes(b'source')
        with patch('app.core.ffmpeg_dir', return_value='/unused'), patch('app.core.os.path.isfile', return_value=True), \
                patch('app.danmaku_encoders.media', return_value=(320,240,30,1,'h264','mp4')):
            spec = self.claim(t)
            self.assertEqual(spec['encoder'], 'av1_nvenc')
            for index in (0, 1):
                self.client.call('get', job=spec['job'], index=index, offset=0)
            self.client.call('put', b'wrong codec', job=spec['job'], size=11, offset=0)
            self.client.call('done', job=spec['job'])
            self.finished(t, core.FAILED)
        self.assertIn('校验失败', t.error)
        self.assertFalse(t.burned_path)
        self.assertTrue(Path(t.filepath).is_file())
        self.assertFalse(self.d.history.recent())

    @unittest.skipUnless(environ.get('TIDEHAUL_TEST_VT') == '1', 'real VideoToolbox test not requested')
    def test_real_hevc_local(self):
        self.check_hevc(local=True)

    @unittest.skipUnless(environ.get('TIDEHAUL_TEST_VT') == '1', 'real VideoToolbox test not requested')
    def test_real_hevc_return(self):
        self.check_hevc(local=False)

    def check_hevc(self, local):
        ffmpeg = shutil.which('ffmpeg')
        speeds = danmaku_encoders.probe(ffmpeg)
        self.assertIn('hevc_videotoolbox', speeds)
        self.assertNotIn('av1', {danmaku_encoders.ENCODER_CODEC[name] for name in speeds})
        self.d.nodes.local = self.poll['speeds'] = speeds
        self.client.call('poll', **self.poll)
        t = self.prepare('hevc', 'auto', local=local)
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=320x240:r=30',
                        '-t','1','-c:v','libx264',t.filepath],check=True)
        if local:
            t.status = core.PAUSED
            self.d.manager.resume(t)
        else:
            spec = self.claim(t)
            self.assertEqual(spec['encoder'], 'hevc_videotoolbox')
            node.process(self.client, spec, ffmpeg, self.work, speeds)
        self.finished(t, core.DONE)
        self.assertEqual(danmaku_encoders.media(ffmpeg, t.burned_path)[4], 'hevc')
        self.assertEqual(danmaku_encoders.media(ffmpeg, t.filepath)[4], 'h264')
        self.assertIn('hevc_videotoolbox · 输出 HEVC', t.note)
        row, = self.d.history.recent()
        self.assertIn('HEVC', str(row))

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg not installed')
    def test_real_av1_return_fixture(self):
        # Simulate an AV1-capable peer on CI. libsvtav1 creates the fixture
        # only; it is deliberately not a production candidate or fallback.
        encoders = subprocess.check_output(['ffmpeg', '-hide_banner', '-encoders'], text=True)
        filters = subprocess.check_output(['ffmpeg', '-hide_banner', '-filters'], text=True)
        if 'libsvtav1' not in encoders or 'libx264' not in encoders or ' ass ' not in filters:
            self.skipTest('AV1 fixture requires libsvtav1, libx264 and libass')
        self.poll['speeds']['av1_nvenc'] = 200
        self.client.call('poll', **self.poll)
        t = self.prepare('av1', 'auto')
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x240:r=30',
                        '-t', '1', '-c:v', 'libx264', t.filepath], check=True, timeout=15)
        spec = self.claim(t)
        self.assertEqual(spec['encoder'], 'av1_nvenc')
        for index, name in enumerate(('src.mp4', 'dm.ass')):
            _, data = self.client.call('get', job=spec['job'], index=index, offset=0)
            (self.work / name).write_bytes(data)
        subprocess.run(['ffmpeg', '-v', 'error', '-i', 'src.mp4', '-vf', 'ass=dm.ass', '-c:v', 'libsvtav1',
                        '-preset', '10', '-tag:v', 'av01', 'fixture.mp4'], cwd=self.work,
                       capture_output=True, check=True, timeout=20)
        data = (self.work / 'fixture.mp4').read_bytes()
        self.client.call('put', data, job=spec['job'], size=len(data), offset=0)
        self.client.call('done', job=spec['job'])
        self.finished(t, core.DONE)
        self.assertEqual(Path(t.burned_path).read_bytes(), data)
        self.assertIn('输出 AV1', t.note)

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
