'use strict';

// No updater has permission to stop a shared service or replace a live executable.
(() => {
  const panel = get('updates');
  const summary = panel.querySelector('summary');
  const content = get('update-content');
  const status = get('update-status');
  let sequence = 0;

  function row(...children) {
    const line = element('div', '', 'row-actions');
    line.append(...children);
    return line;
  }

  async function download(asset) {
    status.textContent = `正在下载并校验 ${asset.name}…`;
    try {
      const response = await fetch('/api/update-package', {
        method: 'POST', headers: {'Content-Type': 'application/json', 'X-TideHaul': '1'},
        body: JSON.stringify({name: asset.name})
      });
      if (!response.ok) throw new Error((await response.json()).error || '请重新检查更新');
      const blob = await response.blob();
      if (blob.size !== asset.size) throw new Error('传输不完整，请重试');
      const link = element('a');
      link.download = asset.name;
      link.href = URL.createObjectURL(blob);
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      status.textContent = `${asset.name} 已通过服务端校验，已请求浏览器保存。请在服务主机上安装。`;
    } catch (error) {
      status.textContent = '下载失败：' + error.message;
    }
  }

  function render(data) {
    const release = data.release;
    const hint = [release?.newer && `TideHaul ${release.version}`,
      data.reset ? '重启后恢复内置内核' : data.pending ? `内核 ${data.pending} 待重启` :
        data.available && `内核 ${data.latest} 可更新`, data.startup];
    summary.textContent = ['版本与更新', ...hint].filter(Boolean).join(' · ');
    const app = element('div', '', 'item');
    const page = element('a', '发布页', 'secondary');
    page.href = release?.page || 'https://github.com/VailElla/TideHaul/releases/latest';
    page.target = '_blank';
    page.rel = 'noopener noreferrer';
    app.append(element('h2', `TideHaul ${data.version}`),
      row(action('检查应用更新', () => run('updates', 'check')), page));
    if (release?.newer) {
      app.append(element('p', `发现正式版 ${release.version}`, 'metadata'));
      for (const line of release.notes.split('\n').filter(Boolean)) app.append(element('p', line, 'metadata'));
      if (!release.assets.length) app.append(element('p', '没有可校验的适用发布包，请查看发布页。', 'metadata'));
      for (const asset of release.assets) {
        app.append(element('p', `${asset.name} · SHA-256 ${asset.sha256}`, 'metadata'),
          row(action(`校验并下载${asset.name.endsWith('-source.zip') ? '源码' : '便携包'} · ${bytes(asset.size)}`,
            () => download(asset), true)));
      }
      app.append(element('p', '按服务主机平台选包，浏览器保存到当前设备。在主机停止服务，另解压到新目录，源码版按说明重建环境和引擎。用原数据目录和启动参数运行新版，刷新核实版本；启动失败可改回旧目录。', 'metadata'),
        row(action('跳过此版本', () => run('updates', 'skip', {version: release.version}))));
    } else if (release) {
      app.append(element('p', `当前版本不低于最新正式版 ${release.version}`, 'metadata'));
    }
    const core = element('div', '', 'item');
    const channel = element('select');
    channel.setAttribute('aria-label', '内核更新通道');
    channel.append(new Option('稳定版', 'stable'), new Option('预览版 · nightly', 'nightly'));
    channel.value = data.channel;
    const controls = row(action('检查内核更新', () => run('core', 'check')));
    if (!data.reset) {
      controls.append(action('检查并更新内核', () => run('core', 'update'), true));
      if (data.active || data.pending) controls.append(action(data.active ? '恢复内置版本' : '取消待生效更新',
        () => run('core', 'reset')));
    }
    core.append(element('h2', `解析内核 ${data.current} · ${data.active ? '在线更新版' : '内置版'}`),
      element('p', [data.latest && `通道最新 ${data.latest}`, ...hint.slice(1)].filter(Boolean).join(' · '), 'metadata'),
      controls, element('p', '更新仅写入当前服务的数据目录。请待队列空闲，按原方式重启主机上的 TideHaul 服务，再刷新本页核实。刷新浏览器不会切换内核。', 'metadata'));
    const prefs = element('div', '', 'item');
    const flags = {};
    prefs.append(element('h2', '更新设置'), row('内核通道', channel));
    for (const [key, text] of Object.entries({checkApp: '自动检查应用版本', checkCore: '自动检查内核版本',
      autoCore: '自动检查时下载新内核（不会自动重启）'})) {
      const input = flags[key] = element('input');
      input.type = 'checkbox';
      input.checked = data[key];
      const label = element('label');
      label.append(input, ' ' + text);
      prefs.append(row(label));
    }
    prefs.append(row(action('保存更新设置', () => run('updates', 'settings', {channel: channel.value,
      checkApp: flags.checkApp.checked, checkCore: flags.checkCore.checked, autoCore: flags.autoCore.checked}))));
    content.replaceChildren(app, core, prefs);
  }

  async function run(path, cmd, options = {}) {
    const seq = ++sequence;
    const silent = cmd === 'automatic';
    if (!silent) status.textContent = cmd === 'update' ? '正在检查并下载内核…' : '正在处理…';
    try {
      const result = await request('/api/' + path, {action: cmd, ...options});
      if (seq !== sequence || (silent && panel.open)) return;
      render(result);
      status.textContent = result.message || (cmd === 'settings' ? '更新设置已保存' : '');
    } catch (error) {
      if (seq === sequence && !silent) status.textContent = `操作失败，请重试：${error.message}`;
    }
  }

  window.tidehaulRetryUpdate = job => job.outdated ? action('更新内核后重试', () => {
    panel.open = true;
    panel.scrollIntoView();
    return run('core', 'update', {retry: job.id});
  }) : null;
  panel.addEventListener('toggle', () => {
    if (panel.open && !status.textContent) run('updates', 'status');
  });
  run('updates', 'status').then(() => { if (sequence === 1) run('updates', 'automatic'); });
  setInterval(() => { if (!panel.open) run('updates', 'automatic'); }, 12 * 3600 * 1000);
})();
