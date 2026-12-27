// Manual sample gallery and multi-image editor.
let trainRows = [],
  trainIndex = 0,
  trainSaving = false,
  trainLimit = 48;
const trainCache = new Map();
async function drawTraining(ticket) {
  const results = [];
  for (let start = 0; start < trainLimit; start += 48) {
    const data = await api('training?offset=' + start, null, true);
    if (ticket !== revision) return;
    results.push(...data);
    if (data.length < 48) break;
  }
  trainCache.clear();
  for (const row of results) trainCache.set(row.id, row);
  $('moreTraining').hidden = results.length >= state.personal.manual;
  const grid = $('trainGrid');
  // Keep existing no-store images mounted as learning results arrive.
  const cards = new Map();
  for (const card of grid.querySelectorAll('[data-sample]')) {
    const id = Number(card.dataset.sample);
    if (trainCache.has(id)) cards.set(id, card);
    else card.remove();
  }
  grid.querySelector('.trainBlank')?.remove();
  for (const [i, row] of results.entries()) {
    const card = cards.get(row.id) || createTrainingCard(row);
    const detail = card.querySelector('.sampleDetail');
    const label = row.error || row.ai_error || (!row.encoded ? '提取中' : notePhase(row.state) || '已提取');
    detail.querySelector('small').textContent = label;
    detail.querySelector('.sampleRating').textContent = '★'.repeat(row.stars);
    detail.querySelector('p').textContent = row.note || '点击修改星级与备注';
    if (grid.children[i] !== card) grid.insertBefore(card, grid.children[i] || null);
  }
  if (!results.length) {
    grid.innerHTML =
      '<div class="trainBlank"><div aria-hidden="true">＋</div><h3>添加一张你喜欢的图片</h3><p>支持一次选多张。逐张评分，告诉 AI 哪些细节值得再推荐。</p><button class="primary" id="firstTraining">选择本地图片</button></div>';
    $('firstTraining').onclick = () => $('trainInput').click();
  }
}
function createTrainingCard(row) {
  const card = document.createElement('button');
  card.className = 'sample';
  card.dataset.sample = row.id;
  card.innerHTML =
    '<img loading="lazy"><div class="sampleDetail"><div><span class="sampleRating"></span><small></small></div><strong></strong><p></p></div>';
  const img = card.querySelector('img');
  img.src = '/api/training/' + row.id + '/image';
  img.alt = row.name;
  card.querySelector('strong').textContent = row.name;
  return card;
}

function trainShow(i) {
  trainIndex = i;
  const r = trainRows[i],
    edit = !!r.id;
  setText('trainTitle', edit ? '编辑训练图片' : '添加训练图片');
  $('trainImage').src = edit ? '/api/training/' + r.id + '/image' : r.url;
  setText('trainPosition', edit ? '手动样本' : '第 ' + (i + 1) + ' / ' + trainRows.length + ' 张');
  if (edit) setText('trainCount', r.error || notePhase(r.state) || '');
  setText('trainName', r.name);
  $('trainNote').value = r.note || '';
  $('trainArrows').hidden = edit || trainRows.length === 1;
  $('trainBack').disabled = i === 0;
  $('trainNext').disabled = i === trainRows.length - 1;
  $('skipTraining').hidden = edit || trainRows.length === 1;
  $('removeTraining').hidden = !edit;
  setText('removeTraining', '移出训练集');
  setText(
    'submitTraining',
    edit ? '保存修改' : '确认添加' + (trainRows.length > 1 ? ' ' + trainRows.length + ' 张' : '')
  );
  setText('trainMessage', '');
  trainRate(r.stars);
  if (!$('trainer').open) $('trainer').showModal();
}
function trainRate(n) {
  const r = trainRows[trainIndex];
  r.stars = n;
  $('trainStars').innerHTML = [1, 2, 3, 4, 5]
    .map(
      x =>
        '<button aria-label="训练评分 ' +
        x +
        ' 星" aria-pressed="' +
        (x === n) +
        '" data-score="' +
        x +
        '" class="' +
        (x <= n ? 'on' : '') +
        '">★</button>'
    )
    .join('');
  if (!r.id) setText('trainCount', trainRows.filter(t => t.stars).length + ' 张已评分');
  if (n) setText('trainMessage', '');
}
function trainBusy(value) {
  trainSaving = value;
  $('trainer')
    .querySelectorAll('button:not(#trainBack):not(#trainNext),textarea')
    .forEach(el => (el.disabled = value));
  $('trainBack').disabled = value || trainIndex === 0;
  $('trainNext').disabled = value || trainIndex === trainRows.length - 1;
}
async function uploadSample(r) {
  const formData = new FormData();
  formData.append('file', r.file);
  formData.append('stars', r.stars);
  formData.append('note', r.note);
  const response = await fetch('/api/training', {
    method: 'POST',
    headers: { 'X-SPFinder': '1' },
    body: formData,
  });
  const data = await response.json();
  if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '添加失败');
  return data;
}

