"""Only expose encoder names which can really encode an ASS sample on this host."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

from . import danmaku

# This allowlist is independent of the dispatcher's own OS. Workers still have
# to probe the full ASS → MP4 path before advertising any of these encoders.
CODECS = {'h264': 'H.264', 'av1': 'AV1', 'hevc': 'HEVC'}
TAGS = {'h264': 'avc1', 'av1': 'av01', 'hevc': 'hvc1'}
ENCODER_CODEC = {f'{codec}_{backend}': codec for codec in CODECS for backend in ('nvenc', 'qsv', 'vaapi')}
SUPERFAST = 'libx264_superfast'
SOFTWARE = {'libx264', SUPERFAST}
ENCODER_CODEC[SUPERFAST] = 'h264'
ENCODER_CODEC.update(libx264='h264', h264_amf='h264', h264_videotoolbox='h264', hevc_videotoolbox='hevc')


# Longer ASS runs on matching hardware are more representative than a cold
# 2-second trial. Never infer support from the model or send its name over RPC.
MEASURED = {'h264_vaapi', 'hevc_videotoolbox', 'av1_nvenc', SUPERFAST}


def measured_preference(options):
    def query(*command):
        return subprocess.run(command, check=True, capture_output=True, text=True, timeout=3,
                              creationflags=danmaku._NO_WINDOW).stdout.strip()

    try:
        if 'hevc_videotoolbox' in options and sys.platform == 'darwin':
            if query('/usr/sbin/sysctl', '-n', 'machdep.cpu.brand_string') == 'Apple M4 Pro':
                return 'hevc_videotoolbox'
        if 'av1_nvenc' in options and (smi := shutil.which('nvidia-smi')):
            # Do not assume which GPU FFmpeg used on a mixed-GPU host.
            models = query(smi, '--query-gpu=name', '--format=csv,noheader').splitlines()
            if set(models) == {'NVIDIA GeForce RTX 4070 Ti SUPER'}:
                return 'av1_nvenc'
        if 'h264_vaapi' in options and sys.platform.startswith('linux'):
            cpu = Path('/proc/cpuinfo').read_text(errors='replace')
            if re.search(r'^model name\s*:\s*Intel(?:\(R\))? N100\s*$', cpu, re.M):
                return 'h264_vaapi'
    except (OSError, subprocess.SubprocessError, UnicodeError):
        pass
    return None


def platform_module():
    if sys.platform == 'darwin':
        from . import danmaku_macos as module
    elif os.name == 'nt':
        from . import danmaku_windows as module
    elif sys.platform.startswith('linux'):
        from . import danmaku_linux as module
    else:
        return None
    return module


def candidates(cap):
    module = platform_module()
    encoders = module.candidates(cap) if module else {}
    encoders['libx264'] = ['-c:v:0', 'libx264', '-preset', 'faster', '-crf', '23', '-maxrate', f'{cap}k',
                           '-bufsize', f'{cap * 2}k', '-pix_fmt:v:0', 'yuv420p']
    if 'hevc_videotoolbox' in encoders:
        encoders[SUPERFAST] = ['superfast' if arg == 'faster' else arg for arg in encoders['libx264']]
    for name, args in encoders.items():
        args.extend(['-tag:v:0', TAGS[ENCODER_CODEC[name]]])
    return encoders


def filters(encoder, fps):
    module = platform_module()
    pre = getattr(module, 'pre_input', lambda _: [])(encoder)
    suffix = getattr(module, 'filter_suffix', lambda _: '')(encoder)
    return pre, (f'fps={fps},' if fps else '') + 'ass=dm.ass' + suffix


def timing(encoder, fps):
    if fps:
        return []
    args = ['-fps_mode:v:0', 'passthrough']
    if encoder in ('hevc_videotoolbox', SUPERFAST):
        args += ['-enc_time_base:v:0', 'demux']
    return args


def probe(ffmpeg):
    return capabilities(ffmpeg)[0]


def _trial(ffmpeg, folder, name, args, *, timed=True):
    seconds = 2 if timed else 0.1
    pre, filt = filters(name, 0)
    cmd = [str(ffmpeg), '-nostdin', '-v', 'error', '-y', *pre, '-f', 'lavfi', '-i',
           f'testsrc2=size=1280x720:rate=30:duration={seconds}', '-filter:v:0', filt,
           *timing(name, 0), *args, 'test.mp4']
    flags = danmaku._NO_WINDOW | danmaku._LOW_PRIORITY
    try:
        if timed:
            start = time.monotonic()
        subprocess.run(cmd, cwd=folder, capture_output=True, check=True, timeout=20, creationflags=flags)
        speed = round(60 / (time.monotonic() - start), 2) if timed else 0
        width, height, rate, length, codec, fmt = media(ffmpeg, Path(folder, 'test.mp4'))
        if ((width, height, rate) != (1280, 720, 30) or not abs(length - seconds) < .05
                or codec != ENCODER_CODEC[name] or 'mp4' not in fmt):
            return None
        return speed
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, ZeroDivisionError):
        return None


def capabilities(ffmpeg):
    """Zero means verified, not timed. Never estimate throughput from a smoke test."""
    options = candidates(4500)
    preferred = measured_preference(options)
    speeds = {}
    with tempfile.TemporaryDirectory() as folder:
        sample = danmaku.parse_xml('<i><d p="0,1,32,16777215">弹幕 Test</d></i>')
        Path(folder, 'dm.ass').write_text(danmaku.to_ass(sample), encoding='utf-8')
        # On the matched Mac, the full-length speed and low-CPU winners differ.
        # Other devices don't inherit this software preset or its ranking.
        if preferred != 'hevc_videotoolbox':
            options.pop(SUPERFAST, None)
        for name in sorted(options, key=lambda n: (n != preferred, n in SOFTWARE, n == 'libx264')):
            timed = name == SUPERFAST or (preferred not in speeds and (name not in SOFTWARE or not speeds))
            speed = _trial(ffmpeg, folder, name, options[name], timed=timed)
            if speed is not None:
                speeds[name] = speed
    if SUPERFAST in speeds:
        return speeds, SUPERFAST
    return speeds, preferred if preferred in speeds else None


def media(ffmpeg, video):
    ffprobe = Path(ffmpeg).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe')
    cmd = [str(ffprobe), '-v', 'error', '-protocol_whitelist', 'file', '-select_streams', 'V:0',
           '-show_entries', 'stream=codec_name,width,height,avg_frame_rate:format=duration,format_name',
           '-of', 'json', str(video)]
    data = json.loads(subprocess.run(cmd, check=True, capture_output=True, timeout=20,
                                     creationflags=danmaku._NO_WINDOW).stdout)
    stream = data['streams'][0]
    return (stream['width'], stream['height'], float(Fraction(stream['avg_frame_rate'])),
            float(data['format']['duration']), stream['codec_name'], data['format']['format_name'])


def subtitles(ffmpeg, video):
    """Inspect actual in-file tracks, including on resumed jobs without in-memory embed flags."""
    ffprobe = Path(ffmpeg).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe')
    cmd = [str(ffprobe), '-v', 'error', '-protocol_whitelist', 'file', '-select_streams', 's',
           '-show_entries', 'stream=codec_name,nb_frames:stream_tags=language', '-of', 'json', str(video)]
    return json.loads(subprocess.run(cmd, check=True, capture_output=True, timeout=20,
                                     creationflags=danmaku._NO_WINDOW).stdout)['streams']


def verify_subtitles(ffmpeg, source, output):
    original = subtitles(ffmpeg, source)
    if not original:
        return
    rendered = subtitles(ffmpeg, output)
    if len(rendered) != len(original):
        raise RuntimeError('弹幕版字幕轨数量不符，已保留原片')
    for before, after in zip(original, rendered):
        language = before.get('tags', {}).get('language', 'und')
        if (after['codec_name'] != 'mov_text'
                or language not in ('und', after.get('tags', {}).get('language'))
                or (before['codec_name'] == 'mov_text' and int(before.get('nb_frames', 0))
                    > int(after.get('nb_frames', 0)))):
            raise RuntimeError('弹幕版字幕轨校验失败，已保留原片')
