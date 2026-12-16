'use strict';

// Each browser navigates independently; sending only checked IDs keeps all
// filenames, sizes and provider metadata authoritative on the server.
const shareViews = new Map();

function renderShare(job, card) {
  openHeading(card, job.title || '网盘分享', job.platform);
  let state = shareViews.get(job.id);
  if (!state || state.url !== job.url || state.revision !== job.revision) {
    state = {url: job.url, revision: job.revision, tree: new Map([['', job.entries]]),
      picked: new Set(), partial: new Set(), trail: [], query: '', warning: '', searching: false};
    shareViews.set(job.id, state);
  }
  const {tree, picked, partial, trail} = state;
  const login = () => action('登录网盘', () => window.openAccounts('网盘'));
  if (job.note) {
    card.append(element('p', job.note, 'metadata'), login());
  }
  const toolbar = element('div', '', 'row-actions share-controls');
  const search = element('input');
  search.type = 'search';
  search.placeholder = '搜索所有文件夹';
  search.setAttribute('aria-label', search.placeholder);
  search.value = state.query;
  const status = element('p', '', 'metadata');
  status.setAttribute('role', 'status');
  const crumb = element('div', '', 'row-actions share-controls');
  const list = element('div', '', 'pick-list share-list');
  const summary = element('p', '', 'metadata');
  const stage = element('div', '', 'metadata');
  const controls = element('div', '', 'row-actions');
  const current = () => trail.at(-1)?.id || '';
  let visible = [], selectedIDs = [], timer, sequence = 0;

  // Changing a folder also sets its loaded descendants; a folder expanded
  // later inherits its previous state. Recompute mixed states bottom-up.
  function mark(entries, on) {
    const stack = [...entries], seen = new Set();
    while (stack.length) {
      const {id} = stack.pop();
      if (seen.has(id)) continue;
      seen.add(id);
      if (on) picked.add(id); else picked.delete(id);
      for (const child of tree.get(id) || []) stack.push(child);
    }
  }
  function inherit() {
    mark([...picked].map(id => ({id})), true);
  }
  function updateSelection() {
    const seen = new Set();
    let size = 0, files = 0, folders = 0;
    partial.clear();
    function visit(entry) {
      const {id} = entry;
      if (seen.has(id)) return;
      seen.add(id);
      const children = tree.get(id);
      if (entry.isDir && children?.length) {
        children.forEach(visit);
        if (children.every(child => picked.has(child.id))) picked.add(id);
        else {
          picked.delete(id);
          if (children.some(child => picked.has(child.id) || partial.has(child.id))) partial.add(id);
        }
      } else if (picked.has(id)) {
        if (entry.isDir) folders++;
        else { files++; size += Math.max(0, entry.size); }
      }
    }
    tree.get('').forEach(visit);
    selectedIDs = [];
    const visited = new Set();
    function collect(entry) {
      if (visited.has(entry.id)) return;
      visited.add(entry.id);
      if (picked.has(entry.id)) selectedIDs.push(entry.id);
      else if (partial.has(entry.id)) tree.get(entry.id).forEach(collect);
    }
    tree.get('').forEach(collect);
    for (const box of list.querySelectorAll('input')) {
      box.checked = picked.has(box.value);
      box.indeterminate = partial.has(box.value);
    }
    summary.textContent = selectedIDs.length ? `已选 ${files} 个文件` + (size ? ` · ${bytes(size)}` : '') +
      (folders ? ` · ${folders} 个文件夹` : '') : '还没有选择';
    download.disabled = !selectedIDs.length || !!job.note || state.adding;
    clearTimeout(timer);
    const requestID = ++sequence;
    stage.replaceChildren();
    if (!download.disabled && ['baidu', 'quark', 'pikpak'].includes(job.provider)) {
      timer = setTimeout(async () => {
        try {
          const result = await request('/api/download-share', {job:job.id, entries:selectedIDs, check:true});
          if (requestID !== sequence) return;
          stage.textContent = result.text || '';
          stage.classList.toggle('error', !!result.warn);
          if (result.login) stage.append(login());
        } catch (error) {
          if (requestID === sequence) stage.textContent = error.message;
        }
      }, 300);
    }
  }
  const enqueue = async () => {
    if (!selectedIDs.length || state.adding || job.note) return;
    state.adding = true;
    download.textContent = '正在添加…';
    try {
      const result = await request('/api/download-share', {job:job.id, entries:selectedIDs});
      if (result.added) selectTab('tasks', true);
      notify('已添加 ' + result.added + ' 个任务' + (result.errors.length ? ' · ' + result.errors.join('\n') : ''),
        result.errors.length > 0);
      await refresh();
    } finally {
      state.adding = false;
      download.textContent = '下载所选';
      updateSelection();
    }
  };
  const download = action('下载所选', enqueue, true);
  card.classList.add('batch-share');
  card.enqueue = enqueue;
  controls.append(download, action('清空选择', () => { picked.clear(); updateSelection(); }));
  function show() {
    const query = state.query.trim().toLowerCase();
    visible = query ? Array.from(tree.values()).flat().filter(entry => entry.name.toLowerCase().includes(query)) : tree.get(current());
    status.textContent = state.searching ? '正在读取所有文件夹…' : query ? `找到 ${visible.length} 项 ${state.warning}` : '';
    crumb.replaceChildren();
    if (query) crumb.append(action('退出搜索', () => { state.query = search.value = ''; show(); }));
    else if (trail.length) crumb.append(action('返回上一级', () => { trail.pop(); show(); }),
      element('span', trail.map(e => e.name).join(' / '), 'muted'));
    const rows = pickList(visible, (entry, row) => {
      if (query) row.querySelector('label span').textContent = entry.path || entry.name;
      if (entry.isDir && !query) row.append(action('打开文件夹', async () => {
        const before = current();
        if (!tree.has(entry.id)) {
          const result = await request('/api/share-dir', {job:job.id, directory:entry.id, local:true});
          tree.set(entry.id, result.entries);
          inherit();
        }
        if (current() === before && !state.query) { trail.push(entry); show(); }
      }));
      else row.append(element('span', entry.isDir ? '文件夹' : bytes(entry.size), 'muted'));
    });
    const fragment = document.createDocumentFragment();
    while (rows.firstChild) fragment.append(rows.firstChild);
    list.replaceChildren(fragment);
    if (!visible.length) list.append(element('p', query ? '没有匹配项' : '这个文件夹没有可列出的文件。', 'metadata'));
    list.scrollTop = 0;
    only.hidden = !query;
    updateSelection();
  }
  list.addEventListener('change', event => {
    const box = event.target;
    mark([{id:box.value}], box.checked);
    updateSelection();
  });
  const only = action('只选这些', () => { picked.clear(); mark(visible, true); updateSelection(); });
  toolbar.append(search, action('全选', () => { mark(visible, true); updateSelection(); }),
    action('全不选', () => { mark(visible, false); updateSelection(); }), only);
  search.addEventListener('input', async () => {
    state.query = search.value;
    if (!state.query.trim() || state.searched || state.searching) { show(); return; }
    state.searching = true;
    show();
    try {
      const result = await request('/api/share-tree', {job:job.id});
      for (const [id, entries] of Object.entries(result.dirs)) tree.set(id, entries);
      inherit();
      state.warning = [result.failed ? `${result.failed} 个文件夹读取失败` : '', result.truncated ? '条目过多，结果不完整' : ''].filter(Boolean).join(' · ');
      state.searched = !state.warning;
    } catch (error) {
      state.warning = error.message;
    } finally {
      state.searching = false;
      state.show();
    }
  });
  state.show = show;
  card.append(toolbar, status, crumb, list, summary, stage, controls);
  show();
}

