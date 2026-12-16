"""Same-origin account actions. Never expose engine RPC, files, or session credentials."""

import re
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import segno

from app import bili_lists, bilibili, browser, core, login_check, secure_store, site_login, tg
from app.config import BROWSERS
from .cloud import Cloud


class AccountError(ValueError):
    pass


def text(body, key, limit=None):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or (limit and len(value) > limit) or '\x00' in value:
        raise AccountError(f'请填写有效的 {key}')
    return value


def public_error(exc):
    # Keep upstream diagnostics verbatim except for actual credential values.
    return re.sub(r'(?i)([?&](?:access_token|refresh_token|upload_id|client_secret|token|api_hash)=)[^&\s]+',
                  r'\1***', str(exc)) or type(exc).__name__


def site_for(body):
    value = text(body, 'site').strip()
    site = site_login.get(value) or site_login.custom(value)
    if not site or not re.fullmatch(r'[\w.-]+', site.key) or '..' in site.key:
        raise AccountError('请填写有效的网站域名或网址')
    parsed = urlsplit(site.url)
    if parsed.scheme not in ('http', 'https') or parsed.username is not None or not parsed.hostname:
        raise AccountError('请填写有效的网站域名或网址')
    return site


class Accounts:
    def __init__(self, downloads):
        self.downloads = downloads
        self.settings = downloads.settings
        self.pan = downloads.pan
        self.lock = threading.RLock()
        self.qr = {}
        self.window = None
        self.bili_info = None
        self.cloud = Cloud(downloads)
        self.telegram = Telegram(self.pan, downloads.folder, self.cloud)
        browser.prefer(self.settings.login_browser)
        self.stop = threading.Event()
        self.renewal = threading.Thread(target=self.renew, name='bili-renew', daemon=True)
        self.renewal.start()

    def renew(self):
        while not self.stop.is_set():
            try:
                self.bili_info = bilibili.ensure_fresh()
            except Exception:
                pass  # A transport failure isn't expiry; explicit checks report it.
            if self.stop.wait(6 * 3600):
                break

    def proxy_changed(self):
        if self.downloads.pan_version:
            self.pan.call('tgConfig', proxy=self.settings.proxy or tg.system_proxy())

    def close(self):
        self.stop.set()
        self.renewal.join()
        browser.shutdown(plain=bool(self.window))
        self.cloud.close()

    def handle(self, body):
        try:
            action = text(body, 'action', 64)
            if action == 'list':
                return self.list()
            if action == 'cloudGuide':
                from app import cloud_guide
                return {'intro': cloud_guide.INTRO, 'steps': cloud_guide.STEPS, 'faq': cloud_guide.FAQ}
            if action.startswith('cloud'):
                return self.cloud.handle(action, body)
            if action.startswith('tg'):
                return self.telegram.handle(action, body)
            if action in ('pendingCaptchas', 'submitCaptcha', 'cancelCaptcha', 'refreshCaptcha'):
                if action == 'pendingCaptchas':
                    return {'items': self.pan.call(action) or [] if self.downloads.pan_version else []}
                params = {'id': text(body, 'id')}
                if action == 'submitCaptcha':
                    params['code'] = text(body, 'code', 100).strip()
                self.pan.call(action, **params)
                return {}
            if action == 'biliLists':
                name, sources = bili_lists.my_sources(bili_lists._session(self.settings.proxy))
                return {'name': name, 'sources': sources}
            if action == 'biliLoad':
                session = bili_lists._session(self.settings.proxy)
                _, sources = bili_lists.my_sources(session)
                source = next((s for s in sources if s['key'] == body.get('key')), None)
                if not source:
                    raise AccountError('没有这个列表')
                return {'entries': bili_lists.load(source, session)}
            if action == 'checkSite':
                key = text(body, 'site')
                if key == 'bilibili.com':
                    account = self.bili_info = bilibili.ensure_fresh()
                    return {'message': ('未登录' if not account else '登录已失效，请重新登录' if account.get('expired') else
                                        f"登录有效：{account['name']} · {account['vip_label'] or '不是大会员'}")}
                return self.check_site(site_for(body), body.get('force') is True)
            with self.lock:
                if action.startswith('site') or action.startswith('cookie'):
                    return self.website(action, body)
                return self.provider(action, body)
        except AccountError:
            raise
        except Exception as exc:
            message = public_error(exc)
            for key in ('token', 'password', 'apiHash', 'code', 'phone', 'cookies', 'client', 'callback'):
                if value := body.get(key):
                    if isinstance(value, str):
                        message = message.replace(value, '***')
            raise AccountError(message) from None

    def list(self):
        saved = site_login.status()
        imports = [name for name in core.cookie_file_names() if not name.startswith(core.SITE_PREFIX)]
        cookies = core.folder_cookies()
        sites = {s.key: s for s in [*site_login.SITES, *site_login.listed()]}
        info = self.bili_info or {}
        result = {'bili': bilibili.is_logged_in(), 'biliExpires': bilibili.sessdata_expires(),
                  'biliInfo': {k: info[k] for k in ('name', 'vip_label', 'expired') if k in info},
                  'sites': [{'key': s.key, 'name': s.name, 'use': s.use, 'saved': s.key in saved,
                             'present': bool(login_check.login_cookies(s.key, cookies))} for s in sites.values()],
                  'browsers': [name for name, _ in browser.installed()], 'browser': self.settings.login_browser,
                  'imports': imports, 'cookieBrowsers': BROWSERS, 'cookieMode': self.settings.cookie_mode,
                  'cookieBrowser': self.settings.cookie_browser, 'cloud': self.cloud.status(), 'pan': [], 'tg': {}}
        if self.downloads.pan_version:
            result['pan'] = self.pan.call('accounts')
            result['tg'] = self.pan.call('tgStatus')
        else:
            result['panError'] = public_error(self.downloads.pan_error or '网盘引擎尚未启动')
        return result

    def refresh_shares(self, provider):
        self.downloads.refresh_shares(provider)

    def refresh_videos(self, key):
        downloads = self.downloads
        with downloads.lock:
            for job_id, job in downloads.jobs.items():
                view = job['view']
                if view['kind'] != 'video' or view['state'] not in ('error', 'ready') or job.get('discard'):
                    continue
                url = view['url']
                if key == 'bilibili.com':
                    host = urlsplit(url).hostname or ''
                    if not any(login_check.match(host, k) for k in ('bilibili.com', 'b23.tv', 'bili2233.cn')):
                        continue
                elif view['state'] != 'error' or getattr(site_login.guess(url), 'key', '') != key:
                    continue
                job['videos'] = []
                view.update(state='pending', error='', raw='', action='', site='', videos=[])
                view.pop('playlist', None)
                downloads.submit_video(job_id, url)

    def check_site(self, site, force):
        got = login_check.check(site.key, self.settings, saved=site_login.logged_in(site.key), force=force)
        return {'message': got.text, 'state': got.state}

    def website(self, action, body):
        if action == 'cookieImport':
            jar = secure_store.parse_cookies(text(body, 'cookies'))
            if not jar:
                raise AccountError('没有读到 Cookie，请使用 Netscape 格式的 cookies.txt')
            name = 'import_' + secrets.token_hex(5)
            secure_store.save_cookies(str(Path(core.COOKIE_DIR) / (name + '.bin')), jar)
            login_check.forget()
            for key, _ in login_check.sites_in(jar):
                self.refresh_videos(key)
            return {'count': len(jar), 'sites': [s for _, s in login_check.sites_in(jar)]}
        if action == 'cookieRemove':
            name = text(body, 'name')
            if name.startswith(core.SITE_PREFIX) or name not in core.cookie_file_names():
                raise AccountError('未找到导入的文件')
            path = str(Path(core.COOKIE_DIR) / (name + '.bin'))
            secure_store.remove(path)
            secure_store.forget(path)
            login_check.forget()
            return {}
        if action == 'cookieMode':
            mode, name = body.get('mode'), body.get('name')
            if mode not in ('none', 'browser') or name not in BROWSERS:
                raise AccountError('请选择浏览器')
            with self.downloads.lock:
                self.settings.cookie_mode = mode
                self.settings.cookie_browser = name
                self.settings.save()
            login_check.forget()
            return {}
        if action == 'siteOpen':
            site = site_for(body)
            name = body.get('browser', '')
            if name not in ('', *browser.NAMES):
                raise AccountError('请选择登录浏览器')
            if self.window and browser.plain_open():
                raise AccountError('请先完成或取消正在进行的登录')
            if not browser.available():
                raise AccountError(browser.NOT_FOUND + '，也可以导入 cookies.txt')
            with self.downloads.lock:
                self.settings.login_browser = name
                self.settings.save()
            browser.prefer(name)
            name = browser.find_browser()[1]
            browser.open_plain(site.url, name)
            flow = secrets.token_urlsafe()
            self.window = flow, site, name
            return {'flow': flow, 'browser': name, 'site': site.name}
        if action in ('siteSave', 'siteCancel', 'sitePoll'):
            if not self.window or self.window[0] != body.get('flow'):
                raise AccountError('登录窗口已关闭，请重新开始')
            if action == 'sitePoll' and browser.plain_open():
                return {'waiting': True}
            _, site, name = self.window
            browser.close_plain()
            self.window = None
            if action == 'siteCancel':
                return {}
            cookies = browser.read_cookies(name)
            if ((site.names and not site_login.has_login(site, cookies)) or
                    not site_login.save(site, cookies, name)):
                raise AccountError(f'没有检测到 {site.name} 的登录，请完成网站验证后再关闭窗口')
            self.refresh_videos(site.key)
            return self.check_site(site, True)
        if action == 'siteLogout':
            site = site_for(body)
            site_login.logout(site)
            login_check.forget(site.key)
            return {}
        raise AccountError('未知的网站操作')

    def provider(self, action, body):
        provider = text(body, 'provider')
        if provider not in ('bili', 'baidu', 'quark', 'pan123', 'pikpak'):
            raise AccountError('不支持的登录平台')
        if action == 'startQR':
            if provider == 'bili':
                session = bilibili.TvQrLogin() if body.get('tv') is True else bilibili.QrLogin()
                result = {'image': segno.make_qr(session.generate()).png_data_uri(scale=6), 'hint': '请用哔哩哔哩 App 扫码'}
            else:
                result = self.pan.call('startQR', provider=provider)
                session = result.pop('id')
            result['flow'] = secrets.token_urlsafe()
            self.qr[provider] = result['flow'], session, time.monotonic()
            return result
        if action in ('cancelQR', 'pollQR'):
            flow, session, start = self.qr.get(provider, ('', None, 0))
            if not session or flow != body.get('flow') or time.monotonic() - start > 900:
                raise AccountError('登录已过期，请重新开始')
            if action == 'cancelQR':
                self.qr.pop(provider)
                return {}
            if provider == 'bili':
                state, message = session.poll()
                result = {'state': 'confirmed' if state == bilibili.SUCCESS else state, 'message': message}
                if state == bilibili.SUCCESS:
                    self.bili_info = None
                    login_check.forget('bilibili.com')
                    self.refresh_videos('bilibili.com')
            else:
                result = self.pan.call('pollQR', provider=provider, qrId=session)
            if result['state'] == 'confirmed' and provider != 'bili':
                self.refresh_shares(provider)
            if result['state'] not in ('waiting', 'scanned'):
                self.qr.pop(provider)
            return result
        if action == 'logout':
            self.qr.pop(provider, None)
            if provider == 'bili':
                bilibili.logout()
                self.bili_info = None
                login_check.forget('bilibili.com')
            else:
                self.pan.call('logout', provider=provider)
            return {}
        if action == 'loginToken' and provider in ('baidu', 'quark', 'pan123'):
            result = self.pan.call(action, provider=provider, token=text(body, 'token').strip())
            self.qr.pop(provider, None)
            self.refresh_shares(provider)
            return result
        if action == 'refreshAccount' and provider != 'bili':
            return self.pan.call(action, provider=provider, force=body.get('force') is True)
        raise AccountError('不支持的账号操作')


