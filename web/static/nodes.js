'use strict';

// No implicit offload: the default is always the host, even after pairing.
const nodePanel = get('node-panel');
const nodeRequest = (action, fields = {}) => request('/api/nodes', {action, ...fields});
let nodeSnapshot;
let nodeRefresh;
function nodeList(force = false) {
  if (!nodeSnapshot || force) {
    nodeSnapshot = nodeRequest('list').finally(() => {
      clearTimeout(nodeRefresh);
      nodeRefresh = setTimeout(() => { nodeSnapshot = null; }, 3000);
    });
  }
  return nodeSnapshot;
}
const nodeLabel = n => `${n.name} · ${n.system} · ${!n.online ? '离线' : n.busy ? '忙碌' : '在线'}`;
const burnFormats = {h264:'H.264', av1:'AV1', hevc:'HEVC'};
function encoderLabel(name) {
  return name === 'libx264' ? 'libx264 · 软件' : name + ' · 硬件';
}
async function showNodes() {
  if (!nodePanel.open) nodePanel.showModal();
  const result = await nodeList(true);
  const cards = result.nodes.map(n => {
    const item = element('article', '', 'item');
    openHeading(item, nodeLabel(n), n.rate ? `${bytes(n.rate)}/s 双向测速` : '');
    if (!Object.keys(n.speeds).length) item.append(element('p', result.probing && n.id === 'local' ?
      '正在试编…' : '暂无可用编码器，请检查 FFmpeg 与 libass。', 'metadata'));
    for (const [name, speed] of Object.entries(n.speeds)) {
      const prev = n.last[name];
      const last = prev ? ` · 上次 ${prev.total}s（含传输 ${prev.transfer}s）` : '';
      item.append(element('p', `${burnFormats[result.codecs[name]]} · ${encoderLabel(name)} · 720p 试编 ${speed} fps${last}`, 'metadata'));
    }
    if (n.id !== 'local') item.append(action('解除配对', async () => {
      if (!confirm(`解除与 ${n.name} 的配对？此设备正在处理的任务会中断。`)) return;
      await nodeRequest('revoke', {id:n.id});
      await showNodes();
    }));
    return item;
  });
  get('node-cards').replaceChildren(...cards);
  if (nodePanel.open && result.probing) setTimeout(() => {
    if (nodePanel.open) showNodes().catch(e => notify(e.message, true));
  }, 2000);
}
get('tools').append(action('弹幕处理设备', showNodes));
get('node-actions').append(action('刷新设备', showNodes), action('生成配对码', async () => {
  const {code} = await nodeRequest('pair');
  const field = input('一次性配对码', code);
  field.readOnly = true;
  field.onclick = () => field.select();
  const help = element('code', `python -m web.node --server ${location.origin} --name 我的设备 --pair`);
  get('node-pair').replaceChildren(element('p','在可信设备运行以下命令，按提示粘贴一次性配对码。3 分钟内有效，新码会使旧码失效。'), help, field);
  setTimeout(() => field.remove(), 180000);
}, true));
nodePanel.onclose = () => {
  get('node-pair').replaceChildren();
  nodeSnapshot = null;
};

