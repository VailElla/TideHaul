"""Linux H.264 encoders. The common burn path verifies candidates with a real encode."""
import glob
import os


def _render_device():
    return next((p for p in sorted(glob.glob('/dev/dri/renderD*')) if os.access(p, os.R_OK | os.W_OK)), None)


def candidates(cap_kbps):
    options = {}
    bitrate = min(4500, cap_kbps)
    rates = ['-b:v:0', f'{bitrate}k', '-maxrate:v:0', f'{cap_kbps}k', '-bufsize:v:0', f'{cap_kbps * 2}k']
    if _render_device():
        options['h264_vaapi'] = ['-c:v:0', 'h264_vaapi', *rates]
        options['h264_qsv'] = ['-c:v:0', 'h264_qsv', '-low_power:v:0', '1', *rates]
    if os.path.exists('/dev/nvidiactl'):
        options['h264_nvenc'] = ['-c:v:0', 'h264_nvenc', '-pix_fmt:v:0', 'yuv420p', *rates]
    return options


def pre_input(encoder):
    if encoder == 'h264_vaapi':
        return ['-init_hw_device', f'vaapi=va:{_render_device()}', '-filter_hw_device', 'va']
    if encoder == 'h264_qsv':
        return ['-init_hw_device', f'qsv=qs:hw,child_device={_render_device()}', '-filter_hw_device', 'qs']
    return []


def filter_suffix(encoder):
    return ',format=nv12,hwupload=extra_hw_frames=32' if encoder in ('h264_vaapi', 'h264_qsv') else ''
