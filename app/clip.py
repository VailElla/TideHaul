"""只下载视频里的一段（安卓用；电脑版由 ffmpeg 按时间直接读网上的文件，见 core._build_opts 的 download_ranges）。

手机上没有 ffmpeg，但也不用把整个视频下完再剪——两小时的视频只要 30 秒时太费时间和流量：
- 单个文件的直链（B站、YouTube、抖音等大多数）：安卓系统的 MediaExtractor 按时间找到那一段在文件里的位置，
  要哪一块就向 RangeReader 要哪一块，别的不下（Kotlin 那边见 Clip.kt）；
- HLS / DASH 分片：先把分片列表裁到只剩那一段（trim_m3u8 / trim_fragments），再照常下载。
"""
import re
import struct
import threading
import time

from . import fastdl


def label(section):
    """写进文件名、历史记录的起止时间：(83, 125) → '1m23s-2m05s'"""
    def t(sec):
        h, rem = divmod(int(sec), 3600)
        m, s = divmod(rem, 60)
        return f'{h}h{m:02d}m{s:02d}s' if h else f'{m}m{s:02d}s'
    return f'{t(section[0])}-{t(section[1])}'


# ---------------------------------------------------------------- HLS / DASH：把分片列表裁到只剩那一段

_ATTR = re.compile(r'(\d+)(?:@(\d+))?')


def trim_m3u8(text, start, end):
    """HLS 播放列表只留下 [start, end) 秒用得到的分片。
    返回 (新的播放列表, 留下的第一片从整个视频的第几秒开始)；看不懂、直播中的、时间超出范围的返回 None。"""
    if '#EXTM3U' not in text or '#EXT-X-STREAM-INF' in text or '#EXT-X-ENDLIST' not in text:
        return None
    head, segs = [], []
    t, dur, seq = 0.0, None, 0
    key = xmap = rng = None
    tags = []               # 下一片自己的标签（#EXT-X-DISCONTINUITY 等）
    ends = {}               # 每个文件读到哪了：BYTERANGE 没写起点时接着上一片
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if not line.startswith('#'):
            if dur is None:
                return None
            if rng:
                n, at = rng
                at = ends.get(line, 0) if at is None else at
                ends[line] = at + n
                tags.append(f'#EXT-X-BYTERANGE:{n}@{at}')
            segs.append((t, dur, tags, line, key, xmap))
            t += dur
            dur, tags, rng = None, [], None
        elif line.startswith('#EXTINF:'):
            m = re.match(r'#EXTINF:\s*([\d.]+)', line)
            if not m:
                return None
            dur = float(m.group(1))
            tags.append(line)
        elif line.startswith('#EXT-X-KEY'):
            key = None if 'METHOD=NONE' in line else line
        elif line.startswith('#EXT-X-MAP'):
            xmap = line
        elif line.startswith('#EXT-X-BYTERANGE:'):
            m = _ATTR.match(line.split(':', 1)[1].strip())
            if not m:
                return None
            rng = int(m.group(1)), int(m.group(2)) if m.group(2) else None
        elif line.startswith('#EXT-X-MEDIA-SEQUENCE:'):
            seq = int(line.split(':', 1)[1])
        elif line.startswith('#EXT-X-ENDLIST'):
            break
        elif line.startswith('#EXT'):
            (tags if segs or dur is not None or line.startswith(('#EXT-X-DISCONTINUITY', '#EXT-X-PROGRAM')) else head).append(line)
    keep = _pick([(s[0], s[1]) for s in segs], start, end, lead=not any('INDEPENDENT-SEGMENTS' in x for x in head))
    if keep is None:
        return None
    a, b = keep
    # 加密的分片没写 IV 时用序号当 IV：序号要跟着改成留下的第一片原来的
    out = [x for x in head if not x.startswith('#EXT-X-PLAYLIST-TYPE')] + [f'#EXT-X-MEDIA-SEQUENCE:{seq + a}']
    now_key = now_map = None
    for _t, _d, tags, uri, key, xmap in segs[a:b]:
        if key != now_key:
            out.append(key or '#EXT-X-KEY:METHOD=NONE')
            now_key = key
        if xmap != now_map and xmap:
            out.append(xmap)
            now_map = xmap
        out += tags + [uri]
    return '\n'.join(out + ['#EXT-X-ENDLIST', '']), segs[a][0]


def trim_fragments(fragments, start, end):
    """DASH 的分片列表（yt-dlp 的 fragments）只留下用得到的。返回 (新列表, 第一片从第几秒开始)；不知道每片多长的返回 None。"""
    frags = list(fragments or [])
    init = []
    while frags and not frags[0].get('duration'):       # 最前面的是头部信息（没有时长），一定要留
        init.append(frags.pop(0))
    if not frags or len(init) > 1 or any(not f.get('duration') for f in frags):
        return None
    spans, t = [], 0.0
    for f in frags:
        spans.append((t, float(f['duration'])))
        t += float(f['duration'])
    keep = _pick(spans, start, end)
    if keep is None:
        return None
    return init + frags[keep[0]:keep[1]], spans[keep[0]][0]


def _pick(spans, start, end, lead=False):
    """哪几片和 [start, end) 有重叠：(第一片, 最后一片的下一片)。
    lead：往前多留一片——列表没有保证每一片都从关键帧开始时，开头那几帧可能要靠前一片才解得出来"""
    hit = [i for i, (t, d) in enumerate(spans) if t < end and t + d > start]
    if not hit:
        return None
    return max(0, hit[0] - 1) if lead else hit[0], hit[-1] + 1


