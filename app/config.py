import json
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field, fields


def app_root():
    """程序所在目录：源码运行时为项目根目录，打包后为 exe 所在目录。只放程序文件（ffmpeg、网盘引擎等），不写数据。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# The Web launcher sets this before importing the download core.
ROOT = app_root()
ISOLATED_DATA_ROOT = os.environ.get('TIDEHAUL_DATA_ROOT') or os.path.join(os.path.expanduser('~'), '.tidehaul')
DATA = ISOLATED_DATA_ROOT
os.makedirs(DATA, mode=0o700, exist_ok=True)
CONFIG_PATH = os.path.join(DATA, 'config.json')
DEFAULT_DOWNLOAD_DIR = os.path.join(os.path.expanduser('~'), 'Downloads', 'TideHaul')

FILENAME_TEMPLATES = {
    'title_quality': ('标题 [清晰度]', '%(title).80s [{quality}].%(ext)s'),
    'title': ('标题', '%(title).100s.%(ext)s'),
    'title_id': ('标题 [视频ID]', '%(title).80s [%(id)s].%(ext)s'),
    'uploader_title': ('作者 - 标题', '%(uploader).30s - %(title).80s.%(ext)s'),
}

CODEC_PREFERENCES = {
    'compat': '兼容优先（H.264，任何播放器都能放）',
    'quality': '体积优先（AV1/VP9/H.265，同画质文件更小）',
    'best': '画质优先（同一清晰度选码率最高的，文件最大）',
    'h264': '指定 H.264',           # 指定编码：这个清晰度有就选它，没有的按兼容优先选
    'h265': '指定 H.265',
    'av1': '指定 AV1',
    'vp9': '指定 VP9',
}

COOKIE_MODES = {
    'none': '不使用',
    'browser': '从浏览器读取',
    'file': 'cookies.txt 文件',
}

SUBFOLDER_MODES = {
    'none': '不分文件夹（全部放在下载目录）',
    'platform': '按平台（如 Download\\B站\\）',
    'platform_uploader': '按平台 + 作者（如 Download\\B站\\UP主名\\）',
}

SUB_LANG_MODES = {
    'zh_orig': '中文 + 原语言（推荐）',
    'zh': '只要中文（没有中文时用原语言）',
    'all': '全部人工字幕',
}

DANMAKU_AREAS = {          # 弹幕显示范围：画面高度的百分之几（和 B站 播放器的那几档一样）
    10: '最上面一小条（10%）',
    25: '1/4 屏',
    50: '半屏',
    75: '3/4 屏（默认）',
    100: '全屏',
}

BROWSERS = ['firefox', 'edge', 'chrome', 'brave', 'opera', 'vivaldi', 'chromium']


@dataclass
class Settings:
    download_dir: str = DEFAULT_DOWNLOAD_DIR
    max_concurrent: int = 3
    fragment_threads: int = 8     # 分片格式（HLS / DASH）同时下几片
    connections: int = 8          # 直链格式每个文件同时用几条连接（多连接下载，1 = 不用）
    filename_template: str = 'title_quality'
    codec_preference: str = 'compat'
    proxy: str = ''               # 空 = 跟随系统代理
    login_browser: str = ''       # 登录网站用哪个浏览器：空 = 自动（Edge 优先）/ Edge / Chrome / Brave（app/browser.py）
    cookie_mode: str = 'none'
    cookie_browser: str = 'firefox'
    cookie_file: str = ''
    auto_parse_clipboard: bool = True
    save_cover: bool = False      # 下载视频时同时保存封面
    embed_cover: bool = True      # 把封面写进视频/音频文件（资源管理器、播放器里显示封面）
    subfolder: str = 'none'       # 自动分文件夹
    notify_done: bool = True      # 下载完成时系统通知
    notify_sound: bool = True     # 全部下载完成时提示音
    open_dir_when_done: bool = False
    save_danmaku: bool = False    # 下 B站 视频时要不要弹幕。2.8 起默认不要（以前默认下成弹幕版，#32）；老用户存过的设置不变
    burn_danmaku: bool = False     # 另外生成弹幕画进视频的高帧率「弹幕版」，任何播放器都流畅
    danmaku_fps: int = 0  # 0：跟随原片（含可变帧率）
    danmaku_area: int = 75        # 弹幕显示范围（DANMAKU_AREAS）
    danmaku_4k_60: bool = True    # 4K 及以上的视频，弹幕版最高 60 帧（4K 120 帧软件编码极慢，很多设备硬件解码不了）
    keep_original: bool = False   # 生成弹幕版后是否保留原视频和外挂弹幕
    burn_hint_shown: bool = False  # 「下到的是弹幕版，不要弹幕在哪关」提醒过了（只提醒一次）
    close_to_tray: bool = True    # 关闭窗口时缩小到托盘，下载继续
    tray_hint_shown: bool = False
    tour_shown: bool = False      # 第一次打开时的新手引导看过了（设置 → 新手帮助 里能再看）
    hotkey: str = 'Ctrl+Alt+D'    # 全局快捷键：解析剪贴板里的链接
    # Web 服务默认不联机检查；在“版本与更新”按实例开启。
    check_core_update: bool = False
    auto_core_update: bool = False   # 有新内核时在后台直接下载，重启后生效
    core_channel: str = 'stable'    # 内核更新通道：stable 稳定版 / nightly 预览版
    show_hdr: bool = True           # 解析结果里列出 HDR / 杜比视界版本
    douyin_live: bool = True        # 抖音图文：在后台用浏览器打开帖子，找出实况图的动态部分（见 webpage.py）
    cloud_upload: bool = False      # 输入框下的「云盘」开关：下载完同时上传到谷歌云盘
    cloud_keep_local: bool = True   # 上传完保留本地文件（关掉则移到回收站）
    check_app_update: bool = False   # 启动时检查软件新版本（GitHub 发布页）
    skip_app_version: str = ''      # 用户选了「跳过这个版本」的版本号
    save_subs: bool = True        # 字幕（B站 CC / YouTube 等）
    sub_langs: str = 'zh_orig'
    embed_subs: bool = False      # 把字幕放进视频文件里（播放器的字幕菜单里开关），不另存 .srt
    sub_hint_shown: bool = False  # 「字幕怎么显示」提醒过了（只提醒一次）
    yt_api_key: str = ''          # YouTube Data API v3 密钥（可选，抓 YouTube 评论用官方接口）
    font_scale: int = 100         # 设置 → 字体：整体字号（%）
    side_font_scale: int = 100    # 侧边栏字号（在整体字号的基础上，%）
    font_latin: str = ''          # 英文用的字体（空 = 自带的 VDSans）
    font_cjk: str = ''            # 中文用的字体（空 = 微软雅黑）
    font_serif: str = ''          # 标题用的衬线字体（空 = 自带的 VDSerif）
    dark_oled: bool = False       # 深色时用纯黑（OLED）
    theme: str = 'system'         # 外观：system 跟随系统 / light / dark
    avatar: str = ''  # Web 头像：只保存裁剪后的缩略图
    nickname: str = ''            # 首页问候语里的称呼
    show_tips: bool = True        # 显示功能说明（解释每个功能是做什么的小字）；关掉后界面更干净，状态和错误不受影响
    library_view: str = 'list'    # 「已下载的视频」怎么显示：list 列表 / grid 大封面
    sidebar_collapsed: bool = False
    preset: str = 'pick'          # 输入框下方的清晰度预设
    window_geometry: str = ''
    extra: dict = field(default_factory=dict)

    @classmethod
    def load(cls):
        data = {}
        try:
            with open(CONFIG_PATH, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            pass
        names = {f.name for f in fields(cls)}
        s = cls(**{k: v for k, v in data.items() if k in names})
        if data and 'tour_shown' not in data:     # 从旧版升级的老用户：不弹新手引导
            s.tour_shown = True
        if s.filename_template not in FILENAME_TEMPLATES:
            s.filename_template = 'title_quality'
        if s.codec_preference not in CODEC_PREFERENCES:
            s.codec_preference = 'compat'
        if s.sub_langs not in SUB_LANG_MODES:
            s.sub_langs = 'zh_orig'
        if s.danmaku_area not in DANMAKU_AREAS:
            s.danmaku_area = 75
        if s.subfolder not in SUBFOLDER_MODES:
            s.subfolder = 'none'
        if s.cookie_mode not in COOKIE_MODES:
            s.cookie_mode = 'none'
        if s.core_channel not in ('stable', 'nightly'):
            s.core_channel = 'stable'
        if s.theme not in ('system', 'light', 'dark'):
            s.theme = 'system'
        s.max_concurrent = min(max(int(s.max_concurrent or 3), 1), 10)
        if data.get('fragment_threads') == 4 and not s.extra.get('frag8'):
            s.fragment_threads = 8      # 2.7.1 及以前默认 4：没改过的跟着新的默认走（服务器远、延迟高时快一倍多）
        s.extra['frag8'] = True         # 以后用户自己改成 4 的不再动
        s.fragment_threads = min(max(int(s.fragment_threads or 8), 1), 16)
        s.connections = min(max(int(s.connections or 8), 1), 32)
        return s

    def save(self):
        tmp = CONFIG_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(asdict(self), f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)


def ffmpeg_dir():
    if os.name == 'nt':
        for root in (ROOT, getattr(sys, '_MEIPASS', ROOT)):
            directory = os.path.join(root, 'ffmpeg')
            if os.path.isfile(os.path.join(directory, 'ffmpeg.exe')):
                return directory
    executable = shutil.which('ffmpeg')
    return os.path.dirname(os.path.abspath(executable)) if executable else None
