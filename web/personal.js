// Per-picture drafts remain independent of the current selection and rating.
const noteDrafts = new Map();
let shownNote = null;
const noteModels = {
  off: '仅保存备注',
  instruct: 'Qwen3-VL-2B Instruct',
  thinking: 'Qwen3-VL-2B Thinking',
  qwen4: '千问四 high',
};
function analysisStatus(p) {
  const model = state.config.note_model;
  const label = noteModels[model] + (model === 'qwen4' ? ' · ' + p.qwen : '');
  return label + (model === 'off' ? '　暂存 ' : '　待分析 ') + p.queued + ' 条';
}
function notePhase(key) {
  return key === 'queued' && state.config.note_model === 'off' ? '已保存' : phase[key];
}
const phase = { draft: '草稿', queued: '等待分析', done: '已分析', error: '分析失败', missing: '缺少图片' };
function saveDraft(id) {
  const d = noteDrafts.get(id);
  if (!d) return;
  clearTimeout(d.timer);
  d.timer = null;
  const value = d.text;
  d.pending = (d.pending || Promise.resolve())
    .then(() => api('items/' + id + '/draft', { note: value }, true, true))
    .then(() => {
      if (noteDrafts.get(id) !== d || d.text !== value) return;
      d.saved = true;
      if (shownNote === id) setText('noteStatus', value.trim() ? '草稿已存' : '选填');
    })
    .catch(() => {
      if (shownNote === id && noteDrafts.get(id) === d) setText('noteStatus', '暂未保存');
    });
  return d.pending;
}
function showNote(r) {
  const field = $('preferenceNote'),
    write = r.status === 'pending';
  const visible = !!state.personal && (write || !!r.note);
  $('notePanel').hidden = !visible;
  viewer.classList.toggle('hasNote', visible);
  if (!visible) {
    shownNote = null;
    field.value = '';
    return;
  }
  const d = noteDrafts.get(r.id);
  if (shownNote !== r.id || !write) {
    shownNote = r.id;
    field.value = write && d ? d.text : r.note || '';
    setText(
      'noteStatus',
      write ? (d && !d.saved ? '保存中' : field.value ? '草稿已存' : '选填') : notePhase(r.analysis) || ''
    );
  }
  field.readOnly = !write;
  setText(
    'noteGuide',
    state.config.note_model === 'off'
      ? '仅保存备注。可在设置中启用图文分析。删除会清空备注。'
      : write
        ? '切图保留草稿。保留、纯养料、不喜欢会在本机结合图片学习。删除会清空备注，不送分析。'
        : '这里只展示已保存的原话。可在偏好分析查看 AI 的理解。'
  );
  $('viewPrev').disabled = $('viewNext').disabled = rows.length < 2;
}
function forgetDrafts(ids) {
  for (const id of ids) {
    const d = noteDrafts.get(id);
    if (d) clearTimeout(d.timer);
    noteDrafts.delete(id);
    if (shownNote === id) shownNote = null;
  }
}
async function pendingNotes(ids, action) {
  if (!state.personal || action === 'rate' || action === 'undo') return;
  const out = {},
    pending = [];
  for (const id of ids) {
    const d = noteDrafts.get(id);
    if (!d) continue;
    clearTimeout(d.timer);
    d.timer = null;
    if (d.pending) pending.push(d.pending);
    if (action !== 'deleted') out[id] = d.text;
  }
  await Promise.all(pending);
  if (action !== 'deleted') return out;
}

function personalize(s) {
  const p = s.personal;
  if (!p) return;
  $('trainingTab').hidden = $('addTraining').hidden = $('learningPrivacy').hidden = false;
  setText(
    'feedbackRule',
    '不喜欢提供负面样本。纯养料和手动添加按星级学习，1–2 星减少推荐，3 星中性，4–5 星增加推荐。开启图文分析后可学习备注里的局部喜恶。'
  );
  setText(
    'progress',
    s.model ? s.progress + (s.errors ? ' · ' + s.errors + ' 张导出失败' : '') : 'PixAI 运行环境不可用'
  );
  setText(
    'notes',
    [
      'PixAI Tagger v1.0 · 已分析 ' + s.encoded + ' 张',
      '个人模型 · ' + p.count + ' 张样本　' + p.activity,
      analysisStatus(p),
      ...s.notes,
      s.config.daily ? '每日 ' + s.config.at + ' 自动运行' : '定时任务未开启',
    ].join('\n')
  );
  setText(
    'trainSummary',
    p.manual +
      ' 张手动样本 · ' +
      p.encoding +
      ' 张待提取 · ' +
      p.queued +
      (s.config.note_model === 'off' ? ' 条备注暂存。' : ' 条待分析。') + '手动添加不计入每日保留率。'
  );
  $('retryLearning').hidden = !p.failed && (!p.queued || s.config.note_model === 'off');
}
let currentNotes = [],
  correcting = null;
