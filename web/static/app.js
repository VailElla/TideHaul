'use strict';

const get = id => document.getElementById(id);
const tabs = [...document.querySelectorAll('[role="tab"]')];
const taskStates = {
  queued: '等待中', running: '下载中', merging: '处理中', paused: '已暂停',
  done: '已完成', completed: '已完成', exists: '已存在', failed: '失败', canceled: '已取消'
};
let noticeTimer;
let refreshSequence = 0;
let appliedSequence = 0;

function element(tag, text, css) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (css) node.className = css;
  return node;
}

function notify(text, error = false) {
  const notice = get('notice');
  (document.querySelector('dialog[open]') || document.body).append(notice);
  notice.textContent = text;
  notice.classList.toggle('error', error);
  notice.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => { notice.hidden = true; }, error ? 12000 : 4500);
}

async function request(path, data) {
  const options = data === undefined ? {} : {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-TideHaul': '1'},
    body: JSON.stringify(data)
  };
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '请求失败');
  return result;
}

function action(label, run, primary = false) {
  const button = element('button', label, primary ? 'primary' : 'secondary');
  button.type = 'button';
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await run();
    } catch (error) {
      notify(error.message, true);
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

function selectTab(id, focus = false) {
  get('task-tools').hidden = id !== 'tasks';
  for (const tab of tabs) {
    const selected = tab.id === 'tab-' + id;
    tab.setAttribute('aria-selected', selected);
    tab.tabIndex = selected ? 0 : -1;
    get(tab.getAttribute('aria-controls')).hidden = !selected;
    if (selected && focus) tab.focus();
  }
}

function bytes(value) {
  if (!(value > 0)) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const unit = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1);
  return (value / 1024 ** unit).toFixed(unit ? 1 : 0) + ' ' + units[unit];
}

function openHeading(card, title, badge, style = '') {
  const heading = element('div', '', 'item-heading');
  heading.append(element('h2', title));
  if (badge) heading.append(element('span', badge, 'badge ' + style));
  card.append(heading);
}

function duration(value) {
  return Math.floor(value / 60) + ':' + String(Math.floor(value % 60)).padStart(2, '0');
}

function renderVideo(video, job, index) {
  const variant = element('div', '', 'variant');
  openHeading(variant, video.title, video.platform);
  const metadata = [video.uploader, video.duration && duration(video.duration)].filter(Boolean);
  if (metadata.length) variant.append(element('p', metadata.join(' · '), 'metadata'));
  if (video.locked) variant.append(element('p', video.locked, 'metadata'));
  if (!video.options.length) {
    if (!video.locked) variant.append(element('p', '没有可下载的格式', 'metadata'));
    return variant;
  }
  videoControls(variant, video, job, index);
  return variant;
}

function pickList(items, render) {
  const container = element('div', '', 'pick-list');
  for (const item of items) {
    const row = element('div', '', 'pick-row');
    const label = document.createElement('label');
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    const name = item.name || item.title;
    checkbox.value = item.id || item.url;
    label.append(checkbox, element('span', name));
    row.append(label);
    render?.(item, row);
    container.append(row);
  }
  return container;
}

function selected(list) {
  return [...list.querySelectorAll('input:checked')].map(input => input.value);
}

