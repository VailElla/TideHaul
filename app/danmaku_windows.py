"""Windows hardware candidates. The caller probes each on the actual device."""


def candidates(cap_kbps: int) -> dict[str, list[str]]:
    # The ASS renderer supplies system-memory frames. Limit all options to
    # the main video so attached pictures can still be copied unmodified.
    encoders = {}
    for codec in ('h264', 'hevc', 'av1'):
        av1 = codec == 'av1'
        target = min(3200 if av1 else 4500, cap_kbps)
        rate = ['-b:v:0', f'{target}k', '-maxrate:v:0', f'{cap_kbps}k', '-bufsize:v:0', f'{cap_kbps * 2}k']
        nvenc = f'{codec}_nvenc'
        encoders[nvenc] = ['-c:v:0', nvenc, '-pix_fmt:v:0', 'yuv420p',
                           '-preset:v:0', 'p1' if av1 else 'p4', '-rc:v:0', 'vbr', *rate]
        qsv = f'{codec}_qsv'
        encoders[qsv] = ['-c:v:0', qsv, '-pix_fmt:v:0', 'nv12', '-preset:v:0', 'fast',
                         '-low_power:v:0', '1', '-extbrc:v:0', '1', *rate]
        if codec == 'h264':
            encoders['h264_amf'] = ['-c:v:0', 'h264_amf', '-pix_fmt:v:0', 'yuv420p',
                                    '-quality:v:0', 'balanced', '-rc:v:0', 'vbr_peak', *rate]
    return encoders
