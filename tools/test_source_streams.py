"""Source stream selection, format loss and real ffmpeg merge checks without public network access."""
import functools
import http.server
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_state = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_state.cleanup)
os.environ['no_proxy'] = os.environ['NO_PROXY'] = '127.0.0.1,localhost,::1'
os.environ['TIDEHAUL_DATA_ROOT'] = _state.name
from app import core
from app.config import CODEC_PREFERENCES
from web.server import Downloads


CODECS = [('av1', 'av01', 'libsvtav1', 'av1'), ('h265', 'hvc1', 'libx265', 'hevc'),
          ('vp9', 'vp09', 'libvpx-vp9', 'vp9'), ('h264', 'avc1', 'libx264', 'h264')]


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def sample(url):
    formats = [{'url': url + k + '.mp4', 'format_id': k, 'vcodec': name, 'acodec': 'none',
                'protocol': 'http', 'ext': 'mp4', 'width': 320, 'height': 240, 'tbr': 512 + i}
               for i, (k, name, _, _) in enumerate(CODECS)]
    formats.append({'url': url + 'audio.m4a', 'format_id': 'audio', 'vcodec': 'none', 'acodec': 'mp4a.40.2',
                    'protocol': 'http', 'ext': 'm4a', 'abr': 96})
    return {'formats': formats, 'title': 'sample', 'id': 'example', 'duration': 1, 'webpage_url': url,
            'extractor': 'generic', 'extractor_key': 'Generic'}


class SourceTest(unittest.TestCase):
    def test_auto_fallback_vs_explicit_choice(self):
        info = sample('https://example.org/')
        for pref in CODEC_PREFERENCES:
            auto = core.build_options(info, pref)[0]
            self.assertFalse(auto.pinned_codec)
            if pref in ('av1', 'h265', 'vp9', 'h264'):
                self.assertEqual(auto.format, pref + '+audio')
        opts = core.build_options(info, native=True)
        self.assertCountEqual([o.pinned_codec for o in opts], [k for k, *_ in CODECS])
        pin = next(o for o in opts if o.pinned_codec == 'av1')
        core.check_source(pin, info)
        info['formats'][0]['vcodec'] = 'vp09'
        with self.assertRaisesRegex(ValueError, 'AV1'):
            core.check_source(pin, info)
        del info['formats'][0]
        with self.assertRaisesRegex(ValueError, 'AV1'):
            core.check_source(pin, info)
        self.assertEqual(core.build_options(info, 'av1')[0].format, 'h264+audio')

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Requires ffmpeg and ffprobe')
    def test_merge_and_probe(self):
        encoders = subprocess.check_output(['ffmpeg', '-hide_banner', '-encoders'], text=True)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=tmp))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            info = sample(f'http://127.0.0.1:{server.server_port}/')
            def make(name, source, codec):
                subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', source, '-t', '1', '-c', codec,
                                str(root / name)], capture_output=True, check=True)

            make('audio.m4a', 'sine=frequency=500', 'aac')
            dl = Downloads(root / 'out', root / 'absent')
            dl.settings.embed_cover = False
            dl.settings.proxy = ""
            self.addCleanup(dl.close)
            with mock.patch.object(core, 'extract', return_value=info):
                jid = dl.submit({'text': info['webpage_url']})['ids'][0]
                self.wait(lambda: dl.jobs[jid]['view']['state'] != 'pending')
            job = dl.jobs[jid]['view']
            self.assertEqual(job['state'], 'ready', job)
            dl.preferences({'values': {'codec_preference': 'vp9'}})
            video = dl.jobs[jid]['view']['videos'][0]
            self.assertEqual(video['options'][0]['format'], 'vp9+audio')
            for key, _, encoder, expected in CODECS:
                with self.subTest(codec=key):
                    if encoder not in encoders:
                        self.skipTest(encoder + ' encoder unavailable')
                    make(key + '.mp4', 'color=size=320x240:rate=4', encoder)
                    i, option = next((i, o) for i, o in enumerate(video['options']) if o['pinned'] == key)
                    dl.download_video({'job': jid, 'video': 0, 'quality': i, 'format': option['format'], 'pinned': key})
                    task = dl.manager.tasks[-1]
                    self.wait(lambda: not task.active)
                    self.assertEqual(task.status, core.DONE, (task.error, task.error_raw))
                    codecs = subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_name',
                                                      '-of', 'csv=p=0', task.filepath], text=True).splitlines()
                    self.assertCountEqual(codecs, [expected, 'aac'])
                    self.wait(lambda: bool(dl.overview()['history']))
                    self.assertIn('download', dl.overview()['history'][0])
                    print('Source', key, '→', ', '.join(codecs))

    def wait(self, ready):
        end = time.monotonic() + 30
        while not ready():
            self.assertLess(time.monotonic(), end)
            time.sleep(.05)


if __name__ == '__main__':
    unittest.main()
