"""Web adapters for upstream settings, library, collections and import/export tools.

Do not import app modules using config.DATA before the launcher selects the instance.
"""
import base64
import hashlib
import threading
from pathlib import Path

from . import files
from .updates import Updates


PREFERENCES = '''max_concurrent fragment_threads connections filename_template codec_preference proxy
    save_cover embed_cover subfolder show_hdr douyin_live save_subs sub_langs embed_subs save_danmaku
    burn_danmaku danmaku_fps danmaku_area danmaku_4k_60 keep_original auto_parse_clipboard notify_done
    notify_sound open_dir_when_done theme nickname avatar show_tips dark_oled font_scale side_font_scale
    font_latin font_cjk font_serif library_view preset hotkey'''.split()
PAN_PREFS = ('maxConcurrent', 'connsPerTask', 'speedLimitKB', 'maxAutoRetries', 'proxy')


class Features(Updates):
    def set_live_photos(self):
        from app import webpage
        self.core.page_fetch = webpage.fetch if self.settings.douyin_live else None

    def thumbnail(self, body):
        from app import core
        job = self.get_job(body, 'video', ready=True)
        info = job['videos'][body['video']].info
        if body.get('picture'):
            item = core.gallery_items(info)[body['picture'] - 1]
            headers, url = item['headers'], item['thumb']
        else:
            headers, url = info.get('http_headers', {}), info['thumbnail']
        with core.new_ydl(core.base_options(self.settings, core._Logger())) as ydl:
            from yt_dlp.networking import Request
            with ydl.urlopen(Request(url, headers=headers)) as response:
                mime = response.headers.get('content-type', 'image/jpeg').split(';')[0]
                return {'image': f'data:{mime};base64,' + base64.b64encode(response.read()).decode()}

    def video_options(self, video):
        from app import details
        s = self.settings
        info = video.info
        auto = self.core.build_options(info, s.codec_preference, hdr=s.show_hdr)
        native = [] if info.get('vd_gallery') or info.get('vd_gif') else self.core.build_options(
            info, s.codec_preference, hdr=s.show_hdr, native=True)
        video.options = auto + native
        codecs = {f.get('format_id'): details.codec_name(f.get('vcodec')) for f in info.get('formats') or [info]}
        rates = {f.get('format_id'): f.get('fps') for f in info.get('formats') or [info]}
        human, translated = self.core.pick_subtitles(info, s.sub_langs)
        return {'options': [{'label': o.label, 'size': o.size, 'kind': o.kind, 'res': o.res, 'convert': o.convert, 'tag': o.tag,
                             'fps': rates.get(o.streams[0][0]) if o.streams else info.get('fps'),
                             'codec': codecs.get(o.streams[0][0], '') if o.streams and o.kind == 'video' else '',
                             'pinned': o.pinned_codec, 'format': o.format} for o in video.options],
                'subtitles': [self.core.sub_name(k, k in translated) for k in human + translated]}

    def refresh_options(self):
        for key, job in self.jobs.items():
            videos = job['view'].get('videos')
            if videos:
                self.update(key, videos=[dict(row, **self.video_options(video))
                                         for row, video in zip(videos, job['videos'])])

    def preferences(self, body):
        from app import config, core_update
        with self.lock:
            fields = body.get('values', {})
            for name in PREFERENCES:
                if name in fields and type(fields[name]) is not type(getattr(self.settings, name)):
                    raise ValueError(f'设置值类型不正确：{name}')
            for name in PREFERENCES:
                if name in fields:
                    setattr(self.settings, name, fields[name])
            if 'yt_api_key' in fields:
                self.settings.yt_api_key = fields['yt_api_key']
            if fields:
                self.settings.save()
                vars(self.settings).update(vars(config.Settings.load()))
                self.set_live_photos()
                self.manager._schedule()
                if any(key in fields for key in ('codec_preference', 'show_hdr', 'sub_langs')):
                    self.refresh_options()
            values = {k: getattr(self.settings, k) for k in PREFERENCES}
        if 'proxy' in fields:
            self.accounts.proxy_changed()
        pan = {}
        if self.pan_version:
            pan = self.pan.call('getSettings')
            if body.get('pan'):
                pan.update({k: body['pan'][k] for k in PAN_PREFS if k in body['pan']})
                self.pan.call('saveSettings', settings=pan)
                pan = self.pan.call('getSettings')
        choices = {'codec_preference': config.CODEC_PREFERENCES, 'subfolder': config.SUBFOLDER_MODES,
                   'filename_template': {key: v[0] for key, v in config.FILENAME_TEMPLATES.items()},
                   'sub_langs': config.SUB_LANG_MODES, 'danmaku_area': config.DANMAKU_AREAS}
        return {'values': values, 'choices': choices, 'pan': {k: pan[k] for k in PAN_PREFS if k in pan},
                'keySet': bool(self.settings.yt_api_key), 'current': core_update.current_version(),
                'pending': core_update.pending_version()}

    def library(self, body):
        from app import details, help_guide
        db, cmd = self.history, body.get('action')
        parse = body.get('parse')
        row, section = body.get('id'), body.get('section')
        if cmd == 'torrent':
            from app import config
            record = next((r for r in db.parses(kind='pan', limit=-1) if r['id'] == row), None)
            if not record or not record['pkey'].startswith('torrent:'):
                raise ValueError('找不到种子记录')
            if record['url'].lower().startswith(('https://', 'http://', 'magnet:?')):
                return self.submit({'text': record['url']})
            path = Path(record['url'])
            if (path.parent != Path(config.DATA) / 'torrents' or path.suffix != '.torrent'
                    or not path.is_file() or path.is_symlink()
                    or hashlib.sha256(path.read_bytes()).hexdigest() != path.stem):
                raise ValueError('种子文件已移走或更改，请重新导入')
            return self.open_torrent(path)
        if cmd == 'last-comments':
            from app import comments
            last = comments.last_export(body['url'])
            if not last:
                raise ValueError('没有可用的上次评论导出')
            files = []
            for r in db.recent(limit=-1):
                if r['platform'] == '评论' and r['filepath'] == last['out_dir']:
                    files.extend(self.outputs(f"video:{r['id']}"))
            return {'outputs': files, 'title':last['title'], 'main':last['n_main'], 'sub':last['n_sub']}
        if cmd == 'help':
            return {'groups': help_guide.groups('pc')}
        if cmd == 'visibility':
            db.set_section_hidden(section, body['hidden'])
        elif cmd == 'create':
            db.create_section(body['title'], kind=body['kind'])
        elif cmd == 'rename-section':
            db.update_section(section, name=body.get('title'), icon=body.get('icon'))
        elif cmd == 'delete-section':
            db.delete_section(section)
        elif cmd in ('rename','move') and not parse and str(row).startswith('pan:'):
            if cmd == 'move':
                db.move_pan(row[4:], section)
            else:
                db.rename_pan(row[4:], body['title'])
        elif cmd == 'rename':
            (db.rename_parse if parse else db.rename)(row, body['title'])
        elif cmd == 'move':
            (db.move_parses if parse else db.move)([row], section)
        elif cmd == 'delete':
            if not parse and isinstance(row, str) and row.startswith('pan:'):
                db.delete_pan(row[4:])
            else:
                (db.delete_parse if parse else db.delete)(row)
        elif cmd == 'clear':
            (db.clear_parses if parse else db.clear)()
        elif cmd == 'details':
            rec = next(r for r in db.recent(limit=-1) if r['id'] == row)
            return {'text': details.as_text(rec['title'], details.rows(rec, db.details([row])[row]))}
        return {}

    def record_outputs(self, owner, paths):
        for path in set(filter(None, paths)):
            try:
                info = files.inspect_file(self.folder, path)
            except (OSError, ValueError):
                continue
            self.history.add_output(owner, path, files.fingerprint(info), info.st_size)

    def outputs(self, owner):
        return [{'name': Path(path).name, 'size': size, 'download': f'/api/files/output/{fid}'}
                for fid, path, mark, size in self.history.outputs(owner)
                if mark == files.identity(self.folder, path, size)]

    def collection_view(self, job_id, col):
        with self.lock:
            job = self.jobs[job_id]
            job['collection'] = col
            self.update(job_id, playlist={
                'title': col.get('title') or col.get('kind') or '播放列表', 'lazy': bool(col.get('lazy') and not col.get('entries')),
                'sources': [{'key': s['key'], 'label': s.get('label') or s['title']} for s in col.get('sources', [])],
                'source': col.get('source'), 'current': col.get('current', -1), 'episodes': col.get('episodes'),
                'entries': [{k: e.get(k) for k in ('url','title','no','group','p','id','invalid','duration')}
                            for e in (col.get('entries') or [])]})

    def collection(self, body):
        from app import bili_lists, collection
        if body.get('mine'):
            col = bili_lists.my_collection(self.settings.proxy)
            with self.lock:
                job_id = self.new_job('video', '')
                self.update(job_id, state='ready')
        else:
            job = self.get_job(body, 'video', ready=True)
            job_id, col = body['job'], job['collection'].copy()
            if 'source' in body:
                bili_lists.switch(col, body['source'], self.settings.proxy)
            else:
                collection.load_lazy(col, lambda url: self.parser._flat(url, self.settings))
        self.collection_view(job_id, col)
        return {'job': job_id}

    def import_file(self, body):
        from app import config, qr_import
        data = base64.b64decode(body['data'])
        if body['kind'] == 'qr':
            import zxingcpp
            frame = zxingcpp.ImageView(data, body['width'], body['height'], zxingcpp.ImageFormat.Lum)
            text, message, _ = qr_import.explain(list(dict.fromkeys(b.text.strip() for b in zxingcpp.read_barcodes(frame))))
            if not text:
                raise ValueError(message)
            return dict(self.submit({'text': text}), message=message)
        if body['kind'] != 'torrent' or not 0 < len(data) <= 32 << 20:
            raise ValueError('请选择不超过 32 MB 的种子文件')
        folder = Path(config.DATA) / 'torrents'
        folder.mkdir(exist_ok=True)
        path = folder / (hashlib.sha256(data).hexdigest() + '.torrent')
        path.write_bytes(data)
        return self.open_torrent(path)

    def open_torrent(self, path):
        links = self.pan.call('detect', text=str(path))['shares']
        link = next((entry for entry in links if entry['provider'] == 'torrent'
                     and entry.get('extra', {}).get('kind') == 'file' and Path(entry['url']) == path), None)
        if not link:
            raise ValueError('无法打开种子，请重新导入')
        with self.lock:
            job_id = self.new_job('share', str(path), link=link)
            self.workers.submit(self.open_share, job_id)
        return {'ids': [job_id]}

    def retry_job(self, body):
        job = self.jobs[body['job']]
        view = job['view']
        if view['kind'] == 'share' and 'link' in job:
            self.update(view['id'], state='pending', error='')
            self.workers.submit(self.open_share, view['id'])
            return {'ids': [view['id']]}
        return self.submit({'text': view['url']})

    def background(self, kind, url, run):
        with self.lock:
            stop = threading.Event()
            job_id = self.new_job(kind, url, stop=stop)

        def work():
            try:
                self.update(job_id, state='ready', **run(job_id, stop))
            except Exception as exc:
                self.update(job_id, state='error', error=str(exc))
        self.workers.submit(work)
        return {'job': job_id}

    def sniff(self, body):
        from app import page_sniff
        if 'resource' in body:
            job = self.get_job(body, 'sniff', ready=True)
            res, cookies = job['resources'][body['resource']]
            from app.site_login import _to_cookie
            if res.protected:
                raise ValueError('这个视频受版权保护（DRM），无法下载')
            extra = page_sniff.extra_for(res, [_to_cookie(c) for c in cookies])
            extra.update(codec=res.codec, height=res.heights[0] if len(res.heights) == 1 else 0)
            extra['title'] = (res.page_title or job['view']['title'] or res.host)
            if body['resource']:
                extra['title'] += f" ({body['resource'] + 1})"
            with self.lock:
                new_id = self.new_job('video', res.url)
                self.submit_video(new_id, res.url, extra=extra)
            return {'job': new_id}
        url = body['url']

        def find(job_id, stop):
            cookies, resources, errors, title = {}, [], [], ''
            if not body.get('dynamic'):
                try:
                    from app import secure_store, site_login
                    site = site_login.for_url(url)
                    saved = (secure_store.load_cookies(site_login.path_of(site.key))
                             if site and site_login.logged_in(site.key) else None)
                    title, resources = page_sniff.sniff_static(url, cookies=saved, log=self.core_log)
                except page_sniff.SniffError as exc:
                    errors.append(str(exc))
            if not resources and not stop.is_set():
                self.update(job_id, status='正在后台打开网页并尝试播放…')
                try:
                    sn, cookies = page_sniff.sniff_dynamic(url, stopped=stop.is_set, log=self.core_log)
                    resources = sn.resources
                except Exception as exc:
                    errors.append(str(exc))
            if not resources:
                raise ValueError('\n'.join(errors) or '网页里没有找到视频')
            resources = page_sniff.ordered(resources)
            self.jobs[job_id]['resources'] = [(r, cookies.get(r.key, [])) for r in resources]
            return {'title': title or url, 'resources': [{'label': page_sniff.describe(r), 'url': r.url,
                    'protected': r.protected, 'size': r.size} for r in resources], 'note': '\n'.join(errors)}
        return self.background('sniff', url, find)

    def export_comments(self, body):
        from app import comments
        url = body['url']

        def fetch(job_id, stop):
            def progress(info):
                self.update(job_id, status=f"{info['stage']} · 主评论 {info['main']} · 回复 {info['sub']} · 图片 {info['media']}")
            opts = comments.Options.from_dict(body.get('options'))
            opts.out_root, opts.embed = str(self.folder / '评论'), True
            result = comments.Fetcher(opts, self.settings.proxy, progress, stop, self.settings,
                                      self.settings.yt_api_key).fetch(url)
            comments.remember(result, url)
            title = result.meta.get('title') or url
            outputs = [*result.files.values(), *result.created_media]
            row_id = self.history.add_record('comments:' + url, title, '评论', '', url, '评论', result.out_dir,
                                             sum(Path(p).stat().st_size for p in outputs))
            owner = f'video:{row_id}'
            self.record_outputs(owner, outputs)
            return {'title': title, 'outputs': self.outputs(owner), 'note': '\n'.join([*result.notes, result.stopped]),
                    'status': f'主评论 {result.n_main} · 回复 {result.n_sub}'}
        return self.background('comments', url, fetch)

    def close_job(self, body):
        job_id = body['job']
        with self.lock:
            job = self.jobs[job_id]
            if 'stop' in job:
                job['stop'].set()
            if job['view']['state'] == 'pending':
                job['discard'] = not body.get('stop')
            else:
                del self.jobs[job_id]
        if 'session' in job:
            self.pan.call('closeShare', sessionId=job['session'])
        return {}
