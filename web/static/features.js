'use strict';

const settings = {};
const row = (...elements) => {
  const box = element('div', '', 'row-actions');
  box.append(...elements);
  return box;
};
function disclosure(title, text) {
  const box = element('details');
  box.append(element('summary', title));
  if (text) box.append(element('p', text, 'metadata'));
  return box;
}
function input(label, value = '', type = 'text') {
  const field = element('input');
  field.type = type;
  field.placeholder = label;
  field.setAttribute('aria-label', label);
  if (type === 'checkbox') field.checked = value;
  else field.value = value;
  return field;
}
function labeled(title, field) {
  const label = element('label', title + ' ');
  label.append(field);
  return label;
}
function choose(options, value, title) {
  const select = element('select');
  select.setAttribute('aria-label', title);
  for (const [key, label] of Object.entries(options)) select.append(new Option(label, key));
  if (value != null) select.value = String(value);
  return select;
}
async function call(name, body) {
  const result = await request('/api/' + name, body);
  await refresh();
  return result;
}
function pickTools(list) {
  const find = input('筛选', '', 'search');
  find.oninput = () => {
    for (const item of list.children) item.hidden = !item.textContent.toLowerCase().includes(find.value.toLowerCase());
  };
  function mark(value) {
    list.querySelectorAll('.pick-row:not([hidden]) input').forEach(el => { if (!el.disabled) { el.checked = value ?? !el.checked; el.onchange?.(); } });
  }
  return row(find, action('全选', () => mark(true)), action('反选', () => mark()), action('全不选', () => mark(false)));
}
function appendOutputs(card, item) {
  if (!item.outputs?.length) return;
  const list = element('div', '', 'row-actions');
  for (const file of item.outputs) {
    const link = retrieval({...file, title: file.name});
    link.textContent = `${file.name} · ${bytes(file.size)}`;
    link.className = 'secondary file-link';
    list.append(link);
    window.appendPreview?.(list,file);
  }
  card.append(list);
}
function parseTimestamp(value) {
  const text = value.trim();
  const units = text.match(/^(?:(\d+)\s*(?:小时|时)\s*)?(?:(\d+)\s*分(?:钟)?\s*)?(?:(\d+(?:\.\d+)?)\s*秒)?$/);
  if (text && units) return Number(units[1] || 0)*3600 + Number(units[2] || 0)*60 + Number(units[3] || 0);
  const fields = text.split(/[:：]/);
  if (!fields.every(f => /^\d+(\.\d+)?$/.test(f))) throw new Error('请输入秒数或 时:分:秒');
  return fields.reduce((total, number) => total * 60 + Number(number), 0);
}
function videoControls(variant, video, job, index) {
  const controls = element('div', '', 'quality');
  const presets = ['audio', 'mp3'];
  const options = video.options;
  const select = element('select');
  select.setAttribute('aria-label', video.title + '的下载格式');
  const auto = element('optgroup');
  auto.label = '自动 · 按设置偏好选择';
  const source = element('optgroup');
  source.label = '手动选择源编码 · 不替换或转码';
  for (const [i, option] of options.entries()) {
    const label = (option.pinned ? '原流 ' : '') + option.label + (option.codec && !option.label.includes(option.codec) ? ` · ${option.codec}` : '');
    (option.pinned ? source : auto).append(new Option(label, i));
  }
  select.append(auto);
  if (source.children.length) select.append(source);
  const preset = settings.preset;
  if (presets.includes(preset)) {
    const i = (preset === 'mp3' ? options.find(o => o.convert === 'mp3') : options.find(o => o.convert === 'flac')) ||
      options.find(o => o.tag === '音频') || options.find(o => o.kind === 'audio');
    if (i) select.value = options.indexOf(i);
  } else if (Number(preset)) {
    const videos = options.filter(o => !o.pinned && o.kind === 'video');
    if (videos.length) select.value = options.indexOf(videos.find(o => o.res && o.res <= Number(preset)) || videos.at(-1));
  }
  controls.append(select);
  const info = element('p', '', 'metadata');
  const mode = choose({off:'不下载弹幕', sidecar:'外挂弹幕', burn:'生成弹幕版'},
    !settings.save_danmaku ? 'off' : settings.burn_danmaku ? 'burn' : 'sidecar', '弹幕方式');
  const area = choose({10:'弹幕 10%', 25:'弹幕 1/4 屏', 50:'弹幕半屏', 75:'弹幕 3/4 屏', 100:'弹幕全屏'}, settings.danmaku_area, '弹幕范围');
  const fps = choose(choices.danmaku_fps, settings.danmaku_fps, '弹幕版帧率');
  const keep = input('保留原片', settings.keep_original, 'checkbox');
  const preserve = labeled('保留原片',keep);
  const burn = video.danmaku ? burnControls(video, select, fps) : null;
  if (burn) controls.append(mode, area, fps, preserve, burn.box);
  const clip = disclosure('只下载一段');
  clip.append(element('p','支持秒数、时:分:秒、1分30秒。片段不附字幕，弹幕从片段起点对齐。','metadata'));
  const start = input('开始 0:00');
  const end = input('结束时间或秒数');
  const precise = input('精确剪切', false, 'checkbox');
  clip.append(row(start, end, labeled('精确剪切（重编码）', precise)));
  const update = () => {
    const chosen = options[Number(select.value)];
    mode.hidden = chosen.kind !== 'video';
    area.hidden = mode.hidden || mode.value === 'off';
    fps.hidden = mode.hidden || mode.value !== 'burn';
    burn?.show(!fps.hidden);
    preserve.hidden = fps.hidden || Boolean(chosen.pinned);
    clip.hidden = ['gif','gallery'].includes(chosen.kind) || chosen.convert === 'gif';
    precise.disabled = Boolean(chosen.pinned);
    if (precise.disabled) precise.checked = false;
    info.textContent = [chosen.pinned ? '指定原流' : '自动', chosen.codec && `源编码 ${chosen.codec}`, chosen.format,
      chosen.pinned && video.danmaku && mode.value === 'burn' ? '保留原流，另存重编码弹幕版' : '',
      video.subtitles.length ? '字幕：' + video.subtitles.join('、') : ''].filter(Boolean).join(' · ');
  };
  mode.onchange = select.onchange = update;
  update();
  const preview = picture => action(picture ? '预览' : '预览及保存封面', async () => {
    const {image} = await request('/api/thumbnail', {job:job.id,video:index,picture});
    const photo = element('img');
    photo.className = 'photo';
    photo.alt = video.title;
    photo.src = image;
    const panel = row(photo);
    const save = element('a', '另存图片', 'secondary file-link');
    save.download = `${video.title}${picture ? ' - ' + picture : ''}.${image.slice(11,image.indexOf(';'))}`;
    save.href = image;
    panel.append(save, action('复制图片', async () => {
      await photo.decode();
      const bitmap = await createImageBitmap(photo);
      const canvas = document.createElement('canvas');
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      canvas.getContext('2d').drawImage(bitmap, 0, 0);
      bitmap.close();
      const blob = await new Promise(resolve => canvas.toBlob(resolve));
      await navigator.clipboard.write([new ClipboardItem({'image/png': blob})]);
      notify('图片已复制');
    }), action('关闭预览', () => panel.remove()));
    variant.prepend(panel);
  });
  if (video.cover) controls.append(preview(0));
  let gallery;
  if (video.gallery.length) {
    gallery = pickList(video.gallery.map(pic => ({id: String(pic.i), name:`第 ${pic.i} 张 ${pic.width}×${pic.height} ${pic.live ? '实况' : ''}`})), (pic,line) => line.append(preview(Number(pic.id))));
    gallery.querySelectorAll('input').forEach(c => { c.checked = true; });
    const photos = disclosure(`选择图片 · 默认全部 ${video.gallery.length} 张`);
    photos.append(pickTools(gallery), gallery);
    variant.append(photos);
  }
  const overwrite = input('覆盖已有文件', false, 'checkbox');
  const enqueue = async (batch = false) => {
    const o = options[Number(select.value)];
    const body = {job: job.id, video: index, quality: Number(select.value), format: o.format, pinned: o.pinned,
      overwrite: overwrite.checked, danmakuArea: video.danmaku && !area.hidden ? Number(area.value) : 0,
      burn: mode.value === 'burn', ...burn?.values(), fps:Number(fps.value), keep:keep.checked};
    if (!clip.hidden && (start.value || end.value)) {
      body.section = [parseTimestamp(start.value || '0'), parseTimestamp(end.value || String(video.duration))];
      body.precise = precise.checked;
    }
    if (gallery && o.kind === 'gallery') {
      body.pick = selected(gallery).map(Number);
      if (!body.pick.length) throw new Error('请勾选要下载的图片');
    }
    if (batch && !body.overwrite && !body.section && !body.pick && !body.burn &&
        libraryData.tasks.some(t => t.url === video.url && t.format === o.format &&
          ['done','exists'].includes(t.state) && t.download)) return;
    const result = await request('/api/download-video', body);
    return result.existing ? '任务已在队列中：' + (taskStates[result.existing] || result.existing) : '已加入下载队列';
  };
  variant.enqueue = enqueue;
  controls.append(action(video.live ? '录制直播' : '下载', async () => {
    notify(await enqueue());
    selectTab('tasks', true);
    await refresh();
  }, true));
  variant.append(controls, info);
  if (!video.live && !gallery) variant.append(clip);
  const details = disclosure('详细信息', video.details);
  details.append(row(labeled('覆盖已有文件', overwrite)));
  variant.append(details);
  if (video.comments) variant.append(commentOptions(video.url));
}
function commentOptions(url) {
  const details = disclosure('保存评论区');
  const sort = choose({hot:'热门', time:'最新'}, 'hot', '排序');
  const limit = input('主评论上限', 500, 'number');
  const sub = choose({all:'全部回复', none:'不抓回复', limit:'限制每层回复数'}, 'all', '楼中楼');
  const replies = input('每层回复数', 20, 'number');
  const images = input('图片', true, 'checkbox');
  const avatars = input('头像', true, 'checkbox');
  const imageQuality = choose({compressed:'压缩图片', original:'原图'}, 'compressed', '图片质量');
  const formats = ['html', 'csv', 'xlsx'].map(k => [k, input(k, k === 'html', 'checkbox')]);
  details.append(row(sort, labeled('主评论（0 全部）', limit), sub, replies), row(labeled('图片', images),
    imageQuality, labeled('头像', avatars), ...formats.map(([k, c]) => labeled(k.toUpperCase(), c)),
    action('抓取评论', () => call('comments', {url, options: {sort: sort.value, max_main: Number(limit.value),
      sub_mode: sub.value, sub_limit: Number(replies.value), avatars: avatars.checked, images: images.checked,
      image_quality: imageQuality.value, formats: formats.filter(([,c]) => c.checked).map(([k]) => k)}}), true)));
  const last = element('div');
  details.append(action('上次导出', async () => {
    const result = await libraryAction('last-comments', {url});
    last.textContent = `主评论 ${result.main} · 回复 ${result.sub}`;
    appendOutputs(last, result);
  }),last);
  return details;
}
function renderExtra(card, job) {
  openHeading(card, job.title || job.url, job.status || job.kind);
  if (job.note) card.append(element('p', job.note, 'metadata'));
  for (const [resource, item] of (job.resources || []).entries()) {
    const line = row(element('span', [item.label, bytes(item.size)].join(' ')));
    if (!item.protected) line.append(action('解析资源', () => call('sniff', {job: job.id, resource})));
    else line.append(element('span', '受保护'));
    line.append(disclosure('资源地址', item.url));
    card.append(line);
  }
  appendOutputs(card, job);
}
window.reloadShare = job => call('retry', {job});
function jobActions(card, job) {
  if (job.raw) card.append(disclosure('原始报错', job.raw));
  if (job.help) card.append(disclosure('看详细步骤', job.help));
  if (job.state === 'ready' && job.url) card.append(disclosure('原链接', job.url));
  const buttons = row();
  if (job.state === 'pending' && ['sniff','comments'].includes(job.kind)) buttons.append(action('停止', () => call('close', {job:job.id, stop:true})));
  if (job.state === 'error') {
    const retry = window.tidehaulRetryUpdate?.(job);
    if (retry) buttons.append(retry);
    else if (job.kind === 'comments') card.append(commentOptions(job.url));
    else if (job.kind === 'sniff') buttons.append(action('动态嗅探', () => call('sniff', {url:job.url, dynamic:true})));
    else buttons.append(action('重试', () => window.reloadShare(job.id)));
    if (job.action === 'proxy') buttons.append(action('设置代理', showSettings));
    if (job.kind === 'video') buttons.append(action('嗅探网页', () => call('sniff', {url:job.url})));
    buttons.append(action('去登录', () => window.openAccounts(job.kind === 'share' ? '网盘' : '网站')));
  }
  buttons.append(action('移除', () => call('close', {job:job.id})));
  card.append(buttons);
}

