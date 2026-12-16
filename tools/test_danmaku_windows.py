"""Offline option checks and an opt-in real Windows burn test.

Set TIDEHAUL_TEST_WINDOWS_ENCODERS to a comma-separated list of required
encoders on a machine with FFmpeg and FFprobe on PATH, e.g. h264_nvenc,h264_qsv.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import danmaku, danmaku_windows


class WindowsEncoders(unittest.TestCase):
    def test_stream_scoped_rates(self):
        for cap in (3000, 9156, 16000):
            candidates = danmaku_windows.candidates(cap)
            self.assertEqual(set(candidates), {'h264_nvenc', 'h264_qsv', 'h264_amf'})
            for name, args in candidates.items():
                with self.subTest(name=name, cap=cap):
                    options = dict(zip(args[::2], args[1::2]))
                    self.assertEqual(len(args), 2 * len(options))
                    self.assertTrue(all(k.endswith(':v:0') for k in options))
                    self.assertEqual(options['-c:v:0'], name)
                    self.assertEqual(options['-pix_fmt:v:0'], 'nv12' if name == 'h264_qsv' else 'yuv420p')
                    self.assertEqual(options['-b:v:0'], f'{min(cap, 4500)}k')
                    self.assertEqual(options['-maxrate:v:0'], f'{cap}k')
                    self.assertEqual(options['-bufsize:v:0'], f'{2 * cap}k')

    @unittest.skipUnless(os.environ.get('TIDEHAUL_TEST_WINDOWS_ENCODERS'), 'Windows hardware test not requested')
    def test_real_burn(self):
        ffmpeg = shutil.which('ffmpeg')
        self.assertIsNotNone(ffmpeg)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, 'source.mp4')
            ass = Path(tmp, 'test.ass')
            ass.write_text(danmaku.to_ass([(0, 5, 32, 0xffffff, '弹幕 Test')]), encoding='utf-8')
            subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=size=640x360:rate=24:duration=1',
                            '-f', 'lavfi', '-i', 'sine=duration=1', '-c:v', 'libx264', '-c:a', 'aac', str(source)],
                           check=True, timeout=20, creationflags=danmaku._LOW_PRIORITY)
            for name in os.environ['TIDEHAUL_TEST_WINDOWS_ENCODERS'].split(','):
                for fps in (0, 60, 120):
                    with self.subTest(name=name, fps=fps):
                        output = Path(tmp, f'{name}-{fps}.mp4')
                        selected = []
                        danmaku.burn(ffmpeg, source, ass, output, fps=fps, encoder=name, on_encoder=selected.append)
                        self.assertEqual(selected, [name])
                        streams = json.loads(subprocess.check_output([
                            'ffprobe', '-v', 'error', '-show_entries', 'stream=codec_name,r_frame_rate,nb_frames',
                            '-of', 'json', str(output)], timeout=20))['streams']
                        self.assertEqual([s['codec_name'] for s in streams], ['h264', 'aac'])
                        self.assertEqual(streams[0]['r_frame_rate'], f'{fps or 24}/1')
                        self.assertEqual(int(streams[0]['nb_frames']), fps or 24)


if __name__ == '__main__':
    unittest.main()
