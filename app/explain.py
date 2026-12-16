"""解析失败以后告诉用户：出了什么事、接下来怎么办。电脑版、手机版共用。

很多人第一次用就直接粘贴 X、Instagram 或者别的网站的链接：没登录、没开代理，或者复制的是首页。以前只有一行字，长一点就被截断，
「怎么办」正好看不到；登录过的人也不知道登录到底有没有用（2026-12 反馈）。所以分成两截：一句话说出了什么事，再说怎么办；
跟登录有关的，先去问一下网站现在的登录还有没有效（login_check.py），再决定怎么说、给哪个按钮。"""
import re
import urllib.parse
from dataclasses import dataclass

from . import help_guide, login_check
from .login_check import BAD, NONE, OK, SAVED, match

PHONE = False           # 手机版由 android_bridge 设成 True：按钮和位置不一样

# 卡片上多给的按钮：去登录 / 重新登录 / 登录这个网站（不一定是登录的问题，不抢眼）/ 代理设置 / 怎么导入登录信息（手机上的 YouTube）
LOGIN, AGAIN, MAYBE, PROXY, IMPORT = 'login', 'again', 'maybe', 'proxy', 'import'
SNIFF = 'sniff'         # 没有专门的解析器：不是失败，改为从网页里找视频


@dataclass(frozen=True)
class Why:
    head: str
    body: str = ''
    act: str = ''
    site: str = ''      # 要登录的是哪个网站（主域名）
    dead: bool = False  # 链接不对、加了密：重试、更新内核都没有用

    @property
    def text(self):
        return self.head + ('\n' + self.body if self.body else '')

    __str__ = text.fget

    @property
    def help(self):
        """卡片上「看详细步骤」打开帮助里的哪一条（help_guide 里的标题）。话已经说全了的（链接不对、加了密）不给"""
        if self.dead:
            return ''
        if self.head.startswith('YouTube 拦住'):
            return help_guide.YT_BOT
        if self.head.startswith(('连不上', '网络连接失败')):
            return help_guide.PROXY
        if self.site and self.act != MAYBE:
            return {'tencent.com': help_guide.CHANNELS, 'bilibili.com': help_guide.BILI, 'x.com': help_guide.X_VIDEO}.get(self.site, help_guide.LOGIN)
        return help_guide.FAIL


NOT_HERE = '平时用的浏览器、App 里登录过不算，要在这里登录一次'
AFTER = '登录好会自动重新解析'
X_SHOW = '在 X 网页的 设置 → 隐私和安全 → 你看到的内容 里打开「显示可能含有敏感内容的媒体」'

# 会员视频网站、正版音乐：正片大多加了密，登录也没用
CLOSED = {'iqiyi.com': '爱奇艺', 'iq.com': '爱奇艺', 'v.qq.com': '腾讯视频', 'youku.com': '优酷', 'mgtv.com': '芒果TV',
          'netflix.com': 'Netflix', 'disneyplus.com': 'Disney+', 'primevideo.com': 'Prime Video',
          'max.com': 'HBO Max', 'hbomax.com': 'HBO Max', 'hulu.com': 'Hulu', 'tv.apple.com': 'Apple TV+', 'music.apple.com': 'Apple Music',
          'spotify.com': 'Spotify', 'crunchyroll.com': 'Crunchyroll'}

# 认得的平台里，哪些地址不是某一个视频。(域名, 首页 / 推荐页, 个人主页, 一条内容叫什么)
_PAGES = [
    ('x.com', r'(?:home|explore|notifications|messages|search|settings|i/bookmarks|i/flow)\b.*|', r'(?!i/)\w{1,15}(?:/(?:media|likes|with_replies|highlights))?', '推文'),
    ('instagram.com', r'(?:explore|direct|accounts)\b.*|', r'[\w.]+(?:/(?:reels|tagged))?', '帖子'),
    ('douyin.com', r'(?:jingxuan|follow|friend|discover|recommend|hot|channel)\b.*|', r'user/[^/]+', '视频'),
    ('kuaishou.com', r'(?:new-reco|brilliant|follow|search)\b.*|', r'(?:profile|u|user)/[^/]+', '视频'),
    ('xiaohongshu.com', r'explore|login|search_result.*|', r'user/profile/[^/]+', '笔记'),
    ('bilibili.com', r'index\.html|', None, '视频'),
    ('tiktok.com', r'(?:foryou|explore|following|live|friends)|', None, '视频'),
    ('youtube.com', r'', None, '视频'),
    ('weibo.com', r'(?:hot|newlogin|login|mygroups)\b.*|', r'(?:u/)?\d+', '微博'),
    ('baidu.com', r'(?:s|baidu)\b.*|', None, '视频'),
]
# 这些参数说明地址里其实指着一个视频（抖音网页版：主页 + modal_id）
_PICKED_RE = re.compile(r'(?:^|&)(?:modal_id|vid|v|id|aweme_id)=', re.I)