const groups = {
  下载: {preset:'清晰度预设', codec_preference:'同档编码偏好', show_hdr:'显示 HDR 和杜比视界',
    douyin_live:'查找抖音实况图', save_cover:'单独保存封面', embed_cover:'将封面写进视频或音频',
    filename_template:'文件名', subfolder:'自动分文件夹', max_concurrent:'并行任务', fragment_threads:'分片连接',
    connections:'直链连接', proxy:'代理（空白使用系统代理）'},
  字幕与弹幕: {save_subs:'保存字幕', sub_langs:'字幕语言', embed_subs:'把字幕放进视频', save_danmaku:'下载弹幕',
    danmaku_area:'弹幕范围', burn_danmaku:'生成弹幕版', danmaku_fps:'弹幕版帧率', danmaku_4k_60:'4K 最高 60 帧',
    keep_original:'生成弹幕版后保留原片（手选源编码始终保留）'},
  网盘: {maxConcurrent:'同时下载', connsPerTask:'每个任务的连接数', speedLimitKB:'限速 KB/s（0 不限）',
    maxAutoRetries:'自动重试次数', proxy:'网盘代理'},
  通知与操作: {auto_parse_clipboard:'粘贴链接后自动解析', hotkey:'从剪贴板解析（网页内快捷键）',
    notify_done:'下载完成通知', notify_sound:'全部完成提示音', open_dir_when_done:'完成后自动显示历史'},
  外观与个人: {nickname:'称呼', theme:'外观', dark_oled:'深色使用纯黑', font_scale:'字号 %', side_font_scale:'导航字号 %',
    font_latin:'西文字体', font_cjk:'中文字体', font_serif:'标题字体', library_view:'历史布局', show_tips:'显示功能说明'}
};
const choices = {
  theme:{system:'跟随系统', light:'浅色', dark:'深色'}, library_view:{list:'列表', grid:'网格'},
  danmaku_fps:{0:'跟随原片帧率',60:'60 fps', 120:'120 fps'}, preset:{pick:'逐个选择', best:'全部最高画质', 1080:'全部 1080p',
    720:'全部 720p', 480:'全部 480p', 360:'全部 360p', audio:'全部仅音频', mp3:'全部转为 MP3'}
};
const quick = ['preset','codec_preference','show_hdr','save_cover','save_subs','save_danmaku'];
const dark = matchMedia('(prefers-color-scheme: dark)');
function appearance() {
  const root = document.documentElement;
  root.classList.toggle('dark', settings.theme === 'dark' || (settings.theme === 'system' && dark.matches));
  root.classList.toggle('oled', settings.dark_oled);
  const portrait = get('avatar');
  portrait.hidden = !settings.avatar;
  portrait.nextElementSibling.hidden = !!settings.avatar;
  if (settings.avatar) portrait.src = settings.avatar;
  else portrait.removeAttribute('src');
  root.classList.toggle('compact', !settings.show_tips);
  root.style.fontSize = settings.font_scale + '%';
  root.style.fontFamily = [settings.font_latin, settings.font_cjk, 'system-ui', 'sans-serif'].filter(Boolean).join(',');
  document.querySelector('.tabs').style.fontSize = settings.side_font_scale + '%';
  get('heading').style.fontFamily = settings.font_serif || '';
  get('heading').textContent = (settings.nickname ? settings.nickname + '，' : '') + '解析链接';
  get('records').classList.toggle('grid', settings.library_view === 'grid');
}
dark.addEventListener('change', appearance);
function control(key, label, values) {
  const value = values[key];
  if (choices[key]) return choose(choices[key], value, label);
  return input(label, value, {boolean:'checkbox',number:'number'}[typeof value] || 'text');
}
const readControl = (field, old) => typeof old === 'number' ? Number(field.value) :
  typeof old === 'boolean' ? field.checked : field.value;
