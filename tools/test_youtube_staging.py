"""Offline checks for YouTube metadata selection and owned subtitle staging."""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_state = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_state.cleanup)
os.environ['TIDEHAUL_DATA_ROOT'] = _state.name
from app import core, task_store
from app.config import Settings


class YouTubeStagingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=_state.name)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.settings = Settings(save_subs=True, embed_subs=False)
        self.manager = core.DownloadManager(lambda: self.settings, mock.Mock(), mock.Mock())
        self.addCleanup(self.manager.shutdown)
        self.url = 'https://www.youtube.com/watch?v=example1234'
        self.info = {'id': 'v', 'title': 'clip', 'ext': 'mp4', 'extractor_key': 'Youtube',
                     'webpage_url': self.url, 'subtitles': {'en': [{'ext': 'srt', 'data': 'caption'}]}}
        option = core.QualityOption('Video', '1080p', '137+140', 'video')
        video = core.ParsedVideo(self.url, self.info, 'clip', 'YouTube', 30, '', [option])
        self.task = core.DownloadTask(video, option, str(self.folder))
        self.target = self.folder / 'clip.mp4'
        self.sub = self.folder / 'clip.en.srt'
        self.task._expected_name = str(self.target)
        self.ydl = mock.Mock(cookiejar=[])

    def test_metadata_avoids_unselected_hls_and_keeps_fallback(self):
        parser = core.Parser(lambda: self.settings, mock.Mock())
        self.addCleanup(parser.pool.shutdown)
        self.addCleanup(parser.slow.shutdown)
        with mock.patch.object(core, 'extract', return_value=self.info) as extract, \
                mock.patch.object(core, 'ensure_js_runtime'), mock.patch.object(core, 'site_cookies_fresh'), \
                mock.patch.object(parser, '_make', return_value=mock.Mock(options=[])):
            for url in ('https://example.invalid/video', self.url):
                parser._run(url, mock.Mock(), mock.Mock(), None, probe=False)
                opts = extract.call_args.args[0]
                if url != self.url:
                    self.assertNotIn('format', opts)
        self.assertEqual(self.manager._build_opts(self.task, core._Logger())['format'], '137+140')
        video = dict(format_id='137', ext='mp4', protocol='https', vcodec='avc1', acodec='none')
        audio = dict(format_id='140', ext='m4a', protocol='https', vcodec='none', acodec='mp4a')
        hls = dict(video, format_id='616', protocol='m3u8_native', acodec='mp4a', __needs_testing=True)
        with core.probe_ydl(opts) as ydl, mock.patch.object(ydl, 'dl', return_value=(True, True)) as dl:
            choices = [audio, video, hls]
            self.assertEqual(ydl._select_formats(choices, ydl.format_selector)[0]['format_id'], '137+140')
            self.assertEqual(len(choices), 3)
            dl.assert_not_called()
            self.assertEqual(ydl._select_formats([hls], ydl.format_selector)[0]['format_id'], '616')
            self.assertTrue(dl.called)

    def test_only_enabled_vod(self):
        for obj, attr, value in [(self.task, 'save_subs', False), (self.task, 'section', (1, 2)),
                                 (self.settings, 'save_subs', False), (self.settings, 'sub_langs', 'all'),
                                 (self.settings, 'cookie_mode', 'file'), (self.task.option, 'kind', 'audio')]:
            with self.subTest(attr=attr), mock.patch.object(obj, attr, value):
                self.assertIsNone(self.manager._prefetch_subtitles(self.task, self.info, self.ydl))
        with mock.patch.object(self.ydl, 'cookiejar', [mock.Mock(domain='.youtube.com')]):
            self.assertIsNone(self.manager._prefetch_subtitles(self.task, self.info, self.ydl))
        for info in (dict(self.info, extractor_key='Generic'), dict(self.info, subtitles={}),
                     dict(self.info, subtitles={'danmaku': [{}], 'en': [{}]})):
            self.assertIsNone(self.manager._prefetch_subtitles(self.task, info, self.ydl))

    def simulate(self, result, fetch):
        with mock.patch.object(core, 'new_ydl') as new, mock.patch.object(self.manager, '_fetch_extras', side_effect=fetch) as sub:
            ydl = new.return_value.__enter__.return_value
            ydl.prepare_filename.return_value = str(self.target)
            ydl.process_ie_result.side_effect = result
            self.manager._download(self.task)
            self.assertEqual(sub.call_count, 1)

    def test_stage_then_publish_without_clobber(self):
        ready = threading.Event()
        def fetch(stem, *_):
            Path(stem + '.en.srt').write_text('fresh')
            ready.set()
        def result(*a, **kw):
            self.assertTrue(ready.wait(3))
            self.assertFalse(self.sub.exists())
            self.target.write_bytes(b'video')
            return {'filepath': str(self.target)}
        self.simulate(result, fetch)
        self.assertEqual(self.task.status, core.DONE, self.task.error)
        self.assertEqual(self.sub.read_text(), 'fresh')
        self.assertEqual(self.task.sidecars, [str(self.sub)])
        self.assertFalse(list(self.folder.glob('.extras-*')))

    def test_staged_subtitle_respects_existing_attachment(self):
        self.sub.write_text('owned')

        def fetch(stem, *_):
            Path(stem + '.en.srt').write_text('fresh')

        def result(*a, **kw):
            self.target.write_bytes(b'video')
            return {'filepath': str(self.target)}

        self.simulate(result, fetch)
        self.assertEqual(self.task.status, core.DONE, self.task.error)
        self.assertEqual(self.sub.read_text(), 'owned')
        self.assertFalse(self.task.sidecars)
        self.assertFalse(list(self.folder.glob('.extras-*')))

    def test_cancel_does_not_wait_or_publish(self):
        release, started = threading.Event(), threading.Event()
        waited = threading.Event()
        def fetch(stem, *_):
            started.set()
            if not release.wait(4):
                waited.set()
            Path(stem + '.en.srt').write_text('discard')
        def cancel(*a, **kw):
            self.assertTrue(started.wait(3))
            self.task._stop = 'cancel'
            raise core.yt().DownloadCancelled()
        try:
            self.simulate(cancel, fetch)
            self.assertEqual(self.task.status, core.CANCELED)
        finally:
            release.set()
            self.manager.shutdown()
        self.assertFalse(list(self.folder.glob('.extras-*')))
        self.assertFalse(self.sub.exists())
        self.assertFalse(waited.is_set())

    def test_cancel_while_waiting_does_not_publish_or_delete_video(self):
        release = threading.Event()
        started = threading.Event()
        def fetch(stem, *_):
            started.set()
            release.wait(4)
            Path(stem + '.en.srt').write_text('discard')
        def result(*a, **kw):
            self.assertTrue(started.wait(2))
            self.target.write_bytes(b'video')
            return {'filepath': str(self.target)}
        def on_stage(task):
            if task.status == core.MERGING and not task._stop:
                self.manager.cancel(task)
        self.manager.on_update = on_stage
        try:
            self.simulate(result, fetch)
            self.assertEqual(self.task.status, core.CANCELED)
            self.assertEqual(self.target.read_bytes(), b'video')
        finally:
            release.set()
            self.manager.shutdown()
        self.assertFalse(self.sub.exists())
        self.assertFalse(list(self.folder.glob('.extras-*')))

    def test_cancel_reused_inode_and_clock_tick(self):
        with mock.patch.object(core.DownloadManager, '_cleanup_stamp', return_value=[1, 42, 7, 8, 8]):
            self.test_cancel_ownership_survives_pause_restart_and_replacement()

    def test_cancel_does_not_adopt_legacy_marks(self):
        part = self.folder / 'clip.mp4.part'
        part.write_bytes(b'partial')
        self.task._owned_partials[str(part)] = self.manager._cleanup_stamp(part.stat())
        self.task.status = core.PAUSED
        self.addCleanup(task_store.save, [])
        task_store.save([self.task])
        restored, = task_store.load()
        self.manager.cancel(restored)
        self.assertEqual(part.read_bytes(), b'partial')

    def test_cancel_ownership_survives_pause_restart_and_replacement(self):
        self.info['formats'] = [dict(format_id='137', ext='mp4'), dict(format_id='140', ext='m4a')]
        self.settings.save_subs = False
        prior, part = self.folder / 'clip.f140.m4a', self.folder / 'clip.f137.mp4.part'
        prior.write_bytes(b'library')
        self.addCleanup(task_store.save, [])
        with mock.patch.object(core, 'new_ydl') as new:
            ydl = new.return_value.__enter__.return_value
            ydl.prepare_filename.return_value = str(self.target)
            for restart, resume, replace in [(True, True, False), (True, False, False), (False, False, True),
                                              (True, False, True), (True, True, True), (False, False, False),
                                              (False, True, False), (False, True, True)]:
                with self.subTest(restart=restart, resume=resume, replace=replace):
                    part.unlink(missing_ok=True)
                    t = core.DownloadTask(self.task.video, self.task.option, str(self.folder))
                    def paused(*args, **kwargs):
                        part.write_bytes(b'partial')
                        t.downloaded = 7
                        t._stop = 'pause'
                        raise core.yt().DownloadCancelled()
                    ydl.process_ie_result.side_effect = paused
                    self.manager._download(t)
                    self.assertEqual(t.status, core.PAUSED, t.error)
                    if restart:
                        task_store.save([t])
                        t, = task_store.load()
                    if replace:
                        part.unlink()
                        part.write_bytes(b'another')
                    if resume:
                        def cancel(*args, **kwargs):
                            t._stop = 'cancel'
                            raise core.yt().DownloadCancelled()
                        ydl.process_ie_result.side_effect = cancel
                        t.status, t._stop = core.RUNNING, None
                        self.manager._download(t)
                    else:
                        self.manager.cancel(t)
                    self.assertEqual(t.status, core.CANCELED, t.error)
                    self.assertEqual(prior.read_bytes(), b'library')
                    if replace:
                        self.assertEqual(part.read_bytes(), b'another')
                    else:
                        self.assertFalse(part.exists())

    def test_only_exact_selected_stream_partials_removed(self):
        self.info['formats'] = [dict(format_id='137',ext='mp4'), dict(format_id='140',ext='m4a')]
        keep = ['clip.fr.srt','clip.mp4','clip2.mp4.part','clip.f138.mp4','clip.f137.srt',
                'clip.f137.mp4.part-Frag9.backup','clip.sub.mp4.part','clip.f140.m4a']
        drop = ['clip.f137.mp4','clip.mp4.part','clip.f140.m4a.part-Frag2','clip.mp4.part.vdstate.tmp']
        for x in keep + drop:
            (self.folder/x).write_bytes(b'x')
        self.task._owned_partials = {str(self.folder / name): self.manager._file_mark(self.task, self.folder / name)
                                     for name in drop}
        self.manager._cleanup_partial(self.task)
        self.assertCountEqual([x.name for x in self.folder.iterdir()],keep)

    def test_failure_preserves_existing_subtitle_and_video(self):
        self.sub.write_text('owned')
        def result(*a, **kw):
            self.target.write_bytes(b'video')
            return {'filepath': str(self.target)}
        self.simulate(result, OSError('no captions'))
        self.assertEqual(self.task.status, core.DONE, self.task.error)
        self.assertEqual(self.sub.read_text(), 'owned')
        self.assertEqual(self.target.read_bytes(), b'video')
        self.assertFalse(self.task.sidecars)
        self.assertFalse(list(self.folder.glob('.extras-*')))


if __name__ == '__main__':
    unittest.main()
