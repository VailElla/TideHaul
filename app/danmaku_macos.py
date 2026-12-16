"""macOS 弹幕版硬件编码。AV1 解码能力不等于硬件编码能力。"""


def candidates(cap_kbps):
    # GOP 60 减少高帧率下关键帧抢占的码率；HEVC 用速度优先的质量模式，不混用平均码率。
    common = [
        '-allow_sw:v:0', '0', '-pix_fmt:v:0', 'yuv420p', '-g:v:0', '60',
        '-maxrate:v:0', f'{cap_kbps}k', '-bufsize:v:0', f'{cap_kbps * 2}k',
    ]
    return {
        'h264_videotoolbox': [
            '-c:v:0', 'h264_videotoolbox', '-profile:v:0', 'high',
            '-b:v:0', f'{min(4500, cap_kbps)}k', *common,
        ],
        'hevc_videotoolbox': [
            '-c:v:0', 'hevc_videotoolbox', '-profile:v:0', 'main',
            '-prio_speed:v:0', '1', '-q:v:0', '50', *common,
        ],
    }