function appendPanBatch(card, task) {
  if (!String(task.id).startsWith('pan:')) return;
  const parts = [task.files && `${task.files} 个文件`, task.verified && `${task.verified} 校验通过`,
    task.conns && `${task.conns} 个连接`, task.retryAt && `自动重试 ${new Date(task.retryAt).toLocaleTimeString()}`];
  if (parts.some(Boolean)) card.append(element('p', parts.filter(Boolean).join(' · '), 'metadata'));
  if (task.needLogin) card.append(action('登录后重试', () => window.openAccounts('网盘')));
  const batch = task.batch;
  if (!batch) return;
  const details = [`${batch.title} · 批次完成 ${batch.done}/${batch.total}`, batch.verified && `已校验 ${batch.verified} 个`,
    batch.size && `${bytes(batch.downloaded) || '0 B'} / ${bytes(batch.size)}`];
  card.append(element('p', details.filter(Boolean).join(' · '), 'metadata'));
  if (batch.failed) card.append(action(`重试本批失败的 ${batch.failed} 项`, async () => {
    await request('/api/task-action', {task:`batch:${batch.id}`, action:'resume'});
    await refresh();
  }));
}

function appendPreview(parent, item) {
  if (!item.preview || !item.download) return;
  const label = item.name || item.file || item.title;
  const button = action('预览', async () => {
    const url = item.download.replace('/api/files/', '/api/preview/');
    const dialog = element('dialog', '', 'file-preview');
    dialog.setAttribute('aria-label', label);
    const title = element('div', '', 'item-heading');
    title.append(element('h2', label), action('关闭', () => dialog.close()));
    dialog.append(title);
    document.body.append(dialog);
    dialog.showModal();
    const kind = item.preview.split('/')[0];
    const media = element({image:'img', video:'video', audio:'audio', text:'pre'}[kind]);
    dialog.append(media);
    const controller = new AbortController();
    dialog.addEventListener('close', () => {
      controller.abort();
      media.removeAttribute('src');
      media.load?.();
      dialog.remove();
    });
    if (kind === 'text') {
      try {
        const response = await fetch(url, {headers:{Range:'bytes=0-262143'}, signal:controller.signal});
        if (!response.ok) throw new Error('成品不可用，请刷新下载列表');
        media.textContent = await response.text();
        if (item.size > 262144) dialog.append(element('p', '仅显示前 256 KB，请保存到设备查看全文。', 'metadata'));
      } catch (error) { if (dialog.open) media.textContent = error.message; }
    } else {
      media.alt = label;
      media.controls = media.playsInline = true;
      media.onerror = () => {
        if (dialog.open) media.replaceWith(element('p', '文件不可用或浏览器不支持此格式，请尝试保存到设备。'));
      };
      media.src = url;
    }
  });
  button.setAttribute('aria-label', `预览：${label}`);
  parent.append(button);
}