// A list can be reloaded or switched without resetting another client's picks.
const playlistChoices = new Map();
function renderPlaylist(playlist, job) {
  const container = disclosure([playlist.title, playlist.episodes ? playlist.episodes + ' 集' : '',
    playlist.entries.length ? playlist.entries.length + ' 项' : ''].filter(Boolean).join(' · '));
  container.open = true;
  if (playlist.sources?.length) {
    const sources = choose(Object.fromEntries(playlist.sources.map(s => [s.key, s.label])), playlist.source, '选择列表');
    container.append(sources, action('切换列表', () => call('collection', {job, source: sources.value})));
  }
  if (playlist.lazy) container.append(action('获取列表', () => call('collection', {job})));
  if (!playlist.entries.length) return container;
  if (!playlistChoices.has(job)) playlistChoices.set(job, new Set());
  const picked = playlistChoices.get(job);
  const boxes = [];
  const list = pickList(playlist.entries.map((e,i) => ({...e, id:String(i),
    name: [playlist.current === i ? '当前' : '', e.invalid ? '已失效' : '', e.p ? 'P' + e.p : '', e.title,
      e.duration ? duration(e.duration) : ''].filter(Boolean).join(' · ')})), (e,line) => {
    const box = line.querySelector('input');
    boxes.push(box);
    box.disabled = Boolean(e.invalid);
    box.checked = !box.disabled && picked.has(e.url);
    box.onchange = () => box.checked ? picked.add(e.url) : picked.delete(e.url);
    if (e.group && !playlist.entries.slice(0,Number(e.id)).some(a => a.no === e.no)) {
      line.prepend(action('整集 · ' + e.group, () => {
        const episode = boxes.filter((b,i) => !b.disabled && playlist.entries[i].no === e.no);
        const check = !episode.every(b => b.checked);
        for (const b of episode) { b.checked = check; b.onchange(); }
      }));
    }
  });
  const tools = pickTools(list);
  if (playlist.current >= 0) tools.append(action('从当前开始', () => {
    boxes.forEach((b,i) => { b.checked = !b.disabled && i >= playlist.current; b.onchange(); });
  }));
  const submit = async auto => {
    const indexes = selected(list).map(Number);
    if (!indexes.length) throw new Error('请先勾选视频');
    await call('parse', {job, playlist:indexes, urls:indexes.map(i => playlist.entries[i].url), auto});
    if (auto) selectTab('tasks',true);
  };
  container.append(tools, list, row(action('解析所选视频', () => submit(false), true),
    action('解析后按预设下载', () => submit(true))));
  return container;
}

function renderJob(job) {
  const card = element('article', '', 'item');
  if (job.state === 'ready') {
    if (job.kind === 'share') renderShare(job, card);
    else if (job.kind !== 'video') renderExtra(card, job);
    else {
      for (const [i, video] of (job.videos || []).entries()) card.append(renderVideo(video, job, i));
      if (job.playlist) card.append(renderPlaylist(job.playlist, job.id));
    }
  } else {
    const state = {pending: '解析中', error: '解析失败', password: '需要验证'}[job.state];
    openHeading(card, job.url || `解析任务 ${job.id}`, state, job.state === 'error' ? 'error' : '');
    if (job.error || job.status) card.append(element('p', job.error || job.status, 'metadata'));
    if (job.state === 'password') {
      const row = element('div', '', 'row-actions');
      const input = document.createElement('input');
      input.type = 'password';
      input.placeholder = job.label;
      input.setAttribute('aria-label', job.label);
      row.append(input, action('验证', async () => {
        await request('/api/share-password', {job: job.id, password: input.value});
        await refresh();
      }, true));
      card.append(row);
    }
  }
  jobActions(card, job);
  return card;
}

function retrieval(item) {
  const link = element('a', '保存到此设备', 'primary');
  link.href = item.download;
  link.download = '';
  link.setAttribute('aria-label', `保存到此设备：${item.title}`);
  return link;
}

