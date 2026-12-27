let saving = false,
  checkingPixiv = false,
  settingsVersion = 0,
  networkVersion = 0,
  authBusy = false,
  authSession = null;

function setStatus(id, text, kind) {
  const el = $(id);
  el.textContent = text;
  el.classList.toggle('ok', kind === 'ok');
  el.classList.toggle('issue', kind === 'issue');
}
function authStatus(text, kind = '') {
  setStatus('pixivStatus', text, kind);
  setStatus('guideStatus', text, kind);
}
function authError(error, label) {
  const status = error?.status;
  if (status === 404)
    return '当前运行的后端没有 Pixiv 授权接口（HTTP 404）。请关闭并重新启动 SPFinder 后端，刷新页面后再试。';
  if (status === 403) return '本机拒绝了本次请求（HTTP 403）' + (error.message ? '：' + error.message : '。');
  if (status)
    return (
      label +
      '未完成（HTTP ' +
      status +
      '）' +
      (error.message && !error.message.includes('HTTP ' + status) ? '：' + error.message : '。')
    );
  return label + '未完成：无法连接本机服务，请确认 SPFinder 后端仍在运行，然后刷新页面重试。';
}
function authPending() {
  return !!authSession && (authSession.status === 'pending' || authSession.status === 'exchanging');
}
function syncPixivControls() {
  const pending = authPending(),
    busy = authBusy;
  for (const id of ['pixiv', 'authorize', 'recheck', 'startAuth']) $(id).disabled = checkingPixiv || busy;
  for (const id of ['pixivCode', 'submitPixiv', 'cancelPixiv']) {
    $(id).hidden = !pending;
    $(id).disabled = busy;
  }
  $('startAuth').hidden = pending;
  $('authPanel').hidden = !pending;
  const url = pending ? authSession.login_url || '' : '';
  $('openAuth').href = url || '#';
  $('openAuth').hidden = !url;
  $('authLink').value = url;
  $('authLink').disabled = busy;
  $('copyAuth').disabled = busy || !url;
  $('cancelAuth').disabled = busy;
  modelSettings();
}
function noteModelSettings() {
  const d = state.note_download;
  if (!d) return;
  $('analysisSettings').hidden = false;
  const model = form.elements.note_model.value;
  const small = model === 'instruct' || model === 'thinking';
  const installed = d.present.includes(model);
  const link = $('noteModelLink');
  link.hidden = model === 'off';
  link.href = small
    ? 'https://huggingface.co/Qwen/Qwen3-VL-2B-' + (model === 'thinking' ? 'Thinking' : 'Instruct')
    : 'https://github.com/jat785/SPFinder/blob/main/docs/personal.md';
  link.textContent = small ? '官方模型页 ↗' : 'Seppia 配置指南 ↗';
  const button = $('getNoteModel');
  button.hidden = !small || installed || d.active;
  button.disabled = saving;
  button.textContent = (d.model === model && d.error ? '重试下载' : '下载所选模型') + ' · 约 4.27 GB';
  const hint = {
    off: '按图片和评分学习。备注保存在本机，开启图文分析后会自动处理积压备注。已分析的偏好标签继续生效。',
    instruct: '适合简短、明确的喜恶。速度优先，复杂否定和指代建议核对。',
    thinking: '适合一张图里同时有喜欢和反感的细节。分析时间更长。',
    qwen4: '需自行配置本机 Seppia 与千问四视觉模型。优先复用已有服务，程序自启的进程空闲 10 分钟后释放。',
  };
  const extra = small
    ? ' 使用下方的 CPU 或 GPU 设置，CPU 较慢。' +
      (installed ? '' : '从 Hugging Face 下载，沿用下方联网方式。无需安装 Seppia。')
    : '';
  setText('noteModelHelp', hint[model] + extra);
  $('noteProgress').hidden = !d.active;
  $('noteProgress').max = d.total || 1;
  $('noteProgress').value = d.received;
  const error = d.model === model && !installed && d.error;
  const status = d.active
    ? '正在下载 ' + noteModels[d.model] + ' · ' + Math.floor(100 * d.received / d.total) + '%，可以关闭设置'
    : error || (installed ? (state.config.note_model === model ? '已启用' : '已找到模型，点击保存启用') : '');
  setStatus('noteModelStatus', status, error ? 'issue' : installed && !d.active ? 'ok' : '');
}
form.elements.note_model.onchange = noteModelSettings;
$('getNoteModel').onclick = async e => {
  const button = e.currentTarget;
  if (button.disabled || state.note_download.active) return;
  const f = form.elements;
  button.disabled = true;
  try {
    $('configError').textContent = '';
    await api('learning/download', {
      model: f.note_model.value,
      network: f.network.value,
      proxy_url: f.network.value === 'direct' ? '' : f.proxy_url.value.trim(),
    });
    await render();
  } catch (error) {
    $('configError').textContent = error.message;
  } finally {
    button.disabled = false;
  }
};

