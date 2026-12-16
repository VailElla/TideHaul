"""识别图片里的二维码（网盘分享海报、微信 / QQ 里截的图）：解出里面的链接，再照常解析。

解码用 zxing-cpp（Apache-2.0，pip 有 Windows 轮子，直接认 QImage）。电脑版：Ctrl+V 粘贴截图、把图片拖进窗口、
输入框「+」→「识别图片里的二维码…」。手机版用 ZXing（Java），文字处理在这里（见 explain）。"""
import os
import re

IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.gif', '.jfif', '.tif', '.tiff')
_URL_RE = re.compile(r'https?://\S+|magnet:\?\S+', re.I)


def is_image_file(path):
    return os.path.splitext(path or '')[1].lower() in IMAGE_EXTS


def explain(texts):
    """识别结果 → (要解析的文字, 给用户的提示, 提示的类型)。要解析的文字为空时只提示。"""
    links = [t for t in texts if _URL_RE.search(t)]
    if links:
        n = sum(len(_URL_RE.findall(t)) for t in links)
        return '\n'.join(links), f'从二维码里识别到 {n} 个链接，正在解析', 'ok'
    if texts:
        first = texts[0].replace('\n', ' ')
        return '', f'二维码里不是链接：「{first[:40]}{"…" if len(first) > 40 else ""}」', 'warning'
    return '', ('图片里没有找到二维码。微信小程序码（圆形的）识别不了；二维码太小、太模糊、被遮住也识别不了，'
                '可以截一张只有二维码的图再试'), 'warning'