def mp4_start(path):
    """分片 MP4 里第一帧在整个视频里的时间（秒）：头部的时间单位 + 第一个片段的 tfdt。看不出来返回 None。
    播放列表里写的每片时长是四舍五入过的，视频、音频分开下时用这个对齐，声音和画面才不会错开。"""
    try:
        with open(path, 'rb') as f:
            data = f.read(4 << 20)
    except OSError:
        return None

    def boxes(at, stop):
        while at + 8 <= stop:
            size, name = struct.unpack_from('>I4s', data, at)
            head = 8
            if size == 1 and at + 16 <= stop:
                size, head = struct.unpack_from('>Q', data, at + 8)[0], 16
            if size < head:
                return
            yield name, at + head, min(at + size, stop)
            at += size

    def find(names, at, stop):
        for name, a, b in boxes(at, stop):
            if name == names[0]:
                return (a, b) if len(names) == 1 else find(names[1:], a, b)
        return None

    try:
        mdhd = find([b'moov', b'trak', b'mdia', b'mdhd'], 0, len(data))
        tfdt = find([b'moof', b'traf', b'tfdt'], 0, len(data))
        if not mdhd or not tfdt:
            return None
        scale = struct.unpack_from('>I', data, mdhd[0] + (20 if data[mdhd[0]] == 1 else 12))[0]
        base = struct.unpack_from('>Q' if data[tfdt[0]] == 1 else '>I', data, tfdt[0] + 4)[0]
        return base / scale if scale else None
    except struct.error:
        return None


# ---------------------------------------------------------------- 单个文件的直链：要哪一块读哪一块

class RangeReader:
    """网上的一个文件，按需读取任意一段。几个线程可以同时用。urlopen 和 fastdl 的一样（带着代理、Cookie）。

    连不上、传到一半断开：等一会儿再试，一共 TRIES 次，每次重试前调用 on_retry(报错, 第几次, 一共几次)。
    下载地址过期（每个地址都是 403 / 404 / 410）：用 renew() 重新解析，拿到新地址接着读。
    is_cancelled() 为真、或者 closed 设成了 True：不要了，正在重试的马上停下（抛 fastdl.Cancelled）。"""
    TRIES = 10

    def __init__(self, urls, headers, urlopen, renew=None, on_retry=None, is_cancelled=None):
        self.urls = [u for u in dict.fromkeys(urls) if u]
        self.headers = {**{k: v for k, v in (headers or {}).items() if k.lower() not in ('range', 'accept-encoding')},
                        'Accept-Encoding': 'identity'}
        self.urlopen = urlopen
        self.renew = renew
        self.on_retry = on_retry
        self.is_cancelled = is_cancelled or (lambda: False)
        self.total = 0
        self.closed = False
        self.error = None               # 试到最后还是不行的那个错误
        self._lock = threading.Lock()

    def open(self):
        """读开头一点点，确认服务器支持只读一段，得到文件总大小"""
        self.read(0, 1024, refused=3)
        if not self.total:
            raise fastdl.RangeUnsupported('服务器没有告诉文件有多大')
        return self.total

    def read(self, start, end, refused=TRIES):
        """[start, end) 的内容。服务器不支持只读一段时抛 fastdl.RangeUnsupported；试了几次还不行抛最后一次的错误。
        refused：服务器回了报错（4xx / 5xx）时最多试几次"""
        urls, gone, n = self.urls, set(), 0
        while True:
            self._check()
            url = urls[n % len(urls)]
            try:
                return self._get(url, start, end)
            except fastdl.Cancelled:
                raise
            except fastdl.RangeUnsupported as e:
                self.error = e
                raise
            except Exception as e:  # noqa: BLE001 - 断开、超时：过一会儿换个地址再试
                n += 1
                code = fastdl._http_code(e)
                if code in (403, 404, 410):
                    gone.add(url)
                    if len(gone) == len(urls):
                        urls, gone = self._fresh(urls), set()
                        if not urls:
                            self.error = self.error or e
                            raise
                        continue
                if n >= (refused if code else self.TRIES):
                    self.error = self.error or e
                    raise
                self._check()
                if self.on_retry:
                    self.on_retry(e, n + 1, self.TRIES)
            self._wait(min(0.5 * 2 ** (n - 1), 8))

    def _check(self):
        if self.closed or self.is_cancelled():
            raise fastdl.Cancelled('已取消')

    def _get(self, url, start, end):
        resp = self.urlopen(url, {**self.headers, 'Range': f'bytes={start}-{end - 1}'})
        try:
            if fastdl._status(resp) != 206:
                raise fastdl.RangeUnsupported('服务器不支持只下载文件的一部分')
            fastdl._check_range(resp, start, self.total)
            m = fastdl._CONTENT_RANGE.search(fastdl._header(resp, 'Content-Range'))
            if m and m.group(3) != '*':
                self.total = int(m.group(3))
            want = (min(end, self.total) if self.total else end) - start
            got = []
            while want > 0:
                self._check()
                block = resp.read(min(want, 64 * 1024))
                if not block:
                    break
                got.append(block)
                want -= len(block)
        finally:
            resp.close()
        if want > 0 and self.total:
            raise fastdl.DownloadFailed('数据没有收完整')
        return b''.join(got)

    def _fresh(self, old):
        """地址过期了：换新的。几个线程一起碰到时只重新解析一次；已经换过一次、新地址也不行的返回 None"""
        with self._lock:
            if self.urls is old:
                renew, self.renew = self.renew, None
                new = [u for u in dict.fromkeys(renew() or []) if u] if renew else []
                self.urls = new or old
            return None if self.urls is old else self.urls

    def _wait(self, sec):
        end = time.monotonic() + sec
        while time.monotonic() < end:
            self._check()
            time.sleep(0.1)
