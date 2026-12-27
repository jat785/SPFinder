// Discoveries, review history, preview controls and keyboard shortcuts.
// Keep image nodes mounted across reviews: previews are deliberately no-store.
function reconcileCards(history) {
  const gallery = $('gallery');
  const cards = new Map(Array.from(gallery.children, el => [+el.dataset.id, el]));
  const wanted = new Set(rows.map(r => r.id));
  for (const [id, el] of cards) if (!wanted.has(id)) el.remove();
  rows.forEach((r, i) => {
    let card = cards.get(r.id);
    if (!card || card.dataset.history !== String(history) || card.dataset.available !== String(r.available)) {
      if (card) card.remove();
      card = document.createElement('article');
      Object.assign(card.dataset, { id: r.id, history, available: r.available });
      card.innerHTML =
        (!history ? '<input type="checkbox" aria-label="选择图片" data-select="' + r.id + '">' : '') +
        (r.available
          ? '<img loading="lazy" alt="作品预览" src="/api/image/' + r.id + '">'
          : '<div class="missing">#' + r.id + ' · 预览已清理</div>') +
        '<div class="details"></div>';
    }
    if (r.available) card.querySelector('img').dataset.view = i;
    if (!history) card.querySelector('input').checked = selected.has(r.id);
    const key = JSON.stringify([
      r.status,
      r.stars,
      r.error,
      r.reason,
      r.day,
      draft?.id === r.id ? draft.stars : null,
    ]);
    if (card.dataset.key !== key) {
      card.dataset.key = key;
      card.querySelector('.details').innerHTML =
        '<div class="caption"><span>' +
        esc(r.site) +
        ' · ' +
        r.day.slice(5) +
        '</span><span>' +
        esc(history ? labels[r.status] : r.reason || '') +
        '</span></div>' +
        buttons(r) +
        (r.error ? '<div class="error">' + esc(r.error) + '</div>' : '');
    }
    if (gallery.children[i] !== card) gallery.insertBefore(card, gallery.children[i] || null);
  });
}
function editable(r) {
  return tab === 'pending' && r.status === 'pending';
}
let draft = null;
async function editRating(id, command) {
  if (busy || tab !== 'all') return;
  const r = rows.find(item => item.id === id);
  if (!r || !['kept', 'rejected', 'feedback'].includes(r.status)) return;
  if (command === 'edit') {
    if (draft && draft.id !== id) {
      toast('请先保存或取消正在修改的评分');
      return;
    }
    draft = { id, status: r.status, modified: r.modified, previous: r.stars, stars: r.stars };
  } else if (draft?.id !== id) return;
  else if (command === 'cancel') draft = null;
  else if (command === 'save') {
    if (!draft.stars) return;
    const { id: item, ...changes } = draft;
    busy = true;
    try {
      await api('items/' + item + '/rating', changes);
      draft = null;
      toast('评分已保存，下次生成推荐时生效');
      await render();
    } catch (error) {
      toast(error.message);
    } finally {
      busy = false;
    }
    return;
  } else draft.stars = +command;
  reconcileCards(true);
}
function buttons(r, preview = false) {
  const edit = editable(r),
    deleted = ['deleted', 'skipped'].includes(r.status);
  const editing = !preview && draft?.id === r.id;
  let stars = '';
  if (!preview || edit) {
    stars = '<div class="stars">' + (deleted ? '不参与学习' : '');
    for (let n = 1; !deleted && n <= 5; n++) {
      const cls = (editing ? draft.stars : r.stars) >= n ? 'on' : '';
      if (editing) {
        stars +=
          '<button class="' + cls + '" data-rating="' + n + '" aria-label="改为 ' + n + ' 星">★</button>';
        continue;
      }
      stars += edit
        ? '<button class="' +
          cls +
          '" data-id="' +
          r.id +
          '" data-star="' +
          n +
          '" aria-label="' +
          n +
          ' 星">★</button>'
        : '<span class="' + cls + '">★</span>';
    }
    stars += '</div>';
  }
  let actions = '';
  if (edit) {
    actions = (r.error ? '<button data-action="retry">重试导出</button>' : '') + actionButtons;
  } else if (editing) {
    actions =
      '<button class="primary" data-rating="save" ' +
      (!draft.stars ? 'disabled' : '') +
      '>保存</button><button data-rating="cancel">取消</button>';
  } else if (r.status !== 'pending') {
    actions =
      '<button data-action="undo" title="24 小时内使用预览撤销，清理后可能需要联网。已导出的文件保持不变">撤销决定</button>';
    if (!preview)
      actions +=
        '<button data-rating="edit" ' +
        (deleted
          ? 'disabled title="已删除的作品不参与学习"'
          : r.status === 'exporting'
            ? 'disabled title="请等待导出完成"'
            : '') +
        '>重新打分</button>';
  }
  return stars + (actions ? '<div class="actions" data-id="' + r.id + '">' + actions + '</div>' : '');
}
const actionButtons =
  '<button class="kept" data-action="kept" title="导出原图，未打星也算喜欢，5 星比 4 星更有影响">保留</button>' +
  '<button class="feedback" data-action="feedback" title="按评分学习，不导出。1–2 星少推荐，3 星中性，4–5 星多推荐">纯养料</button>' +
  '<button class="rejected" data-action="rejected" title="作为负面样本，不导出">不喜欢</button>' +
  '<button class="deleted" data-action="deleted" title="清除评分，不学习、不导出，不动原文件">删除</button>';