function renderTask(task) {
  const card = element('article', '', 'item');
  openHeading(card, task.title, taskStates[task.state] || task.state,
    ['done', 'completed', 'exists'].includes(task.state) ? 'finished' : task.state === 'failed' ? 'error' : '');
  card.append(element('p', [task.platform, task.detail, task.file].filter(Boolean).join(' · '), 'metadata'));
  if (['queued', 'running', 'merging', 'paused'].includes(task.state)) {
    const progress = document.createElement('progress');
    progress.max = 1;
    const fraction = task.progress ?? (task.size > 0 ? task.downloaded / task.size : 0);
    progress.value = Math.min(1, fraction);
    progress.setAttribute('aria-label', '下载进度');
    card.append(progress);
    const counter = [];
    if (task.state === 'merging') {
      const burn = /([0-9.]+)%/.exec(task.stage);
      if (burn) progress.value = Number(burn[1]) / 100;
      else progress.removeAttribute('value');
    } else if (task.live) {
      progress.removeAttribute('value');
      counter.push(`已录制 ${Math.floor(task.recorded || 0)} 秒`);
    } else counter.push(Math.floor(progress.value * 100) + '%');
    if (task.downloaded) counter.push(bytes(task.downloaded) + (task.size > 0 ? ' / ' + bytes(task.size) : ''));
    if (task.speed) counter.push(bytes(task.speed) + '/s');
    if (task.stage) counter.push(task.stage);
    if (task.eta) counter.push(`剩余 ${Math.round(task.eta)} 秒`);
    card.append(element('p', counter.join(' · '), 'metadata'));
  }
  if (task.note || task.retry) card.append(element('p', task.note || task.retry, 'metadata'));
  if (task.raw) card.append(disclosure('原始报错', task.raw));
  appendOutputs(card, task);
  if (task.error) card.append(element('p', task.error, 'metadata error'));
  const buttons = element('div', '', 'row-actions');
  if (task.original) {
    const original = retrieval({...task, download:task.original});
    original.textContent = '先保存原片';
    buttons.append(original);
  }
  if (task.download) { buttons.append(retrieval(task)); window.appendPreview?.(buttons,task); }
  window.appendPanBatch?.(card,task);
  const controls = {
    merging: task.rendering ? [['取消烧录', 'cancel']] : [],
    queued: [['暂停', 'pause'], ['取消', 'cancel']],
    running: [[task.live ? '结束并保存' : '暂停', 'pause'], ['取消', 'cancel']],
    paused: [['继续', 'resume'], ['取消', 'cancel']],
    failed: [[task.registration ? '重试登记' : '重试', 'resume']],
    done: [], completed: [], exists: [], canceled: [['重试', 'resume']]
  };
  for (const [label, command] of controls[task.state] || []) {
    buttons.append(action(label, async () => {
      await request('/api/task-action', {task: task.id, action: command});
      await refresh();
    }));
  }
  if (task.rendering && ['paused', 'failed', 'canceled'].includes(task.state)) {
    const choices = element('div', '', 'row-actions');
    buttons.append(action('更换处理设备', async () => {
      const {nodes, codecs, probing} = await nodeList(true);
      const matches = name => codecs[name] === task.burnCodec && (task.burnEncoder === 'auto' ||
        (task.burnEncoder === 'hardware' && !softwareEncoder(name)) || task.burnEncoder === name);
      const targets = nodes.filter(n => n.online && Object.keys(n.speeds).some(matches));
      choices.replaceChildren(element('span', targets.length ? '保留原输出格式及编码器选择，用以下设备重试：' :
        (probing ? '本机正在试编，请稍后重选。' : '没有支持原输出格式及编码器的在线设备。')));
      for (const n of targets) {
        choices.append(action(nodeLabel(n), async () => {
          if (n.id !== 'local' && !confirm(`发送原片和弹幕到 ${n.name} 并重新烧录？`)) return;
          await request('/api/task-action', {task: task.id, action: 'resume', device: n.id});
          await refresh();
        }));
      }
    }), choices);
  }
  if (!['queued', 'running', 'merging'].includes(task.state)) buttons.append(action('移出队列', () => call('task-action', {task: task.id, action: 'remove'})));
  if (task.url) buttons.append(action('重新解析', () => parseText(task.url)));
  if (buttons.childElementCount) card.append(buttons);
  return card;
}

function renderHistory(item) {
  const card = element('article', '', 'item');
  openHeading(card, item.title, item.platform);
  const date = new Date(item.ts * 1000).toLocaleString('zh-TW');
  card.append(element('p', [item.quality, bytes(item.size), date].filter(Boolean).join(' · '), 'metadata'));
  if (item.download) {
    const buttons = element('div', '', 'row-actions');
    buttons.append(retrieval(item));
    window.appendPreview?.(buttons,item);
    card.append(buttons);
  }
  historyActions(card, item);
  if (item.comments) card.append(commentOptions(item.url));
  appendOutputs(card, item);
  return card;
}