class Telegram:
    """Permit only user-facing methods. Server chooses paths and owns sessions."""

    def __init__(self, pan, folder, cloud):
        self.cloud = cloud
        self.pan, self.folder = pan, folder
        self.sessions = {}
        self.lock = threading.Lock()

    @staticmethod
    def mark_downloaded(items, folder):
        for item in items or ():
            path = folder / item['name']
            try:
                item['downloaded'] = (path.parent == folder and path.is_file()
                                      and path.stat().st_size == item['size'])
            except OSError:
                item['downloaded'] = False

    def handle(self, action, body):
        if action == 'tgDetect':
            return {'links': [link['url'] for link in self.pan.call(action, text=text(body, 'text'))]}
        if action == 'tgDialogs':
            return {'items': self.pan.call(action, timeout=90) or []}
        if action == 'tgOpen':
            url = text(body, 'url')
            result = self.pan.call(action, url=url, timeout=90)
            post = result.get('post')
            counts = result.get('counts') or {}
            key = f"tg:{result['peerId']}" + (f'/{post}' if post else '')
            info = ' · '.join(f'{tg.KIND_NAMES[k]} {counts[k]}' for k in tg.KINDS if counts.get(k))
            self.cloud.downloads.history.add_parse('pan', key, result['title'], 'Telegram', '',
                                                    url if post else result['url'], info, sum(counts.values()))
            with self.lock:
                folder = self.folder / 'Telegram' / tg.safe_dir_name(result['title'])
                self.sessions[result['sessionId']] = folder, str(result['peerId']), result['title'], url
            self.mark_downloaded(result.get('postItems'), folder)
            return result
        if action in ('tgScan', 'tgDownload', 'tgThumbs', 'tgClose'):
            session = text(body, 'sessionId')
            with self.lock:
                entry = self.sessions.get(session)
                if action == 'tgClose':
                    self.sessions.pop(session, None)
            if not entry:
                raise AccountError('请重新打开频道')
            if action == 'tgClose':
                self.pan.call(action, sessionId=session)
                return {}
            folder, peer, title, url = entry
            if action == 'tgScan':
                kind = text(body, 'kind')
                if kind not in tg.KINDS:
                    raise AccountError('请选择媒体类型')
                result = self.pan.call(action, sessionId=session, kind=kind, limit=tg.SCAN_BATCH, timeout=90)
                self.mark_downloaded(result.get('items'), folder)
                return result
            ids = body.get('ids')
            if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i.isdigit() for i in ids):
                raise AccountError('请先选择要下载的消息')
            if action == 'tgThumbs':
                return self.pan.call(action, sessionId=session, ids=ids)
            result = self.pan.call(action, sessionId=session, ids=ids, saveDir=str(folder), timeout=90)
            added = result['added'] or []
            if added:
                label = added[0]['name'] if len(added) == 1 else f'{title} · {len(added)} 个文件'
                self.cloud.downloads.history.add_batch(tg.PROVIDER, peer, label, url, str(folder),
                                                       [task['id'] for task in added])
                self.cloud.track(added)
            return {'added': len(added), 'errors': result['errors']}
        if action == 'tgSetApi':
            api_id = body.get('apiId')
            if type(api_id) is not int or not 0 <= api_id < 2 ** 31:
                raise AccountError('请填写有效的 API ID')
            return self.pan.call(action, apiId=api_id, apiHash=text(body, 'apiHash') if api_id else '')
        if action == 'tgLogout':
            self.pan.call(action)
            with self.lock:
                self.sessions.clear()
            return {}
        fields = {'tgLoginQR': '', 'tgLoginState': '', 'tgCancelLogin': '', 'tgSendCode': 'phone',
                  'tgResendCode': '', 'tgSignIn': 'code', 'tgPassword': 'password'}
        if action not in fields:
            raise AccountError('未知的 Telegram 操作')
        field = fields[action]
        result = self.pan.call(action, timeout=90, **({field: text(body, field)} if field else {})) or {}
        result.pop('qr', None)  # Render the PNG, never return the raw login URI.
        return result