async function preferences(data = {}) {
  const result = await request('/api/preferences', data);
  Object.assign(settings, result.values);
  Object.assign(choices, result.choices);
  appearance();
  const labels = Object.assign({}, ...Object.values(groups));
  get('quick').replaceChildren(...quick.map(key => {
    const field = control(key, labels[key], settings);
    field.onchange = async () => {
      try { await preferences({values:{[key]:readControl(field,settings[key])}}); await refresh(); }
      catch (error) { notify(error.message, true); }
    };
    return labeled(labels[key], field);
  }));
  return result;
}
function avatarSettings(changes) {
  const box = disclosure('更换头像');
  const upload = input('选择头像', '', 'file');
  upload.accept = 'image/*';
  const preview = element('canvas');
  preview.width = preview.height = 240;
  preview.className = 'avatar-editor';
  const context = preview.getContext('2d');
  const scale = input('头像缩放', 1, 'range');
  Object.assign(scale,{min:1,max:5,step:.05,value:1});
  const edit = element('div');
  edit.hidden = true;
  let image, angle = 0, x = 0, y = 0, previous;
  function draw() {
    const zoom = scale.value * 240 / Math.min(image.width, image.height);
    const limit = size => Math.max(0, size*zoom/2-120);
    const dx = limit(angle%2 ? image.height : image.width), dy = limit(angle%2 ? image.width : image.height);
    x = Math.max(-dx,Math.min(dx,x));
    y = Math.max(-dy,Math.min(dy,y));
    context.clearRect(0,0,240,240);
    context.save();
    context.translate(120+x,120+y);
    context.rotate(angle*Math.PI/2);
    context.scale(zoom,zoom);
    context.drawImage(image,-image.width/2,-image.height/2);
    context.restore();
    changes.values.avatar = preview.toDataURL('image/webp',.92);
  }
  upload.onchange = async () => {
    if (!upload.files.length) return;
    try {
      const bitmap = await createImageBitmap(upload.files[0]);
      image?.close();
      image = bitmap;
      x = y = angle = 0;
      scale.value = 1;
      draw();
      edit.hidden = false;
    } catch (error) { notify(error.message,true); }
  };
  scale.oninput = draw;
  preview.onpointerdown = e => { previous = e; preview.setPointerCapture(e.pointerId); };
  preview.onpointermove = e => {
    if (!previous || !preview.hasPointerCapture(e.pointerId)) return;
    const factor = 240 / preview.clientWidth;
    x += (e.clientX-previous.clientX)*factor;
    y += (e.clientY-previous.clientY)*factor;
    previous = e;
    draw();
  };
  preview.onlostpointercapture = () => { previous = null; };
  edit.append(element('p','拖动图片调整裁剪位置，保存设置后生效。'),preview,
    row(labeled('缩放',scale),action('旋转 90°',()=>{ angle++; x=y=0; draw(); })));
  box.append(upload,edit,action('恢复默认头像',()=>{
    changes.values.avatar = '';
    edit.hidden = true;
    upload.value = '';
  }));
  return box;
}
async function showSettings() {
  const {values, pan, keySet} = await preferences();
  const panel = get('preferences');
  panel.replaceChildren();
  const changes = {values:{}, pan:{}};
  for (const [name, fields] of Object.entries(groups)) {
    const section = disclosure(name);
    section.open = name === '下载';
    const isPan = name === '网盘';
    const state = isPan ? pan : values;
    for (const [key, label] of Object.entries(fields)) {
      if (!Object.hasOwn(state, key)) continue;
      const field = control(key, label, state);
      field.onchange = () => { changes[isPan ? 'pan' : 'values'][key] = readControl(field,state[key]); };
      section.append(labeled(label, field));
    }
    if (!Object.keys(state).length) section.append(element('p',get('pan-status').textContent,'metadata'));
    if (name === '外观与个人') section.append(avatarSettings(changes));
    panel.append(section);
  }
  const key = input(keySet ? '已配置，留空不改' : '可选', '', 'password');
  panel.append(labeled('YouTube 评论 API Key', key), action('清除密钥', () => {
    changes.values.yt_api_key = '';
    key.value = '';
    key.placeholder = '保存后清除';
  }));
  panel.append(row(action('保存设置', async () => {
    if (key.value) changes.values.yt_api_key = key.value;
    await preferences(changes);
    get('options').close();
    await refresh();
    notify('设置已保存');
  }, true), action('允许桌面通知', async () => {
    if (!window.Notification) throw new Error('此浏览器环境不支持系统通知，完成时会在网页中显示。');
    notify(await Notification.requestPermission());
  }), action('新手帮助', async () => {
    const help = await request('/api/library', {action:'help'});
    const section = disclosure('使用帮助');
    const find = input('搜索帮助', '', 'search');
    section.append(find, element('p','浏览器中从“账号与备份”登录，打开“设置与帮助”调整格式及并发。文件保存在服务主机，点“保存到此设备”取回。下方为上游说明，桌面菜单与系统操作不适用于网页。'));
    find.oninput = () => {
      for (const group of section.querySelectorAll(':scope > details')) {
        group.open = !!find.value;
        for (const entry of group.querySelectorAll('details')) {
          entry.hidden = !entry.textContent.toLowerCase().includes(find.value.toLowerCase());
        }
        group.hidden = !group.querySelector('details:not([hidden])');
      }
    };
    for (const [title, entries] of help.groups) {
      const topic = disclosure(title);
      for (const [label, text] of entries) topic.append(disclosure(label, text));
      section.append(topic);
    }
    section.open = true;
    panel.append(section);
    section.scrollIntoView();
  })));
  get('options').showModal();
}
let libraryData;
const libraryMode = () => get('library-kind').value === 'parses';
const libraryAction = (action, data) => call('library', {action, parse:libraryMode(), ...data});
function historyActions(card, item) {
  if (item.info) card.append(element('p', item.info, 'metadata'));
  if (item.url) card.append(disclosure('原链接', item.url));
  const id = item.id;
  const controls = row();
  if (item.url) controls.append(action('重新解析', async () => {
    if (item.url.endsWith('.torrent') && item.kind === 'pan') {
      await call('library', {action:'torrent', id});
      selectTab('results', true);
    } else await parseText(item.url);
  }));
  if (!libraryMode() && !String(id).startsWith('pan:')) controls.append(action('详细信息', async () => {
    const {text} = await libraryAction('details', {id});
    const box = disclosure('详细信息', text);
    box.open = true;
    card.append(box);
  }));
  {
    controls.append(action('重命名', async () => {
      const title = prompt('在记录中显示的标题（留空恢复）', item.title);
      if (title !== null) await libraryAction('rename', {id, title});
    }));
    const sections = libraryData.sections.filter(s => s.kind === (item.kind || 'video'));
    const target = choose({'':'不分区', ...Object.fromEntries(sections.map(s => [s.id, s.name]))}, item.section_id ?? '', '分区');
    controls.append(target, action('移至分区', () => libraryAction('move', {id, section:Number(target.value) || null})));
  }
  controls.append(action('删除记录', () => {
    if (libraryMode() || confirm('删除下载记录会同时移除队列中的取回链接，不会删除磁盘文件。继续？'))
      return libraryAction('delete', {id});
  }));
  card.append(controls);
}
function renderLibrary(result) {
  libraryData = result;
  const select = get('sections');
  const current = select.value;
  const items = libraryMode() ? result.parses : result.history;
  const counts = new Map();
  for (const item of items) counts.set(item.section_id,(counts.get(item.section_id)||0)+1);
  const signature = JSON.stringify([result.sections,[...counts]]);
  if (signature !== select.dataset.sections) {
    select.dataset.sections = signature;
    select.replaceChildren(new Option('全部分区', ''), ...result.sections.filter(s => !s.hidden).map(s =>
      new Option(`${s.builtin || s.icon === 'folder' ? '' : s.icon+' '}${s.name} (${counts.get(s.id)||0})`, s.id)));
    select.value = result.sections.some(s => !s.hidden && String(s.id) === current) ? current : '';
  }
  const q = get('search').value.trim().toLowerCase();
  const rows = (get('library-kind').value === 'recent' ? items.slice(0,30) : items).filter(item =>
    (!select.value || item.section_id === Number(select.value)) && (!q || [item.title, item.orig_title, item.platform,
      item.uploader, item.url, item.quality].join(' ').toLowerCase().includes(q)));
  showHistory(rows.map(item => ({...item, parse: libraryMode(), sections: signature})));
}
for (const key of ['library-kind','sections','search']) get(key).oninput = () => renderLibrary(libraryData);
get('library-tools').append(...['video','pan'].map(kind => action(kind === 'video' ? '新建视频分区' : '新建网盘分区', async () => {
  const title = prompt('分区名');
  if (title) await libraryAction('create', {title, kind});
})), action('改分区名', async () => {
  const section = Number(get('sections').value);
  const title = section && prompt('新名称');
  if (title) await libraryAction('rename-section', {section,title});
}), action('分区图标', async () => {
  const selected = libraryData.sections.find(s => s.id === Number(get('sections').value));
  if (!selected || selected.builtin) throw new Error('请选择一个自建分区');
  const icon = prompt('输入图标或表情，留空恢复默认', selected.icon === 'folder' ? '' : selected.icon);
  if (icon !== null) await libraryAction('rename-section', {section:selected.id, icon:icon||'folder'});
}), action('隐藏分区', async () => {
  const section = Number(get('sections').value);
  if (!section) throw new Error('请选择要隐藏的分区');
  await libraryAction('visibility',{section,hidden:true});
}), action('找回隐藏分区', async () => {
  const hidden = libraryData.sections.filter(s => s.hidden);
  if (!hidden.length) throw new Error('没有隐藏的分区');
  const answer = prompt('输入要找回的分区编号：\n'+hidden.map(s => `${s.id} · ${s.name}`).join('\n'), hidden[0].id);
  if (answer !== null && hidden.some(s => s.id === Number(answer))) await libraryAction('visibility',{section:Number(answer), hidden:false});
}), action('删除分区', async () => {
  const section = Number(get('sections').value);
  if (!libraryData.sections.some(s => s.id === section && !s.builtin)) throw new Error('请选择一个自建分区');
  if (confirm('只删分区，保留记录和文件？')) await libraryAction('delete-section', {section});
}), action('清空记录', () => confirm(`清空全部${libraryMode() ? '解析' : '下载'}记录？不会删除文件。`) && libraryAction('clear', {})));
let previousTasks;
let audio;
document.addEventListener('pointerdown', () => {
  if (window.AudioContext && settings.notify_sound) audio ??= new AudioContext();
});
function trackTasks(tasks) {
  const done = tasks.filter(t => ['done','completed'].includes(t.state) && previousTasks && previousTasks.get(t.id) !== t.state);
  previousTasks = new Map(tasks.map(t => [t.id, t.state]));
  if (!done.length) return;
  if (settings.notify_done) {
    const text = `下载完成：${done.map(t => t.title).join('、')}`;
    notify(text);
    if (window.Notification?.permission === 'granted') new Notification('TideHaul', {body:text});
  }
  if (tasks.some(t => ['queued','running','merging'].includes(t.state))) return;
  if (settings.open_dir_when_done) selectTab('history');
  if (settings.notify_sound && audio) {
    const oscillator = audio.createOscillator();
    const gain = audio.createGain();
    gain.gain.value = .05;
    oscillator.connect(gain).connect(audio.destination);
    oscillator.start();
    oscillator.stop(audio.currentTime + .22);
  }
}
function encodeData(bytes) {
  let raw = '';
  for (let i=0; i < bytes.length; i+=16384) raw += String.fromCharCode(...bytes.subarray(i, i+16384));
  return btoa(raw);
}
async function importFiles(files) {
  try {
    for (const file of files) {
      if (/\.(txt|url)$/i.test(file.name)) await parseText(await file.text());
      else if (/\.torrent$/i.test(file.name)) {
        await call('import', {kind:'torrent', data:encodeData(new Uint8Array(await file.arrayBuffer()))});
      } else {
        const bitmap = await createImageBitmap(file);
        const {width,height} = bitmap;
        const canvas = element('canvas');
        canvas.width = width;
        canvas.height = height;
        const context = canvas.getContext('2d');
        context.drawImage(bitmap,0,0);
        bitmap.close();
        const pixels = context.getImageData(0,0,width,height).data;
        const gray = new Uint8Array(width*height);
        for (let i=0; i<gray.length; i++) gray[i] = (pixels[4*i]+pixels[4*i+1]+pixels[4*i+2])/3;
        const result = await call('import', {kind:'qr',width,height,data:encodeData(gray)});
        if (result.telegram?.length) await window.showTelegram(result.telegram);
        if (result.message) notify(result.message);
      }
    }
    selectTab('results', true);
  } catch (error) { notify(error.message,true); }
}
get('file-import').onchange = async event => {
  await importFiles(event.target.files);
  event.target.value = '';
};
document.addEventListener('dragover', e => e.preventDefault());
document.addEventListener('drop', event => {
  event.preventDefault();
  if (event.dataTransfer.files.length) importFiles(event.dataTransfer.files);
  else parseText(event.dataTransfer.getData('text')).catch(e => notify(e.message, true));
});
get('source').addEventListener('paste', event => {
  if (event.clipboardData.files.length) { event.preventDefault(); importFiles(event.clipboardData.files); }
  else if (settings.auto_parse_clipboard) setTimeout(() => get('parse-form').requestSubmit(), 0);
});
document.addEventListener('keydown', event => {
  if ((event.ctrlKey || event.metaKey) && event.code === 'KeyK') {
    event.preventDefault(); selectTab('history'); get('search').focus(); return;
  }
  const shortcut = [event.ctrlKey && 'Ctrl', event.metaKey && 'Meta', event.altKey && 'Alt', event.shiftKey && 'Shift',
    event.code.replace(/^Key/, '')].filter(Boolean).join('+');
  if (shortcut === settings.hotkey) { event.preventDefault(); get('paste').click(); }
});
get('tools').append(action('种子 / 二维码 / 文本', () => get('file-import').click()), action('网页嗅探', async () => {
  const url = prompt('输入要检查的网页地址',get('source').value.trim());
  if (url) { await call('sniff',{url}); selectTab('results',true); }
}), action('全部下载', async () => {
  const cards = [...document.querySelectorAll('#results .variant, #results .batch-share')].filter(el => el.enqueue);
  if (!cards.length) throw new Error('没有可下载的项目');
  const errors = [];
  for (const card of cards) {
    try { await card.enqueue(true); } catch (error) { errors.push(error.message); }
  }
  selectTab('tasks',true);
  await refresh();
  if (errors.length) notify(errors.join('\n'),true);
}), action('设置与帮助',showSettings));
for (const [title, states, command] of [
  ['全部暂停',['queued','running'],'pause'], ['全部继续',['paused'],'resume'],
  ['重试全部失败',['failed'],'resume'], ['清除已完成',['done','completed','exists'],'remove']
]) {
  get('task-tools').append(action(title,async () => {
    const errors=[];
    let skipped = 0;
    for (const t of libraryData.tasks.filter(t => states.includes(t.state))) {
      if (command === 'pause' && t.live) { skipped++; continue; }
      try { await request('/api/task-action',{task:t.id,action:command}); }
      catch (e) { errors.push(t.title + '：' + e.message); }
    }
    await refresh();
    if (skipped) notify(`直播无法暂停，已跳过 ${skipped} 项。请单独选择「结束并保存」。`);
    if (errors.length) throw new Error(errors.join('\n'));
  }));
}
// The first overview may already contain videos. Wait for all deferred controls.
document.addEventListener('DOMContentLoaded', () => preferences().catch(e => notify(e.message,true)).finally(poll));
