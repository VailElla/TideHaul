"""共享 Python 核心（电脑版、手机版都用）的离线回归测试：不联网、不碰真实账号，外部服务用本地服务器或替身代替。

运行：.venv\\Scripts\\python.exe tools\\test_core_offline.py
"""
import csv
import errno
import hashlib
import http.cookiejar
import http.server
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix='vd-test-')
os.environ['TIDEHAUL_DATA_ROOT'] = _TMP          # 数据目录放到临时文件夹：不动本机的设置和历史
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import comments, core, fastdl, gdrive, page_sniff, task_store  # noqa: E402


# ---------------------------------------------------------------- 工具

class _Server:
    """本地 HTTP 服务器：handler(请求处理器, 第几次请求) 负责回应"""

    def __init__(self, handler):
        outer = self
        self.count = 0
        self.seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                with lock:
                    outer.count += 1
                    n = outer.count
                outer.seen.append((self.headers.get('Host'), self.path, self.headers.get('Cookie')))
                try:
                    handler(self, n)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass                  # 客户端发现内容不对 / 这段被别的连接接走，主动断开

        lock = threading.Lock()
        self.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def _reply(rpid, name='用户', text='评论', pinned=False):
    return {'rpid': rpid, 'mid': rpid * 10, 'member': {'uname': name}, 'content': {'message': text},
            'like': 1, 'ctime': 1700000000 + rpid}


def _fetcher(pages, opts=None, fail_on=None):
    """不联网的评论抓取器：pages 是每次请求主评论接口返回的 data；fail_on = 第几次请求抛限流"""
    o = opts or comments.Options(formats=('csv',), images=False, avatars=False, sub_mode='none')
    o.out_root = tempfile.mkdtemp(dir=_TMP)
    f = comments.Fetcher.__new__(comments.Fetcher)
    f.opts, f.progress, f.cancel, f.logged_in, f._mixin = o, (lambda d: None), threading.Event(), True, 'x'
    f._state = {}
    f._buvid = lambda: None
    f.resolve = lambda url: {'aid': 1, 'reply_total': 100, 'owner_mid': 0, 'title': '测试视频'}
    calls = [0]

    def get(path, params, sign=False):
        calls[0] += 1
        if fail_on and calls[0] == fail_on:
            raise comments.CommentError('B站限制了访问频率，请过一会儿再试')
        return pages[min(calls[0], len(pages)) - 1]
    f._get = get
    return f


def _page(replies, end=False, tops=()):
    return {'cursor': {'is_end': end, 'pagination_reply': {'next_offset': 'next'}, 'all_count': 100},
            'replies': replies, 'top_replies': list(tops)}


# ---------------------------------------------------------------- 评论抓取

class CommentFetchTest(unittest.TestCase):
    def test_stop_between_pages_keeps_fetched(self):
        f = _fetcher([_page([_reply(1), _reply(2)])])

        def stop():                       # 翻页间点了「停止」
            f.cancel.set()
            raise comments.Canceled()
        f._pause = stop
        r = f.fetch('https://www.bilibili.com/video/BV1xx411c7mD')
        self.assertEqual(r.n_main, 2)
        self.assertEqual(r.stopped, '已停止')
        self.assertTrue(os.path.isfile(r.files['csv']))

    def test_rate_limited_on_later_page_keeps_fetched(self):
        f = _fetcher([_page([_reply(1), _reply(2)]), _page([_reply(3)])], fail_on=2)
        f._pause = lambda: None
        r = f.fetch('https://www.bilibili.com/video/BV1xx411c7mD')
        self.assertEqual(r.n_main, 2)
        self.assertIn('限制', r.stopped)

    def test_stop_before_any_comment_says_stopped(self):
        f = _fetcher([_page([])])

        def get(*a, **k):
            f.cancel.set()
            raise comments.Canceled()
        f._get = get
        with self.assertRaises(comments.CommentError) as cm:
            f.fetch('https://www.bilibili.com/video/BV1xx411c7mD')
        self.assertIn('已停止', str(cm.exception))

    def test_pinned_counts_toward_limit(self):
        o = comments.Options(formats=('csv',), images=False, avatars=False, sub_mode='none', max_main=1)
        f = _fetcher([_page([_reply(2)], tops=[_reply(1)])], opts=o)
        f._pause = lambda: None
        r = f.fetch('https://www.bilibili.com/video/BV1xx411c7mD')
        self.assertEqual(r.n_main, 1)
        self.assertTrue(r.comments[0]['pinned'])


class CsvTest(unittest.TestCase):
    def test_formula_like_text_is_neutralized(self):
        names = ['-阿伟-', '=_=', '+1', '@某人', '普通用户']
        res = comments.Result(meta={'title': 't'}, comments=[], options=comments.Options())
        for i, n in enumerate(names, 1):
            c = comments.Fetcher._norm(_reply(i, name=n, text=n), 0)
            res.comments.append(c)
        path = os.path.join(tempfile.mkdtemp(dir=_TMP), 'c.csv')
        comments.write_csv(res, path)
        with open(path, encoding='utf-8-sig', newline='') as f:
            rows = list(csv.reader(f))[1:]
        got = [r[2] for r in rows]
        self.assertEqual(got[:4], ['\t' + n for n in names[:4]])
        self.assertEqual(got[4], '普通用户')
        for r, n in zip(rows, names):
            self.assertEqual(r[10].lstrip('\t'), n)        # 内容列也处理了，去掉前缀后和原文一样


# ---------------------------------------------------------------- 链接提取

class ExtractUrlsTest(unittest.TestCase):
    def test_parentheses(self):
        cases = {
            '看 https://example.com/wiki/movie_(cut) 不错': 'https://example.com/wiki/movie_(cut)',
            '(见 https://a.com/x)。': 'https://a.com/x',
            'https://a.com/x).': 'https://a.com/x',
            'https://a.com/movie_(cut)).': 'https://a.com/movie_(cut)',
            '链接：https://www.bilibili.com/video/BV1xx411c7mD?p=2!': 'https://www.bilibili.com/video/BV1xx411c7mD?p=2',
        }
        for text, want in cases.items():
            self.assertEqual(core.extract_urls(text), [want], text)

    def test_bare_bv_id(self):
        """单独复制的 BV 号补成 B站 视频链接；链接里的 BV 号、长串里碰巧的一截不算"""
        v = 'https://www.bilibili.com/video/BV1xx411c7mD'
        cases = {
            'BV1xx411c7mD': [v],
            '【毛骨悚然】BV1xx411c7mD，好看': [v],
            '看这个 BV1xx411c7mD 和 https://b23.tv/abc': [v, 'https://b23.tv/abc'],
            'https://www.bilibili.com/video/BV1xx411c7mD?p=2 BV1xx411c7mD': [v + '?p=2'],
            'BV1xx411c7mD BV1xx411c7mD': [v],
            'xBV1xx411c7mD': [],                 # 前面紧挨着字母
            'BV1xx411c7mDx': [],                 # 太长
            'bv1xx411c7mD': [],                  # 小写开头不是 BV 号
            'BV2xx411c7mD': [],                  # 不是 BV1 开头
        }
        for text, want in cases.items():
            self.assertEqual(core.extract_urls(text), want, text)


# ---------------------------------------------------------------- 谷歌云盘

class SidecarTest(unittest.TestCase):
    def test_only_generated_attachments(self):
        d = tempfile.mkdtemp(dir=_TMP)
        names = ['Ep.1.mp4', 'Ep.1.jpg', 'Ep.1.zh-Hans.srt', 'Ep.1.danmaku.ass', 'Ep.1.danmaku.xml',
                 'Ep.1.5 特别篇.mp4', 'Ep.1.5 特别篇.jpg', 'Ep.1.笔记.txt', 'Ep.1.notes.txt', 'Ep.1.mp4.part']
        for n in names:
            open(os.path.join(d, n), 'wb').close()
        got = [os.path.basename(p) for p in gdrive.sidecars(os.path.join(d, 'Ep.1.mp4'))]
        self.assertEqual(got, ['Ep.1.danmaku.ass', 'Ep.1.danmaku.xml', 'Ep.1.jpg', 'Ep.1.zh-Hans.srt'])


