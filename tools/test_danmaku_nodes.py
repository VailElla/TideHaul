"""Exercise the real node RPC over loopback; no remote sites or accounts."""
import http.client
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

unittest.addModuleCleanup(fixture._state.cleanup)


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

    def test_measured_hardware_match_is_exact(self):
        preference = danmaku_encoders.measured_preference
        with patch.object(sys, 'platform', 'linux'), patch.object(Path, 'read_text') as model:
            model.return_value = 'model name\t: Intel(R) N100\n'
            self.assertEqual(preference({'h264_vaapi'}), 'h264_vaapi')
            self.assertIsNone(preference({'hevc_vaapi'}))
            model.return_value = 'model name\t: Intel(R) N1000\n'
            self.assertIsNone(preference({'h264_vaapi'}))
        with patch.object(sys, 'platform', 'darwin'), patch.object(subprocess, 'run') as run:
            run.return_value.stdout = 'Apple M4 Pro\n'
            self.assertEqual(preference({'hevc_videotoolbox'}), 'hevc_videotoolbox')
            run.return_value.stdout = 'Apple M4 Max\n'
            self.assertIsNone(preference({'hevc_videotoolbox'}))
        with patch.object(shutil, 'which', return_value='nvidia-smi'), patch.object(subprocess, 'run') as run:
            run.return_value.stdout = 'NVIDIA GeForce RTX 4070 Ti SUPER\n'
            self.assertEqual(preference({'av1_nvenc'}), 'av1_nvenc')
            run.return_value.stdout += 'NVIDIA GeForce RTX 4070 Ti\n'
            self.assertIsNone(preference({'av1_nvenc'}))
            run.side_effect = OSError()
            self.assertIsNone(preference({'av1_nvenc'}))

    def test_n100_retry_never_offloads_or_reselects(self):
        d = self.d
        d.nodes.local = {'h264_vaapi': 50, 'hevc_qsv': 80}
        d.nodes.preferred = 'h264_vaapi'
        self.client.call('poll', speeds={'h264_vaapi': 5000}, rate=10**9)
        t = self.prepare(local=True, encoder=None)
        self.assertEqual((t.burn_device, t.burn_codec, t.burn_encoder), ('local', 'h264', 'h264_vaapi'))
        Path(t.filepath).write_bytes(b'video')
        t.status = core.PAUSED
        with patch('app.core.ffmpeg_dir', return_value='/unused'), patch('app.core.os.path.isfile', return_value=True), \
                patch('app.danmaku_encoders.media', return_value=(320,240,30,1,'h264','mp4')), \
                patch('app.danmaku.burn', side_effect=RuntimeError('local failure')) as burn, \
                patch.object(d.nodes, '_remote') as remote:
            for preferred in ('h264_vaapi', 'hevc_qsv'):
                d.nodes.preferred = preferred
                d.task_action(dict(action='resume', task=f'video:{t.id}'))
                self.finished(t, core.FAILED)
                self.assertEqual(burn.call_args.kwargs['encoder'], 'h264_vaapi')
            self.assertEqual(burn.call_count, 2)
            remote.assert_not_called()

    def test_fast_mac_choice_is_not_a_hardware_encoder(self):
        d = self.d
        fast = danmaku_encoders.SUPERFAST
        d.nodes.local = {fast: 100, 'hevc_videotoolbox': 300, 'h264_videotoolbox': 0, 'libx264': 0}
        d.nodes.preferred = fast
        snapshot = d.nodes.list()
        self.assertEqual(snapshot[0]['recommended'], fast)
        self.assertEqual(snapshot[0]['hardware'], 'hevc_videotoolbox')
        self.assertEqual([r[2] for r in nodes.ranking(snapshot, 'local', 'hardware', 1, 1)], ['h264_videotoolbox'])
        d.download_video(dict(self.request, burn=True))
        task, = d.manager.tasks
        task_store.save([task])
        self.addCleanup(task_store.save, [])
        saved, = task_store.load()
        self.assertEqual((saved.burn_device, saved.burn_codec, saved.burn_encoder, saved.danmaku_fps),
                         ('local', 'h264', fast, 0))
        with patch.object(danmaku_encoders, 'measured_preference', return_value=None), \
                patch.object(danmaku_encoders, 'candidates', return_value={fast: [], 'libx264': []}), \
                patch.object(danmaku_encoders, '_trial', return_value=50):
            self.assertEqual(danmaku_encoders.capabilities('ffmpeg'), ({'libx264':50}, None))

    @unittest.skipUnless(environ.get('TIDEHAUL_TEST_VT') == '1', 'real Mac burn not requested')
    def test_real_mac_fast_choice_burn_command(self):
        # Exercise the exact profile even on Mac runners with a different CPU.
        with patch.object(danmaku_encoders, 'measured_preference', return_value='hevc_videotoolbox'):
            self.d.nodes.local = None
            self.d.nodes.probe()
        t = self.prepare(local=True, encoder=None)
        self.assertEqual(t.burn_encoder, 'libx264_superfast')
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=320x240:r=24000/1001',
                        '-t', '1', '-c:v', 'libx264', t.filepath], check=True)
        t.status = core.PAUSED
        with patch.object(subprocess, 'Popen', wraps=subprocess.Popen) as spawn:
            self.d.manager.resume(t)
            self.finished(t, core.DONE)
        cmd, = [call.args[0] for call in spawn.call_args_list if '-progress' in call.args[0]]
        for key, value in {'-c:v:0':'libx264', '-preset':'superfast', '-crf':'23', '-fps_mode:v:0':'passthrough',
                           '-enc_time_base:v:0':'demux', '-c:a':'copy'}.items():
            self.assertEqual(cmd[cmd.index(key)+1], value)
        self.assertFalse(any(arg.startswith('-threads') for arg in cmd))
        info = danmaku_encoders.media(self.d.nodes.ffmpeg, t.burned_path)
        self.assertEqual(info[4], 'h264')
        self.assertAlmostEqual(info[2], 24000 / 1001, places=3)

    def test_4070_recommendation_keeps_automatic_p1_with_no_split_trials(self):
        from app import danmaku, danmaku_windows
        with patch.object(danmaku_encoders, 'platform_module', return_value=danmaku_windows), \
                patch.object(danmaku_encoders, 'measured_preference', return_value='av1_nvenc'), \
                patch.object(danmaku_encoders, '_trial', side_effect=lambda *a, timed: 100 if timed else 0) as trial:
            speeds, preferred = danmaku_encoders.capabilities('ffmpeg')
            self.assertEqual([c.args[2] for c in trial.call_args_list if c.kwargs['timed']], ['av1_nvenc'])
            self.assertEqual(sum(name.startswith('av1_nvenc') for name in speeds), 1)
            self.client.call('poll', speeds=speeds, preferred=preferred, rate=10**6)
            self.d.download_video(dict(self.request, burn=True, device=self.client.node))
            t, = self.d.manager.tasks
            self.assertEqual((t.burn_codec, t.burn_encoder), ('av1', 'av1_nvenc'))
            with patch.object(subprocess, 'run', return_value=Mock(stdout='2616000')):
                args = danmaku._encoder_args('ffprobe', 'source', t.danmaku_fps, t.burn_encoder)
            settings = dict(zip(args[::2], args[1::2], strict=True))
            self.assertEqual(settings['-c:v:0'], 'av1_nvenc')
            self.assertEqual(settings['-preset:v:0'], 'p1')
            self.assertEqual(settings['-rc:v:0'], 'vbr')
            self.assertEqual(settings['-b:v:0'], '3200k')
            self.assertFalse(any('split' in arg for arg in args))

    def test_timed_probe_only_for_confirmed_fast_path(self):
        def sample(codec, seconds):
            return (1280, 720, 30, seconds, codec, 'mp4')
        options = {'libx264': [], 'h264_nvenc': [], 'av1_nvenc': []}
        with patch.object(danmaku_encoders, 'candidates', return_value=options), \
                patch.object(danmaku_encoders, 'measured_preference', return_value='av1_nvenc'), \
                patch.object(subprocess, 'run') as run, patch.object(danmaku_encoders, 'media') as media:
            media.side_effect = [sample('av1', 2), sample('h264', .1), sample('h264', .1)]
            speeds, preferred = danmaku_encoders.capabilities('ffmpeg')
            self.assertEqual(preferred, 'av1_nvenc')
            self.assertGreater(speeds.pop(preferred), 0)
            self.assertEqual(speeds, {'libx264': 0, 'h264_nvenc': 0})
            self.assertEqual(sum('duration=2' in ' '.join(c.args[0]) for c in run.call_args_list), 1)
            media.side_effect = [sample('h264', 2), sample('h264', 2), sample('h264', .1)]
            speeds, preferred = danmaku_encoders.capabilities('ffmpeg')
            self.assertIsNone(preferred)
            self.assertNotIn('av1_nvenc', speeds)
            self.assertGreater(speeds['h264_nvenc'], 0)

    def test_default_api_and_preset_stay_on_web_host_and_restore_concrete_choice(self):
        d = self.d
        self.client.call('poll', speeds={'hevc_videotoolbox': 9999, 'av1_nvenc': 9000}, rate=10**9,
                         preferred='av1_nvenc')
        d.nodes.local = None
        d.nodes.ffmpeg = 'unused'
        d.settings.save_danmaku = d.settings.burn_danmaku = True
        self.video.info['subtitles'] = {'danmaku': []}
        local = {'h264_videotoolbox': 200, 'hevc_videotoolbox': 100, 'libx264': 0}
        with patch.object(danmaku_encoders, 'capabilities', return_value=(local, 'hevc_videotoolbox')) as probe:
            d.download_video(dict(job='1', video=0, quality=0))
            d.auto_download('1', 0, self.video)
            probe.assert_called_once()
        task, = d.manager.tasks
        expected = ('local', 'hevc', 'hevc_videotoolbox', 0)
        self.assertEqual((task.burn_device, task.burn_codec, task.burn_encoder, task.danmaku_fps), expected)
        view = d.video_task(task)
        self.assertIn('hevc_videotoolbox', view['detail'])
        task_store.save([task])
        self.addCleanup(task_store.save, [])
        d.nodes.local = {'h264_videotoolbox': 999}
        saved, = task_store.load()
        self.assertEqual((saved.burn_device, saved.burn_codec, saved.burn_encoder, saved.danmaku_fps), expected)
        self.assertFalse(nodes.ranking(d.nodes.list(), saved.burn_device, saved.burn_encoder, 10, 10, saved.burn_codec))
        d.nodes.local = {}
        with self.assertRaisesRegex(server.InputError, '不会自动换机'):
            d.download_video(dict(self.request, burn=True))
        d.download_video(dict(self.request, burn=True, device=self.client.node))
        remote = d.manager.tasks[-1]
        self.assertEqual((remote.burn_device, remote.burn_codec, remote.burn_encoder),
                         (self.client.node, 'av1', 'av1_nvenc'))

    def test_unknown_hardware_uses_own_probe_and_compatibility_override(self):
        d = self.d
        d.nodes.local = {'libx264': 900, 'h264_nvenc': 120, 'hevc_nvenc': 130, 'av1_nvenc': 100}
        self.assertEqual(d.nodes.list()[0]['recommended'], 'hevc_nvenc')
        self.client.call('poll', speeds={'h264_nvenc': 0, 'av1_nvenc': 250}, rate=10**6, preferred='hevc_nvenc')
        remote = d.nodes.list()[1]
        self.assertFalse(remote['matched'])
        self.assertEqual(remote['recommended'], 'av1_nvenc')
        d.download_video(dict(self.request, burn=True, burnCodec='h264', encoder='libx264', fps=60))
        t, = d.manager.tasks
        self.assertEqual((t.burn_device, t.burn_codec, t.burn_encoder, t.danmaku_fps), ('local','h264','libx264',60))
        self.assertEqual(nodes.ranking([remote], self.client.node, 'auto', 10, 10)[0][0], float('inf'))

    def test_probe_checks_actual_output(self):
        sample = (1280, 720, 30, 2, 'h264', 'mp4')
        with patch.object(danmaku_encoders, 'candidates', return_value={'av1_qsv': [], 'libx264': []}), \
                patch.object(subprocess, 'run'), patch.object(danmaku_encoders, 'media', return_value=sample):
            self.assertEqual(set(danmaku_encoders.probe('ffmpeg')), {'libx264'})

    def prepare(self, codec='h264', encoder='libx264', local=False):
        d = self.d
        device = 'local' if local else self.client.node
        choice = dict(burnCodec=codec, encoder=encoder) if encoder else {}
        d.download_video(dict(self.request, burn=True, fps=0, device=device, keep=True, **choice))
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
        self.assert_history_media(t)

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
        self.assert_history_media(t)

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

    def assert_history_media(self, t):
        self.d.pan_version, self.d.pan_error, self.d.ffmpeg = '', '', True
        row, = self.d.overview()['history']
        self.assertEqual(row['id'], self.d.records[t.id])
        output, = [item for item in row['outputs'] if item['name'] == Path(t.burned_path).name]
        self.assertEqual(self.http_status(row['download'], Path(t.filepath).read_bytes()), 200)
        self.assertEqual(self.http_status(output['download'], Path(t.burned_path).read_bytes()), 200)

    def http_status(self, url, expected=None):
        conn = http.client.HTTPConnection(self.client.origin.netloc, timeout=3)
        try:
            conn.request('GET', url)
            response = conn.getresponse()
            data = response.read()
            if expected is not None:
                self.assertEqual(data, expected)
            return response.status
        finally:
            conn.close()

    def test_burn_conflicts_before_enqueue_and_after_path_resolution(self):
        d = self.d
        request = dict(self.request, burn=True, device=self.client.node, encoder='libx264')
        d.download_video(request)
        for choice in [dict(device='local'), dict(encoder='auto')]:
            with self.assertRaisesRegex(server.InputError, '其他设备或编码器'):
                d.download_video(dict(request, **choice))
        t, = d.manager.tasks
        manager = core.DownloadManager(lambda:d.settings, Mock(), Mock())
        self.addCleanup(manager.shutdown)
        contender = core.DownloadTask(t.video, t.option, t.out_dir)
        contender.burn_danmaku = True
        manager.tasks = [t, contender]
        name = str(d.folder / 'same')
        manager._reserve_burn_output(t, name + '.mp4')
        with self.assertRaisesRegex(RuntimeError, '同名'):
            manager._reserve_burn_output(contender, name + '.webm')
        manager.remove(t)
        manager._reserve_burn_output(contender, name + '.webm')

    def test_cancel_restart_remove_revokes_only_original(self):
        t = self.prepare()
        d = self.d
        Path(t.filepath).write_bytes(b'video')
        d.nodes.check_inputs(t)
        t.original_ready = True
        d.task_changed(t)
        link = f'/api/files/original/{t.id}'
        with self.assertRaises(server.InputError):
            d.task_action(dict(action='remove', task=f'video:{t.id}'))
        self.assertEqual(self.http_status(link), 200)
        t.status = core.CANCELED
        d.task_changed(t)
        self.assertEqual(self.http_status(link), 200)
        self.addCleanup(task_store.save, [])
        task_store.save([t])
        saved, = task_store.load()
        self.assertEqual(saved.status, core.PAUSED)
        d.manager.tasks.clear()
        d.originals.clear()
        d.manager.restore(saved)
        link = f'/api/files/original/{saved.id}'
        self.assertEqual(self.http_status(link), 200)
        d.task_action(dict(action='cancel', task=f'video:{saved.id}'))
        d.task_action(dict(action='remove', task=f'video:{saved.id}'))
        self.assertEqual(self.http_status(link), 404)
        self.assertNotIn(saved.id, d.originals)
        self.assertTrue(Path(t.filepath).exists())
        self.assertTrue(Path(t.burn_pending['ass']).exists())
        task_store.save(d.manager.tasks)
        self.assertFalse(task_store.load())

    def test_revoke_requires_explicit_reassignment(self):
        t = self.prepare()
        d = self.d
        Path(t.filepath).write_bytes(b'video')
        d.nodes.local = self.poll['speeds']
        with patch('app.core.ffmpeg_dir', return_value='/unused'), patch('app.core.os.path.isfile', return_value=True), \
                patch('app.danmaku_encoders.media', return_value=(320,240,30,1,'h264','mp4')), \
                patch('app.danmaku.burn', side_effect=RuntimeError('local requested')) as local:
            self.claim(t)
            d.node_action({'action':'revoke', 'id':self.client.node})
            self.finished(t, core.FAILED)
            action = dict(task=f'video:{t.id}', action='resume')
            d.task_action(action)
            self.finished(t, core.FAILED)
            self.assertIn('解除配对', t.error)
            self.assertEqual(t.burn_device, self.client.node)
            local.assert_not_called()
            d.nodes.local = {'hevc_videotoolbox': 20}
            with self.assertRaisesRegex(server.InputError, '原编码器'):
                d.task_action(dict(action, device='local'))
            self.assertEqual(t.burn_device, self.client.node)
            d.nodes.local = self.poll['speeds']
            d.task_action(dict(action, device='local'))
            self.finished(t, core.FAILED)
            local.assert_called_once()
            self.assertEqual(t.error, 'local requested')
        self.assertEqual(self.http_status(f'/api/files/original/{t.id}'), 200)
        d.task_action(dict(action, action='remove'))
        self.assertEqual(self.http_status(f'/api/files/original/{t.id}'), 404)

    def subtitled(self):
        fixture.require_burn(self)
        t = self.prepare()
        t.keep_original = False
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=black:s=320x240:r=30',
                        '-t', '1', '-c:v', 'libx264', t.filepath], check=True)
        tracks = []
        for lang in ('zh', 'en'):
            path = self.d.folder / f'sub.{lang}.srt'
            path.write_text(f'1\n00:00:00,100 --> 00:00:00,900\ncaption-{lang}\n', encoding='utf-8')
            tracks.append((lang, str(path)))
        self.d.manager._embed_subs(t, tracks, set())
        self.assertTrue(t.subs_embedded)
        self.assertFalse(any(Path(p).exists() for _, p in tracks))
        return t

    def verify_render(self, t):
        self.finished(t, core.DONE)
        self.assertEqual(t.filepath, t.burned_path)
        self.assertFalse((self.d.folder / 'private-title.mp4').exists())
        streams = danmaku_encoders.subtitles(shutil.which('ffmpeg'), t.filepath)
        self.assertEqual([s['tags']['language'] for s in streams], ['chi', 'eng'])
        for i, lang in enumerate(('zh', 'en')):
            text = subprocess.check_output(['ffmpeg', '-v', 'error', '-i', t.filepath, '-map', f'0:s:{i}',
                                            '-f', 'srt', '-'], text=True)
            self.assertIn(f'caption-{lang}', text)
        # Input is solid black. Soft subtitles are not rendered by a plain decode.
        frame = subprocess.check_output(['ffmpeg', '-v', 'error', '-ss', '0.5', '-i', t.filepath, '-frames:v', '1',
                                         '-pix_fmt', 'gray', '-f', 'rawvideo', '-'])
        self.assertGreater(max(frame), 90)
        row = self.d.records[t.id]
        self.d.task_action(dict(action='remove', task=f'video:{t.id}'))
        self.assertEqual(self.http_status(f'/api/files/video/{row}'), 200)

    def test_real_local_burn_preserves_soft_subtitles_and_existing_ass(self):
        old = self.d.folder / 'private-title.danmaku.ass'
        old.write_bytes(b'existing file')
        t = self.subtitled()
        self.assertNotEqual(t.burn_pending['ass'], str(old))
        t.status, t.burn_device = core.PAUSED, 'local'
        self.d.nodes.local = self.poll['speeds']
        self.d.manager.resume(t)
        self.verify_render(t)
        self.assertEqual(old.read_bytes(), b'existing file')

    def test_real_remote_burn_preserves_soft_subtitles_cli_work_dir(self):
        t = self.subtitled()
        state, job_dir = self.work / 'state.json', self.work / 'jobs'
        job_dir.mkdir()
        node_wire.store(state, dict(origin=self.origin, id=self.client.node, key=self.client.key))
        t.status = core.PAUSED
        self.d.manager.resume(t)
        # Launch the CLI (real outbound RPC and FFmpeg); use a bounded wait for worker startup.
        subprocess.run([sys.executable, '-m', 'web.node', '--server', self.origin, '--once', '--state',
                        str(state), '--work-dir', str(job_dir)], timeout=40, check=True,
                       cwd=fixture.ROOT)
        self.verify_render(t)
        self.assertFalse(list(job_dir.iterdir()))

    def test_reject_real_video_missing_subtitle_tracks(self):
        t = self.subtitled()
        t.status, t.burn_device = core.PAUSED, 'local'
        self.d.nodes.local = self.poll['speeds']
        def strip(ffmpeg, video, ass, out, **_):
            subprocess.run([ffmpeg, '-v', 'error', '-i', video, '-c', 'copy', '-sn', out], check=True)
        with patch('app.danmaku.burn', strip):
            self.d.manager.resume(t)
            self.finished(t, core.FAILED)
        self.assertIn('字幕轨', t.error)
        self.assertFalse(t.burned_path)
        self.assertTrue(Path(t.filepath).exists())
        self.assertFalse(self.d.history.recent())

    def test_real_encode_return_queue_history(self):
        fixture.require_burn(self)
        t = self.prepare()
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=s=320x240:r=30',
                        '-t','1','-c:v','libx264',t.filepath],check=True)
        spec = self.claim(t)
        node.process(self.client, spec, shutil.which('ffmpeg'), self.work, self.poll['speeds'])
        self.finished(t, core.DONE)
        self.assertIn('workstation · libx264', t.note)
        self.assert_history_media(t)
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
