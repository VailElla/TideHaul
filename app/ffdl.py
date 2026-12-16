"""由 ffmpeg 直接下载的两种任务（电脑版）：「下载片段」和录直播。

yt-dlp 把它们整个交给 ffmpeg，然后一直等到它结束：界面上没有进度；点暂停 / 取消也要等整段下完才停（实测 30 分钟的片段
要再等 54 秒，文件还留在硬盘上），直播就是永远停不下来。这里换掉它启动 ffmpeg 用的 Popen：
- 让 ffmpeg 报进度（-progress），转成 yt-dlp 平常的进度回调：界面照常显示百分比和速度，暂停、取消马上生效；
- 录直播时点「结束录制」：让 ffmpeg 正常收尾（按 q），后面照常处理；对方断开了也一样，录到的都留着；
- 出错时带上 ffmpeg 说的原因（yt-dlp 只说「exited with code 1」）。地址过期写成「HTTP Error 403」，
  下载任务看到它会重新解析再试。
只在下载任务传了 vd_should_stop 时生效。"""
import collections
import re
import subprocess
import threading
import time

_PROGRESS = ['-progress', 'pipe:1', '-nostats']
_now = threading.local()
_HTTP_RE = re.compile(r'(?:HTTP error|Server returned)\s+([45][\dX]{2})\s*([^\r\n(]*)', re.I)


class _Job:
    """一次 ffmpeg 下载"""
    END_WAIT = 10           # 结束录制后最多等它收尾多少秒
    LIVE_STALL = 60         # 直播这么久没有新数据：当成断了，把录到的存好（连接没断时 ffmpeg 会一直等下去）

    def __init__(self, fd, tmp, info):
        self.fd, self.tmp, self.info = fd, tmp, info
        self.live = bool(info.get('is_live'))
        end = info.get('section_end')
        self.length = end - (info.get('section_start') or 0) if end else 0
        self.began = self.fresh = time.monotonic()      # fresh：上次有新数据的时间
        self.size, self.pos = 0, 0.0                    # 写了多少字节、下到第几秒
        self.recent = collections.deque(maxlen=20)      # 最近 5 秒的 (时间, 字节, 第几秒)，算速度用
        self.errors = collections.deque(maxlen=12)
        self.over = False
        self.deadline = 0

    def read(self, pipe):
        try:
            for line in pipe:
                key, _, value = line.decode('ascii', 'replace').strip().partition('=')
                if key in ('total_size', 'out_time_us') and value.isdigit():        # 刚开始时是 N/A 或者负数
                    if key == 'total_size':
                        if int(value) > self.size:
                            self.size, self.fresh = int(value), time.monotonic()
                    else:
                        self.pos = int(value) / 1e6
        except (OSError, ValueError):       # 已经关掉了
            pass

    def read_errors(self, pipe):
        try:
            for line in pipe:
                if line.strip():
                    self.errors.append(line.decode('utf-8', 'replace').strip())
        except (OSError, ValueError):
            pass

    def check(self, proc):
        """每 0.25 秒一次：该停就停，有进度就报"""
        from yt_dlp.utils import DownloadCancelled
        params, now = self.fd.params, time.monotonic()
        if self.deadline:
            if now > self.deadline:
                subprocess.Popen.kill(proc)
        elif self.live and (self.size and now - self.fresh > self.LIVE_STALL or params.get('vd_finish') and params['vd_finish']()):
            self.deadline = now + self.END_WAIT
            try:
                proc.stdin.write(b'q')
                proc.stdin.flush()
            except OSError:
                pass
        elif params['vd_should_stop']():
            raise DownloadCancelled('cancelled')
        if self.size:
            self.report(now)

    def report(self, now):
        self.recent.append((now, self.size, self.pos))
        t0, size0, pos0 = self.recent[0]
        gone = now - t0
        d = {'status': 'downloading', 'filename': self.fd.undo_temp_name(self.tmp), 'tmpfilename': self.tmp,
             'downloaded_bytes': self.size, 'elapsed': now - self.began, 'speed': (self.size - size0) / gone if gone > 0 else None,
             'eta': None}
        if self.live:
            d['vd_seconds'] = self.pos
        elif self.length and self.pos > 0:
            pos = min(self.pos, self.length)
            d['total_bytes_estimate'] = int(self.size * self.length / pos)
            if gone > 0 and self.pos > pos0:
                d['eta'] = int((self.length - pos) * gone / (self.pos - pos0))
        self.fd._hook_progress(d, self.info)

    def why(self, code):
        text = '\n'.join(self.errors)
        http = _HTTP_RE.search(text)
        if http:
            return f'HTTP Error {http.group(1)}: {http.group(2).strip()}'
        return (self.errors[-1] if self.errors else '') or f'ffmpeg exited with code {code}'


def install():
    """给 yt-dlp 的 ffmpeg 下载器打补丁（整个程序只打一次）"""
    from yt_dlp.downloader import external
    from yt_dlp.utils import DownloadCancelled, DownloadError
    FFmpegFD = external.FFmpegFD
    if getattr(FFmpegFD, '_vd_ffdl', False):
        return
    call, Base = FFmpegFD._call_downloader, external.Popen

    class Popen(Base):
        def __init__(self, args, *rest, **kw):
            self._vd_job = job = getattr(_now, 'job', None)
            if job is not None:
                args = ['error' if a == 'quiet' and args[i - 1] == '-loglevel' else a for i, a in enumerate(args)]
                args[1:1] = _PROGRESS
                kw.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            super().__init__(args, *rest, **kw)
            if job is not None:
                self._vd_readers = [threading.Thread(target=f, args=(p,), daemon=True)
                                    for f, p in ((job.read, self.stdout), (job.read_errors, self.stderr))]
                for t in self._vd_readers:
                    t.start()

        def wait(self, timeout=None):
            job = self._vd_job
            if job is None or job.over or timeout is not None:
                return super().wait(timeout)
            job.over = True             # 后面再等它（结束进程、with 收尾）就照原来的
            while True:
                try:
                    code = super().wait(0.25)
                    break
                except subprocess.TimeoutExpired:
                    job.check(self)
            for t in self._vd_readers:
                t.join(2)
            if job.live and job.size:
                return 0                # 直播：不管是点了结束、对方下播还是断开，录到的都留着
            if job.deadline:
                raise DownloadCancelled('cancelled')        # 还没录到东西就点了结束
            if code:
                raise DownloadError(f'unable to download video data: {job.why(code)}')
            return code

    def _call_downloader(self, tmpfilename, info_dict):
        if not (self.params or {}).get('vd_should_stop'):
            return call(self, tmpfilename, info_dict)
        _now.job = _Job(self, tmpfilename, info_dict)
        try:
            return call(self, tmpfilename, info_dict)
        finally:
            _now.job = None

    external.Popen = Popen
    FFmpegFD._call_downloader = _call_downloader
    FFmpegFD._vd_ffdl = True