async function trainSave(remove = false) {
  if (trainSaving) return;
  const missing = trainRows.findIndex(t => !t.stars);
  if (missing >= 0 && !remove) {
    trainShow(missing);
    setText('trainMessage', '请给这张图片打星');
    return;
  }
  const item = trainRows[0];
  trainBusy(true);
  let updated = 0,
    saved = 0;
  try {
    if (item.id) {
      const body = { previous: item.changed };
      if (!remove) Object.assign(body, { stars: item.stars, note: item.note || '' });
      await api('training/' + item.id + '/' + (remove ? 'remove' : 'edit'), body, true);
    } else {
      for (const r of trainRows) {
        setText('trainMessage', '正在添加 ' + (saved + 1) + ' / ' + trainRows.length);
        const data = await uploadSample(r);
        if (data.updated) updated++;
        saved++;
      }
    }
  } catch (e) {
    if (saved) {
      trainRows.splice(0, saved).forEach(r => URL.revokeObjectURL(r.url));
      await render();
    }
    trainShow(0);
    setText('trainMessage', (saved ? '已保存 ' + saved + ' 张。' : '') + e.message);
    return;
  } finally {
    trainBusy(false);
  }
  $('trainer').close();
  if (tab !== 'training') $('trainingTab').click();
  else await render();
  toast(
    item.id
      ? remove
        ? '已移出训练集，原图保持不变'
        : '训练记录已更新'
      : '已添加 ' +
          (saved - updated) +
          ' 张' +
          (updated ? '，更新 ' + updated + ' 张' : '') +
          '，正在后台学习'
  );
}

document.addEventListener('DOMContentLoaded', () => {
  $('addTraining').onclick = () => $('trainInput').click();
  $('trainInput').onchange = e => {
    const files = [...e.target.files];
    e.target.value = '';
    if (!files.length) return;
    trainRows = files.map(file => ({
      file,
      name: file.name,
      note: '',
      stars: 0,
      url: URL.createObjectURL(file),
    }));
    trainShow(0);
  };
  $('trainGrid').onclick = e => {
    const el = e.target.closest('[data-sample]');
    if (!el) return;
    trainRows = [{ ...trainCache.get(+el.dataset.sample) }];
    trainShow(0);
  };
  $('trainer').oncancel = e => {
    if (trainSaving) e.preventDefault();
  };
  $('trainer').onclose = () => {
    for (const r of trainRows) if (r.url) URL.revokeObjectURL(r.url);
    $('trainImage').removeAttribute('src');
    trainRows = [];
  };
  $('closeTrainer').onclick = () => $('trainer').close();
  $('trainNote').oninput = e => {
    trainRows[trainIndex].note = e.target.value;
  };
  $('trainStars').onclick = e => {
    if (e.target.dataset.score) trainRate(+e.target.dataset.score);
  };
  $('trainBack').onclick = () => trainShow(trainIndex - 1);
  $('trainNext').onclick = () => trainShow(trainIndex + 1);
  $('submitTraining').onclick = () => trainSave();
  $('skipTraining').onclick = () => {
    URL.revokeObjectURL(trainRows[trainIndex].url);
    trainRows.splice(trainIndex, 1);
    trainShow(Math.min(trainIndex, trainRows.length - 1));
  };
  $('removeTraining').onclick = e => {
    if (e.target.textContent === '确认移出') trainSave(true);
    else {
      setText('removeTraining', '确认移出');
      setText('trainMessage', '仅移除本条学习记录，保留原文件。');
    }
  };
  $('moreTraining').onclick = () => {
    trainLimit += 48;
    render();
  };
  $('retryLearning').onclick = async () => {
    await api('learning/retry', {});
    await render();
    toast('已请求重新学习');
  };
});
