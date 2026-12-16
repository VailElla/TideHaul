"""End-to-end adapters exercised on local media, without provider accounts."""
import io
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_state = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_state.cleanup)
os.environ['TIDEHAUL_DATA_ROOT'] = _state.name
from app import config, core, task_store
from app.history import History
from web import files, nodes
from web.server import Downloads


def require_burn(test):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        message = 'FFmpeg/FFprobe not installed'
    elif ' ass ' not in subprocess.check_output(['ffmpeg', '-hide_banner', '-filters'], text=True):
        message = 'FFmpeg without libass'
    else:
        return
    if os.environ.get('TIDEHAUL_REQUIRE_BURN') == '1':
        test.fail(message)
    test.skipTest(message)


class LanFeatures(unittest.TestCase):
    def setUp(self):
        d = self.d = Downloads.__new__(Downloads)
        d.core, d.store, d.lock = core, Mock(UNFINISHED=task_store.UNFINISHED), threading.RLock()
        d.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        d.nodes = nodes.Nodes(d.folder, d.folder, None)
        d.nodes.local = {'libx264': 25}
        d.history = History(':memory:')
        self.addCleanup(d.history.conn.close)
        d.settings = config.Settings(download_dir=str(d.folder))
        d.records, d.task_status, d.originals = {}, {}, {}
        d.manager = Mock(tasks=[])
        d.manager.add.side_effect = d.manager.tasks.append
        url = 'https://example.org/movie.mp4'
        info = {'id':'movie', 'title':'movie', 'url':url, 'duration':1, 'width':320, 'height':240}
        option = core.QualityOption('Video', '240p', 'best', 'video')
        self.video = core.ParsedVideo(url, info, 'Test', 'Test', 1, '', [option])
        d.jobs = {'1': {'view':{'id':'1','kind':'video','state':'ready'},'videos':[self.video]}}
        self.request = {'job':'1','video':0,'quality':0,'danmakuArea':50}

    def test_queue_completion_waits_for_history_publication(self):
        d = self.d
        d.pan_version, d.pan_error, d.ffmpeg = '', '', False
        d.download_video(dict(self.request, danmakuArea=0))
        task = d.manager.tasks[0]
        task.status = core.RUNNING
        d.task_changed(task)
        target = d.folder / 'fixture.mp4'
        target.write_bytes(b'fixture')
        task.filepath = str(target)
        d.accounts = Mock()
        # Reproduce a poll between DownloadManager._finish and its final callback.
        core.DownloadManager._finish(task)
        before = d.overview()
        self.assertEqual(task.status, core.DONE)
        self.assertEqual(before['tasks'][0]['state'], core.MERGING)
        self.assertNotIn('download', before['tasks'][0])
        self.assertFalse(before['history'])
        d.task_changed(task)
        after = d.overview()
        self.assertEqual(after['tasks'][0]['state'], core.DONE)
        self.assertEqual(after['tasks'][0]['download'], after['history'][0]['download'])
        target.unlink()
        missing = d.overview()
        self.assertEqual(missing['tasks'][0]['state'], core.DONE)
        self.assertNotIn('download', missing['tasks'][0])
        self.assertNotIn('download', missing['history'][0])

    def test_history_exception_retry_does_not_download_again(self):
        d = self.d
        d.pan_version, d.pan_error, d.ffmpeg = '', '', False
        d.accounts = Mock()
        for stage in ('add', 'add_output'):
            d.download_video(dict(self.request, danmakuArea=0))
            task = d.manager.tasks[-1]
            task.status = core.RUNNING
            d.task_changed(task)
            base = d.folder / f'{stage}.mp4'
            base.write_bytes(b'video')
            side = base.with_suffix('.ass')
            side.write_bytes(b'danmaku')
            task.filepath = str(base)
            task.sidecars = [str(side)]
            core.DownloadManager._finish(task)
            with patch.object(d.history, stage, side_effect=sqlite3.OperationalError('database is locked')):
                d.task_changed(task)
            failed = d.overview()['tasks'][0]
            self.assertEqual(failed['state'], core.FAILED)
            self.assertEqual(failed['error'], 'database is locked')
            self.assertTrue(failed['registration'])
            self.assertNotIn(task.id, d.records)
            if stage == 'add':
                d.task_changed(task)
            else:
                d.task_action(dict(task=failed['id'], action='resume'))
            d.manager.resume.assert_not_called()
            done = d.overview()['tasks'][0]
            self.assertEqual(done['state'], core.DONE)
            self.assertIn('download', done)
            self.assertEqual(len(done['outputs']), 1)
        self.assertEqual(len(d.history.recent()), 2)

    def test_gallery_transfer_uses_private_stage(self):
        path = self.d.folder / 'image.png'
        prior = self.d.folder / 'image.png.part'
        prior.write_bytes(b'other download')
        data = b'\x89PNG\r\n\x1a\n' + bytes(50)
        def response(request):
            self.assertEqual(request.url, 'https://example.org/image.png')
            resp = io.BytesIO(data)
            resp.headers = {'Content-Type': 'image/png'}
            return resp
        ydl = Mock()
        ydl.urlopen.side_effect = response
        args = ydl, ['https://example.org/image.png'], {}, str(path)
        with self.assertRaises(core._Stopped):
            core.fetch_file(*args, should_stop=lambda: True)
        self.assertFalse(path.exists())
        self.assertEqual(core.fetch_file(*args), (len(data), str(path)))
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(prior.read_bytes(), b'other download')
        self.assertEqual(set(self.d.folder.iterdir()), {path, prior})

    def test_gallery_cancel_reused_inode_and_clock_tick(self):
        # Keep real files, the original same-size replacement and both assertions. Only
        # force the repeated stat tuple that depends on the runner's filesystem/timing.
        with patch.object(core.DownloadManager, '_cleanup_stamp', return_value=[1, 42, 5, 7, 7]):
            self.test_gallery_cancel_preserves_replaced_slide()

    def test_gallery_cancel_preserves_replaced_slide(self):
        d = self.d
        manager = core.DownloadManager(lambda:d.settings, d.task_changed, Mock())
        self.addCleanup(manager.shutdown)
        manager.gallery_completed = d.gallery_completed
        manager.GALLERY_WORKERS = 1
        self.video.info['vd_gallery'] = [{'url':f'https://example.org/{i}.png', 'ext':'png'} for i in range(3)]
        self.video.options = core.gallery_options(self.video.info)
        d.download_video(dict(self.request, danmakuArea=0))
        task, = d.manager.tasks
        created = []
        def fetch(_ydl, urls, headers, path, progress, stopped):
            if len(created) == 2:
                created[0].unlink()
                created[0].write_bytes(b'other')
                task._stop = 'cancel'
                raise core._Stopped()
            created.append(Path(path))
            created[-1].write_bytes(b'image')
            return 5, path
        with patch.object(core, 'fetch_file', fetch):
            manager._download_gallery(task)
        self.assertEqual(task.status, core.CANCELED)
        self.assertEqual(created[0].read_bytes(), b'other')
        self.assertFalse(created[1].exists())

    def test_lazy_lists_and_prior_entries(self):
        d = self.d
        d.collection_view('1', {'entries':None, 'lazy':'youtube'})
        self.assertTrue(d.jobs['1']['view']['playlist']['lazy'])
        self.assertTrue({'视频号', 'PikPak'} <= {s['name'] for s in d.history.sections()})
        for i, exists in enumerate((False, False, True)):
            row = d.history.add_record('photos', 'gallery', 'Test', '', '', 'album', str(d.folder), 0, existing=exists)
            if not exists:
                path = d.folder / str(i)
                path.write_text('test')
                d.record_outputs(f'video:{row}', [str(path)])
        self.assertEqual(len(d.outputs(f'video:{row}')), 2)

    def test_danmaku_selection_and_restart(self):
        d = self.d
        self.assertFalse(d.settings.burn_danmaku)
        self.assertEqual(d.settings.danmaku_fps, 0)
        for burn, fps in ((False,0), (True,0), (True,60), (True,120)):
            d.settings.burn_danmaku = not burn
            d.download_video(dict(self.request, burn=burn, fps=fps, keep=True))
        tasks = d.manager.tasks
        self.assertEqual(len({t.tag for t in tasks}), 4)
        task_store.save(tasks)
        try:
            restored = task_store.load()
            self.assertEqual([t.tag for t in restored], [t.tag for t in tasks])
            self.assertEqual([t.danmaku_fps for t in restored], [0,0,60,120])
            self.assertTrue(all(t.keep_original for t in restored))
        finally:
            task_store.save([])

    def test_upgrade_keep_original_on_duplicate(self):
        d = self.d
        d.download_video(dict(self.request, burn=True, fps=60, keep=False))
        d.download_video(dict(self.request, burn=True, fps=60, keep=True))
        self.assertEqual(len(d.manager.tasks), 1)
        self.assertTrue(d.manager.tasks[0].keep_original)
        task_store.save(d.manager.tasks)
        self.addCleanup(task_store.save, [])
        self.assertTrue(task_store.load()[0].keep_original)

    def test_gallery_resume_and_one_slide_per_selection(self):
        from unittest.mock import patch
        d = self.d
        d.accounts = Mock()
        manager = core.DownloadManager(lambda:d.settings, d.task_changed, Mock())
        self.addCleanup(manager.shutdown)
        manager.gallery_completed = d.gallery_completed
        info = self.video.info
        info['vd_gallery'] = [{'url': f'https://example.org/{i}.png','ext':'png'} for i in range(4)]
        self.video.options = core.gallery_options(info)
        def fetch(_ydl, urls, headers, path, progress, stopped):
            Path(path).write_bytes(b'image')
            progress(5)
            task._stop = 'pause'
            return 5,path
        for pick in [[1,2],[3],[4]]:
            d.download_video(dict(self.request, pick=pick,danmakuArea=0))
            task = d.manager.tasks[-1]
            with patch.object(core,'fetch_file',fetch):
                manager._download_gallery(task)
            self.assertEqual(task.status, core.PAUSED)
            self.assertEqual(len(task.gallery_marks),len(pick))
            task_store.save([task])
            restored = task_store.load()[0]
            self.addCleanup(task_store.save, [])
            if len(pick)>1:
                path = Path(restored.sidecars[0]); path.unlink(); path.write_bytes(b'other')
            manager._download_gallery(restored)
            self.assertEqual(restored.status, core.EXISTS, restored.error)
            d.task_changed(restored)
        records = d.history.recent()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['size'], 15)
        self.assertEqual(len(d.outputs(f"video:{records[0]['id']}")),3)

    def test_original_during_burn(self):
        d = self.d
        d.download_video(dict(self.request, burn=True))
        t = d.manager.tasks[0]
        path = d.folder / 'movie.mp4'
        path.write_bytes(b'original')
        t.filepath = str(path)
        t.status = core.MERGING
        d.task_changed(t)
        t.original_ready = True
        d.task_changed(t)
        with files.open_file(d.folder, *d.artifact(f'/api/files/original/{t.id}')) as (file, _):
            self.assertEqual(file.read(), b'original')
        t.status = core.FAILED
        d.task_changed(t)
        self.assertFalse(d.originals)

    def test_ass_and_source_cadence(self):
        require_burn(self)
        d = self.d
        d.accounts = Mock()
        manager = core.DownloadManager(lambda:d.settings, d.task_changed, Mock())
        self.addCleanup(manager.shutdown)
        for burn, fps in ((False,0), (True,0), (True,60), (True,120)):
            with self.subTest(burn=burn, fps=fps):
                d.settings.burn_danmaku = not burn
                d.download_video(dict(self.request, burn=burn, fps=fps, keep=True))
                t = d.manager.tasks[-1]
                base = str(d.folder / str(t.id))
                t.status, t.filepath = core.MERGING, base + '.mp4'
                subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i','testsrc2=s=320x240:r=24000/1001',
                                '-t','1','-c:v','libx264',t.filepath],check=True)
                with tempfile.TemporaryDirectory(dir=d.folder) as tmp:
                    xml = Path(tmp)/'data.xml'
                    xml.write_text('<i><d p="0.01,5,25,16777215,1,0,1,1">TideHaul</d></i>')
                    manager._convert_danmaku(t,base,d.settings,str(xml),str(xml.with_suffix('.ass')))
                self.assertEqual(bool(t.burned_path), burn, t.note)
                manager._finish(t)
                d.task_changed(t)
                outputs = d.outputs('video:' + str(d.records[t.id]))
                self.assertEqual({Path(i['name']).suffix for i in outputs}, {'.ass','.xml'} | ({'.mp4'} if burn else set()))
                if burn:
                    rate = subprocess.check_output(['ffprobe','-v','error','-show_entries','stream=avg_frame_rate',
                                                    '-of','csv=p=0',t.burned_path], text=True).strip()
                    self.assertEqual(rate, f'{fps}/1' if fps else '24000/1001')


if __name__ == '__main__':
    unittest.main()