function burnControls(video, select, fps) {
  const device = choose({local:'本机 · Web 主机', auto:'自动 · 包括已配对设备'}, 'local', '处理设备');
  const codec = choose({h264:'输出 H.264 · 默认', av1:'输出 AV1', hevc:'输出 HEVC / H.265'}, 'h264', '弹幕版输出编码');
  const encoder = choose({auto:'最快交付（含传输）', hardware:'低 CPU · 仅硬编'}, 'auto', '弹幕编码器');
  const summary = element('p', '', 'metadata');
  const box = element('div', '', 'burn-devices');
  const controls = row(device, codec, encoder, action('刷新设备', () => load(true)));
  box.append(controls, summary);
  let nodes = [];
  let codecs = {};
  let supported = false;
  let enabled = false;
  let retry;
  codec.disabled = encoder.disabled = true;
  function update() {
    codec.disabled = encoder.disabled = !nodes.length;
    const available = nodes.filter(n => n.online && (device.value === 'auto' || device.value === n.id));
    const all = available.flatMap(n => Object.keys(n.speeds));
    for (const option of codec.options) {
      option.disabled = !all.some(name => codecs[name] === option.value);
    }
    const names = new Set(all.filter(name => codecs[name] === codec.value));
    encoder.options[1].disabled = ![...names].some(name => name !== 'libx264');
    const selected = encoder.value;
    encoder.options.length = 2;
    for (const name of names) encoder.append(new Option(encoderLabel(name), name));
    if (selected && !['hardware','auto'].includes(selected) && !names.has(selected)) {
      const unavailable = new Option(`${selected} · 不可用`, selected);
      unavailable.disabled = true;
      encoder.append(unavailable);
    }
    encoder.value = selected;
    const o = video.options[Number(select.value)];
    const seconds = Number(video.duration) || 0;
    const rate = Number(fps.value) || o.fps || 30;
    const frames = seconds * rate * ((o.res || 720) / 720) ** 2;
    const estimates = [];
    for (const n of available) {
      for (const [name, speed] of Object.entries(n.speeds)) {
        if (!names.has(name)) continue;
        if (selected === 'hardware' ? name === 'libx264' : !['auto', name].includes(selected)) continue;
        const last = n.last[name];
        const transfer = n.id === 'local' ? 0 : (o.size || 0) * (1 + (last?.ratio ?? 1)) / (last?.rate || n.rate);
        const total = frames / (last?.speed || speed) + transfer;
        estimates.push({busy:n.busy, total, text:`${n.name} · ${name} · ${speed} fps` +
          (seconds && o.size ? ` · 约 ${total.toFixed(1)}s（含双向传输 ${transfer.toFixed(1)}s）` : ' · 取到原片后估时')});
      }
    }
    estimates.sort((a,b) => Number(a.busy) - Number(b.busy) || a.total - b.total);
    supported = estimates.length > 0;
    const format = burnFormats[codec.value];
    const hint = codec.value === 'h264' ? '' : '请确认播放设备支持此格式。';
    summary.textContent = supported ? `弹幕版 MP4 · ${format}。${hint}推荐：${estimates[0].text}。按上次实测或 720p 试编估算，派发时复核。` :
      `${format} 暂无可用编码器。请刷新或更换设备、输出格式或编码器，不会自动改用其他格式。`;
  }
  async function load(force) {
    const result = await nodeList(force);
    nodes = result.nodes;
    codecs = result.codecs;
    const selected = device.value;
    device.options.length = 2;
    for (const n of nodes) {
      if (n.id === 'local') device.options[0].text = nodeLabel(n);
      else device.append(new Option(nodeLabel(n), n.id));
    }
    if (selected !== 'auto' && !nodes.some(n => n.id === selected)) device.append(new Option('设备已解除配对', selected));
    device.value = selected;
    update();
    if (result.probing) {
      if (!supported) summary.textContent = '正在试编并测量设备能力…';
      clearTimeout(retry);
      retry = setTimeout(() => {
        if (enabled && box.isConnected) load(true).catch(e => { summary.textContent = e.message; });
      }, 2200);
    }
  }
  codec.onchange = () => { encoder.value = 'auto'; update(); };
  device.onchange = encoder.onchange = fps.onchange = update;
  return {box, show(value) {
    box.hidden = !value;
    if (value && !enabled) load(false).catch(e => { summary.textContent = e.message; });
    else if (value) update();
    enabled = value;
  }, values() {
    if (!enabled) return {};
    if (!supported) throw new Error('所选输出编码尚未试编通过，请刷新或更换设备、输出格式或编码器');
    return {device:device.value, burnCodec:codec.value, encoder:encoder.value};
  }};
}