function settings() {
  if (!state) return;
  $('configError').textContent = '';
  const cfg = state.config;
  settingsVersion++;
  clearTests();
  authStatus(authPending() ? authSession.message || '等待本轮授权…' : '');
  setStatus('guideLocal', '', '');
  for (const box of form.querySelectorAll('[name=sites]')) box.checked = cfg.sites.includes(box.value);
  for (const [k, v] of Object.entries(cfg)) {
    if (k === 'sites') continue;
    const el = form.elements[k];
    if (el.type === 'checkbox') el.checked = v;
    else el.value = Array.isArray(v) ? v.join('\n') : v;
  }
  syncSettings();
  syncPixivControls();
  prefs.showModal();
  form.querySelector('.fields').scrollTop = 0;
}
function syncSettings() {
  const f = form.elements,
    direct = f.network.value === 'direct';
  $('proxyLabel').hidden = f.proxy_url.disabled = direct;
  $('networkHint').textContent =
    (direct
      ? '直连不使用系统代理。'
      : '填写 HTTP 或 HTTPS 地址和端口，不含账号密码。代理失败不会自动直连。') +
    '适用于模型下载、图站采集、预览恢复和原图下载。浏览器打开的网页使用浏览器自身的网络设置。';
  $('deviceHint').hidden = f.device.value !== 'cuda';
  $('timeLabel').hidden = f.at.disabled = !f.daily.checked;
}
form.elements.network.onchange = form.elements.device.onchange = form.elements.daily.onchange = syncSettings;
$('settings').onclick = $('begin').onclick = settings;
$('cancel').onclick = $('closePrefs').onclick = () => {
  if (!saving) prefs.close();
};
prefs.oncancel = e => {
  if (guide.matches(':popover-open')) {
    e.preventDefault();
    guide.hidePopover();
  } else if (saving) e.preventDefault();
};
prefs.onclose = () => {
  settingsVersion++;
  checkingPixiv = false;
  $('pixiv').disabled = $('recheck').disabled = $('authorize').disabled = false;
  if ($('shotZoom').matches(':popover-open')) closeShotZoom();
  if (guide.matches(':popover-open')) guide.hidePopover();
};
document.addEventListener(
  'keydown',
  e => {
    if (e.key === 'Escape' && !e.repeat && $('shotZoom').matches(':popover-open')) {
      e.preventDefault();
      e.stopPropagation();
      closeShotZoom();
      return;
    }
    const g = $('guide');
    if (e.key !== 'Escape' || e.repeat || !g.matches(':popover-open')) return;
    e.preventDefault();
    e.stopPropagation();
    g.hidePopover();
  },
  true
);
form.onsubmit = async e => {
  e.preventDefault();
  if (saving || state.busy || checkingPixiv || authBusy) return;
  const cfg = {},
    action = e.submitter?.value;
  for (const k of Object.keys(state.config)) {
    const el = form.elements[k];
    if (el.disabled) {
      cfg[k] = state.config[k];
      continue;
    }
    cfg[k] =
      k === 'sites'
        ? new FormData(form).getAll(k)
        : el.type === 'checkbox'
          ? el.checked
          : el.type === 'number'
            ? +el.value
            : el.value.trim();
  }
  cfg.favorites = cfg.favorites
    .split('\n')
    .map(s => s.trim())
    .filter(Boolean);
  saving = true;
  modelSettings();
  $('configError').textContent = '';
  try {
    const installing = action === 'download';
    await api(installing ? 'config?download=true' : 'config', cfg);
    await render();
    if (installing) {
      form.querySelector('.fields').scrollTop = 0;
    } else {
      prefs.close();
      toast('设置已保存');
    }
  } catch (error) {
    if (prefs.open) $('configError').textContent = error.message;
    else toast(error.message);
  } finally {
    saving = false;
    modelSettings();
  }
};

