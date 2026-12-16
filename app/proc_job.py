"""子进程跟着软件一起退出（Windows Job Object）。

Windows 上父进程退出不会带走子进程：退出软件时如果正在合并音视频、生成弹幕版，ffmpeg 会留在后台继续跑，
占着 CPU 和文件，用户还看不到；软件崩溃时网盘引擎、内置浏览器也会留下。

做法：启动时建一个「关闭时结束所有成员」的 Job，之后用 subprocess 启动的每个子进程都放进去
（ffmpeg / ffprobe、yt-dlp 调用的 Deno、网盘引擎、内置浏览器……它们再启动的进程也自动在里面）。
软件不管怎么结束（正常退出、崩溃、被任务管理器结束），系统关掉 Job 句柄时会把里面的进程全部结束。

软件自己不进 Job：用 os.startfile 打开的播放器、资源管理器是用户要留着用的，不能跟着软件一起关。
需要留下来的子进程（重启软件时的新进程）用 `with proc_job.detached():` 启动。

顺便：干重活的后台子进程（ffmpeg / ffprobe：合并音视频、转音频格式、嵌封面、生成弹幕版；网盘引擎：下载、校验大文件）
用「低于正常」优先级启动（1-11，有用户反馈下载时电脑卡顿）。电脑空闲时速度不受影响，用户在用别的程序时让着它们。
"""
import ctypes
import os
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from ctypes import wintypes

_job = None
_local = threading.local()

_KILL_ON_JOB_CLOSE = 0x2000
_EXTENDED_LIMIT_INFORMATION = 9

_BELOW_NORMAL = 0x4000
# 进程优先级的几个标志（调用方自己指定了任何一个就不改）：IDLE、NORMAL、HIGH、REALTIME、BELOW_NORMAL、ABOVE_NORMAL
_PRIORITY_FLAGS = 0x40 | 0x20 | 0x80 | 0x100 | 0x4000 | 0x8000
_BACKGROUND_EXES = {'ffmpeg', 'ffprobe', 'pan-engine'}


def _program(args):
    """要启动的程序名（小写、不带 .exe），认不出时返回空字符串"""
    first = (args[0] if args else '') if isinstance(args, (list, tuple)) else args
    if isinstance(first, bytes):
        first = first.decode(errors='ignore')
    if not isinstance(first, (str, os.PathLike)):
        return ''
    first = os.fspath(first)
    if isinstance(args, str):        # 整条命令写成一个字符串：取第一段（可能带引号）
        first = first[1:].split('"', 1)[0] if first.startswith('"') else first.split(' ', 1)[0]
    name = os.path.basename(first).lower()
    return name[:-4] if name.endswith('.exe') else name


def background_flags(args, creationflags=0):
    """干重活的后台子进程加上「低于正常」优先级（调用方已经指定了优先级就不动）"""
    if _program(args) in _BACKGROUND_EXES and not creationflags & _PRIORITY_FLAGS:
        return creationflags | _BELOW_NORMAL
    return creationflags


class _BasicLimits(ctypes.Structure):
    _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                ('LimitFlags', wintypes.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', wintypes.DWORD),
                ('Affinity', ctypes.c_size_t), ('PriorityClass', wintypes.DWORD),
                ('SchedulingClass', wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                                               'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [('BasicLimitInformation', _BasicLimits), ('IoInfo', _IoCounters),
                ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]


def install():
    """程序启动时调用一次。返回是否生效（不是 Windows、或系统不允许时返回 False，软件照常运行）。"""
    global _job
    if _job is not None:
        return True
    if sys.platform != 'win32':
        return False
    try:
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        k32.SetInformationJobObject.restype = wintypes.BOOL
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.AssignProcessToJobObject.restype = wintypes.BOOL
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return False
        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = _KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, _EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(job)
            return False
    except (OSError, AttributeError):
        return False
    _job = job          # 句柄一直留到进程结束：进程一没，系统关掉它，Job 里的子进程随之结束

    original = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        cmd = args[0] if args else kwargs.get('args')
        flags = kwargs.get('creationflags', 0) or 0
        new = background_flags(cmd, flags)
        if new != flags and len(args) < 14:        # creationflags 是第 14 个位置参数：没有按位置传时才改
            kwargs['creationflags'] = new
        original(self, *args, **kwargs)
        if getattr(_local, 'detached', 0):
            return
        try:
            k32.AssignProcessToJobObject(_job, int(self._handle))
        except Exception:  # noqa: BLE001 - 放不进去就算了，不影响子进程运行
            pass

    subprocess.Popen.__init__ = init
    return True


def free_children():
    """打包版：之后从软件里打开的播放器、浏览器等，不再加载安装文件夹里的 DLL。

    PyInstaller 启动时把「到哪找 DLL」设成了 _internal，这个设置会传给从这里打开的每个程序：播放器会加载我们的
    VCRUNTIME140.dll、sqlite3.dll……版本不合适可能出怪问题；它还开着的时候更新软件，这些文件就删不掉，
    安装程序报「错误代码 5，拒绝访问」。Qt 的插件路径（环境变量）也会传下去，让别的 Qt 程序找到我们的插件。
    要在 QApplication 建好以后调用（那时 Qt 已经读过插件路径）。"""
    base = getattr(sys, '_MEIPASS', None)
    if sys.platform != 'win32' or not base:
        return
    os.add_dll_directory(base)          # 自己以后再加载的模块照样找得到（这个设置不会传给别的程序）
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    for k in ('QT_PLUGIN_PATH', 'QML2_IMPORT_PATH'):
        os.environ.pop(k, None)
    os.environ['PATH'] = os.pathsep.join(p for p in os.environ.get('PATH', '').split(os.pathsep)
                                         if os.path.normcase(p) != os.path.normcase(base))


def run_ffmpeg(cmd, cwd=None, should_stop=None):
    """运行一条 ffmpeg 命令直到结束。出错时抛 RuntimeError（带 ffmpeg 最后几行报错）；
    should_stop() 变成真（用户点了取消 / 暂停）时结束它、抛 InterruptedError。"""
    with tempfile.TemporaryFile() as err:
        p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        while True:
            try:
                p.wait(0.2)
                break
            except subprocess.TimeoutExpired:
                if should_stop and should_stop():
                    p.kill()
                    p.wait()
                    raise InterruptedError('cancelled') from None
        if p.returncode:
            err.seek(0)
            raise RuntimeError(err.read().decode('utf-8', 'replace').strip()[-300:] or f'ffmpeg 退出码 {p.returncode}')


def stay_awake():
    """告诉系统「还在干活」：重新计「多久不用就睡眠」的时间。下载、录直播、合并时隔一会儿叫一次，电脑就不会下到一半
    自己睡着（屏幕照常会关）；没有数据在传了就不再叫，该睡还是会睡。"""
    if os.name == 'nt':
        ctypes.windll.kernel32.SetThreadExecutionState(1)        # ES_SYSTEM_REQUIRED


@contextmanager
def detached():
    """在这个 with 里启动的子进程不进 Job，软件退出后继续运行。"""
    _local.detached = getattr(_local, 'detached', 0) + 1
    try:
        yield
    finally:
        _local.detached -= 1
