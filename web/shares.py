"""Browser-local navigation, engine-backed share selections and completion manifests."""
from pathlib import Path

from . import files
from .pan import PanError


def selection(tree, picked):
    """Resolve only engine-returned IDs, once, with selected folders covering descendants."""
    if not isinstance(picked, list) or not picked or not all(isinstance(i, str) for i in picked):
        raise ValueError('请先勾选文件或文件夹')
    ids = set(picked)
    chosen, sizes, unknown = [], [], 0
    seen = set()
    stack = [(entry, False) for entry in tree['']]
    while stack:
        entry, covered = stack.pop()
        key = entry['id']
        if key in seen:
            continue
        seen.add(key)
        if key in ids and not covered:
            chosen.append(entry)
            covered = True
        if entry['isDir']:
            if key in tree:
                stack.extend((child, covered) for child in tree[key])
            elif covered:
                unknown += 1
        elif covered:
            sizes.append(max(0, entry['size']))
    if not ids <= seen:
        raise ValueError('文件列表已经变化，请重新勾选')
    return chosen[::-1], sizes, unknown


class Shares:
    def share_tree(self, body):
        """Search unopened subfolders without putting the entire tree in each overview poll."""
        with self.lock:
            job = self.get_job(body, 'share', ready=True)
            sid = job['session']
            tree = job['entries']
            missing = [e['id'] for items in tree.values() for e in items if e['isDir'] and e['id'] not in tree]
        result = self.pan.call('listTree', sessionId=sid, ids=missing, timeout=240) if missing else {}
        with self.lock:
            if self.jobs.get(body['job']) is not job or job['session'] != sid:
                raise ValueError('解析结果已过期，请重新解析')
            tree.update(result.get('dirs') or {})
            return dict(result, dirs=tree.copy())

    def refresh_shares(self, provider):
        """Account handler calls this after login; don't replace a user's active selection."""
        with self.lock:
            sessions = [(key, job['session']) for key, job in self.jobs.items()
                        if job.get('link', {}).get('provider') == provider and 'session' in job]
        for key, sid in sessions:
            try:
                note = self.pan.call('downloadNote', sessionId=sid)
            except PanError as exc:
                note = str(exc)
            with self.lock:
                if self.jobs.get(key, {}).get('session') == sid:
                    self.update(key, note=note or '')
        self.retry_pan(provider=provider)

    def retry_pan(self, *, provider=None, batch=None):
        failed = [t for t in self.pan.call('listTasks') or [] if t['status'] == 'failed']
        if batch is not None:
            group = next((b for b in self.history.batches() if str(b['id']) == batch), None)
            if not group:
                raise ValueError('下载批次不存在')
            members = set(group['task_ids'])
            ids = [t['id'] for t in failed if t['id'] in members]
        else:
            ids = [t['id'] for t in failed if t['provider'] == provider and t.get('needLogin')]
        if ids:
            self.pan.call('resumeMany', ids=ids)
        return {'retried': len(ids)}

    def pan_batches(self, tasks):
        by_id = {task['id']: task for task in tasks}
        summaries = {}
        for batch in self.history.batches():
            members = [by_id[i] for i in batch['task_ids'] if i in by_id]
            if not members:
                continue
            done = sum(t['status'] == 'completed' for t in members)
            if done == len(members) and batch['state'] != 'done':
                self.history.update_batch(batch['id'], state='done')
            if len(members) > 1:
                summaries[members[0]['id']] = {
                    'id': batch['id'], 'title': batch['title'], 'done': done, 'total': len(members),
                    'failed': sum(t['status'] == 'failed' for t in members),
                    'verified': sum(bool(t.get('verified')) for t in members if t['status'] == 'completed'),
                    'size': sum(max(0, t['size']) for t in members),
                    'downloaded': sum(max(0, t['downloaded']) for t in members)}
        return summaries

    def pan_members(self, item):
        # The provider's selected, sanitized layout is authoritative. A directory
        # walk would also register stray files and partially downloaded neighbours.
        root = Path(item['filePath'])
        manifest = item['manifest']
        if (item.get('provider') != 'torrent' or item.get('files') != len(manifest)
                or sum(entry['size'] for entry in manifest) != item['size']):
            return []
        members = []
        for entry in manifest:
            rel = Path(entry['path'])
            if rel.anchor or '..' in rel.parts or not rel.parts:
                continue
            path = root / rel
            if mark := files.identity(self.folder, path, entry['size']):
                members.append((str(path), mark, entry['size']))
        if self.history.record_pan_artifact(item, 'manifest', members):
            return [p for p, _, _ in members]
        return []

    def pan_outputs(self, item):
        outputs = []
        for fid, path, mark, size in self.history.outputs('pan:' + item['id']):
            if Path(path).is_relative_to(item['filePath']) and files.identity(self.folder, path, size) == mark:
                outputs.append({'name': Path(path).relative_to(item['filePath']).as_posix(), 'size': size,
                                'download': f"/api/files/pan/{item['id']}/{fid}"})
        return outputs

    def pan_history_row(self, item, record=None):
        record = record or item
        row = {'id': 'pan:' + item['id'], 'title': record.get('custom_title') or item['name'],
               'orig_title': item['name'], 'platform': item['provider'], 'kind': 'pan',
               'section_id': record.get('section_id'),
               'quality': '网盘 / 种子', 'size': item['size'], 'ts': item['finishedAt'] / 1000,
               'filepath': item['filePath'], 'verified': item.get('verified'), 'files': item.get('files')}
        if self.pan_identity(item):
            row['download'] = f"/api/files/pan/{item['id']}"
        elif item['provider'] == 'torrent':
            row['outputs'] = self.pan_outputs(item)
        return row

    def pan_record(self, task_id):
        # Live tasks still take precedence (never serve a paused/incomplete
        # task). Removed tasks and offline engines use the completion record.
        if self.pan_version:
            try:
                for item in self.pan.call('listTasks', timeout=2) or []:
                    if item['id'] == task_id:
                        return item if item['status'] == 'completed' else None
            except PanError:
                pass
        return self.history.pan_downloads(task_id).get(task_id)