class _FakeDrive:
    def __init__(self, remote):
        self.remote = remote          # [{'id', 'size', 'md5Checksum'}]
        self.uploads = 0

    def ensure_folder(self, parts):
        return 'folder'

    def _list(self, name, parent, folder=False):
        return self.remote

    def find_same(self, *a, **k):
        return gdrive.Drive.find_same(self, *a, **k)

    def start_upload(self, path, parent, name):
        return 'session'

    def upload(self, path, session, progress, cancelled):
        self.uploads += 1
        return 'new-id'


class UploaderDedupTest(unittest.TestCase):
    def _run(self, remote_md5):
        d = tempfile.mkdtemp(dir=_TMP)
        path = os.path.join(d, 'v.mp4')
        with open(path, 'wb') as f:
            f.write(b'new!')
        drive = _FakeDrive([{'id': 'old-id', 'size': '4', 'md5Checksum': remote_md5}])
        up = gdrive.Uploader.__new__(gdrive.Uploader)
        up.drive, up._lock, up.uploaded = drive, threading.RLock(), {}
        up._persist = lambda: None
        up.on_change = lambda j: None
        recycled = []
        orig = gdrive.to_recycle_bin
        gdrive.to_recycle_bin = lambda p: recycled.append(p) or True
        try:
            j = {'path': path, 'folder': ['a'], 'size': 4, 'session': '', 'keep_local': False, 'state': 'running',
                 'done': 0}
            up._run(j)
        finally:
            gdrive.to_recycle_bin = orig
        return drive, j, recycled, up, path

    def test_same_name_size_but_different_content_is_uploaded(self):
        drive, j, recycled, _, _ = self._run(hashlib.md5(b'old!').hexdigest())
        self.assertEqual(drive.uploads, 1)
        self.assertEqual(j['file_id'], 'new-id')
        self.assertEqual(len(recycled), 1)          # 真传上去了，才按设置回收本地文件

    def test_identical_content_skips_upload(self):
        drive, j, recycled, _, _ = self._run(hashlib.md5(b'new!').hexdigest())
        self.assertEqual(drive.uploads, 0)
        self.assertEqual(j['file_id'], 'old-id')

    def test_replaced_file_is_not_considered_uploaded(self):
        _, _, _, up, path = self._run(hashlib.md5(b'new!').hexdigest())
        self.assertIsNotNone(up.uploaded_info(path))
        with open(path, 'wb') as f:
            f.write(b'a newer, longer version')
        self.assertIsNone(up.uploaded_info(path))


# ---------------------------------------------------------------- 网页嗅探的 Cookie

def _cookie(name, value, domain, path='/', secure=False, subdomains=None):
    sub = domain.startswith('.') if subdomains is None else subdomains
    return http.cookiejar.Cookie(0, name, value, None, False, domain, sub, domain.startswith('.'), path, True,
                                 secure, None, True, None, None, {})


class SniffCookieTest(unittest.TestCase):
    def test_same_site_handles_two_part_suffix(self):
        self.assertFalse(page_sniff._same_site('https://a.sina.com.cn/x', 'https://evil.com.cn/y'))
        self.assertTrue(page_sniff._same_site('https://www.weibo.com/x', 'https://video.weibo.com/y'))
        self.assertFalse(page_sniff._same_site('https://www.weibo.com/x', 'https://evilweibo.com/y'))

    def test_cookies_matched_per_url(self):
        jar = [_cookie('SID', 'google', '.google.com'), _cookie('YSC', 'yt', '.youtube.com'),
               _cookie('sec', 's', '.youtube.com', secure=True), _cookie('p', 'root', '.youtube.com'),
               _cookie('p', 'deep', '.youtube.com', path='/watch'), _cookie('host', 'h', 'm.youtube.com')]
        self.assertEqual(page_sniff._cookies_for('https://www.youtube.com/watch?v=1', jar),
                         {'YSC': 'yt', 'sec': 's', 'p': 'deep'})
        self.assertEqual(page_sniff._cookies_for('http://www.youtube.com/', jar), {'YSC': 'yt', 'p': 'root'})
        self.assertEqual(page_sniff._cookies_for('https://m.youtube.com/watchlater', jar),
                         {'YSC': 'yt', 'sec': 's', 'p': 'root', 'host': 'h'})
        self.assertIsNone(page_sniff._cookies_for('https://evil.com/', jar))

    def test_redirect_to_other_host_drops_cookies(self):
        def handle(h, n):
            if h.path == '/start':
                h.send_response(302)
                h.send_header('Location', f'http://localhost:{srv.port}/landed')
                h.end_headers()
            else:
                h.send_response(200)
                h.send_header('Content-Type', 'text/html')
                h.end_headers()
                h.wfile.write(b'<html></html>')
        srv = _Server(handle)
        try:
            import requests
            r = page_sniff._fetch(requests.Session(), f'http://127.0.0.1:{srv.port}/start',
                                  cookies=[_cookie('SESSDATA', 'secret', '127.0.0.1')])
            self.assertEqual(r.status_code, 200)
            self.assertEqual(srv.seen[0][2], 'SESSDATA=secret')     # 本站请求带着
            self.assertTrue(srv.seen[1][0].startswith('localhost'))
            self.assertIsNone(srv.seen[1][2])                       # 跳到别的主机就不带
        finally:
            srv.close()


# ---------------------------------------------------------------- 任务列表保存