def _split(url):
    try:
        u = urllib.parse.urlsplit(url or '')
        return (u.hostname or '').lower(), u.path.strip('/'), u.query
    except ValueError:
        return '', '', ''


def page_kind(url):
    """认得的平台：'home' 网站首页 / 推荐页，'user' 个人主页，'' 是一条内容（或者不认得）"""
    host, path, query = _split(url)
    if _PICKED_RE.search(query):
        return ''
    for domain, home, user, _what in _PAGES:
        if match(host, domain) or domain == 'x.com' and match(host, 'twitter.com'):
            if re.fullmatch(home, path, re.I):
                return 'home'
            return 'user' if user and re.fullmatch(user, path, re.I) else ''
    return ''


def wrong_page(url):
    """复制的是首页、个人主页，不是某个视频：说清楚要复制哪种链接。不是这种情况返回 None"""
    kind, (host, path, query) = page_kind(url), _split(url)
    key = login_check.key_of(url)
    name = login_check.name_of(key)
    sep = '' if re.match(r'[一-鿿]', name) else ' '
    if kind:
        what = next(w for d, _h, _u, w in _PAGES if d == key)
        how = f'打开想下载的那条{what}' if what in ('推文', '帖子', '笔记', '微博') else '打开想下载的那个视频'
        tail = '（推文的链接里有 /status/ 和一串数字）' if key == 'x.com' else ''
        if kind == 'home':
            return Why(f'这是{sep}{name}{sep}的首页，不是某一个视频', f'{how}，点「分享」→「复制链接」，再粘贴到这里{tail}。', dead=True)
        return Why(f'这是{sep}{name}{sep}的个人主页，不是某一个视频',
                   f'现在还不能整个主页一起下。{how}，点「分享」→「复制链接」，再粘贴到这里{tail}。', dead=True)
    if host and not path and not query:
        return Why('这是网站的首页，没有找到视频', '打开能直接播放视频的那一页，复制它的网址再粘贴到这里。')
    return None


def closed_site(url):
    host = _split(url)[0]
    return next((name for d, name in CLOSED.items() if match(host, d)), '')


def _closed(name):
    return Why(f'{name} 的内容下不了' if re.match(r'\w+$', name, re.A) else f'{name}的内容下不了',
               '这类会员网站的电影、剧集、综艺、正版音乐大多加了密（版权保护），登录了会员也解不开，这不是软件坏了。'
               f'想留着看，可以用{name if re.match(r"[一-鿿]", name) else " " + name + " "}自己 App 里的缓存功能。', dead=True)


# 网页标题里有这些字：打开的不是要的那一页，是要真人点一下、拖一下的验证页（百度安全验证、Cloudflare 的「请稍候…」）
_GATE_RE = re.compile(r'(?:安全|人[机機]|访问|訪問|滑动|身份)[验驗][证證]|验证码|[请請]稍[候等]|just a moment|attention required|security check|captcha|access denied|'
                      r'(?:verify|checking|are) (?:you|that you|if you|your)\b', re.I)


def _gate(title, key):
    do = ('点「登录这个网站」，在打开的网页里把验证做完、看得到视频了，再点右上角的「完成」，会自动重新解析' if PHONE else
          '点「登录这个网站」，在打开的浏览器窗口里把验证做完、看得到视频了，再关掉窗口，软件会重新查找')
    return Why('这个网站要先做人机验证', f'打开这个网页，看到的是「{title}」：要真人来点，软件不能代替。可以试试{do}。还不行就换一个网络，或者过一会儿再试。', MAYBE, key)


