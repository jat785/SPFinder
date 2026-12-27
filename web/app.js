const $ = id => document.getElementById(id);
const viewer = $('viewer'),
  prefs = $('prefs'),
  form = $('options'),
  batch = $('batch'),
  pageSize = 300;
const themeOptions = $('theme');
themeOptions.querySelector('input[value="' + theme + '"]').checked = true;
themeOptions.onchange = e => {
  theme = e.target.value;
  applyTheme();
  try {
    localStorage.setItem('spfinder.theme', theme);
  } catch {}
};
let state,
  rows = [],
  tab = 'pending',
  index = 0,
  offset = 0,
  busy = false,
  loading = false,
  selected = new Set(),
  toastTimer;
const labels = {
  pending: '待筛选',
  exporting: '后台导出中',
  kept: '已保留',
  rejected: '不喜欢',
  feedback: '纯养料',
  deleted: '已删除',
  skipped: '已删除',
};
const esc = s =>
  String(s)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
function setText(id, value) {
  const element = $(id);
  if (element.textContent !== value) element.textContent = value;
}
let requests = 0,
  loadTimer,
  largeLoading = false,
  revision = 0,
  pollTimer;
function syncLoader() {
  const count = state?.counts.exporting || 0,
    box = $('loader');
  if (!requests && !largeLoading && !count && (!state?.busy || state.download.active)) {
    clearTimeout(loadTimer);
    loadTimer = null;
    if (!box.hidden) box.hidden = true;
    return;
  }
  setText(
    'loadText',
    '正在加载' + (count ? ' · 后台导出剩余 ' + count + ' 张' : state?.busy ? ' · 生成推荐中' : '…')
  );
  if (!loadTimer && box.hidden)
    loadTimer = setTimeout(() => {
      box.hidden = false;
    }, 500);
}
const loaderObserver = new MutationObserver(() => {
  const parent = document.querySelector('dialog[open]') || document.body;
  if ($('loader').parentNode !== parent) parent.append($('loader'));
});
for (const dialog of [viewer, prefs]) loaderObserver.observe(dialog, { attributeFilter: ['open'] });
function finishLarge() {
  largeLoading = false;
  syncLoader();
}
$('large').onload = $('large').onerror = finishLarge;
viewer.onclose = finishLarge;
async function api(url, body, silent = false, keepalive = false) {
  if (!silent) {
    requests++;
    syncLoader();
  }
  try {
    const r = await fetch(
      '/api/' + url,
      body
        ? {
            method: 'POST',
            keepalive,
            headers: { 'Content-Type': 'application/json', 'X-SPFinder': '1' },
            body: JSON.stringify(body),
          }
        : {}
    );
    let data = null;
    try {
      data = await r.json();
    } catch {}
    if (!r.ok) {
      let message =
        r.status === 404
          ? '接口不存在（HTTP 404）'
          : data && typeof data.detail === 'string'
            ? data.detail
            : 'HTTP ' + r.status;
      if (Array.isArray(data?.detail)) message = '请求参数不正确（HTTP ' + r.status + '）';
      const error = Error(message);
      error.status = r.status;
      throw error;
    }
    if (data === null) throw Error('本机服务返回了无法解析的响应（HTTP ' + r.status + '）');
    return data;
  } finally {
    if (!silent) {
      requests--;
      syncLoader();
    }
  }
}
function toast(text, undo) {
  clearTimeout(toastTimer);
  $('toast').hidden = false;
  $('toast').textContent = text;
  if (undo) {
    const b = document.createElement('button');
    b.textContent = '撤销';
    b.onclick = () => act('undo', undo);
    $('toast').append(b);
  }
  toastTimer = setTimeout(() => ($('toast').hidden = true), 6000);
}
window.onunhandledrejection = e => toast(e.reason.message);
function modelStatus() {
  const d = state.download;
  if (d.active) return '正在下载模型 · ' + Math.floor((100 * d.received) / d.total) + '%';
  if (state.model) return '已校验，可使用';
  return d.error ? '下载失败' : '尚未安装';
}
function modelSettings() {
  const d = state.download;
  setText(
    'mode',
    { personal: '个人版 · PixAI', user: '用户模式', portable: '便携模式', isolated: '隔离模式' }[
      state.storage.mode
    ]
  );
  setText('paths', '设置：' + state.storage.config + '\n学习数据：' + state.storage.database);
  setText('modelStatus', modelStatus());
  $('modelProgress').hidden = !d.active;
  $('modelProgress').max = d.total;
  $('modelProgress').value = d.received;
  setText(
    'modelHelp',
    d.active
      ? '可以关闭设置，下载会在后台继续。'
      : state.model
        ? '已安装在 ' + state.config.model_dir + '。保存后切换到新目录。'
        : d.error ||
          '约 355 MiB。选好目录和联网方式，点击「保存并下载模型」。已有 vision.onnx 可直接选择其所在目录并保存，校验通过后无需下载。'
  );
  $('modelHelp').classList.toggle('issue', !!d.error && !state.model);
  $('download').hidden = state.model || !!state.personal;
  if (state.personal) {
    setText('modelName', 'PixAI Tagger v1.0 · 本地视觉模型');
    setText('modelHelp', '仅用 PixAI 和评分即可学习并推荐。下方可选装图文模型，进一步分析备注。');
    noteModelSettings();
    setText('storageHelp', '模型与学习库独立保存在新版目录，原 SigLIP 2 库保持不变。');
    form.elements.model_dir.readOnly = true;
    form.elements.cache_dir.readOnly = true;
    document.querySelector('[data-test=model]').closest('.probe').hidden = true;
    setText('deviceHint', '使用本机 GPU 提取 PixAI 特征。显存紧张时自动切换到 CPU。');
  }
  setText('download', d.active ? '正在下载…' : d.error ? '保存并重试下载' : '保存并下载模型');
  for (const el of form.querySelectorAll('[type=submit]'))
    el.disabled = state.busy || saving || checkingPixiv || authBusy;
  $('cancel').disabled = $('closePrefs').disabled = saving;
}
function info() {
  syncLoader();
  setText(
    'summary',
    '待筛 ' +
      (state.counts.pending || 0) +
      '　已保留 ' +
      (state.counts.kept || 0) +
      '　今日已推 ' +
      (state.days.find(d => d.day === state.today)?.total || 0) +
      ' / ' +
      state.config.count
  );
  setText('today', state.today.replaceAll('-', ' / '));
  const failed = !state.busy && state.failed_sites?.length;
  const prefix = state.busy ? '运行中　' : failed ? '上次任务 · ' : '';
  if (state.personal) personalize(state);
  else {
    setText(
      'progress',
      !state.model || state.download.active
        ? 'SigLIP 2 · ' + (state.download.error || modelStatus())
        : prefix + state.progress + (state.errors ? '　·　' + state.errors + ' 张导出失败' : '')
    );
    setText(
      'notes',
      [
        'SigLIP 2 · ' + (state.model ? '模型已安装' : '缺少模型') + '　/　已提取 ' + state.encoded + ' 张',
        ...state.notes,
        state.config.daily ? '每日 ' + state.config.at + ' 自动运行' : '定时任务未开启',
      ].join('\n')
    );
  }
  if (failed && !$('task').classList.contains('issue')) $('task').open = true;
  $('task').classList.toggle('issue', Boolean(failed));
  if ($('run').disabled !== state.busy) $('run').disabled = state.busy;
  setText(
    'run',
    state.download.active
      ? '下载中…'
      : state.busy
        ? '任务运行中'
        : state.model
          ? '✦　生成推荐'
          : '配置视觉模型'
  );
  if (prefs.open) modelSettings();
}
async function drawProfile(result, ticket) {
  const c = state.counts,
    neg = c.rejected || 0,
    { kept, reviewed } = result;
  const rate = reviewed
    ? (kept / reviewed).toLocaleString('zh-CN', { style: 'percent', maximumFractionDigits: 1 })
    : '—';
  const stats = {
    纯养料: c.feedback || 0,
    初始收藏: c.seed || 0,
    特征向量: state.encoded,
    明确保留: kept,
    不喜欢: neg,
    保留率: rate,
  };
  $('stats').innerHTML = Object.entries(stats)
    .map(
      ([k, v]) =>
        '<div class="stat">' +
        k +
        '<b>' +
        v +
        '</b>' +
        (k === '保留率' ? '<small>已保留 ' + kept + ' / 已筛选 ' + reviewed + ' 张</small>' : '') +
        '</div>'
    )
    .join('');
  $('insightText').innerHTML = result.insights.map(line => '<p>' + esc(line) + '</p>').join('');
  $('evidence').textContent = result.evidence;
  if (!state.personal)
    $('rankingMode').textContent =
      neg && (c.seed || kept)
        ? '下次生成将结合个人评分模型与视觉近邻。'
        : c.seed || kept
          ? '目前按视觉相似度匹配。积累明确的负面样本后，会加入个人评分模型。'
          : neg
            ? '目前会降低与「不喜欢」相似的作品的排名。'
            : c.feedback
              ? '下一轮推荐将参考纯养料的评分。'
              : '可从已有收藏开始，或在每日发现中选择喜欢的作品。';
  $('keptTags').textContent = result.tags.join('　') || '等待带标签的保留样本';
  $('siteStats').innerHTML =
    result.sites.map(r => '<li>' + esc(r.site) + '　保留 ' + r.kept + ' / ' + r.n + ' 张</li>').join('') ||
    '<li>暂无已筛选的作品</li>';
  if (state.personal) await drawMemory(ticket);
}

