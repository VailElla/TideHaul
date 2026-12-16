"""在后台用电脑上的浏览器打开一个网页，拿它的内容（没有窗口，几秒就好）。只有电脑版有。

有的网页只给真的浏览器看：抖音网页版要先跑一段脚本才给数据，直接去请求只会得到验证页。
这里不模仿也不破解，就是让真的浏览器去打开；碰到要人来点的验证码就算了，返回 None。

用一个单独的配置目录（browser-page-edge 这样的）：里面没有用户的登录信息，也不会和登录窗口、资源嗅探抢同一个目录。
连着解析好几个时浏览器先留着，IDLE 秒没人用再关。"""
import base64
import logging
import os
import queue
import threading
import time

from . import browser
from .config import DATA

log = logging.getLogger(__name__)
IDLE = 20
# 只要网页本身：图片、视频、字体都不下
_BLOCK = ['*.jpg*', '*.jpeg*', '*.png*', '*.webp*', '*.gif*', '*.avif*', '*.heic*', '*.mp4*', '*.mp3*', '*.m4a*', '*.woff*', '*.ttf*']
_ARGS = ('--disable-extensions', '--disable-sync', '--disable-component-update', '--disk-cache-size=20971520',
         '--blink-settings=imagesEnabled=false')
_lock = threading.Lock()        # 一次只开一个网页
_browser = None
_timer = None


def available():
    return browser.available()


def _get():
    global _browser
    if _browser is not None and not _browser.alive:
        _browser.kill()
        _browser = None
    if _browser is None:
        name = browser.find_browser()[1]
        _browser = browser.Browser(headless=True, profile=os.path.join(DATA, f'browser-page-{name.lower()}'), extra=_ARGS)
    return _browser


def _close():
    global _browser
    b, _browser = _browser, None
    if b is not None:
        b.close(wait=2)


def _idle():
    if _lock.acquire(blocking=False):       # 正好又在用：那一次用完会重新计时
        try:
            _close()
        finally:
            _lock.release()


def fetch(url, marks, timeout=15):
    """打开 url，等到网页源码里 marks 这几段文字都有了，返回源码。timeout 秒内没有、浏览器用不了、碰到验证码都返回 None。"""
    global _timer
    if not available():
        return None
    with _lock:
        if _timer is not None:
            _timer.cancel()
        t0 = time.monotonic()
        try:
            html = _load(_get(), url, marks, timeout)
            log.info('后台打开网页 %s：%s（%.1f 秒）', url.split('?')[0], f'{len(html)} 字' if html else '没有拿到',
                     time.monotonic() - t0)
            return html
        except (browser.BrowserError, OSError) as e:
            log.warning('后台打开网页失败：%s', e)
            _close()
            return None
        finally:
            _timer = threading.Timer(IDLE, _idle)
            _timer.daemon = True
            _timer.start()


def _load(b, url, marks, timeout):
    cdp = b.cdp
    tid = cdp.call('Target.createTarget', {'url': 'about:blank'})['targetId']
    sid = cdp.call('Target.attachToTarget', {'targetId': tid, 'flatten': True})['sessionId']
    docs, done = set(), queue.Queue()

    def on_response(p, session):
        if session == sid and p.get('type') == 'Document':
            docs.add(p['requestId'])

    def on_finished(p, session):        # 回调在读线程里，不能在这里面发命令：交给下面的循环
        if session == sid and p.get('requestId') in docs:
            done.put(p['requestId'])
    cdp.on('Network.responseReceived', on_response)
    cdp.on('Network.loadingFinished', on_finished)
    try:
        cdp.call('Network.enable', {'maxTotalBufferSize': 64 << 20, 'maxResourceBufferSize': 32 << 20}, sid)
        cdp.call('Network.setBlockedURLs', {'urls': _BLOCK}, sid)
        cdp.call('Page.navigate', {'url': url}, sid)
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return None
            try:
                rid = done.get(timeout=min(left, 1))
            except queue.Empty:
                if cdp.closed:
                    raise browser.BrowserError('浏览器已经关闭') from None
                continue
            try:
                res = cdp.call('Network.getResponseBody', {'requestId': rid}, sid)
            except browser.BrowserError:        # 网页已经跳走了，这一份内容没留住：等下一份
                continue
            body = res.get('body') or ''
            if res.get('base64Encoded'):
                body = base64.b64decode(body).decode('utf-8', 'replace')
            if all(m in body for m in marks):
                return body
    finally:
        cdp.off('Network.responseReceived', on_response)
        cdp.off('Network.loadingFinished', on_finished)
        try:
            cdp.call('Target.closeTarget', {'targetId': tid}, timeout=3)
        except browser.BrowserError:
            pass


def shutdown():
    """软件退出时调用"""
    if _timer is not None:
        _timer.cancel()
    b = _browser            # 可能正在用：不等它，直接关（用它的那一边会得到「浏览器已经关闭」）
    if b is not None:
        b.close(wait=2)
