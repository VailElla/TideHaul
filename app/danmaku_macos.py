"""macOS 弹幕版视频编码参数。试编、回退和时间轴由公共烧录流程处理。"""


def candidates(cap_kbps):
    # 与其他平台对齐平均码率；将默认的 12 帧 GOP 放宽至 60 帧，减少高帧率下关键帧抢占的码率。
    # 只给主画面设参数，不改封面。硬件不可用时应由调用方明确回退到 x264。
    target = min(4500, cap_kbps)
    return {
        'h264_videotoolbox': [
            '-c:v:0', 'h264_videotoolbox', '-allow_sw:v:0', '0',
            '-profile:v:0', 'high', '-pix_fmt:v:0', 'yuv420p', '-g:v:0', '60',
            '-b:v:0', f'{target}k', '-maxrate:v:0', f'{cap_kbps}k', '-bufsize:v:0', f'{cap_kbps * 2}k',
        ],
    }