const guide = $('guide');
function setShotSize(actual) {
  for (const id of ['zoomImg', 'zoomBody']) $(id).classList.toggle('actual', actual);
  $('zoomToggle').textContent = actual ? '适应窗口' : '原始大小';
  $('zoomBody').scrollTop = $('zoomBody').scrollLeft = 0;
}
function openShotZoom(src, title) {
  if (!src) return;
  const box = $('shotZoom');
  setShotSize(false);
  const img = $('zoomImg');
  img.src = src;
  img.alt = title || '教程配图';
  $('zoomTitle').textContent = title || '教程配图';
  $('zoomOpen').href = src;
  if (!box.matches(':popover-open')) box.showPopover();
}
function closeShotZoom() {
  const box = $('shotZoom');
  if (box.matches(':popover-open')) box.hidePopover();
  setShotSize(false);
}
function toggleShotZoom() {
  setShotSize(!$('zoomImg').classList.contains('actual'));
}
$('zoomClose').onclick = closeShotZoom;
$('zoomToggle').onclick = toggleShotZoom;
$('zoomImg').onclick = e => {
  e.stopPropagation();
  toggleShotZoom();
};
$('zoomBody').onclick = e => {
  if (e.target === $('zoomBody')) closeShotZoom();
};
for (const site of ['Danbooru', 'Yande.re', 'Konachan', 'Pixiv']) {
  const row = document.createElement('div');
  row.className = 'probe';
  const pixiv = site === 'Pixiv';
  row.innerHTML =
    '<label class="check"><input type="checkbox" name="sites" ' +
    (pixiv ? 'id="pixiv"' : '') +
    ' value="' +
    site +
    '">' +
    site +
    '</label>' +
    (pixiv
      ? '<input id="pixivCode" type="text" maxlength="4096" placeholder="粘贴 code 或回调地址" autocomplete="off" autocapitalize="off" spellcheck="false" aria-label="Pixiv 授权 code 或回调地址" hidden>' +
        '<button type="button" id="authorize" class="line">授权来源</button>' +
        '<button type="button" id="submitPixiv" hidden>提交授权</button>' +
        '<button type="button" id="cancelPixiv" hidden>取消授权</button>'
      : '') +
    '<button type="button" data-test="' +
    site +
    '" aria-label="测试 ' +
    site +
    ' 连接">测试连接</button><span role="status"></span>' +
    (pixiv ? '<small id="pixivStatus" role="status"></small>' : '');
  $('sites').append(row);
}
function clearTests() {
  networkVersion++;
  for (const b of form.querySelectorAll('[data-test]')) {
    b.disabled = false;
    b.parentElement.querySelector('[role=status]').textContent = '';
  }
}
form.elements.network.addEventListener('change', clearTests);
form.elements.proxy_url.oninput = clearTests;
for (const button of form.querySelectorAll('[data-test]')) {
  button.onclick = async () => {
    const ticket = networkVersion,
      field = form.elements;
    const output = button.parentElement.querySelector('[role=status]');
    const target = button.dataset.test,
      network = field.network.value;
    const proxy_url = network === 'proxy' ? field.proxy_url.value.trim() : '';
    button.disabled = true;
    output.textContent = '正在测试…';
    output.className = '';
    try {
      const result = await api('connection', { target, network, proxy_url }, true);
      if (ticket !== networkVersion) return;
      output.textContent = result.message;
      output.className = result.ok ? 'ok' : 'issue';
    } catch {
      if (ticket === networkVersion) {
        output.textContent = '本机服务未完成测试，请检查服务是否在运行。';
        output.className = 'issue';
      }
    } finally {
      if (ticket === networkVersion) button.disabled = false;
    }
  };
}
async function checkPixiv(enabling, updateGuide = true) {
  if (checkingPixiv) return;
  const ticket = settingsVersion,
    box = $('pixiv');
  if (enabling) box.checked = false;
  checkingPixiv = true;
  syncPixivControls();
  let result;
  try {
    result = await api('pixiv/status', null, true);
  } catch {
    result = { ready: false, message: '检查失败，请确认本机服务正在运行。' };
  }
  if (ticket !== settingsVersion || !prefs.open) return;
  checkingPixiv = false;
  syncPixivControls();
  setStatus('pixivStatus', result.message, result.ready ? 'ok' : '');
  setStatus('guideLocal', '本机配置：' + result.message, result.ready ? 'ok' : '');
  if (updateGuide && !authPending()) setStatus('guideStatus', result.message, result.ready ? 'ok' : '');
  if (enabling) {
    box.checked = result.ready;
    if (!result.ready) showGuide();
  }
}
async function authRequest(action, body, progress, label) {
  authBusy = true;
  syncPixivControls();
  authStatus(progress);
  try {
    return await api('pixiv/auth/' + action, body, true);
  } catch (error) {
    return { ok: false, status: 'error', message: authError(error, label) };
  } finally {
    authBusy = false;
  }
}
function syncCurrentSettings(ticket) {
  if (prefs.open) syncPixivControls();
  return prefs.open && ticket === settingsVersion;
}
async function startPixivAuth() {
  if (authBusy) return;
  const ticket = settingsVersion;
  let popup = null;
  try {
    popup = window.open('about:blank', '_blank');
  } catch {}
  $('startAuth').textContent = '正在准备授权页…';
  const result = await authRequest('start', { force: false }, '正在准备本轮授权页…', '授权请求');
  $('startAuth').textContent = '开始 Pixiv 授权';
  if (result.ok) {
    authSession = result;
    if (popup) {
      try {
        popup.opener = null;
        popup.location.href = result.login_url;
      } catch {
        popup = null;
      }
    }
  } else {
    if (popup)
      try {
        popup.close();
      } catch {}
    if (result.status !== 'busy') authSession = null;
  }
  if (!syncCurrentSettings(ticket)) return;
  if (!result.ok) {
    setStatus('guideStatus', result.message || '无法开始授权，请稍后重试。', 'issue');
    return checkPixiv(false, false);
  }
  authStatus(result.message || '等待本轮授权…');
  if (!popup)
    setStatus('guideStatus', '授权页已准备好，请点下方「重新打开授权页」，或复制链接到浏览器打开。', '');
}
async function submitPixivAuth() {
  if (authBusy) return;
  const input = $('pixivCode');
  if (!input.value.trim()) {
    authStatus('输入为空或格式不正确，尚未提交。请粘贴本轮授权 code 或完整回调地址。', 'issue');
    input.focus();
    return;
  }
  const ticket = settingsVersion;
  const result = await authRequest('complete', { code: input.value }, '正在验证并保存授权…', '授权验证');
  if (!['pending', 'exchanging', 'busy'].includes(result.status)) {
    authSession = null;
    input.value = '';
  }
  if (!syncCurrentSettings(ticket)) return;
  if (result.ok) {
    const local = result.local || { ready: false, message: '' };
    $('pixiv').checked = local.ready;
    const kind = local.ready ? 'ok' : 'issue';
    setStatus(
      'guideLocal',
      '本机配置：' + (local.message || (local.ready ? '已找到本机配置。' : '未找到可用配置。')),
      kind
    );
    authStatus(
      (result.message || '授权成功，本机配置已保存。') + (local.ready ? '' : local.message || ''),
      kind
    );
    return;
  }
  if (result.status === 'pending' || result.status === 'exchanging') {
    const invalid = result.category === 'input_error';
    authStatus(result.message, invalid ? 'issue' : '');
    if (invalid) input.focus();
    return;
  }
  setStatus('guideStatus', result.message || '授权未完成。', result.category === 'duplicate' ? '' : 'issue');
  await checkPixiv(false, false);
}
async function cancelPixivAuth() {
  if (authBusy) return;
  const ticket = settingsVersion;
  const result = await authRequest('cancel', {}, '正在取消授权…', '取消授权');
  const cancelled = result.status === 'cancelled';
  if (cancelled) {
    authSession = null;
    $('pixivCode').value = '';
  }
  if (!syncCurrentSettings(ticket)) return;
  const fallback = cancelled ? '已取消本次授权，本机配置未改变。' : '取消失败，请稍后重试。';
  setStatus('guideStatus', result.message || fallback, cancelled ? '' : 'issue');
  await checkPixiv(false, false);
}
$('pixiv').onchange = e => {
  if (e.target.checked) checkPixiv(true);
};
$('authorize').onclick = () => {
  showGuide();
  if (authPending()) authStatus(authSession.message || '等待本轮授权…');
  else checkPixiv(false);
};
$('recheck').onclick = () => checkPixiv(false);
$('startAuth').onclick = () => startPixivAuth();
$('submitPixiv').onclick = submitPixivAuth;
$('cancelPixiv').onclick = cancelPixivAuth;
$('cancelAuth').onclick = cancelPixivAuth;
$('pixivCode').onkeydown = e => {
  if (e.key === 'Enter') {
    e.preventDefault();
    submitPixivAuth();
  }
};
$('copyAuth').onclick = async () => {
  const link = $('authLink').value;
  if (!link) return;
  try {
    await navigator.clipboard.writeText(link);
    toast('本轮授权链接已复制');
  } catch {
    const box = document.createElement('textarea');
    box.value = link;
    box.style.position = 'fixed';
    box.style.opacity = '0';
    document.body.append(box);
    box.select();
    const ok = document.execCommand('copy');
    box.remove();
    toast(ok ? '本轮授权链接已复制' : '复制失败，请点击「重新打开授权页」');
  }
};
function appendInline(el, text) {
  const pattern = /(\*\*[^*]+\*\*|==[^=]+==)/g;
  let last = 0,
    match;
  while ((match = pattern.exec(text))) {
    if (match.index > last) el.append(document.createTextNode(text.slice(last, match.index)));
    const token = match[0];
    const strong = token.startsWith('**');
    const mark = document.createElement(strong ? 'strong' : 'span');
    if (!strong) mark.className = 'hot';
    mark.textContent = token.slice(2, -2);
    el.append(mark);
    last = match.index + token.length;
  }
  if (last < text.length) el.append(document.createTextNode(text.slice(last)));
}
async function showGuide() {
  if (!guide.matches(':popover-open')) {
    guide.style.left = guide.style.top = '';
    guide.showPopover();
    guide.querySelector('.guideBody').scrollTop = 0;
  }
  syncPixivControls();
  const content = $('tutorial');
  if (content.children.length) return;
  try {
    const response = await fetch('/pixiv.md');
    if (!response.ok) throw Error();
    const doc = (await response.text()).replaceAll('\r', '');
    const nodes = [];
    // A small Markdown subset: local image, headings, lists and paragraphs.
    for (const block of doc.trim().split(/\n\s*\n/)) {
      const trimmed = block.trim();
      if (!trimmed) continue;
      const image = trimmed.match(/^!\[(.*?)\]\((pixiv-auth-[123]\.png)\)$/);
      if (image) {
        const el = document.createElement('img');
        el.src = '/' + image[2];
        el.alt = image[1];
        el.tabIndex = 0;
        el.setAttribute('role', 'button');
        el.setAttribute('aria-label', '放大查看：' + image[1]);
        el.title = '点击放大查看';
        el.onclick = () => openShotZoom(el.src, el.alt);
        el.onkeydown = e => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            openShotZoom(el.src, el.alt);
          }
        };
        nodes.push(el);
        continue;
      }
      if (trimmed.startsWith('## ')) {
        const el = document.createElement('h3');
        el.textContent = trimmed.slice(3);
        nodes.push(el);
        continue;
      }
      const lines = trimmed
        .split('\n')
        .map(s => s.trim())
        .filter(Boolean);
      const ordered = /^\d+\. /.test(lines[0]);
      const prefix = ordered ? /^\d+\. / : /^[-*] /;
      if (lines.every(line => prefix.test(line))) {
        const list = document.createElement(ordered ? 'ol' : 'ul');
        if (ordered) list.start = parseInt(lines[0], 10);
        for (const line of lines) {
          const li = document.createElement('li');
          appendInline(li, line.replace(prefix, ''));
          list.append(li);
        }
        nodes.push(list);
        continue;
      }
      const el = document.createElement('p');
      appendInline(el, lines.join('\n'));
      nodes.push(el);
    }
    content.replaceChildren(...nodes);
    const headings = [...content.querySelectorAll('h3')];
    const firstSection = headings.findIndex(el => el.textContent.startsWith('1'));
    if (firstSection >= 0) {
      const nextHeading = headings[firstSection + 1] || null;
      content.insertBefore($('authPanel'), nextHeading);
      content.insertBefore($('startAuth'), $('authPanel'));
    }
  } catch {
    content.textContent = '教程加载失败，请重新打开或查看项目中的 web/pixiv.md。';
  }
}
$('guideBar').onpointerdown = e => {
  if (e.target.closest('button') || e.button !== 0) return;
  const bar = e.currentTarget,
    rect = guide.getBoundingClientRect();
  const x = e.clientX - rect.left,
    y = e.clientY - rect.top;
  bar.setPointerCapture(e.pointerId);
  bar.onpointermove = move => {
    guide.style.left = Math.max(0, Math.min(innerWidth - rect.width, move.clientX - x)) + 'px';
    guide.style.top = Math.max(0, Math.min(innerHeight - rect.height, move.clientY - y)) + 'px';
  };
  bar.onlostpointercapture = () => {
    bar.onpointermove = null;
  };
};
window.addEventListener('resize', () => {
  guide.style.left = guide.style.top = '';
});