class DanmakuAreaTest(unittest.TestCase):
    """弹幕显示范围（#37）：滚动、顶部弹幕不超出选的范围，底部弹幕从最下面往上排、行数一样多；两端用同一套规则"""
    # 滚动 1、底部 4、顶部 5、逆向 6：每种在同一时刻来一大堆，都能把轨道占满
    XML = '<i>' + ''.join(f'<d p="{mode * 20}.0,{mode},25,16777215,0,0,0,0">弹幕{mode}-{i}</d>' for mode in (1, 4, 5, 6) for i in range(60)) + '</i>'

    @staticmethod
    def boxes(ass):
        """ASS 里每条弹幕：(种类, 上边, 下边)"""
        for m in re.finditer(r'\\(?:move\((-?)\d+,(\d+),|an(8|2)\\pos\(\d+,(\d+)\))', ass):
            y = int(m[2] or m[4])
            kind = {'8': 'top', '2': 'bottom'}.get(m[3]) or ('rscroll' if m[1] else 'scroll')
            yield (kind, y - 46, y) if kind == 'bottom' else (kind, y, y + 46)

    @staticmethod
    def rows(h, area):
        """每种弹幕有几行。默认的 3/4 只管滚动弹幕，顶部、底部的不限（2.8.0 和更早就是这样）；选得更小才一起限制"""
        n = int(h * area / 100 // 52)
        fixed = n if area < 75 else h // 52
        return {'scroll': n, 'rscroll': n, 'top': fixed, 'bottom': fixed}

    def test_rows_stay_inside(self):
        from app import danmaku
        from app.config import DANMAKU_AREAS
        items = danmaku.parse_xml(self.XML)
        for w, h in ((1920, 1080), (1080, 1920)):
            for area in DANMAKU_AREAS:
                with self.subTest(size=(w, h), area=area):
                    ass = danmaku.to_ass(items, w, h, area=area)
                    seen = {}
                    for kind, top, bottom in self.boxes(ass):
                        seen.setdefault(kind, []).append((top, bottom))
                    self.assertEqual({k: len(set(v)) for k, v in seen.items()}, self.rows(h, area))     # 范围里都用上了
                    limit = h * area / 100
                    self.assertLessEqual(max(b for k in ('scroll', 'rscroll') for _, b in seen[k]), limit)
                    if area != 75:
                        self.assertLessEqual(max(b for _, b in seen['top']), limit)
                        self.assertGreaterEqual(min(t for t, _ in seen['bottom']), h - limit)
                    self.assertEqual(max(b for _, b in seen['bottom']), h)          # 底部弹幕还贴着最下面

    def test_default_is_three_quarters(self):
        from app import danmaku
        items = danmaku.parse_xml(self.XML)
        self.assertEqual(danmaku.to_ass(items), danmaku.to_ass(items, area=75))
        self.assertNotEqual(danmaku.to_ass(items), danmaku.to_ass(items, area=50))


class DanmakuFilesTest(unittest.TestCase):
    def setUp(self):
        from app.config import Settings
        self.folder = Path(tempfile.mkdtemp(dir=_TMP))
        self.original = self.folder / 'clip.mp4'
        self.ass = self.folder / 'clip.danmaku.ass'
        self.xml = self.folder / 'clip.danmaku.xml'
        self.original.write_bytes(b'original')
        self.ass.write_bytes(b'old ASS')
        self.xml.write_text(DanmakuAreaTest.XML, encoding='utf-8')
        self.settings = Settings(save_danmaku=True, burn_danmaku=True, keep_original=False)
        option = core.QualityOption('Video', '720p', 'best', 'video')
        info = {'id': 'clip', 'title': 'clip', 'ext': 'mp4', 'url': 'https://example.invalid/clip.mp4',
                'subtitles': {'zh-Hans': [{'ext': 'srt', 'data': 'caption'}],
                              'danmaku': [{'ext': 'xml', 'data': DanmakuAreaTest.XML}]}}
        video = core.ParsedVideo(info['url'], info, 'Clip', 'Test', 30, '', [option])
        self.task = core.DownloadTask(video, option, str(self.folder))
        self.task.filepath = str(self.original)
        self.manager = core.DownloadManager.__new__(core.DownloadManager)
        self.manager.get_settings = lambda: self.settings
        self.manager.log = self.manager.on_update = mock.Mock()

    def assert_kept(self):
        self.assertEqual(self.original.read_bytes(), b'original')
        self.assertEqual(self.ass.read_bytes(), b'old ASS')
        self.assertEqual(self.xml.read_text(encoding='utf-8'), DanmakuAreaTest.XML)
        self.assertEqual(self.task.filepath, str(self.original))
        self.assertNotIn('danmaku', self.task.extras)
        self.assertNotIn('burned', self.task.extras)

    def test_existing_video_skips_all_extras(self):
        base = 'clip [720p]'
        files = {self.folder / (base + suffix): suffix.encode() for suffix in
                 ('.mp4', '.zh-Hans.srt', '.en.vtt', '.danmaku.ass', '.danmaku.xml', ' [弹幕版].mp4')}
        for path, data in files.items():
            path.write_bytes(data)
        for enabled in (False, True):
            self.task.save_danmaku = enabled
            self.task.filepath = ''
            with self.subTest(enabled=enabled), mock.patch.object(self.manager, '_download_extras',
                    wraps=self.manager._download_extras) as extras:
                self.manager._download(self.task)
                self.assertEqual(self.task.status, core.EXISTS, self.task.error)
                self.assertEqual(Path(self.task.filepath), self.folder / (base + '.mp4'))
                self.assertEqual({p: p.read_bytes() for p in files}, files)
                extras.assert_not_called()

    def test_yt_dlp_reports_existing_after_initial_check(self):
        with mock.patch.object(core, 'new_ydl') as new, mock.patch.object(self.manager, '_download_extras') as extras:
            ydl = new.return_value.__enter__.return_value
            ydl.prepare_filename.return_value = str(self.folder / 'different.mp4')
            def existing(*args, **kwargs):
                new.call_args.args[0]['logger'].debug(f'[download] {self.original} has already been downloaded')
                return {'filepath': str(self.original)}
            ydl.process_ie_result.side_effect = existing
            self.task.downloaded = 123
            self.manager._download(self.task)
            extras.assert_not_called()
            self.assertEqual(self.task.status, core.EXISTS)
            self.assert_kept()

    def test_older_burned_video_subtitles_and_archive_survive(self):
        archive = self.folder / self.manager.DANMAKU_DIR
        archive.mkdir()
        burned = self.folder / 'clip [弹幕版].mp4'
        paths = [burned, self.folder / 'clip.zh-Hans.srt', self.folder / 'clip.en.vtt', archive / 'clip.xml']
        for path in paths:
            path.write_bytes(b'old')
        os.utime(burned, (1, 1))
        with mock.patch.object(core.danmaku, 'burn') as encoder:
            self.manager._download_extras(self.task, mock.Mock())
            encoder.assert_not_called()
        self.assertEqual(self.original.read_bytes(), b'original')
        self.assertEqual(self.ass.read_bytes(), b'old ASS')
        for path in paths:
            self.assertEqual(path.read_bytes(), b'old')
        self.assertFalse(self.task.danmaku_xml)

    def test_burn_does_not_move_foreign_sidecars_or_replace_destinations(self):
        archive = self.folder / self.manager.DANMAKU_DIR
        archive.mkdir()
        paths = [self.folder / 'clip.en.vtt', self.folder / 'clip.zh-Hans.srt',
                 self.folder / 'clip [弹幕版].zh-Hans.srt', archive / 'clip [弹幕版].xml', archive / 'clip.xml']
        for path in paths:
            path.write_bytes(b'old')
        (self.folder / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')).touch()
        def burn(ff, video, ass, out, **kwargs):
            Path(out).write_bytes(b'fresh')
        with mock.patch.object(core, 'ffmpeg_dir', return_value=str(self.folder)), \
                mock.patch.object(core.danmaku, 'burn', side_effect=burn):
            self.manager._download_extras(self.task, mock.Mock())
        self.assertEqual(Path(self.task.filepath).read_bytes(), b'fresh')
        for path in paths:
            self.assertEqual(path.read_bytes(), b'old')
        self.assertFalse(self.task.danmaku_xml)

    def test_section_xml_respects_overwrite(self):
        archive = self.folder / self.manager.DANMAKU_DIR
        archive.mkdir()
        target = archive / 'clip.xml'
        target.write_bytes(b'old')
        self.settings.burn_danmaku = False
        self.task.section = (0, 30)
        self.manager._download_extras(self.task, mock.Mock())
        self.assertEqual(target.read_bytes(), b'old')
        self.task.overwrite = True
        self.manager._download_extras(self.task, mock.Mock())
        self.assertIn(b'<d ', target.read_bytes())
        self.assertIn('Dialogue:', self.ass.read_text(encoding='utf-8-sig'))

    def test_disabled_with_subtitles_keeps_original_and_old_ass(self):
        self.task.save_danmaku = False  # Web danmakuArea=0
        with mock.patch.object(core.danmaku, 'burn') as burn:
            self.manager._download_extras(self.task, mock.Mock())
            self.assert_kept()
            burn.assert_not_called()
        self.assertEqual((self.folder / 'clip.zh-Hans.srt').read_text(), 'caption')

    def test_missing_fresh_xml_does_not_reuse_previous_files(self):
        with mock.patch.object(core, 'new_ydl'), mock.patch.object(core.danmaku, 'burn') as burn:
            self.manager._download_extras(self.task, mock.Mock())
            self.assert_kept()
            burn.assert_not_called()

    def test_failed_conversion_does_not_burn_old_ass(self):
        self.task.video.info['subtitles']['danmaku'][0]['data'] = '<invalid'
        with mock.patch.object(core.danmaku, 'burn') as burn:
            self.manager._download_extras(self.task, mock.Mock())
            self.assert_kept()
            burn.assert_not_called()

    def test_burn_uses_only_new_ass_and_keeps_existing_sidecars(self):
        def burn(ff, video, ass, out, **kwargs):
            self.assertNotEqual(Path(ass), self.ass)
            self.assertIn('Dialogue:', Path(ass).read_text(encoding='utf-8-sig'))
            Path(out).write_bytes(b'burned')

        (self.folder / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')).touch()
        with mock.patch.object(core, 'ffmpeg_dir', return_value=str(self.folder)), \
                mock.patch.object(core.danmaku, 'burn', side_effect=burn) as encoder:
            self.manager._download_extras(self.task, mock.Mock())
            encoder.assert_called_once()
        self.assertEqual(Path(self.task.filepath).read_bytes(), b'burned')
        self.assertEqual(self.ass.read_bytes(), b'old ASS')
        self.assertEqual(self.xml.read_text(encoding='utf-8'), DanmakuAreaTest.XML)

    def test_fresh_xml_generates_ass_with_selected_area(self):
        self.task.danmaku_area = 25
        self.settings.burn_danmaku = False
        self.ass.unlink()
        self.manager._download_extras(self.task, mock.Mock())
        self.assertIn('danmaku', self.task.extras)
        items = core.danmaku.parse_xml(DanmakuAreaTest.XML)
        self.assertEqual(self.ass.read_text(encoding='utf-8-sig'), core.danmaku.to_ass(items, area=25))
        self.assertEqual(self.original.read_bytes(), b'original')
        self.assertEqual(self.xml.read_text(encoding='utf-8'), DanmakuAreaTest.XML)


class TaskStoreTest(unittest.TestCase):
    def test_older_snapshot_cannot_overwrite_newer(self):
        old_path = task_store.PATH
        task_store.PATH = os.path.join(tempfile.mkdtemp(dir=_TMP), 'tasks.json')
        try:
            old_seq = task_store._next_seq()        # 后台线程先拿到旧快照……
            new_seq = task_store._next_seq()
            task_store._write([{'id': 'new'}], new_seq)     # ……退出时的同步保存先写完
            task_store._write([{'id': 'old'}], old_seq)     # 旧快照这时才拿到文件锁
            with open(task_store.PATH, encoding='utf-8') as f:
                self.assertEqual(json.load(f), [{'id': 'new'}])
        finally:
            task_store.PATH = old_path


# ---------------------------------------------------------------- 多连接下载

def _urlopen(url, headers):
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10)


class FastDownloadTest(unittest.TestCase):
    def test_disk_gets_full(self):
        """下到一半存储空间用光：系统先写进去一部分、不报错，再写才报错。清理出空间接着下，中间不能缺一段"""
        body, free, lock = os.urandom(6 * 1024 * 1024), [0], threading.Lock()

        class File:
            def __init__(self, path):
                self.f = open(path, 'r+b', buffering=0)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

            def __getattr__(self, name):
                return getattr(self.f, name)

            def write(self, data):
                with lock:
                    if not free[0]:
                        raise OSError(errno.ENOSPC, 'No space left on device')
                    n = min(len(data), free[0])
                    free[0] -= n
                return self.f.write(data[:n])
        srv = self._range_server(body)
        self.addCleanup(srv.close)
        fake = lambda p, mode='r', *a, **k: File(p) if mode == 'r+b' else open(p, mode, *a, **k)     # noqa: E731
        with mock.patch.object(fastdl, 'open', fake, create=True), mock.patch.object(fastdl, 'RETRY_STEP', 0.02):
            for room in (1_000_001, 2_345_678, 4_000_003):
                path, free[0] = os.path.join(tempfile.mkdtemp(dir=_TMP), 'a.part'), room
                kw = dict(connections=4, state_path=path + '.vdstate')
                with self.assertRaises(OSError) as e:
                    fastdl.download([f'http://127.0.0.1:{srv.port}/a'], {}, path, _urlopen, **kw)
                self.assertEqual(e.exception.errno, errno.ENOSPC)
                self.assertLessEqual(fastdl.saved_progress(path, path + '.vdstate')[0], room)      # 没写进去的不能算下好了
                free[0] = 1 << 40
                fastdl.download([f'http://127.0.0.1:{srv.port}/a'], {}, path, _urlopen, **kw)
                with open(path, 'rb') as f:
                    self.assertTrue(f.read() == body, room)

    def test_web_page_is_not_the_file(self):
        """公共 Wi-Fi 的登录网页不能存成视频、不能盖掉下了一半的；只是类型写错的照样下"""
        body = [b'<!DOCTYPE html><html>login</html>']

        def handle(h, n):
            h.send_response(200)
            h.send_header('Content-Type', 'text/html; charset=UTF-8')
            h.send_header('Content-Length', str(len(body[0])))
            h.end_headers()
            h.wfile.write(body[0])
        srv = _Server(handle)
        self.addCleanup(srv.close)
        path = os.path.join(tempfile.mkdtemp(dir=_TMP), 'a.part')
        with open(path, 'wb') as f:
            f.write(b'x' * 1000)
        with open(path + '.vdstate', 'w') as f:
            json.dump({'total': 1000, 'segments': [[0, 1000, 600]]}, f)
        with self.assertRaises(fastdl.DownloadFailed) as e:
            fastdl.download([f'http://127.0.0.1:{srv.port}/a'], {}, path, _urlopen, state_path=path + '.vdstate')
        self.assertIn('网页', str(e.exception))
        self.assertEqual(fastdl.saved_progress(path, path + '.vdstate'), (600, 1000))
        body[0] = b'\0\0\0\x18ftypmp42' + os.urandom(5000)
        path += '2'
        fastdl.download([f'http://127.0.0.1:{srv.port}/a'], {}, path, _urlopen)
        with open(path, 'rb') as f:
            self.assertEqual(f.read(), body[0])

    def test_every_connection_is_cut_early(self):
        """有的网络每条连接只让下一小截就断（连 GitHub 常见）：只要还能下到东西就接着下；一点都下不到才放弃"""
        data, give, asked = os.urandom(1024 * 1024 + 7), [40_000], []

        def handle(h, n):
            a, b = h.headers['Range'].replace('bytes=', '').split('-')
            a, b = int(a), min(int(b), len(data) - 1)
            asked.append(a)
            h.send_response(206)
            h.send_header('Content-Range', f'bytes {a}-{b}/{len(data)}')
            h.send_header('Content-Length', str(b - a + 1))
            h.end_headers()
            h.wfile.write(data[a:b + 1][:give[0]])
            h.close_connection = True
        srv = _Server(handle)
        self.addCleanup(srv.close)
        url, path = f'http://127.0.0.1:{srv.port}/a', os.path.join(tempfile.mkdtemp(dir=_TMP), 'a.part')
        with mock.patch.object(fastdl, 'RETRY_STEP', 0.01):
            fastdl.download([url], {}, path, _urlopen, connections=2, state_path=path + '.vdstate')
            with open(path, 'rb') as f:
                self.assertTrue(f.read() == data)
            self.assertGreater(len(asked), 2 * 8)
            give[0] = 100                           # 每次只给几个字节：不能一直试下去
            asked.clear()
            with self.assertRaises(fastdl.Broken):
                fastdl.download([url], {}, path + '2', _urlopen, connections=2, state_path=path + '2.vdstate')
            self.assertLess(len(asked), 40)

    def test_estimate_is_not_used_as_exact_size(self):
        body = b'x' * 17

        def handle(h, n):                 # 不支持 Range，但给了准确的 Content-Length
            h.send_response(200)
            h.send_header('Content-Length', str(len(body)))
            h.end_headers()
            h.wfile.write(body)
        srv = _Server(handle)
        try:
            path = os.path.join(tempfile.mkdtemp(dir=_TMP), 'a.bin')
            fastdl.download([f'http://127.0.0.1:{srv.port}/a'], {}, path, _urlopen, total_hint=19)
            with open(path, 'rb') as f:
                self.assertEqual(f.read(), body)
        finally:
            srv.close()

    def test_wrong_range_is_rejected(self):
        data = os.urandom(3 * 1024 * 1024 + 123)
        bad = set()

        def handle(h, n):
            rng = h.headers.get('Range', '')
            a, b = rng.replace('bytes=', '').split('-')
            a, b = int(a), min(int(b), len(data) - 1)
            if a > 0 and a not in bad:    # 每段第一次请求：故意返回错位但等长的内容
                bad.add(a)
                a2, b2 = a - 1, b - 1
            else:
                a2, b2 = a, b
            h.send_response(206)
            h.send_header('Content-Range', f'bytes {a2}-{b2}/{len(data)}')
            h.send_header('Content-Length', str(b2 - a2 + 1))
            h.end_headers()
            h.wfile.write(data[a2:b2 + 1])
        srv = _Server(handle)
        try:
            path = os.path.join(tempfile.mkdtemp(dir=_TMP), 'b.bin')
            fastdl.download([f'http://127.0.0.1:{srv.port}/b'], {}, path, _urlopen, connections=3,
                            chunk_size=1024 * 1024)
            with open(path, 'rb') as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), hashlib.sha256(data).hexdigest())
            self.assertTrue(bad)
        finally:
            srv.close()


    @staticmethod
    def _range_server(data, delay=lambda start: 0.0, sent=None):
        """支持 Range 的服务器：每 64KB 停 delay(这一段的起点) 秒（模拟慢线路），sent 记下一共发了多少字节"""
        def handle(h, n):
            rng = h.headers.get('Range', '') or f'bytes=0-{len(data) - 1}'
            a, b = rng.replace('bytes=', '').split('-')
            a, b = int(a), min(int(b), len(data) - 1)
            h.send_response(206)
            h.send_header('Content-Range', f'bytes {a}-{b}/{len(data)}')
            h.send_header('Content-Length', str(b - a + 1))
            h.end_headers()
            pause = delay(a)
            for i in range(a, b + 1, 64 * 1024):
                chunk = data[i:min(i + 64 * 1024, b + 1)]
                h.wfile.write(chunk)
                if sent is not None:
                    sent.append(len(chunk))
                if pause:
                    time.sleep(pause)
        return _Server(handle)

    def test_resume_only_fetches_the_rest(self):
        """暂停（取消）后再下：按进度文件只补没下完的部分，结果和原文件一样"""
        data = os.urandom(6 * 1024 * 1024 + 77)
        sent = []
        srv = self._range_server(data, delay=lambda a: 0.03, sent=sent)
        try:
            path = os.path.join(tempfile.mkdtemp(dir=_TMP), 'r.bin')
            state = path + '.state'
            stop = threading.Event()

            def prog(done, total, speed):
                if done > len(data) // 3:
                    stop.set()
            url = f'http://127.0.0.1:{srv.port}/r'
            with self.assertRaises(fastdl.Cancelled):
                fastdl.download([url], {}, path, _urlopen, connections=4, state_path=state, on_progress=prog,
                                is_cancelled=stop.is_set)
            self.assertTrue(os.path.exists(state))
            first = sum(sent)
            sent.clear()
            fastdl.download([url], {}, path, _urlopen, connections=4, state_path=state)
            with open(path, 'rb') as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), hashlib.sha256(data).hexdigest())
            self.assertFalse(os.path.exists(state))
            # 第二次只下了剩下的（加上第一次断开时没写进去的零头），远少于整个文件
            self.assertLess(sum(sent), len(data) - first // 2)
        finally:
            srv.close()

    def test_idle_connections_take_over_slow_part(self):
        """一段特别慢：别的连接下完自己的就把它劈开接走，整体不被它拖住，内容也不错"""
        data = os.urandom(8 * 1024 * 1024)
        slow_from = 6 * 1024 * 1024           # 最后一段（4 条连接时从 6MB 开始）每 64KB 停 0.2 秒
        srv = self._range_server(data, delay=lambda a: 0.2 if a == slow_from else 0.0)
        try:
            path = os.path.join(tempfile.mkdtemp(dir=_TMP), 's.bin')
            t0 = time.monotonic()
            d = fastdl.FastDownloader([f'http://127.0.0.1:{srv.port}/s'], {}, path, _urlopen, connections=4)
            d.run()
            took = time.monotonic() - t0
            with open(path, 'rb') as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), hashlib.sha256(data).hexdigest())
            self.assertGreater(d.steals, 0)
            self.assertLess(took, 6.0)      # 慢的那段单独下要 32 × 0.2 = 6.4 秒
        finally:
            srv.close()


