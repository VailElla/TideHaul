"""离线参数测试；在 Mac 上用 TIDEHAUL_TEST_VT=1 另测带 libass 的 FFmpeg 和真实硬件。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.danmaku import to_ass
from app.danmaku_macos import candidates
from app import danmaku_encoders


class VideoToolboxTests(unittest.TestCase):
    def test_main_stream_only(self):
        for cap in (3000, 9156, 16000):
            options = candidates(cap)
            self.assertEqual(set(options), {'h264_videotoolbox', 'hevc_videotoolbox'})
            args = options['hevc_videotoolbox']
            hevc = dict(zip(args[::2], args[1::2], strict=True))
            self.assertTrue(all(key.endswith(':v:0') for key in hevc))
            self.assertEqual(hevc['-allow_sw:v:0'], '0')
            self.assertEqual(hevc['-profile:v:0'], 'main')
            self.assertEqual(hevc['-prio_speed:v:0'], '1')
            self.assertEqual(hevc['-q:v:0'], '50')
            self.assertEqual(hevc['-maxrate:v:0'], f'{cap}k')
            self.assertNotIn('-b:v:0', hevc)
            self.assertNotIn('-realtime:v:0', hevc)
            args = options['h264_videotoolbox']
            opts = dict(zip(args[::2], args[1::2], strict=True))
            self.assertTrue(all(key.endswith(':v:0') for key in opts))
            self.assertEqual(opts['-c:v:0'], 'h264_videotoolbox')
            self.assertEqual(opts['-allow_sw:v:0'], '0')
            self.assertEqual(opts['-pix_fmt:v:0'], 'yuv420p')
            self.assertEqual(opts['-g:v:0'], '60')
            self.assertEqual(opts['-b:v:0'], f'{min(4500, cap)}k')
            self.assertEqual(opts['-maxrate:v:0'], f'{cap}k')
            self.assertEqual(opts['-bufsize:v:0'], f'{cap * 2}k')

    @unittest.skipUnless(os.environ.get('TIDEHAUL_TEST_VT') == '1', '需启用 VideoToolbox 实机测试')
    def test_hardware_burn(self):
        with tempfile.TemporaryDirectory() as tmp:
            ass = to_ass([(0, 5, 25, 0xFFFFFF, '中文弹幕')])
            Path(tmp, 'dm.ass').write_text(ass, encoding='utf-8-sig')
            for codec in ('h264', 'hevc'):
                self.check_frames(codec, tmp)

    def check_frames(self, codec, tmp):
        for fps, rate, frames in [(0, '30000/1001', 15), (60, '60/1', 30), (120, '120/1', 60)]:
            with self.subTest(codec=codec, fps=fps):
                output = f'{codec}-{fps}.mp4'
                timing = danmaku_encoders.timing(codec + '_videotoolbox', fps)
                filters = (f'fps={fps},' if fps else '') + 'ass=dm.ass'
                subprocess.run([
                    'ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
                    'color=black:s=640x360:r=30000/1001:d=0.5', '-filter:v:0', filters,
                    *timing, *danmaku_encoders.candidates(9156)[codec + '_videotoolbox'], output,
                ], check=True, cwd=tmp, timeout=15)
                info = json.loads(subprocess.check_output([
                    'ffprobe', '-v', 'error', '-show_streams', '-of', 'json', output,
                ], cwd=tmp, timeout=10))['streams'][0]
                self.assertEqual(info['codec_name'], codec)
                self.assertEqual(info['codec_tag_string'], 'avc1' if codec == 'h264' else 'hvc1')
                self.assertEqual(info['pix_fmt'], 'yuv420p')
                self.assertEqual(info['avg_frame_rate'], rate)
                self.assertEqual(int(info['nb_frames']), frames)
                # 黑底上必须确实有字；仅检查编码器返回值容易漏掉空白输出。
                pixels = subprocess.check_output([
                    'ffmpeg', '-v', 'error', '-nostdin', '-i', output, '-frames:v', '1',
                    '-pix_fmt', 'gray', '-f', 'rawvideo', '-',
                ], cwd=tmp, timeout=10)
                self.assertGreater(sum(value > 120 for value in pixels), 40)


if __name__ == '__main__':
    unittest.main()