async function render(current) {
  const ticket = ++revision;
  const analysis = tab === 'profile',
    history = tab === 'all';
  const date = $('date'),
    day = date.value,
    status = history ? $('filter').value : 'pending';
  const next = current || (await api('state'));
  if (ticket !== revision) return;
  state = next;
  info();
  if (!current) schedulePoll();
  $('training').hidden = tab !== 'training';
  if (tab === 'training' && state.personal) {
    setText('heading', '个人训练集');
    for (const id of ['profile', 'filters', 'gallery', 'empty', 'batch']) $(id).hidden = true;
    document.querySelector('footer').hidden = true;
    await drawTraining(ticket);
    return;
  }
  // Keep the current layout intact until the new view is ready to paint.
  const result = await api(analysis ? 'profile' : 'items?' + new URLSearchParams({ day, status, offset }));
  if (ticket !== revision) return;
  setText('heading', analysis ? '偏好分析' : history ? '筛选记录' : '每日发现');
  $('gallery').inert = false;
  $('filters').hidden = analysis;
  $('profile').hidden = !analysis;
  $('gallery').hidden = analysis;
  $('filter').hidden = !history;
  $('selectAll').hidden = history;
  const footer = document.querySelector('footer');
  if (analysis) {
    $('empty').hidden = footer.hidden = true;
    await drawProfile(result, ticket);
    updateBatch();
    return;
  }
  const days = state.days.map(d => d.day);
  if (days.length !== date.length - 1 || days.some((d, i) => date.options[i + 1].value !== d)) {
    date.replaceChildren(new Option('全部日期', ''), ...days.map(d => new Option(d, d)));
    date.value = day;
  }
  const focused = viewer.open ? rows[index]?.id : null;
  rows = result;
  if (
    draft &&
    !rows.some(
      r =>
        r.id === draft.id &&
        r.status === draft.status &&
        r.stars === draft.previous &&
        r.modified === draft.modified
    )
  ) {
    draft = null;
  }
  reconcileCards(history);
  if (focused != null) {
    const pos = rows.findIndex(r => r.id === focused);
    openImage(pos < 0 ? index : pos);
  }
  $('empty').hidden = rows.length > 0;
  if (!rows.length) {
    $('begin').hidden = history;
    $('begin').textContent = state.model
      ? '配置收藏与来源'
      : state.download.active
        ? '查看下载进度'
        : '设置模型与存储';
    $('emptyTitle').textContent = history
      ? '没有符合条件的记录'
      : !state.model
        ? '先准备视觉模型'
        : state.busy
          ? '正在准备你的推荐'
          : state.configured
            ? '当前没有待筛图片'
            : '从你喜欢的画面开始';
    $('hint').textContent = history
      ? '可以切换日期或筛选条件。'
      : !state.model
        ? state.download.active
          ? '模型下载完成后即可生成推荐。'
          : '选择模型和缓存目录，再下载 SigLIP 2（约 355 MiB），也可以使用本地模型。'
        : state.configured
          ? '查看任务详情，或选择其他日期。'
          : '添加已有收藏，选择图站或本地候选。每天发现 50 张新作品，由你决定去留。';
  }
  if (state.personal && !state.model && !history)
    setText('hint', '请检查 .local-v2 下的 PixAI 模型和本地运行环境。');
  footer.hidden = offset === 0 && rows.length < pageSize;
  $('prev').disabled = !offset;
  $('next').disabled = rows.length < pageSize;
  $('page').textContent = '第 ' + (offset / pageSize + 1) + ' 页';
  updateBatch();
}
$('nav').addEventListener('click', e => {
  const d = e.target.dataset;
  if (d.tab) {
    $('toast').hidden = true;
    tab = d.tab;
    document.querySelectorAll('nav button').forEach(b => b.classList.toggle('active', b === e.target));
    // Old cards must not take clicks under the incoming tab's review rules.
    $('gallery').inert = true;
    batch.hidden = true;
    $('date').value = '';
    $('filter').value = 'all';
    reset();
  }
});
async function run() {
  if (!state?.configured || !state.model) {
    settings();
    return;
  }
  $('run').disabled = true;
  try {
    await api('run', {});
  } finally {
    await render();
  }
}
$('run').onclick = run;
function schedulePoll() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(poll, state?.counts.exporting ? 250 : state?.download.active || state?.note_download?.active ? 600 : 2500);
}
async function poll() {
  if (loading || busy || saving || !state) {
    schedulePoll();
    return;
  }
  loading = true;
  const ticket = revision;
  try {
    const next = await api('state', null, true);
    if (ticket !== revision || busy || saving) return;
    if (state.download.active && !next.download.active && !prefs.open)
      toast(next.model ? '视觉模型已就绪，可生成推荐' : next.download.error);
    if (state.note_download?.active && !next.note_download.active && !prefs.open)
      toast(next.note_download.error || '备注模型已下载，请在设置中选择并保存');
    const learningChanged =
      next.personal &&
      ['training', 'profile'].includes(tab) &&
      Object.keys(next.personal).some(k => next.personal[k] !== state.personal?.[k]);
    const changed =
      learningChanged ||
      state.config.note_model !== next.config.note_model ||
      state.model !== next.model ||
      state.download.active !== next.download.active ||
      state.counts.exporting !== next.counts.exporting ||
      state.errors !== next.errors ||
      state.counts.kept !== next.counts.kept;
    if (next.errors > state.errors)
      toast('有 ' + (next.errors - state.errors) + ' 张导出失败，已返回待筛，可重试');
    if (changed || (!next.busy && (state.busy || state.progress !== next.progress))) await render(next);
    else {
      state = next;
      info();
    }
  } catch (error) {
    toast(error.message);
  } finally {
    loading = false;
    schedulePoll();
  }
}
// All deferred scripts register their handlers before the first fetch.
document.addEventListener('DOMContentLoaded', () => render());