@unittest.skipUnless(importlib.util.find_spec('yt_dlp'), '没装 yt-dlp（GitHub 上的自动检查只装了 requests）')
class FastFDTest(unittest.TestCase):
    """yt-dlp 下载直链格式时换成多连接（app/fastfd.py）"""

    class _S:
        proxy, cookie_mode, cookie_browser, cookie_file = '', 'none', '', ''

    def _run(self, url, out, conns=4, should_stop=None, hook=None):
        opts = core.base_options(self._S(), core._Logger())
        opts.update(outtmpl={'default': os.path.join(out, '%(id)s.%(ext)s')}, noprogress=True,
                    vd_connections=conns, vd_should_stop=should_stop or (lambda: False),
                    progress_hooks=[hook] if hook else [])
        with core.new_ydl(opts) as ydl:
            ydl.process_ie_result({'id': 'v', 'title': 'v', 'ext': 'mp4', 'format_id': 'f1', 'extractor': 'test',
                                   'extractor_key': 'Test', 'webpage_url': 'http://x', 'url': url}, download=True)
        return os.path.join(out, 'v.mp4')

    @staticmethod
    def _sha(path):
        with open(path, 'rb') as f:
            return hashlib.sha256(f.read()).hexdigest()

    def test_direct_format_uses_several_connections(self):
        data = os.urandom(5 * 1024 * 1024 + 5)
        srv = FastDownloadTest._range_server(data)
        try:
            out = tempfile.mkdtemp(dir=_TMP)
            path = self._run(f'http://127.0.0.1:{srv.port}/v', out)
            self.assertEqual(self._sha(path), hashlib.sha256(data).hexdigest())
            self.assertGreater(srv.count, 3)        # 探测 1 次 + 至少 3 条连接
            self.assertEqual(sorted(os.listdir(out)), ['v.mp4'])     # 不留 .part / .vdstate
        finally:
            srv.close()

    def test_pause_then_resume_only_fetches_the_rest(self):
        data = os.urandom(6 * 1024 * 1024 + 3)
        sent = []
        srv = FastDownloadTest._range_server(data, delay=lambda a: 0.03, sent=sent)
        try:
            out = tempfile.mkdtemp(dir=_TMP)
            url = f'http://127.0.0.1:{srv.port}/v'
            stop = threading.Event()

            def hook(d):
                if d.get('status') == 'downloading' and (d.get('downloaded_bytes') or 0) > len(data) // 3:
                    stop.set()
            from yt_dlp.utils import DownloadCancelled
            with self.assertRaises(DownloadCancelled):
                self._run(url, out, should_stop=stop.is_set, hook=hook)
            self.assertTrue(os.path.exists(os.path.join(out, 'v.mp4.part.vdstate')))
            first = sum(sent)
            sent.clear()
            # 设置改成 1 条连接也要接着多连接的进度下（不能当成下完了）
            path = self._run(url, out, conns=1)
            self.assertEqual(self._sha(path), hashlib.sha256(data).hexdigest())
            self.assertLess(sum(sent), len(data) - first // 2)
            self.assertEqual(sorted(os.listdir(out)), ['v.mp4'])
        finally:
            srv.close()

    def test_single_connection_part_is_continued(self):
        """yt-dlp 自己的下载器下了一半的 .part（前面的字节是好的）：多连接接着下剩下的"""
        data = os.urandom(4 * 1024 * 1024 + 9)
        sent = []
        srv = FastDownloadTest._range_server(data, sent=sent)
        try:
            out = tempfile.mkdtemp(dir=_TMP)
            have = 3 * 1024 * 1024
            with open(os.path.join(out, 'v.mp4.part'), 'wb') as f:
                f.write(data[:have])
            path = self._run(f'http://127.0.0.1:{srv.port}/v', out)
            self.assertEqual(self._sha(path), hashlib.sha256(data).hexdigest())
            # 没有从头下（本地服务器会把要的整段先塞进网络缓冲区，被劈走的那半段也算进 sent，所以只能这样比）
            self.assertLess(sum(sent), len(data) - have // 2)
        finally:
            srv.close()

    def test_server_ignoring_range_falls_back_to_one_connection(self):
        data = os.urandom(3 * 1024 * 1024)

        def handle(h, n):         # 探测时假装支持分段，真下载时不管 Range、总是给整个文件
            if h.headers.get('Range') == 'bytes=0-0':
                h.send_response(206)
                h.send_header('Content-Range', f'bytes 0-0/{len(data)}')
                h.send_header('Content-Length', '1')
                h.end_headers()
                h.wfile.write(data[:1])
                return
            h.send_response(200)
            h.send_header('Content-Length', str(len(data)))
            h.end_headers()
            h.wfile.write(data)
        srv = _Server(handle)
        try:
            out = tempfile.mkdtemp(dir=_TMP)
            t0 = time.monotonic()
            path = self._run(f'http://127.0.0.1:{srv.port}/v', out)
            self.assertEqual(self._sha(path), hashlib.sha256(data).hexdigest())
            self.assertLess(time.monotonic() - t0, 5)
            self.assertEqual(sorted(os.listdir(out)), ['v.mp4'])
        finally:
            srv.close()

    def test_expired_url_is_reported_for_reparse_and_keeps_progress(self):
        """地址过期（403）：不在这里反复重试，马上报「HTTP Error 403」给 core 重新解析；进度文件留着，换了地址接着下"""
        data = os.urandom(4 * 1024 * 1024)
        served = [0]

        def handle(h, n):
            rng = h.headers.get('Range', '')
            a, b = rng.replace('bytes=', '').split('-')
            a, b = int(a), min(int(b), len(data) - 1)
            if a > 0 and served[0] > 1024 * 1024:
                h.send_response(403)
                h.send_header('Content-Length', '0')
                h.end_headers()
                return
            h.send_response(206)
            h.send_header('Content-Range', f'bytes {a}-{b}/{len(data)}')
            h.send_header('Content-Length', str(b - a + 1))
            h.end_headers()
            for i in range(a, min(b + 1, a + 256 * 1024), 64 * 1024):     # 每次最多给 256KB 就断开（逼它重新请求）
                h.wfile.write(data[i:min(i + 64 * 1024, b + 1)])
                served[0] += 64 * 1024
                time.sleep(0.02)
        srv = _Server(handle)
        try:
            out = tempfile.mkdtemp(dir=_TMP)
            from yt_dlp.utils import DownloadError
            t0 = time.monotonic()
            with self.assertRaises(DownloadError) as cm:
                self._run(f'http://127.0.0.1:{srv.port}/v', out)
            self.assertIn('HTTP Error 403', str(cm.exception))
            self.assertLess(time.monotonic() - t0, 15)
            self.assertTrue(os.path.exists(os.path.join(out, 'v.mp4.part.vdstate')))
        finally:
            srv.close()

    def test_subtitles_and_hls_are_not_taken_over(self):
        from app import fastfd
        p = {'vd_connections': 8}
        self.assertTrue(fastfd.eligible({'url': 'https://a/b.mp4', 'format_id': '1', 'protocol': 'https'}, p))
        self.assertFalse(fastfd.eligible({'url': 'https://a/b.srt', 'protocol': 'https'}, p))
        self.assertFalse(fastfd.eligible({'url': 'https://a/b.m3u8', 'format_id': '1', 'protocol': 'm3u8_native'}, p))
        self.assertFalse(fastfd.eligible({'url': 'https://a/b.mp4', 'format_id': '1', 'protocol': 'https'}, {}))
        self.assertFalse(fastfd.eligible({'url': 'https://a/b.mp4', 'format_id': '1', 'protocol': 'https',
                                          'fragments': [{}]}, p))


class CommentRepliesTest(unittest.TestCase):
    def test_stop_inside_a_thread_keeps_its_replies(self):
        """楼中楼抓到一半停止：这一层已经抓到的回复也要保留（以前整层丢掉）"""
        o = comments.Options(formats=('csv',), images=False, avatars=False, sub_mode='all')
        main = dict(_reply(1), rcount=50)
        f = _fetcher([_page([main], end=True)], opts=o)
        main_get, calls = f._get, [0]

        def get(path, params, sign=False):
            if path != '/x/v2/reply/reply':
                return main_get(path, params, sign)
            calls[0] += 1
            if calls[0] == 2:                 # 第二页回复之前点了「停止」
                f.cancel.set()
                raise comments.Canceled()
            return {'replies': [dict(_reply(100 + i), root=1, parent=1) for i in range(20)]}
        f._get = get
        f._pause = lambda: None
        r = f.fetch('https://www.bilibili.com/video/BV1xx411c7mD')
        self.assertEqual((r.n_main, r.n_sub, r.stopped), (1, 20, '已停止'))


class CsvDisplayTest(unittest.TestCase):
    def test_floor_numbers_and_long_ids_stay_text(self):
        """Excel 会把楼层号「1-1」认成日期、16 位 UID 丢精度：CSV 里都按文字写"""
        main = comments.Fetcher._norm(dict(_reply(1), mid=3546123456789012), 0)
        main['replies'].append(comments.Fetcher._norm(dict(_reply(2), root=1, parent=1), 0))
        res = comments.Result(meta={'title': 't'}, comments=[main], options=comments.Options())
        path = os.path.join(tempfile.mkdtemp(dir=_TMP), 'c.csv')
        comments.write_csv(res, path)
        with open(path, encoding='utf-8-sig', newline='') as f:
            rows = list(csv.reader(f))[1:]
        self.assertEqual(rows[0][3], '\t3546123456789012')
        self.assertEqual(rows[1][0], '\t1-1')
        self.assertEqual(rows[0][0], '1')


class YoutubeCommentTest(unittest.TestCase):
    def test_nested_replies_are_kept_and_linked(self):
        """回复别人回复的那种（parent 是回复的 ID）要归到主评论这一层，并认出回复的是哪一条"""
        raw = [{'id': 'A', 'parent': 'root', 'text': '主评论', 'author': '@a'},
               {'id': 'A.1', 'parent': 'A', 'text': '第一条回复', 'author': '@b'},
               {'id': 'A.2', 'parent': 'A.1', 'text': ' @b  回复 b', 'author': '@c'},
               {'id': 'A.3', 'parent': 'A', 'text': '@c 谢谢', 'author': '@b'},
               {'id': 'B', 'parent': 'root', 'text': '另一条', 'author': '@d', '_time_text': '3 days ago (edited)'}]
        mains = comments.Fetcher._yt_assemble(raw, comments.Options(sub_mode='all'))
        self.assertEqual([len(c['replies']) for c in mains], [3, 0])
        a2, a3 = mains[0]['replies'][1], mains[0]['replies'][2]
        self.assertEqual((a2['reply_to'], a2['parent'], a2['text']), ('b', 'A.1', '回复 b'))
        self.assertEqual((a3['reply_to'], a3['parent']), ('c', 'A.2'))
        self.assertEqual(a2['dialog'], a3['dialog'])          # 来回的回复串成同一段对话
        self.assertEqual(mains[1]['ago'], '3 天前（编辑过）')
        none = comments.Fetcher._yt_assemble(raw, comments.Options(sub_mode='none'))
        self.assertEqual(sum(len(c['replies']) for c in none), 0)

    def test_same_video_same_key(self):
        yt = ['https://www.youtube.com/watch?v=jNQXAC9IVRw', 'https://youtu.be/jNQXAC9IVRw?t=3',
              'https://m.youtube.com/watch?feature=share&v=jNQXAC9IVRw', 'https://www.youtube.com/shorts/jNQXAC9IVRw']
        self.assertEqual({comments.video_key(u) for u in yt}, {'yt:jNQXAC9IVRw'})
        self.assertEqual(comments.video_key('https://www.bilibili.com/video/BV13NWo6zE8B/?p=1'),
                         comments.video_key('看这个 BV13NWo6zE8B'))
        self.assertEqual(comments.platform_of('https://b23.tv/27ti8QK'), 'bili')
        self.assertEqual(comments.platform_of('https://example.com/a'), '')


class DriveTokenTest(unittest.TestCase):
    """谷歌云盘令牌：手机上以前是明文 JSON，现在和 B站登录一样加密；旧文件读出来就换成新格式"""

    def setUp(self):
        from app import secure_store
        self.ss = secure_store
        self.saved = (gdrive.TOKEN_PATH, gdrive.DIR, secure_store._backend)
        d = tempfile.mkdtemp(dir=_TMP)
        gdrive.DIR, gdrive.TOKEN_PATH = d, os.path.join(d, 'token.bin')
        # 假的 Keystore：按位取反，能看出来确实不是明文
        secure_store.set_backend(lambda b: bytes(x ^ 0xFF for x in b), lambda b: bytes(x ^ 0xFF for x in b))

    def tearDown(self):
        gdrive.TOKEN_PATH, gdrive.DIR, self.ss._backend = self.saved

    def _raw(self):
        with open(gdrive.TOKEN_PATH, 'rb') as f:
            return f.read()

    def test_old_plaintext_token_is_migrated(self):
        with open(gdrive.TOKEN_PATH, 'w', encoding='utf-8') as f:
            json.dump({'refresh_token': 'r-secret', 'email': 'a@b.c'}, f)
        self.assertEqual(gdrive.Auth._load_token(), ('r-secret', 'a@b.c'))
        raw = self._raw()
        self.assertTrue(raw.startswith(self.ss.MAGIC))
        self.assertNotIn(b'r-secret', raw)
        self.assertEqual(gdrive.Auth._load_token(), ('r-secret', 'a@b.c'))      # 新格式能读回来

    def test_new_token_is_encrypted_and_logout_removes_it(self):
        auth = gdrive.Auth.__new__(gdrive.Auth)
        auth._lock, auth._session = threading.Lock(), (lambda: None)
        auth.refresh_token, auth.email, auth._access, auth._expires = 'tok-2', 'x@y.z', None, 0
        auth._save_token()
        self.assertNotIn(b'tok-2', self._raw())
        self.assertEqual(gdrive.Auth._load_token(), ('tok-2', 'x@y.z'))
        auth.refresh_token = None                 # 不去谷歌那边撤销（离线）
        auth.logout()
        self.assertFalse(os.path.exists(gdrive.TOKEN_PATH))

    @unittest.skipUnless(os.name == 'nt', '旧的 Windows 令牌是 DPAPI 密文')
    def test_old_windows_dpapi_token_is_migrated(self):
        self.ss._backend = None
        with open(gdrive.TOKEN_PATH, 'wb') as f:
            f.write(self.ss.dpapi(json.dumps({'refresh_token': 'w-tok', 'email': ''}).encode(), True))
        self.assertEqual(gdrive.Auth._load_token(), ('w-tok', ''))
        self.assertTrue(self._raw().startswith(self.ss.MAGIC))
        self.assertEqual(gdrive.Auth._load_token(), ('w-tok', ''))


class SniffReadLimitTest(unittest.TestCase):
    """网页嗅探读内容有上限：服务器不理 Range、一直发几十 MB 时，读到上限就断开，不整个读进内存"""

    def _serve(self, ctype, total):
        sent = [0]

        def handle(h, n):
            h.send_response(200)
            h.send_header('Content-Type', ctype)
            h.send_header('Content-Length', str(total))
            h.end_headers()
            block = b'<p>' + b'x' * 65530 + b'\n'
            try:
                while sent[0] < total:
                    h.wfile.write(block)
                    sent[0] += len(block)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
        return _Server(handle), sent

    def test_huge_page_is_cut_at_limit(self):
        srv, sent = self._serve('text/html', 40 << 20)
        try:
            import requests
            r = page_sniff._fetch(requests.Session(), f'http://127.0.0.1:{srv.port}/big')
            text = page_sniff._text(r, 1 << 20)
            self.assertEqual(len(text.encode()), 1 << 20)
            threading.Event().wait(0.5)
            self.assertLess(sent[0], 20 << 20)           # 远没发完 40 MB 就被断开了
        finally:
            srv.close()

    def test_video_url_is_not_read_at_all(self):
        srv, sent = self._serve('video/mp4', 40 << 20)
        orig = page_sniff._session
        try:
            page_sniff._session = lambda: (__import__('requests').Session(), False)
            with self.assertRaises(page_sniff.SniffError):
                page_sniff.sniff_static(f'http://127.0.0.1:{srv.port}/v.mp4')
            threading.Event().wait(0.5)
            self.assertLess(sent[0], 20 << 20)
        finally:
            page_sniff._session = orig
            srv.close()

    def test_charset_from_meta(self):
        def handle(h, n):
            h.send_response(200)
            h.send_header('Content-Type', 'text/html')
            h.end_headers()
            h.wfile.write('<meta charset="gbk"><title>中文标题</title>'.encode('gbk'))
        srv = _Server(handle)
        try:
            import requests
            r = page_sniff._fetch(requests.Session(), f'http://127.0.0.1:{srv.port}/')
            self.assertIn('中文标题', page_sniff._text(r, 1 << 20))
        finally:
            srv.close()


class FriendlyErrorTest(unittest.TestCase):
    """解析报错 → 卡片上的中文提示"""

    def test_localized_windows_network_error_is_network_hint(self):
        # 中文 Windows 断网 / 代理不通时，系统报错里本身就有中文：不能当成提取器的中文提示原样显示
        raw = ("ERROR: [BiliBili] 1xx411c7mD: Unable to download webpage: ('Unable to connect to proxy', "
               "NewConnectionError(\"HTTPSConnection(host='127.0.0.1', port=9): Failed to establish a new connection: "
               "[WinError 10061] 由于目标计算机积极拒绝，无法连接。\")) (caused by ProxyError('x'))")
        self.assertTrue(core.friendly_error(Exception(raw))[0].startswith('网络连接失败'))
        raw = "ERROR: [youtube] abc: Unable to download API page: [Errno 11001] getaddrinfo 失败"
        self.assertTrue(core.friendly_error(Exception(raw))[0].startswith('网络连接失败'))

    def test_extractor_chinese_message_is_used(self):
        raw = 'ERROR: [DouyinShare] 7311: 抖音未返回作品数据（可能已删除或设为私密）; please report this issue'
        self.assertEqual(core.friendly_error(Exception(raw))[0], '抖音未返回作品数据（可能已删除或设为私密）')
        raw = 'ERROR: [KuaishouShare] 没有找到视频地址'
        self.assertEqual(core.friendly_error(Exception(raw))[0], '没有找到视频地址')


@unittest.skipUnless(importlib.util.find_spec('yt_dlp'), '没装 yt-dlp')
class ProbeTest(unittest.TestCase):
    def test_read_only_cwd_parse_and_reparse(self):
        from app.config import Settings
        url = 'https://www.youtube.com/watch?v=example1234'
        settings = Settings()
        logger = core._Logger()
        seen = []

        def check(ydl, source, download=False):
            def download_sample(path, fmt, test):
                seen.append(Path(path).parent)
                self.assertEqual(seen[-1].parent, Path(core.DATA))
                Path(path + '.part').write_bytes(b'fragment')
                return True, True
            ydl.dl = download_sample
            formats = list(ydl._check_formats([{'format_id': '616'}]))
            self.assertEqual(len(formats), 1)
            return {'id': 'sample', 'title': 'video', 'url': source, 'webpage_url': source, 'formats': formats}

        with tempfile.TemporaryDirectory() as cwd, mock.patch.object(core.yt().YoutubeDL, 'extract_info', check), \
                mock.patch.object(core, 'ensure_js_runtime'):
            previous = os.getcwd()
            os.chdir(cwd)
            try:
                os.chmod(cwd, 0o555)
                info = core.extract(core.base_options(settings, logger), url)
                video = core.ParsedVideo(url, info, 'video', 'YouTube', 1, '', [])
                task = core.DownloadTask(video, core.QualityOption('sample', 'test', '616', 'video'), _TMP)
                manager = core.DownloadManager(lambda: settings, mock.Mock(), mock.Mock())
                manager._reparse(task, info, logger)
                self.assertEqual(len(set(seen)), 2)
                self.assertFalse(any(p.exists() for p in seen))
                self.assertEqual(list(Path.cwd().iterdir()), [])
                with self.assertRaisesRegex(RuntimeError, 'abort'):
                    with core.probe_ydl({}) as ydl:
                        failed = Path(ydl.get_output_path('temp'))
                        raise RuntimeError('abort')
                self.assertFalse(failed.exists())
            finally:
                os.chdir(previous)
                os.chmod(cwd, 0o700)


class DownloadRetryTest(unittest.TestCase):
    """下载断了不要立刻连试 10 次就放弃（电脑刚睡醒、网络还没连上时一两秒就试完了）：重试之间要等一会儿"""

    def test_sleep_grows_and_is_capped(self):
        self.assertEqual([core._retry_sleep(n) for n in range(7)], [1, 2, 4, 8, 10, 10, 10])

    @unittest.skipUnless(importlib.util.find_spec('yt_dlp'), '没装 yt-dlp（GitHub 上的自动检查只装了 requests）')
    def test_broken_download_sleeps_then_resumes(self):
        data = os.urandom(200_000)

        def handle(h, n):
            rng = h.headers.get('Range')
            start = int(rng.split('=')[1].split('-')[0]) if rng else 0
            h.send_response(206 if start else 200)
            if start:
                h.send_header('Content-Range', f'bytes {start}-{len(data) - 1}/{len(data)}')
            h.send_header('Content-Length', str(len(data) - start))
            h.send_header('Accept-Ranges', 'bytes')
            h.end_headers()
            h.wfile.write(data[start:start + 80_000] if n == 1 else data[start:])   # 第一次只给一部分就断开
        srv = _Server(handle)
        slept = []
        out = tempfile.mkdtemp(dir=_TMP)
        try:
            class S:
                proxy, cookie_mode, cookie_browser, cookie_file = '', 'none', '', ''
            opts = core.base_options(S(), core._Logger())
            real = opts['retry_sleep_functions']['http']
            opts['retry_sleep_functions'] = {'http': lambda n: (slept.append(n), real(n) * 0.05)[1]}
            opts.update(outtmpl={'default': os.path.join(out, '%(id)s.%(ext)s')}, noprogress=True)
            with core.new_ydl(opts) as ydl:
                ydl.process_ie_result({'id': 'f', 'title': 'f', 'ext': 'bin', 'extractor': 'test', 'extractor_key': 'Test',
                                       'webpage_url': 'http://x', 'url': f'http://127.0.0.1:{srv.port}/f.bin'}, download=True)
            with open(os.path.join(out, 'f.bin'), 'rb') as f:
                self.assertEqual(f.read(), data)
            self.assertTrue(slept, '断线后没有按设置等待再重试')
        finally:
            srv.close()


class TelegramRoutingTest(unittest.TestCase):
    """Telegram 链接交给 Telegram 部分（不交给视频解析）；文件夹名、卡片的键。"""

    def test_tg_urls(self):
        from app import tg as tg_ui
        for u in ('https://t.me/zsygr222', 'https://t.me/zsygr222/3894', 't.me/s/durov/1', 'https://telegram.me/x_y',
                  'https://t.me/+AbCdEfGhIjKl', 'https://t.me/joinchat/AbCdEfGhIjKl', 'https://t.me/c/123/45'):
            self.assertTrue(tg_ui.is_tg_url(u), u)
        for u in ('https://t.me/addstickers/abc', 'https://t.me/share/url?url=x', 'https://www.youtube.com/watch?v=1',
                  'https://example.com/t.me/x'):
            self.assertFalse(tg_ui.is_tg_url(u), u)
        self.assertTrue(tg_ui.has_tg_link('这是频道：https://t.me/zsygr222（51w订阅者）'))
        self.assertFalse(tg_ui.has_tg_link('https://b23.tv/abc'))
        # 粘贴的整段文字里，Telegram 链接不能被当成视频链接去解析
        urls = [u for u in core.extract_urls('看 https://t.me/zsygr222/3894 和 https://b23.tv/abc') if not tg_ui.is_tg_url(u)]
        self.assertEqual(urls, ['https://b23.tv/abc'])

    def test_keys_and_dir_names(self):
        from app import tg as tg_ui
        self.assertEqual(tg_ui.link_key({'username': 'ZsyGR222'}), 'u:zsygr222/0')
        self.assertEqual(tg_ui.link_key({'username': 'a', 'post': 5}), 'u:a/5')
        self.assertEqual(tg_ui.link_key({'channel': 42}), 'c:42/0')
        self.assertEqual(tg_ui.safe_dir_name('a/b:c*?.'), 'a b c')
        self.assertEqual(tg_ui.safe_dir_name('CON'), '_CON')
        self.assertEqual(tg_ui.safe_dir_name(''), 'Telegram 频道')
        self.assertEqual(len(tg_ui.safe_dir_name('长' * 100)), 60)

    def test_history_has_telegram_section(self):
        from app import history
        h = history.History(os.path.join(_TMP, 'tg-history.db'))
        names = {s['name'] for s in h.sections() if s.get('builtin')}
        self.assertIn('Telegram', names)
        h.add_parse(history.PAN, 'tg:123', '某频道', 'Telegram', '', 'https://t.me/x', '视频 3', 3, 0)
        sec = next(s for s in h.sections() if s.get('platform') == 'telegram')
        self.assertTrue(any(r['pkey'] == 'tg:123' for r in h.parses(section=sec['id'])))
        # 从 2.5.x（数据库版本 4，没有 Telegram 分区）升级：打开时补上
        h.conn.execute("DELETE FROM sections WHERE platform='telegram'")
        h.conn.execute('PRAGMA user_version=4')
        h.conn.commit()
        h.conn.close()
        h = history.History(os.path.join(_TMP, 'tg-history.db'))
        self.assertTrue(any(s.get('platform') == 'telegram' for s in h.sections()))
        h.conn.close()


if __name__ == '__main__':
    unittest.main()