async function drawMemory(ticket) {
  const notes = await api('learning/notes', null, true);
  if (ticket !== revision) return;
  const p = state.personal;
  $('personalStats').hidden = $('memory').hidden = false;
  setText('fitSummary', '已学习 ' + p.count + ' 张　·　PixAI 视觉向量与个人评分');
  setText(
    'fitDetail',
    '正向 ' +
      p.positive +
      '　中性 ' +
      p.neutral +
      '　负向 ' +
      p.negative +
      '　·　手动添加 ' +
      p.manual +
      ' 张'
  );
  [...document.querySelectorAll('.modelMeter i')].forEach(
    (el, i) => (el.style.width = ([p.positive, p.neutral, p.negative][i] * 100) / Math.max(1, p.count) + '%')
  );
  setText(
    'fitCaption',
    (p.updated ? '上次训练 ' + new Date(p.updated * 1000).toLocaleString('zh-CN') + '　·　' : '') +
      p.activity +
      (p.missing ? '　·　' + p.missing + ' 条旧记录缺少图片，保留记录但未训练' : '')
  );
  setText(
    'rankingMode',
    state.config.note_model === 'off'
      ? '按图片、评分和已有偏好标签推荐。新备注仅保存，可在设置中开启图文分析和候选复核。'
      : '结合个人评分、明确表达的局部偏好和候选复核生成推荐。手动图片按星级学习，同一图片只计一次。'
  );
  setText(
    'queueState',
    analysisStatus(p) +
      '　已分析 ' +
      p.analyzed +
      ' 条' +
      (p.failed ? '　异常 ' + p.failed + ' 条，可在训练集重试' : '')
  );
  currentNotes = notes;
  $('memoryRows').innerHTML =
    notes.map(noteMarkup).join('') ||
    '<p>在图片预览中写下喜欢或反感的细节。开启图文分析后，AI 的理解会显示在这里。</p>';
}
function noteMarkup(note, i) {
  const manual = note.item < 0;
  const edit = manual ? '' : '<button class="fixNote" data-fix="' + i + '">修改备注</button>';
  const source = manual ? '手动添加' : labels[note.status];
  const rating = note.stars ? ' · ' + note.stars + ' 星' : '';
  const title = esc(note.title) + (manual ? '' : ' #' + note.item);
  const status = esc(note.error || notePhase(note.state));
  return (
    '<div class="memoryRow">' +
    edit +
    '<small>' +
    title +
    ' · ' +
    source +
    rating +
    '　' +
    status +
    '</small>' +
    '<p>' +
    esc(note.note) +
    '</p>' +
    describe(note.answer) +
    '</div>'
  );
}
function describe(a) {
  if (!a) return '';
  return (
    (a.like ? '<div class="plusCue">喜欢 · ' + esc(a.like) + '</div>' : '') +
    (a.avoid ? '<div class="minusCue">反感 · ' + esc(a.avoid) + '</div>' : '') +
    (!a.like && !a.avoid ? '<small>没有提取到明确评价</small>' : '')
  );
}

document.addEventListener('DOMContentLoaded', () => {
  $('memoryRows').onclick = e => {
    const n = currentNotes[e.target.dataset.fix];
    if (!n) return;
    correcting = n;
    setText('correctLabel', n.title + ' #' + n.item + ' · ' + labels[n.status]);
    setText('correctionMessage', '');
    $('correctText').value = n.note;
    $('correctNote').showModal();
    $('correctText').focus();
  };
  $('cancelCorrection').onclick = () => $('correctNote').close();
  $('correctNote').oncancel = e => {
    if ($('saveCorrection').disabled) e.preventDefault();
  };
  $('saveCorrection').onclick = async () => {
    const n = correcting;
    $('saveCorrection').disabled = $('cancelCorrection').disabled = $('correctText').disabled = true;
    try {
      await api('items/' + n.item + '/note', { version: n.version, note: $('correctText').value }, true);
      $('correctNote').close();
      await render();
    } catch (e) {
      setText('correctionMessage', e.message);
    } finally {
      $('saveCorrection').disabled = $('cancelCorrection').disabled = $('correctText').disabled = false;
    }
  };
  $('preferenceNote').oninput = e => {
    const r = rows[index];
    if (!r || r.status !== 'pending' || r.id !== shownNote) return;
    const d = noteDrafts.get(r.id) || {};
    noteDrafts.set(r.id, d);
    d.text = r.note = e.target.value;
    d.saved = false;
    clearTimeout(d.timer);
    d.timer = setTimeout(() => saveDraft(r.id), 300);
    setText('noteStatus', '保存中');
  };
  viewer.addEventListener('cancel', e => {
    if (e.isComposing) e.preventDefault();
  });
  function flushDrafts() {
    for (const [id, d] of noteDrafts) if (d.timer) saveDraft(id);
  }
  viewer.addEventListener('close', () => {
    flushDrafts();
    shownNote = null;
  });
  window.addEventListener('pagehide', flushDrafts);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) flushDrafts();
  });
  $('viewPrev').onclick = () => openImage(index - 1);
  $('viewNext').onclick = () => openImage(index + 1);
});