_DRM = Why('这个视频加了密（DRM 版权保护），下不了', '网站不允许保存，登录了会员也解不开，这不是软件坏了。', dead=True)


def _login(url, state, hidden=False):
    """要登录才能看（hidden：X 没说要登录，只是说推文里没有视频）。state：现在的登录情况 login_check.Login"""
    key, name, who = state.key, state.name, f'（{state.who}）' if state.who else ''
    x = key == 'x.com'
    bili = key == 'bilibili.com'
    button = '扫码登录 B站' if bili and not PHONE else '登录 B站' if bili else '去登录'
    if state.state == NONE:
        if key == 'youtube.com' and PHONE:
            return Why('要登录 YouTube 才能看', '谷歌不允许在 App 里登录 YouTube：在电脑浏览器里登录、导出登录信息，再导入到手机。点「怎么导入」看步骤。', IMPORT, key)
        if hidden:
            return Why('这条推文里没有找到视频', f'在 X 里看得到视频的话，就是被标成了「敏感内容」，要登录才能看。你还没有在本软件里登录 X（{NOT_HERE}）：'
                                          f'点「去登录」，{AFTER}。推文里本来就只有文字的话，就没有东西可下。', LOGIN, key)
        return Why(f'要登录 {name} 才能看', f'你还没有在本软件里登录 {name}（{NOT_HERE}）。点「{button}」，{AFTER}。', LOGIN, key)
    if state.state == BAD:
        again = '怎么导入' if key == 'youtube.com' and PHONE else button if bili else '重新登录'
        return Why(f'{name} 的登录已经失效', f'刚才问过 {name}，它不认保存的登录了（过期、改过密码、在别处退出都会这样）。点「{again}」，{AFTER}。'
                   + ('推文里本来就只有文字的话，登录了也没有东西可下。' if hidden else ''),
                   IMPORT if key == 'youtube.com' and PHONE else AGAIN, key)
    if state.state == OK:
        if hidden:
            return Why('这条推文里没有找到视频', f'X 的登录是有效的{who}，不用重新登录。可能是推文里本来就没有视频；也可能被标成了「敏感内容」，'
                                          f'而你的账号没有打开显示：{X_SHOW}，再点「重试」。', '', key)
        why = ('要大会员、要单独付费，或者只给充电用户看的视频，账号没有权限就下不了。' if bili else
               f'可能是对方的私密账号你没有关注；也可能是「敏感内容」没有打开显示：{X_SHOW}，再点「重试」。' if x else
               '常见原因：对方是私密账号而你没有关注、要付费或会员、有年龄或地区限制。')
        return Why(f'你的 {name} 账号看不了这条内容', f'登录是有效的{who}，不用重新登录。{why}', '', key)
    if state.offline:
        return Why(f'要登录 {name} 才能看', f'保存过 {name} 的登录信息，但是刚才没连上 {name}，没法确认还有没有效。检查一下网络{"（VPN）" if PHONE else "和代理"}再点「重试」；'
                                      '还不行就「重新登录」。', AGAIN, key)
    return Why(f'要登录 {name} 才能看', f'保存过 {name} 的登录信息，但是这个网站没法确认还有没有效，多半是过期了，或者这个账号没有权限。'
                                  f'可以点「重新登录」再登录一次，{AFTER}。', AGAIN, key)


def _maybe(state):
    """不像是登录的问题，可是也说不准：没登录过、登录失效了的提一句"""
    if state is None or state.key in ('bilibili.com', 'youtube.com'):
        return '', ''
    if state.state == BAD:
        return f'保存的 {state.name} 登录也已经失效了：要登录才能看的话，先点「重新登录」。', AGAIN
    return ('如果这个网站要登录才能看视频，先点「登录这个网站」。', MAYBE) if state.state == NONE else ('', '')


