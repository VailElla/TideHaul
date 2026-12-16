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
const softwareEncoder = name => name === 'libx264' || name === 'libx264_superfast';
function encoderLabel(name) {
  if (name === 'libx264_superfast') return 'libx264 · superfast 软件高速（CPU 占用高）';
  if (name === 'libx264') return 'libx264 · 软件';
  if (name === 'av1_nvenc') return 'av1_nvenc · 硬件 P1';
  if (name === 'hevc_videotoolbox') return 'hevc_videotoolbox · 硬件高速';
  return name + ' · 硬件';
}
function probeLabel(speed) {
  return speed ? `720p 试编 ${speed} fps` : '已验证可用，未测速';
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
      const badge = n.online && n.recommended === name ? '性能推荐 · ' : '';
      item.append(element('p', `${badge}${burnFormats[result.codecs[name]]} · ${encoderLabel(name)} · ${probeLabel(speed)}${last}`, 'metadata'));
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
  const device = choose({local:'本机 · Web 主机', auto:'跨机自动 · 允许传至配对设备'}, 'local', '处理设备');
  const codec = choose({h264:'输出 H.264 · 兼容优先', av1:'输出 AV1', hevc:'输出 HEVC / H.265'}, 'h264', '弹幕版输出编码');
  const encoder = choose({auto:'最快交付（含传输）', hardware:'低 CPU · 仅硬编'}, 'auto', '弹幕编码器');
  const summary = element('p', '', 'metadata');
  const box = element('div', '', 'burn-devices');
  let follow = 'recommended';
  const recommend = action('本机性能推荐', () => { follow = 'recommended'; update(); });
  const lowCPU = action('低 CPU 硬编推荐', () => { follow = 'hardware'; update(); });
  const controls = row(device, codec, encoder, recommend, lowCPU, action('刷新设备', () => load(true)));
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
    const local = device.value === 'local';
    const automatic = device.value === 'auto';
    const node = automatic ? null : available[0];
    const best = node?.[follow];
    recommend.hidden = lowCPU.hidden = automatic;
    recommend.disabled = !node?.recommended;
    lowCPU.disabled = !node?.hardware;
    recommend.textContent = local ? '本机性能推荐' : '此设备性能推荐';
    // Send exactly the displayed choice. A refresh never overrides a manual edit.
    if (follow) codec.value = codecs[best] || 'h264';
    const all = available.flatMap(n => Object.keys(n.speeds));
    for (const option of codec.options) {
      option.disabled = !all.some(name => codecs[name] === option.value);
    }
    const names = new Set(all.filter(name => codecs[name] === codec.value));
    encoder.options[1].disabled = ![...names].some(name => !softwareEncoder(name));
    const selected = follow ? (best || (follow === 'hardware' ? 'hardware' : 'auto')) : encoder.value;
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
        if (selected === 'hardware' ? softwareEncoder(name) : !['auto', name].includes(selected)) continue;
        const last = n.last[name];
        const transfer = n.id === 'local' ? 0 : (o.size || 0) * (1 + (last?.ratio ?? 1)) / (last?.rate || n.rate);
        const throughput = last?.speed || speed;
        const total = throughput ? frames / throughput + transfer : Infinity;
        const eta = !throughput ? '暂无处理估时' : seconds && o.size ?
          `约 ${total.toFixed(1)}s（含双向传输 ${transfer.toFixed(1)}s）` : '取到原片后估时';
        estimates.push({busy:n.busy, total, software:softwareEncoder(name), transfer,
          text:`${n.name} · ${encoderLabel(name)} · ${probeLabel(speed)} · ${eta}`});
      }
    }
    estimates.sort((a,b) => Number(a.busy) - Number(b.busy) || a.total - b.total ||
      Number(a.software) - Number(b.software) || a.transfer - b.transfer);
    supported = estimates.length > 0;
    const format = burnFormats[codec.value];
    const hint = codec.value === 'h264' ? '' : `请确认播放器支持 ${format}，兼容优先可选 H.264。`;
    const route = local ? '仅在 Web 主机处理' : automatic ? '允许传至任一在线配对设备' : '仅传至所选设备';
    const label = follow === 'hardware' ? lowCPU.textContent : recommend.textContent;
    const reason = best ? `${label}（${node.matched ? '同型号实测' : '本设备试编'}）` : '当前选择';
    summary.textContent = supported ? `${route} · 弹幕版 MP4 · ${format}。${hint}${reason}：${estimates[0].text}。` :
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
  codec.onchange = () => { follow = false; encoder.value = 'auto'; update(); };
  encoder.onchange = () => { follow = false; update(); };
  device.onchange = fps.onchange = update;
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