function listView(panel, render, empty) {
  const previous = new Map();
  const placeholder = element('p', empty, 'empty');
  return data => {
    const ids = new Set(data.map(item => item.id));
    for (const [id, {node}] of previous) {
      if (!ids.has(id)) {
        node.remove();
        previous.delete(id);
      }
    }
    for (const [index, item] of data.entries()) {
      let current = previous.get(item.id);
      const signature = JSON.stringify(item);
      if (!current || current.signature !== signature) {
        const node = render(item);
        if (current) {
          const focused = [...current.node.querySelectorAll('button')].indexOf(document.activeElement);
          current.node.replaceWith(node);
          if (focused >= 0) node.querySelectorAll('button')[focused]?.focus({preventScroll: true});
        }
        current = {node, signature};
        previous.set(item.id, current);
      }
      if (panel.children[index] !== current.node) panel.insertBefore(current.node, panel.children[index] || null);
    }
    if (data.length) {
      panel.querySelector('.empty')?.remove();
    } else if (!panel.firstElementChild) {
      panel.append(placeholder);
    }
  };
}

const showJobs = listView(get('results'), renderJob, '解析结果会显示在这里。');
const showTasks = listView(get('tasks'), renderTask, '下载任务会显示在这里。');
const showHistory = listView(get('records'), renderHistory, '已下载的文件会显示在这里。');

async function refresh() {
  const sequence = ++refreshSequence;
  const result = await request('/api/overview');
  if (sequence < appliedSequence) return;
  appliedSequence = sequence;
  get('service').classList.add('online');
  get('service').textContent = 'v' + result.version + (result.shared ? ' · 局域网共享' : ' · 本机运行中');
  get('folder').hidden = false;
  get('folder').textContent = result.shared ? '浏览成品' : '打开下载目录';
  get('folder').dataset.shared = String(result.shared);
  get('sharing').hidden = !result.shared;
  get('directory').textContent = result.directory || '成品可在队列或历史中保存到此设备';
  const modules = [result.panError || '网盘引擎已就绪', result.ffmpeg ? '' : 'FFmpeg 未就绪'];
  get('pan-status').textContent = modules.filter(Boolean).join(' · ');
  get('result-count').textContent = result.jobs.length || '';
  get('task-count').textContent = result.tasks.length || '';
  Object.assign(settings, result.display);
  const activeShares = new Set(result.jobs.filter(job => job.kind === 'share').map(job => job.id));
  for (const key of shareViews.keys()) if (!activeShares.has(key)) shareViews.delete(key);
  showJobs(result.jobs.map(job => job.videos ? {...job, display:result.display} : job));
  showTasks(result.tasks);
  renderLibrary(result);
  trackTasks(result.tasks);
}

async function poll() {
  try {
    await refresh();
  } catch (error) {
    get('service').classList.remove('online');
    get('service').textContent = '与服务断开';
    get('pan-status').textContent = error.message;
  } finally {
    setTimeout(poll, document.hidden ? 4000 : 1200);
  }
}

async function parseText(text) {
  const result = await request('/api/parse', {text});
  selectTab('results', true);
  await refresh();
  if (result.telegram?.length) await window.showTelegram(result.telegram);
  if (result.telegramError) throw new Error(result.telegramError);
}

for (const [index, tab] of tabs.entries()) {
  tab.addEventListener('click', () => selectTab(tab.id.slice(4)));
  tab.addEventListener('keydown', event => {
    const keys = {ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1};
    if (!(event.key in keys)) return;
    event.preventDefault();
    selectTab(tabs[keys[event.key]].id.slice(4), true);
  });
}

get('parse-form').addEventListener('submit', async event => {
  event.preventDefault();
  get('parse').disabled = true;
  try {
    await parseText(get('source').value);
  } catch (error) {
    notify(error.message, true);
  } finally {
    get('parse').disabled = false;
  }
});
get('source').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    get('parse-form').requestSubmit();
  }
});
get('paste').addEventListener('click', async () => {
  const source = get('source');
  try {
    const content = await navigator.clipboard.readText();
    source.setRangeText(content, source.selectionStart, source.selectionEnd, 'end');
  } catch {
    notify('请长按输入框粘贴，或使用 Ctrl+V（macOS 用 ⌘V）', true);
  }
  source.focus();
  if (source.value && settings.auto_parse_clipboard) get('parse-form').requestSubmit();
});
get('folder').addEventListener('click', () => {
  if (get('folder').dataset.shared === 'true') { selectTab('history', true); return; }
  request('/api/open-folder', {}).catch(error => notify(error.message, true));
});
