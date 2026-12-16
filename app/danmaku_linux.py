"""Linux hardware encoders. The common burn path verifies candidates with a real encode."""
import glob
import os


def _render_device():
    return next((p for p in sorted(glob.glob('/dev/dri/renderD*')) if os.access(p, os.R_OK | os.W_OK)), None)


def candidates(cap_kbps):
    options = {}
    render, nvidia = _render_device(), os.path.exists('/dev/nvidiactl')
    for codec in ('h264', 'hevc', 'av1'):
        bitrate = min(3200 if codec == 'av1' else 4500, cap_kbps)
        rates = ['-b:v:0', f'{bitrate}k', '-maxrate:v:0', f'{cap_kbps}k', '-bufsize:v:0', f'{cap_kbps * 2}k']
        if render:
            options[f'{codec}_vaapi'] = ['-c:v:0', f'{codec}_vaapi', *rates]
            options[f'{codec}_qsv'] = ['-c:v:0', f'{codec}_qsv', '-low_power:v:0', '1', *rates]
        if nvidia:
            options[f'{codec}_nvenc'] = ['-c:v:0', f'{codec}_nvenc', '-pix_fmt:v:0', 'yuv420p',
                                        '-preset:v:0', 'p1' if codec == 'av1' else 'p4', '-rc:v:0', 'vbr', *rates]
    return options


def pre_input(encoder):
    if encoder.endswith('_vaapi'):
        return ['-init_hw_device', f'vaapi=va:{_render_device()}', '-filter_hw_device', 'va']
    if encoder.endswith('_qsv'):
        return ['-init_hw_device', f'qsv=qs:hw,child_device={_render_device()}', '-filter_hw_device', 'qs']
    return []


def filter_suffix(encoder):
    return ',format=nv12,hwupload=extra_hw_frames=32' if encoder.endswith(('_vaapi', '_qsv')) else ''