# 报错里有这些字：(标题, 怎么办)。{node}：要代理的网站才有的后半句
_RULES = [
    (r'IP address is blocked|blocked from accessing', '网站不让当前的网络看这个视频', '多半是代理 / VPN 节点的地区不对：换一个节点再点「重试」（TikTok 用美国、日本、新加坡的，香港的不行）。'),
    (r'HTTP Error 404', '没有找到这个页面（404）', '链接可能复制得不完整，或者视频已经删了。在浏览器里打开这个链接看看；能看到视频的话，点「分享」重新复制一次。'),
    (r'HTTP Error 410', '这个视频已经删除（410）', ''),
    (r'HTTP Error 429|Too Many Requests', '请求太频繁，网站暂时不让访问（429）', '等几分钟再点「重试」{node}。'),
    (r'HTTP Error 412', '解析得太频繁，被网站拦下了（412）', '等几分钟再点「重试」{node}。'),
    (r'HTTP Error 403|Forbidden', '网站不让访问（403）', '过一会儿再点「重试」{node}。'),
    (r'HTTP Error 5\d\d', '网站的服务器出错了', '不是软件的问题：过一会儿再点「重试」。在浏览器里也打不开的话，就是网站那边坏了。'),
    (r'HTTP Error 4\d\d', '网站不让访问', '链接可能复制得不完整：在浏览器里打开看看，能看到视频的话，点「分享」重新复制一次{node}。'),
    (r'geo.?restrict|not available in your (?:country|region)|in your country', '这个地区看不了', '视频限制了地区：把代理 / VPN 换成能看这个视频的国家，再点「重试」。'),
    (r'unavailable|has been (?:removed|deleted)|was deleted|not available|no longer (?:available|exist)|does not exist|doesn.t exist|已删除|不存在',
     '这个视频看不了', '可能已经删除、设成了私密，或者当前的地区不能看。在浏览器里打开这个链接看看{node2}。'),
    (r'\b\w*(?:Type|Key|Index|Attribute|Value|Assertion)Error\b|object is not|object has no attribute|list index out of range', '没有解析出来',
     '网站给的内容和平时不一样：链接可能不对、视频可能已经删了，也可能是网站改版了。在浏览器里打开这个链接看看。'),
]


def explain(url, msg, raw, settings, saved=False, log=None, check=login_check.check, looked=False):
    """解析失败：core.friendly_error 给的 (提示, 原始报错) → Why。会联网问一下登录还有没有效，别在界面线程里叫。
    saved(主域名)：保存过这个网站的登录信息没有；looked：已经从网页里找过视频了，没有找到"""
    from . import core
    raw = raw or ''
    key = login_check.key_of(url)
    name = login_check.name_of(key)
    foreign = bool(core._PROXY_HOST_RE.search(_split(url)[0]))
    known = {}

    def state():
        if 'x' not in known:
            known['x'] = check(key, settings, saved=bool(saved and saved(key)), log=log) if key else None
        return known['x']

    if core.YUANBAO_PAGE in raw:
        old = '过期' in msg
        return Why('腾讯元宝的登录过期了' if old else '解析视频号，要先登录一次腾讯元宝',
                   '微信不在网页上放视频号的视频，要借腾讯元宝的网页来解析。点「登录元宝」，用微信、QQ 或手机号登录一次，以后就能直接解析。',
                   AGAIN if old else LOGIN, 'tencent.com')
    if msg in (core.NEED_PROXY, core.NETWORK_FAIL):
        if foreign:
            return Why(f'连不上 {name}', '这个网站在国内要开 VPN 才能打开。确认 VPN 开着、换个节点，再点「重试」。' if PHONE else
                       '这个网站在国内要开代理（VPN）才能打开。确认代理开着、换个节点，再点「重试」。只给浏览器装了代理插件不行：'
                       '要打开代理软件的「系统代理」，或者点「代理设置」填代理地址。', '' if PHONE else PROXY)
        return Why('网络连接失败', f'在浏览器里打开这个链接试试：浏览器也打不开，就是网络的问题。开着{" VPN " if PHONE else "代理"}的话，换个节点或者先关掉再试。')
    if 'DRM' in raw:
        return _closed(closed_site(url)) if closed_site(url) else _DRM
    if re.search(core.YT_BLOCK, raw, re.I):
        st = state()
        tried = '自动多试了几次还是被拦。' if 'not a bot' in raw else ''         # 见 core.past_bot_check
        if st.state in (NONE, BAD):
            how = ('点「怎么导入」，把 YouTube 的登录信息导入进来' if PHONE else '点「去登录」登录 YouTube' if st.state == NONE else '点「重新登录」，YouTube 的登录已经失效了')
            return Why('YouTube 拦住了当前的网络', f'{tried}多半是这个代理 / VPN 节点用的人太多，被当成了机器人：换一个节点再点「重试」；换了还这样，就{how}。',
                       IMPORT if PHONE else LOGIN if st.state == NONE else AGAIN, key)
        return Why('YouTube 拦住了当前的网络', f'{tried}已经登录了 YouTube，多半还是这个代理 / VPN 节点用的人太多：换一个节点再点「重试」。')
    if closed_site(url) and not core.needs_login(raw):
        return _closed(closed_site(url))
    page = wrong_page(url)
    if page and (page_kind(url) or re.search(r'播放列表(?:为空|是空的)', msg)):
        return page
    if msg.startswith('暂不支持'):
        return Why(msg, act=SNIFF)
    if msg == core.X_SENSITIVE:
        return _login(url, state(), hidden='No video could be found' in raw)
    if core.needs_login(raw):
        return _login(url, state())
    if msg in (core.OUTDATED_TEXT, core.FORMAT_GONE):
        return Why(core.OUTDATED_TEXT)
    ours = re.search(r'[一-鿿]', msg) and msg not in core.HINTS         # 自己的提取器说的话，已经很具体了
    rule = None if ours else next((r for r in _RULES if re.search(r[0], raw, re.I)), None)
    if rule:
        pattern, head, body = rule
        body = body.replace('{node}', '，或者换一个代理 / VPN 节点' if foreign else '').replace(
            '{node2}', '；提示地区限制的话，换一个代理 / VPN 节点' if foreign else '')
        if raw.startswith('[generic]') and re.search(r'HTTP Error (?:403|503)', raw):
            if not looked:                      # 不认识的网站，只是不让软件直接读：像浏览器那样打开，常常就能找到
                return Why(head, body, SNIFF)
            body += '也可以用电脑版试试。' if PHONE else ''
        more, act = _maybe(state()) if re.search(r'403|4\\d\\d|unavailable|Type', pattern) else ('', '')
        return Why(head, body + more, act, key if act else '')
    if not re.search(r'[一-鿿]', msg):            # 没有现成的中文说法：至少说清楚这是原话
        more, act = _maybe(state())
        said = re.sub(r'^\[[^\]]+\]\s*(?:\S+:\s+)?', '', msg)
        return Why('没有解析出来', f'报错的原话：{said}' + ('' if said.endswith(('…', '。', '.')) else '。') + more, act, key if act else '')
    return plain(msg)