function allSelected() {
  return rows.length > 0 && rows.every(r => selected.has(r.id));
}
function updateBatch() {
  $('selectAll').textContent = allSelected() ? '取消全选' : '全选本页';
  $('selectAll').disabled = !rows.length;
  batch.hidden = !selected.size || tab !== 'pending';
  if (!batch.hidden) setText('batchCount', '已选 ' + selected.size);
}
batch.innerHTML = '<span id="batchCount"></span>' + actionButtons + '<button id="clear">取消</button>';
$('clear').onclick = () => selectPage(false);
function openImage(i) {
  if (!rows.length) {
    viewer.close();
    return;
  }
  $('viewerHint').hidden = true;
  index = (i + rows.length) % rows.length;
  const r = rows[index];
  if (!r.available) {
    viewer.close();
    return;
  }
  $('caption').textContent =
    index + 1 + ' / ' + rows.length + '　' + r.site + '　' + (r.artist || r.reason || '');
  const src = '/api/image/' + r.id;
  if ($('large').getAttribute('src') !== src) {
    $('large').src = src;
    largeLoading = !$('large').complete;
    syncLoader();
  }
  if (tab === 'all')
    $('caption').textContent +=
      '　' + (r.status === 'pending' ? '待筛选 · 请在每日发现中处理' : labels[r.status]);
  $('shortcuts').hidden = !editable(r);
  $('viewActions').innerHTML = buttons(r, true);
  showNote(r);
  if (!viewer.open) viewer.showModal();
}
async function act(action, ids, stars = 0) {
  if (busy || !ids.length || (action !== 'undo' && tab !== 'pending')) return;
  busy = true;
  const lockNote = state.personal && action !== 'rate' && viewer.open;
  if (lockNote) $('preferenceNote').disabled = true;
  try {
    const notes = await pendingNotes(ids, action);
    const result = await api('review', { action, ids, stars, ...(notes ? { notes } : {}) });
    if (action !== 'rate') forgetDrafts(ids);
    if (action === 'rate') {
      toast(stars ? stars + ' 星已保存' : '已清除评分');
      for (const r of rows) if (ids.includes(r.id)) r.stars = stars;
      reconcileCards(tab === 'all');
      if (viewer.open) openImage(index);
      return;
    }
    if (action === 'undo' && viewer.open && ids.includes(rows[index]?.id)) viewer.close();
    ids.forEach(id => selected.delete(id));
    if (result.errors.length) toast(result.errors.length + ' 张撤销失败。' + result.errors[0]);
    else if (result.queued)
      toast(
        result.queued.length ? '已提交后台导出 · ' + result.queued.length + ' 张' : '没有需要导出的作品',
        result.queued.length ? result.queued : null
      );
    else if (action === 'undo') toast('已恢复待筛，导出文件保持不变');
    else if (action === 'feedback') toast('纯养料 · ' + ids.length + ' 张评分将用于推荐，未导出', ids);
    else if (action === 'deleted') toast('已删除 · ' + ids.length + ' 张，不参与学习', ids);
    else toast(labels[action] + ' · ' + ids.length + ' 张', ids);
    await render();
  } catch (error) {
    if (viewer.open) {
      $('viewerHint').textContent = error.message;
      $('viewerHint').hidden = false;
    } else toast(error.message);
  } finally {
    if (lockNote) $('preferenceNote').disabled = false;
    busy = false;
  }
}
document.addEventListener('click', e => {
  const d = e.target.dataset;
  if (d.rating) editRating(+e.target.closest('article').dataset.id, d.rating);
  if (d.view !== undefined) openImage(+d.view);
  if (d.action) {
    const item = e.target.closest('[data-id]');
    act(d.action, item ? [+item.dataset.id] : [...selected]);
  }
  if (d.star) act('rate', [+d.id], rows.find(r => r.id === +d.id).stars === +d.star ? 0 : +d.star);
  if (d.select) {
    if (e.target.checked) selected.add(+d.select);
    else selected.delete(+d.select);
    updateBatch();
  }
});
function reset() {
  draft = null;
  selected.clear();
  offset = 0;
  render();
}
function selectPage(checked) {
  selected.clear();
  $('gallery')
    .querySelectorAll('input[data-select]')
    .forEach(e => {
      e.checked = checked;
      if (checked) selected.add(+e.dataset.select);
    });
  updateBatch();
}
$('selectAll').onclick = () => selectPage(!allSelected());
$('date').onchange = $('filter').onchange = reset;
function changePage(delta) {
  draft = null;
  offset += delta * pageSize;
  selected.clear();
  render();
}
$('next').onclick = () => changePage(1);
$('prev').onclick = () => changePage(-1);
$('closeView').onclick = () => viewer.close();
function outsideViewer(e) {
  const rect = viewer.getBoundingClientRect();
  return (
    e.target === viewer &&
    (e.clientX < rect.left || e.clientX >= rect.right || e.clientY < rect.top || e.clientY >= rect.bottom)
  );
}
let backdropPress = false;
viewer.onpointerdown = e => {
  backdropPress = outsideViewer(e);
};
viewer.onclick = e => {
  if (backdropPress && outsideViewer(e)) viewer.close();
  backdropPress = false;
};
document.onkeydown = e => {
  if (
    !viewer.open ||
    busy ||
    e.repeat ||
    e.isComposing ||
    e.keyCode === 229 ||
    e.target.closest?.('textarea,input,select,[contenteditable]')
  )
    return;
  if (e.key === 'ArrowLeft') openImage(index - 1);
  if (e.key === 'ArrowRight') openImage(index + 1);
  const r = rows[index];
  if (!editable(r)) return;
  const action = { k: 'kept', s: 'feedback', d: 'rejected', delete: 'deleted' }[e.key.toLowerCase()];
  if (action) act(action, [r.id]);
  if (/^[1-5]$/.test(e.key)) act('rate', [r.id], +e.key);
};
