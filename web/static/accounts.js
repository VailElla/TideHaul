'use strict';

// Separate dialogs own their timers and one-time login flows. No account data in
// overview, history, query strings, local storage, or the clipboard by default.
(() => {
  const api = (action, data = {}) => request('/api/accounts', {action, ...data});
  const hint = message => element('p', message, 'hint');
  const row = (...children) => {
    const box = element('div', '', 'account-row');
    box.append(...children);
    return box;
  };
  const field = (name, type = 'text') => {
    const input = element('input');
    input.type = type;
    input.placeholder = name;
    input.setAttribute('aria-label', name);
    input.autocomplete = 'off';
    input.spellcheck = false;
    return input;
  };
  const choice = (name, items, value) => {
    const select = element('select');
    select.setAttribute('aria-label', name);
    for (const [id, title] of items) select.add(new Option(title, id));
    if (value !== undefined) select.value = value;
    return select;
  };
  const link = (title, url) => {
    const a = element('a', title, 'secondary');
    if (url && new URL(url).protocol === 'https:') a.href = url;
    a.rel = 'noreferrer noopener';
    a.target = '_blank';
    return a;
  };
  function image(uri, name) {
    const img = element('img', '', 'account-image');
    img.alt = name;
    if (/^data:image\/(?:png|jpeg|gif|webp);base64,/i.test(uri)) img.src = uri;
    return img;
  }
  function dialog(title, ...initial) {
    const modal = element('dialog', '', 'account-dialog');
    modal.setAttribute('aria-label', title);
    const heading = element('header');
    const content = element('div', '', 'account-content');
    const message = element('p', '', 'account-message');
    message.setAttribute('role', 'status');
    const say = (msg, error = false) => {
      message.textContent = msg;
      message.classList.toggle('error', error);
    };
    const run = async fn => {
      try { await fn(); } catch (e) { say(e.message, true); }
    };
    const button = (label, fn, primary = false) => action(label, () => run(fn), primary);
    const close = () => modal.close();
    const section = (name, note) => {
      const box = element('section');
      box.append(element('h3', name));
      if (note) box.append(hint(note));
      content.append(box);
      return box;
    };
    const poll = (fn, ms = 2000) => {
      const tick = async () => {
        if (!modal.open) return;
        try { if (await fn()) return; } catch (e) { say(e.message, true); return; }
        if (modal.open) setTimeout(tick, ms);
      };
      setTimeout(tick, ms);
    };
    heading.append(element('h2', title), button('关闭', close));
    content.append(...initial);
    modal.append(heading, content, message);
    document.body.append(modal);
    modal.addEventListener('close', () => {
      modal.remove();
      if (ui.cleanup) ui.cleanup().catch(() => {});
    });
    modal.showModal();
    const ui = {modal, content, run, section, button, say, close, poll};
    return ui;
  }

  function checklist(box, items, caption, showThumb) {
    const list = element('div', '', 'account-list');
    const search = field('筛选列表', 'search');
    const options = [];
    let anchor = null;
    const toggle = action('全选 / 取消全选', () => {
      const shown = options.filter(o => !o.label.hidden && !o.input.disabled);
      const on = !shown.every(o => o.input.checked);
      for (const o of shown) o.input.checked = on;
    });
    search.addEventListener('input', () => {
      for (const o of options) o.label.hidden = !o.label.textContent.toLowerCase().includes(search.value.toLowerCase());
    });
    box.append(row(search, toggle), list);
    function add(more) {
      for (const item of more) {
        const label = element('label', '', 'account-choice');
        const input = field(item.title || item.name, 'checkbox');
        input.disabled = !!item.invalid;
        const index = options.length;
        input.addEventListener('click', event => {
          if (event.shiftKey && anchor !== null) {
            for (const o of options.slice(Math.min(anchor, index), Math.max(anchor, index) + 1)) {
              if (!o.input.disabled && !o.label.hidden) o.input.checked = input.checked;
            }
          }
          anchor = index;
        });
        label.append(input);
        if (item.thumb || (showThumb && item.kind === 'video')) {
          const img = image(item.thumb || '', '缩略图');
          if (showThumb) img.addEventListener('click', event => {
            event.preventDefault();
            showThumb(item, img);
          });
          label.append(img);
        }
        label.append(element('span', caption(item)));
        options.push({input, label, item});
        list.append(label);
      }
      search.dispatchEvent(new Event('input'));
    }
    add(items);
    const markQueued = ids => {
      for (const o of options) {
        if (!ids.has(o.item.id)) continue;
        o.input.checked = false;
        o.label.lastElementChild.textContent = `已加入下载 · ${caption(o.item)}`;
      }
    };
    return {add, markQueued, picked: () => options.filter(o => o.input.checked).map(o => o.item)};
  }

  function qrImage(uri) {
    const img = image(uri, '登录二维码');
    const file = element('a', '保存二维码（请勿分享）');
    file.href = img.src;
    file.download = 'login.png';
    return [img, file];
  }

  async function qr(provider, name, tv, done) {
    const d = dialog(name, hint('正在获取登录信息…'));
    await d.run(async () => {
      const result = await api('startQR', {provider, tv});
      const data = {provider, flow: result.flow};
      if (!d.modal.open) return api('cancelQR', data);
      d.cleanup = () => api('cancelQR', data);
      d.content.replaceChildren(hint(result.hint));
      if (result.image) d.content.append(...qrImage(result.image));
      if (result.link) {
        d.content.append(row(link('打开浏览器授权', result.link), d.button('复制授权网址', async () => {
          await copyText(result.link);
          d.say('已复制，请在浏览器中打开。');
        })));
        if (result.link2) d.content.append(link('备用网址', result.link2));
      }
      let checking = false;
      async function check() {
        if (checking) return;
        checking = true;
        let status;
        try { status = await api('pollQR', data); } finally { checking = false; }
        if (!d.modal.open) return true;
        if (status.state === 'confirmed') {
          d.cleanup = null;
          d.close();
          await done('登录成功');
          return true;
        }
        const messages = {waiting: '等待确认…', scanned: '已扫码，请在手机确认', expired: '二维码已过期', rejected: '登录被拒绝'};
        const finished = !['waiting', 'scanned'].includes(status.state);
        d.say(status.message || messages[status.state] || status.state, finished);
        return finished;
      }
      d.content.append(row(d.button('查询状态', check), d.button('重新获取', () => {
        d.close();
        return qr(provider, name, tv, done);
      })));
      d.poll(check);
    });
  }

  async function website(site, browser, done) {
    const d = dialog('网站登录', hint('正在打开运行服务的电脑上的独立浏览器…'));
    await d.run(async () => {
      const result = await api('siteOpen', {site, browser});
      const data = {flow: result.flow};
      if (!d.modal.open) return api('siteCancel', data);
      d.cleanup = () => api('siteCancel', data);
      const finish = async action => {
        const result = await api(action, data);
        if (result.waiting) return;
        d.cleanup = null;
        d.close();
        await done(result.message, result.state === 'bad');
        return true;
      };
      d.content.replaceChildren(hint(`在服务主机的 ${result.browser} 窗口完成 ${result.site} 登录或网站验证，再关闭窗口或点完成。`),
        d.button('完成', () => finish('siteSave'), true));
      d.poll(() => finish('sitePoll'), 4000);
    });
  }

  async function collections() {
    const d = dialog('B站 · 我的收藏与稍后再看');
    await d.run(async () => {
      d.say('读取收藏夹…');
      const {name, sources} = await api('biliLists');
      if (!sources.length) throw new Error('这个账号还没有收藏夹');
      const select = choice('收藏来源', sources.map(s => [s.key, `${s.label || s.title} · ${s.count}`]));
      const target = element('section');
      const cached = new Map();
      const load = async () => {
        const key = select.value;
        target.replaceChildren();
        d.say('读取列表…');
        if (cached.has(key)) { target.append(cached.get(key)); d.say(''); return; }
        const {entries} = await api('biliLoad', {key});
        if (key !== select.value) return;
        d.say(`共 ${entries.length} 项`);
        const pane = element('div');
        target.append(pane);
        cached.set(key, pane);
        const list = checklist(pane, entries, item => item.title + (item.invalid ? '（已失效）' : ''));
        pane.append(d.button('解析所选视频', async () => {
          const text = list.picked().map(item => item.url).join('\n');
          if (!text) throw new Error('请先选择视频');
          await parseText(text);
          d.close();
          document.querySelector('#account-home')?.close();
        }, true));
      };
      select.onchange = () => d.run(load);
      d.content.append(row(element('strong', name), select), target);
      await load();
    });
  }

  function renderSites(d, state, reload) {
    const box = d.section('B站', state.bili ? '有登录信息' + (state.biliExpires ? ` · 到期 ${new Date(state.biliExpires * 1000).toLocaleDateString()}` : '') : '未登录');
    if (state.bili) {
      const info = state.biliInfo;
      const status = hint('正在检查登录…');
      box.append(status);
      if (info?.name) status.textContent = `${info.name} · ${info.vip_label || '不是大会员'}`;
      else d.run(async () => { status.textContent = (await api('checkSite', {site: 'bilibili.com'})).message; });
      if (state.biliExpires && state.biliExpires * 1000 - Date.now() < 36 * 3600000) box.append(hint('登录即将到期或已失效，请检查登录或重新扫码。'));
    }
    const actions = row(d.button('网页扫码', () => qr('bili', 'B站网页扫码', false, reload)),
      d.button('长效扫码', () => qr('bili', 'B站电视端扫码', true, reload)));
    if (state.bili) actions.append(d.button('我的收藏与稍后再看', collections), d.button('检查与续期', async () => {
      d.say((await api('checkSite', {site: 'bilibili.com'})).message);
    }), d.button('退出登录', async () => {
      if (!confirm('注销当前 B站 登录？')) return;
      await api('logout', {provider: 'bili'});
      await reload('已退出 B站');
    }));
    box.append(actions);
    const sites = d.section('网站登录', '登录窗口在服务主机上打开，使用 TideHaul 独立配置。没有图形桌面时可以导入 cookies.txt。');
    const browser = choice('登录浏览器', [['', '自动选择浏览器'], ...state.browsers.map(b => [b, b])], state.browser);
    const custom = field('其他网站域名或网址');
    sites.append(row(browser, custom, d.button('登录其他网站', () => website(custom.value, browser.value, reload))));
    for (const site of state.sites) {
      const info = element('div');
      const status = hint(site.saved || site.present ? '有登录信息' : '未登录');
      const check = async force => {
        const result = await api('checkSite', {site: site.key, force});
        status.textContent = result.message;
      };
      info.append(element('strong', [site.name, site.use].filter(Boolean).join(' · ')), status);
      const item = row(info, d.button('登录', () => website(site.key, browser.value, reload)), d.button('检查', () => check(true)));
      if (site.saved) item.append(d.button('退出', async () => {
        if (!confirm(`删除服务主机保存的 ${site.name} 登录信息，并退出专用浏览器中的该网站？`)) return;
        await api('siteLogout', {site: site.key});
        await reload('已退出网站。导入的文件请单独移除。');
      }));
      sites.append(item);
      if (site.saved || site.present) d.run(() => check(false));
    }
    const extra = d.section('高级 · 登录来源', '只导入你获准使用的账号。所有能访问本服务的人都可以使用这些登录。');
    const file = field('cookies.txt', 'file');
    file.accept = '.txt';
    extra.append(row(file, d.button('导入 cookies.txt', async () => {
      if (!file.files.length) throw new Error('请选择 cookies.txt');
      const result = await api('cookieImport', {cookies: await file.files[0].text()});
      await reload(`已导入 ${result.count} 条 · ${result.sites.join('、')}`);
    })));
    for (const name of state.imports) extra.append(row(element('div', name), d.button('移除', async () => {
      if (!confirm(`移除 ${name} 的全部登录信息？`)) return;
      await api('cookieRemove', {name});
      await reload('已移除');
    })));
    const mode = choice('额外读取来源', [['none', '不额外读取'], ['browser', '服务主机浏览器']], state.cookieMode);
    const source = choice('浏览器名称', state.cookieBrowsers.map(b => [b, b]), state.cookieBrowser);
    extra.append(row(mode, source, d.button('保存来源', async () => {
      if (mode.value === 'browser' && !confirm('仅在服务主机所有者明确许可后启用。此设置让同一服务的下载使用所选浏览器中的登录。')) return;
      await api('cookieMode', {mode: mode.value, name: source.value});
      await reload('来源已更新');
    })));
  }

  function renderPan(d, state, reload) {
    if (state.panError) d.say(state.panError, true);
    for (const a of state.pan) {
      const box = d.section(a.providerName, a.note);
      if (!a.canLogin) continue;
      const provider = a.provider;
      const info = hint('');
      const describe = a => {
        info.textContent = [a.loggedIn ? (a.expired ? '登录已失效' : a.checked ? '登录有效' : '有登录信息') : '未登录',
          a.nickname || a.uid, a.vip, a.expiresAt > 0 ? new Date(a.expiresAt * 1000).toLocaleDateString() : ''].filter(Boolean).join(' · ');
      };
      const check = async force => describe(await api('refreshAccount', {provider, force}));
      describe(a);
      const buttons = row(d.button(provider === 'pikpak' ? '浏览器授权' : '扫码登录', () => qr(provider, a.providerName, false, reload), true));
      if (a.loggedIn) {
        d.run(() => check(false));
        buttons.append(d.button('检查', () => check(true)), d.button('退出登录', async () => {
          if (!confirm(`删除保存的 ${a.providerName} 登录信息？`)) return;
          await api('logout', {provider});
          await reload('已退出登录');
        }));
      }
      box.append(info, buttons);
      const name = {baidu: 'BDUSS 或 BDUSS 与 STOKEN', quark: '网页版 Cookie', pan123: 'authorToken'}[provider];
      if (name) {
        const token = field(name, 'password');
        box.append(row(token, d.button('凭证登录', async () => {
          try { await api('loginToken', {provider, token: token.value}); } finally { token.value = ''; }
          await reload('登录成功');
        })));
      }
    }
  }

  async function copyText(text) {
    if (navigator.clipboard) return navigator.clipboard.writeText(text);
    const input = element('textarea');
    input.value = text;
    document.querySelector('dialog[open]:last-of-type').append(input);
    input.select();
    const ok = document.execCommand('copy');
    input.remove();
    if (!ok) throw new Error('当前浏览器不允许复制');
  }

  async function telegramLogin(method, params, reload) {
    const d = dialog('登录 Telegram', hint('正在连接…'));
    const via = {app: 'Telegram App 内的 Telegram 会话', sms: '短信', call: '来电', email: '邮箱', fragment: 'Fragment'};
    async function show(s) {
      if (!d.modal.open) return;
      if (s.stage === 'done') {
        d.cleanup = null;
        d.close();
        await reload('Telegram 登录成功');
        return;
      }
      if (s.stage === 'error') throw new Error(s.error);
      if (s.stage === 'qr') {
        d.content.replaceChildren(hint('手机 Telegram → 设置 → 设备 → 连接桌面设备。过期后自动更新。'), ...qrImage(s.qrImage));
        d.say(s.expiresIn ? `${s.expiresIn} 秒后刷新` : '等待扫码');
        d.poll(async () => {
          await show(await api('tgLoginState'));
          return true;
        }, 1200);
        return;
      }
      if (s.stage !== 'code' && s.stage !== 'password') throw new Error('登录已结束，请重试');
      const pass = s.stage === 'password';
      const input = field(pass ? '两步验证密码' : '验证码', 'password');
      const note = pass ? `两步验证提示：${s.hint || '无'}` : `请查看${via[s.codeVia] || s.codeVia}收到的${s.codeLen || ''}位验证码。`;
      d.content.replaceChildren(hint(note), row(input, d.button('继续', async () => {
        const result = pass ? await api('tgPassword', {password: input.value}) : await api('tgSignIn', {code: input.value});
        input.value = '';
        await show(result);
      }, true)));
      d.say('');
      if (s.nextVia) d.content.append(d.button(`${s.timeout || 0} 秒后可重发至${via[s.nextVia] || s.nextVia}`, async () => show(await api('tgResendCode'))));
    }
    d.cleanup = () => api('tgCancelLogin');
    await d.run(async () => show(await api(method, params)));
  }

  async function telegramChannel(url) {
    const d = dialog('Telegram', hint('正在打开…'));
    await d.run(async () => {
      let result;
      try { result = await api('tgOpen', {url}); }
      catch (error) {
        d.content.replaceChildren(d.button('登录 Telegram', async () => {
          d.close();
          await window.openAccounts('Telegram');
          const home = get('account-home');
          home?.addEventListener('close', () => telegramChannel(url), {once: true});
        }), d.button('重试', () => { d.close(); return telegramChannel(url); }));
        throw error;
      }
      const sessionId = result.sessionId;
      if (!d.modal.open) return api('tgClose', {sessionId});
      d.cleanup = () => api('tgClose', {sessionId});
      d.content.replaceChildren();
      if (result.avatar) d.content.append(image(result.avatar, '头像'));
      const heading = d.section(result.title, [result.username && '@' + result.username, result.members && `${result.members} 人`,
        result.about, result.note, result.postError].filter(Boolean).join(' · '));
      heading.append(d.button('重新打开', async () => { d.close(); await telegramChannel(url); }));
      const kinds = {video: '视频', audio: '音频', file: '文件', voice: '语音', round: '视频消息'};
      const panes = new Map();
      if (result.url && result.kind !== 'saved') {
        heading.append(row(link('在 Telegram 中打开', result.url), d.button('复制链接', () => copyText(result.url))));
      }
      const nav = row();
      const panesBox = element('div');
      const buttons = row();
      d.content.append(nav, panesBox, buttons);
      const thumb = (item, img) => d.run(async () => {
        const more = await api('tgThumbs', {sessionId, ids: [item.id]});
        if (more[item.id]) img.src = image(more[item.id], '').src;
      });
      const caption = it => [it.downloaded && '已下载', it.title, it.name !== it.title && it.name, bytes(it.size), it.duration && `${it.duration} 秒`,
        it.height && `${it.width}×${it.height}`, it.date && new Date(it.date * 1000).toLocaleDateString(), it.caption].filter(Boolean).join(' · ');
      async function show(kind) {
        for (const [id, pane] of panes) pane.box.hidden = id !== kind;
        if (panes.has(kind)) return;
        const box = element('section');
        panesBox.append(box);
        const list = checklist(box, kind === 'post' ? result.postItems : [], caption, thumb);
        panes.set(kind, {box, list});
        if (kind === 'post') return;
        let busy = false, stop = false;
        const status = hint('');
        const cancel = d.button('停止扫描', () => { stop = true; });
        cancel.hidden = true;
        const scan = async all => {
          if (busy) return;
          busy = true;
          stop = false;
          cancel.hidden = false;
          try {
            do {
              status.textContent = '扫描中…';
              const page = await api('tgScan', {sessionId, kind});
              list.add(page.items || []);
              status.textContent = `已扫描 ${page.loaded} / ${page.total || '?'} ${page.done ? '· 已扫完' : ''}`;
              if (page.done) { controls.hidden = true; break; }
            } while (all && !stop && d.modal.open);
          } finally { busy = false; cancel.hidden = true; }
        };
        const controls = row(d.button('再扫 100 条', () => scan(false)), d.button('扫描全部', () => scan(true)), cancel);
        box.append(status, controls);
        await scan(false);
      }
      if (result.postItems?.length) nav.append(d.button('这条消息', () => show('post')));
      for (const [k, name] of Object.entries(kinds)) nav.append(d.button(`${name} ${result.counts?.[k] ?? ''}`, () => show(k)));
      const picked = () => [...panes.values()].flatMap(pane => pane.list.picked());
      const copy = async field => {
        const summary = picked().map(it => field === 'url' ? `${result.url}/${it.msgId}` : it.caption || it.title).join('\n');
        if (!summary) throw new Error('请先勾选消息');
        await copyText(summary);
        d.say('已复制');
      };
      buttons.append(d.button('复制说明', () => copy('caption')));
      if (!['saved', 'bot'].includes(result.kind)) buttons.append(d.button('复制消息链接', () => copy('url')));
      buttons.append(d.button('下载所选消息', async () => {
        const items = picked();
        const selected = new Set(items.map(item => item.id));
        if (!selected.size) throw new Error('请先勾选消息');
        if (items.every(it => it.downloaded) && !confirm('已经下载过所选文件。仍要另存一份吗？')) return;
        const r = await api('tgDownload', {sessionId, ids: [...selected]});
        if (r.added && !r.errors?.length) {
          for (const {list} of panes.values()) list.markQueued(selected);
        }
        d.say([`已加入 ${r.added} 项`, ...(r.errors || [])].join(' · '), !!r.errors?.length);
        await refresh();
      }, true));
      await show(result.postItems?.length ? 'post' : Object.keys(kinds).find(k => result.counts?.[k]) || 'video');
    });
  }

  async function telegramDialogs() {
    const d = dialog('我的 Telegram 对话', hint('正在读取…'));
    await d.run(async () => {
      const {items} = await api('tgDialogs');
      d.content.replaceChildren();
      const labels = {channel: '频道', group: '群组', chat: '群组', bot: '机器人', saved: '收藏夹'};
      const list = checklist(d.content, items, item => [labels[item.kind], item.title,
        item.username && `@${item.username}`, item.members && `${item.members} 人`].filter(Boolean).join(' · '));
      if (items.length) d.content.append(d.button('打开所选对话', async () => {
        const urls = list.picked().map(item => item.url);
        if (!urls.length) throw new Error('请先勾选对话');
        await window.showTelegram(urls);
      }, true));
      if (!items.length) list.append(hint('还没有对话'));
    });
  }

  function renderTelegram(d, state, reload) {
    const s = state.tg;
    const box = d.section('Telegram', state.panError || (s.loggedIn ? ['已登录', s.user?.name, s.user?.username, s.user?.phone, s.user?.premium && 'Premium'].filter(Boolean).join(' · ') : '未登录'));
    if (state.panError) return;
    const id = field('api_id');
    const hash = field('api_hash', 'password');
    box.append(hint('本构建不附带第三方 API 凭据。请填写自己的 API ID 和 API Hash。'), link('申请 Telegram API', 'https://my.telegram.org/apps'));
    if (s.apiId) id.value = s.apiId;
    const save = async reset => {
      if (s.hasApi && !confirm('更换或移除 API 凭据会使当前 Telegram 会话退出，继续吗？')) return;
      if (!reset && !/^[1-9]\d*$/.test(id.value)) throw new Error('api_id 应该是一串数字');
      try { await api('tgSetApi', {apiId: reset ? 0 : Number(id.value), apiHash: hash.value}); } finally { hash.value = ''; }
      await reload('API 凭据已更新');
    };
    const config = row(id, hash, d.button('保存 API', () => save(false)));
    if (s.customApi) config.append(d.button('移除 API', () => save(true)));
    box.append(config);
    if (!s.loggedIn) {
      const phone = field('含国家码的手机号', 'tel');
      box.append(hint('验证码通常发到已登录的 Telegram App 内，不是短信。'),
        row(d.button('扫码登录', () => telegramLogin('tgLoginQR', {}, reload), true), phone,
          d.button('发送验证码', () => telegramLogin('tgSendCode', {phone: phone.value}, reload))));
      if (s.login) box.append(d.button('继续上次登录', () => telegramLogin('tgLoginState', {}, reload)));
    } else {
      box.append(row(d.button('我的对话', telegramDialogs, true), d.button('收藏夹', () => telegramChannel('tg://saved')),
        d.button('退出登录', async () => {
          if (!confirm('退出 Telegram 会话？')) return;
          await api('tgLogout');
          await reload('已退出 Telegram');
        })));
    }
    const url = field('频道、群组、机器人或消息链接');
    box.append(row(url, d.button('打开链接', () => telegramChannel(url.value))));
  }

  window.showTelegram = async links => {
    if (!links.length) return;
    if (links.length === 1) await telegramChannel(links[0]);
    else {
      const d = dialog('Telegram 链接');
      for (const url of links) d.content.append(row(element('div', url), d.button('打开', () => telegramChannel(url))));
    }
    return true;
  };

  async function authorizeDrive(reload) {
    const d = dialog('连接 Google Drive', hint('正在创建授权链接…'));
    await d.run(async () => {
      const {flow, url} = await api('cloudLogin');
      if (!d.modal.open) return api('cloudCancelLogin', {flow});
      d.cleanup = () => api('cloudCancelLogin', {flow});
      const callback = field('完整的回调地址', 'password');
      d.content.replaceChildren(link('在 Google 中授权', url), hint('在服务主机上授权可自动完成。在其他设备上授权后，如果浏览器打不开 127.0.0.1，请把地址栏完整地址粘贴到这里，不要分享给他人。'),
        row(callback, d.button('完成回调', async () => {
          try { await api('cloudCallback', {callback: callback.value, flow}); } finally { callback.value = ''; }
        })));
      d.poll(async () => {
        if ((await api('cloudPoll', {flow})).waiting) return;
        d.cleanup = null;
        d.close();
        await reload('已连接 Google Drive');
        return true;
      });
    });
  }

  async function uploadQueue() {
    const d = dialog('上传队列');
    async function update() {
      const {jobs} = await api('cloudQueue');
      d.content.replaceChildren();
      if (!jobs.length) d.content.append(hint('没有上传任务'));
      for (const j of jobs) {
        const box = d.section(j.title, `${taskStates[j.state] || j.state} · ${bytes(j.done) || '0'} / ${bytes(j.size)} ${j.error || ''}`);
        if (j.link) box.append(link('查看文件', j.link));
        if (['queued', 'running'].includes(j.state)) box.append(d.button('取消上传', async () => { await api('cloudCancel', {id: j.id}); await update(); }));
        if (['failed', 'canceled'].includes(j.state)) box.append(d.button('重试上传', async () => { await api('cloudRetry', {id: j.id}); await update(); }));
      }
    }
    await d.run(update);
    d.poll(update);
  }

  function renderCloud(d, state, reload) {
    const s = state.cloud;
    const box = d.section('Google Drive', s.connected ? `已连接 · ${s.email}` : s.configured ? '已配置客户端，尚未连接' : '先在 Google Cloud 创建桌面应用 OAuth 客户端，下载 JSON 密钥文件。');
    box.append(d.button('设置教程与常见问题', async () => {
      const guide = await api('cloudGuide');
      const help = dialog('连接 Google Drive', hint(guide.intro));
      for (const [name, detail, url] of [...guide.steps, ...guide.faq]) {
        const step = help.section(name, detail);
        if (url) step.append(link('打开 Google Cloud', url));
      }
    }));
    box.append(hint('仅申请 drive.file 权限。密钥会加密保存在服务主机，导入不会删除原文件。'));
    const file = field('桌面应用密钥 JSON', 'file');
    file.accept = '.json';
    box.append(row(file, d.button('导入客户端', async () => {
      if (!file.files.length) throw new Error('请选择 JSON 文件');
      if (s.configured && !confirm('更换客户端会断开当前连接并清除已完成的上传记录，继续吗？')) return;
      await api('cloudImport', {client: await file.files[0].text()});
      await reload('已导入客户端');
    })));
    const actions = row(d.button('上传队列', uploadQueue));
    if (s.configured && !s.connected) actions.append(d.button('连接 Google Drive', () => authorizeDrive(reload), true));
    box.append(actions);
    if (!s.connected) return;
    actions.append(link('打开云盘目录', s.root), d.button('查看空间', async () => {
      const {storageQuota: q} = await api('cloudAccount');
      d.say(`已用 ${bytes(q.usage) || '0'} / ${bytes(q.limit) || '不限'}`);
    }), d.button('断开连接', async () => {
      if (!confirm('断开 Google Drive 并清除本地上传记录？不会删除云文件。')) return;
      await api('cloudLogout');
      await reload('已断开');
    }));
    const auto = field('自动上传', 'checkbox');
    auto.checked = s.automatic;
    const keep = field('保留本地文件', 'checkbox');
    keep.checked = s.keep;
    const automatic = element('label');
    automatic.append(auto, ' 新下载自动上传');
    const local = element('label');
    local.append(keep, ' 上传后保留本地文件');
    box.append(row(automatic, local, d.button('保存偏好', async () => {
      if (!keep.checked && !confirm('上传成功后，把服务主机上的本地成品移到回收站？')) return;
      await api('cloudSettings', {automatic: auto.checked, keep: keep.checked});
      await reload('已保存偏好');
    })));
    box.append(d.button('选择已下载文件上传', async () => {
      const {items} = await api('cloudList');
      const picker = dialog('选择成品');
      if (!items.length) picker.content.append(hint('还没有可上传的成品'));
      for (const item of items) picker.content.append(row(element('div', `${item.title} · ${item.count} 个文件`), picker.button('上传', async () => {
        const {added} = await api('cloudUpload', {id: item.id});
        picker.say(added ? `已加入 ${added} 项` : '已上传或已在队列中');
      })));
    }, true));
  }

  window.openAccounts = async (page = '网站') => {
    const existing = get('account-home');
    if (existing) existing.close();
    const d = dialog('账号与备份', hint('正在读取…'));
    d.modal.id = 'account-home';
    const pages = {网站: renderSites, 网盘: renderPan, Telegram: renderTelegram, 备份: renderCloud};
    if (!Object.hasOwn(pages, page)) page = '网站';
    let seq = 0;
    const reload = async (message = '', bad = false) => {
      const current = ++seq;
      const state = await api('list');
      if (seq !== current || !d.modal.open) return;
      const nav = row();
      nav.classList.add('account-nav');
      for (const key of Object.keys(pages)) nav.append(d.button(key, () => { page = key; return reload(); }, key === page));
      d.content.replaceChildren(nav, hint('共享服务中的登录和下载由获准访问的设备共用。请只使用自己的账号或已获授权的账号。'));
      d.say(message, bad);
      pages[page](d, state, reload);
    };
    await d.run(reload);
  };
  get('accounts-open').addEventListener('click', () => window.openAccounts());

  async function captchas() {
    try {
      const {items} = await api('pendingCaptchas');
      if (items.length) {
        const {id, image: uri, prompt} = items[0];
        const d = dialog('网盘验证码', hint(prompt), image(uri, '验证码'));
        const code = field('请输入验证码');
        const send = async action => {
          await api(action, {id, code: code.value});
          d.cleanup = null;
          d.close();
        };
        d.cleanup = () => api('cancelCaptcha', {id});
        d.content.append(row(code, d.button('换一张', () => send('refreshCaptcha')), d.button('提交', () => send('submitCaptcha'), true)));
        code.focus();
        await new Promise(resolve => d.modal.addEventListener('close', resolve, {once: true}));
      }
    } catch (error) { /* Next overview shows engine health. */ }
    setTimeout(captchas, 2500);
  }
  setTimeout(captchas, 1000);
})();