def plain(msg):
    """现成的一句提示「出了什么事：怎么办」→ Why"""
    head, colon, body = msg.partition('：')
    if colon and len(head) <= 24:
        return Why(head, body if body.endswith(('。', '）', '…', '”', '」')) else body + '。')
    return Why(msg)


def nothing_found(url, settings, saved=False, log=None, check=login_check.check, drm=False, title=''):
    """没有专门解析器的网站，网页里也没有找到视频 → Why。title：打开以后网页的标题"""
    if closed_site(url):
        return _closed(closed_site(url))
    if drm:
        return _DRM
    if _GATE_RE.search(title or ''):
        return _gate(title.strip()[:40], login_check.key_of(url))
    page = wrong_page(url)
    if page:
        return page
    key = login_check.key_of(url)
    st = check(key, settings, saved=bool(saved and saved(key)), log=log) if key else None
    name = login_check.name_of(key)
    if st is None or st.state == NONE:
        login = f'要登录才能看（你还没有在本软件里登录这个网站，{NOT_HERE}）'
    elif st.state == BAD:
        login = f'{name} 的登录已经失效'
    elif st.state == OK:
        login = ''
    else:
        login = '要登录才能看（保存过登录信息，但没法确认还有没有效）'
    reasons = [r for r in (login, '视频在别的页面里：打开能直接播放的那一页，再复制它的网址', '视频加了密，下不了') if r]
    body = '可能是：' + '；'.join(f'{"①②③"[i]} {r}' for i, r in enumerate(reasons)) + '。'
    if PHONE:
        body += '也可以用电脑版试试，有的网站只给电脑上的浏览器看。'
    act = '' if st is None or st.state == OK else AGAIN if st.state in (BAD, SAVED) else MAYBE
    return Why('这个网页里没有找到视频', body, act, key if act else '')
