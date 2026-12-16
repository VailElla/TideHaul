"""Windows H.264 candidates. The caller probes each on the actual device."""


def candidates(cap_kbps: int) -> dict[str, list[str]]:
    # Let libass render on the CPU. QSV takes NV12 system-memory frames;
    # NVENC and AMF also take planar 4:2:0, avoiding a needless conversion.
    # Use VBR with room for bursts of text. Limit options to the main video
    # stream so attached pictures can still be copied unmodified.
    target = min(4500, cap_kbps)
    rate = ['-b:v:0', f'{target}k', '-maxrate:v:0', f'{cap_kbps}k', '-bufsize:v:0', f'{cap_kbps * 2}k']
    return {
        'h264_nvenc': ['-c:v:0', 'h264_nvenc', '-pix_fmt:v:0', 'yuv420p',
                       '-preset:v:0', 'p4', '-rc:v:0', 'vbr', *rate],
        # Low-power mode plus extended rate control keeps text clearer at high fps.
        'h264_qsv': ['-c:v:0', 'h264_qsv', '-pix_fmt:v:0', 'nv12',
                     '-preset:v:0', 'fast', '-low_power:v:0', '1', '-extbrc:v:0', '1', *rate],
        'h264_amf': ['-c:v:0', 'h264_amf', '-pix_fmt:v:0', 'yuv420p',
                     '-quality:v:0', 'balanced', '-rc:v:0', 'vbr_peak', *rate],
    }
