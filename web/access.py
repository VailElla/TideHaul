"""Explicit reverse-proxy origin and the shared queue's public projection."""

import argparse
import re
from urllib.parse import urlsplit


def public_origin(value):
    error = argparse.ArgumentTypeError('请指定单一 http(s) 源（不含路径、账号、查询参数或片段）')
    if not re.fullmatch(r'https?://[a-zA-Z0-9.-]+(?::[1-9][0-9]{0,4})?', value):
        raise error
    parsed = urlsplit(value)
    host = parsed.hostname
    if len(host) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part)
                                  for part in host.split('.')):
        raise error
    try:
        port = parsed.port
    except ValueError:
        raise error from None
    if port == {'http': 80, 'https': 443}[parsed.scheme]:
        port = None
    return f'{parsed.scheme}://{host}' + (f':{port}' if port else '')


LINK_IN_TEXT = re.compile(r'://|magnet:\?|(?:pan|yun)\.baidu\.com/|pan\.quark\.cn/|mega\.(?:nz|io|co\.nz)/', re.I)


def display(value):
    # Extractors may use the source URL as the title when metadata is missing.
    if isinstance(value, str) and LINK_IN_TEXT.search(value):
        return '已隐藏链接'
    return value


def fields(item, *keys):
    return {key: display(item[key]) for key in keys if key in item}


def shared_job(job):
    # Provider diagnostics, source URLs (including playlist links), paths and
    # session data stay on the host. Only selections and display fields travel.
    view = fields(job, 'id', 'kind', 'state', 'title', 'platform', 'label')
    if job.get('error'):
        view['error'] = '提取码或密钥错误' if job['state'] == 'password' else '解析失败，请检查链接或稍后重试'
    if 'videos' in job:
        view['videos'] = []
        for video in job['videos']:
            item = fields(video, 'title', 'platform', 'duration', 'uploader', 'danmaku')
            item['options'] = [fields(opt, 'label', 'size') for opt in video.get('options', [])]
            if video.get('locked'):
                item['locked'] = '此格式不可用'
            view['videos'].append(item)
    if 'playlist' in job:
        playlist = job['playlist']
        view['playlist'] = {'title': display(playlist['title']), 'entries': [
            {'id': str(i), 'title': display(item['title']) if item['title'] != item['url'] else f'视频 {i + 1}'}
            for i, item in enumerate(playlist['entries'])]}
    if 'entries' in job:
        view['entries'] = [fields(item, 'id', 'name', 'isDir', 'size') for item in job['entries']]
        view['dirs'] = [fields(item, 'name') for item in job['dirs']]
        if job.get('note'):
            view['note'] = '该分享暂不支持下载。'
    return view


def shared_view(result):
    view = fields(result, 'version', 'ffmpeg', 'pan')
    view['shared'] = True
    view['panError'] = '网盘引擎不可用' if result['panError'] else ''
    view['jobs'] = [shared_job(job) for job in result['jobs']]
    view['history'] = [fields(row, 'id', 'title', 'platform', 'quality', 'size', 'ts', 'download')
                       for row in result['history']]
    view['tasks'] = []
    for task in result['tasks']:
        item = fields(task, 'id', 'title', 'platform', 'detail', 'state', 'downloaded', 'size', 'speed',
                      'progress', 'download')
        if task.get('error'):
            item['error'] = '下载失败，请检查来源或稍后重试'
        view['tasks'].append(item)
    return view
