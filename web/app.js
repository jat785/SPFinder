const $=id=>document.getElementById(id);
const viewer=$('viewer'),prefs=$('prefs'),form=$('options'),batch=$('batch'),pageSize=300;
const themeOptions=$('theme');
themeOptions.querySelector('input[value="'+theme+'"]').checked=true;
themeOptions.onchange=e=>{
  theme=e.target.value;
  applyTheme();
  try{localStorage.setItem('spfinder.theme',theme)}catch{}
};
let state,rows=[],tab='pending',index=0,offset=0,busy=false,loading=false,selected=new Set(),toastTimer;
const labels={pending:'待筛选',exporting:'后台导出中',kept:'已保留',rejected:'不喜欢',feedback:'纯养料',deleted:'已删除',skipped:'已删除'};
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
function setText(id,value){
  const element=$(id);
  if(element.textContent!==value)element.textContent=value;
}
let requests=0,loadTimer,largeLoading=false,revision=0,pollTimer;
function syncLoader(){
  const count=state?.counts.exporting||0,box=$('loader');
  if(!requests&&!largeLoading&&!count&&(!state?.busy||state.download.active)){
    clearTimeout(loadTimer);loadTimer=null;if(!box.hidden)box.hidden=true;return;
  }
  setText('loadText','正在加载'+(count?' · 后台导出剩余 '+count+' 张':state?.busy?' · 生成推荐中':'…'));
  if(!loadTimer&&box.hidden)loadTimer=setTimeout(()=>{box.hidden=false},500);
}
const loaderObserver=new MutationObserver(()=>{
  const parent=document.querySelector('dialog[open]')||document.body;
  if($('loader').parentNode!==parent)parent.append($('loader'));
});
for(const dialog of [viewer,prefs])loaderObserver.observe(dialog,{attributeFilter:['open']});
function finishLarge(){largeLoading=false;syncLoader()}
$('large').onload=$('large').onerror=finishLarge;
viewer.onclose=finishLarge;
async function api(url,body,silent=false){
  if(!silent){requests++;syncLoader()}
  try{
    const r=await fetch('/api/'+url,body?{method:'POST',headers:{'Content-Type':'application/json','X-SPFinder':'1'},body:JSON.stringify(body)}:{});
    let data=null;
    try{data=await r.json()}catch{}
    if(!r.ok){
      let message=r.status===404?'接口不存在（HTTP 404）':data&&typeof data.detail==='string'?data.detail:'HTTP '+r.status;
      if(Array.isArray(data?.detail))message='请求参数不正确（HTTP '+r.status+'）';
      const error=Error(message);
      error.status=r.status;
      throw error;
    }
    if(data===null)throw Error('本机服务返回了无法解析的响应（HTTP '+r.status+'）');
    return data;
  }finally{if(!silent){requests--;syncLoader()}}
}
function toast(text,undo){
  clearTimeout(toastTimer);$('toast').hidden=false;$('toast').textContent=text;
  if(undo){const b=document.createElement('button');b.textContent='撤销';b.onclick=()=>act('undo',undo);$('toast').append(b)}
  toastTimer=setTimeout(()=>$('toast').hidden=true,6000);
}
window.onunhandledrejection=e=>toast(e.reason.message);
function modelStatus(){
  const d=state.download;
  if(d.active)return '正在下载模型 · '+Math.floor(100*d.received/d.total)+'%';
  if(state.model)return '已校验，可使用';
  return d.error?'下载失败':'尚未安装';
}
function modelSettings(){
  const d=state.download;
  setText('mode',{user:'用户模式',portable:'便携模式',isolated:'隔离模式'}[state.storage.mode]);
  setText('paths','设置：'+state.storage.config+'\n学习数据：'+state.storage.database);
  setText('modelStatus',modelStatus());
  $('modelProgress').hidden=!d.active;
  $('modelProgress').max=d.total;
  $('modelProgress').value=d.received;
  setText('modelHelp',d.active?'可以关闭设置，下载会在后台继续。':state.model?
    '已安装在 '+state.config.model_dir+'。保存后切换到新目录。':
    d.error||'约 355 MiB。选好目录和联网方式，点击「保存并下载模型」。已有 vision.onnx 可直接选择其所在目录并保存，校验通过后无需下载。');
  $('modelHelp').classList.toggle('issue',!!d.error&&!state.model);
  $('download').hidden=state.model;
  setText('download',d.active?'正在下载…':d.error?'保存并重试下载':'保存并下载模型');
  for(const el of form.querySelectorAll('[type=submit]'))el.disabled=state.busy||saving||checkingPixiv||authBusy;
  $('cancel').disabled=$('closePrefs').disabled=saving;
}
function info(){
  syncLoader();
  setText('summary','待筛 '+(state.counts.pending||0)+'　已保留 '+(state.counts.kept||0)+'　今日已推 '+(state.days.find(d=>d.day===state.today)?.total||0)+' / '+state.config.count);
  setText('today',state.today.replaceAll('-',' / '));
  setText('progress',!state.model||state.download.active?'SigLIP 2 · '+(state.download.error||modelStatus()): (state.busy?'运行中　':'')+state.progress+(state.errors?'　·　'+state.errors+' 张导出失败':''));
  setText('notes',['SigLIP 2 · '+(state.model?'模型已安装':'缺少模型')+'　/　已提取 '+state.encoded+' 张',...state.notes,state.config.daily?'每日 '+state.config.at+' 自动运行':'定时任务未开启'].join('\n'));
  const failed=!state.busy && state.failed_sites?.length;
  if(failed && !$('task').classList.contains('issue'))$('task').open=true;
  $('task').classList.toggle('issue',Boolean(failed));
  if($('run').disabled!==state.busy)$('run').disabled=state.busy;
  setText('run',state.download.active?'下载中…':state.busy?'任务运行中':state.model?'✦　生成推荐':'配置视觉模型');
  if(prefs.open)modelSettings();
}
async function render(current){
  const ticket=++revision;
  const analysis=tab==='profile',history=tab==='all';
  const date=$('date'),day=date.value,status=history?$('filter').value:'pending';
  const next=current||await api('state');
  if(ticket!==revision)return;
  state=next;info();
  if(!current)schedulePoll();
  // Keep the current layout intact until the new view is ready to paint.
  const result=await api(analysis?'profile':'items?'+new URLSearchParams({day,status,offset}));
  if(ticket!==revision)return;
  setText('heading',analysis?'偏好分析':history?'筛选记录':'每日发现');
  $('gallery').inert=false;
  $('filters').hidden=analysis;$('profile').hidden=!analysis;$('gallery').hidden=analysis;
  $('filter').hidden=!history;$('selectAll').hidden=history;
  const footer=document.querySelector('footer');
  if(analysis){
    $('empty').hidden=footer.hidden=true;
    const c=state.counts,neg=c.rejected||0,{kept,reviewed}=result;
    const rate=reviewed?(kept/reviewed).toLocaleString('zh-CN',{style:'percent',maximumFractionDigits:1}):'—';
    const stats={'纯养料':c.feedback||0,'初始收藏':c.seed||0,'特征向量':state.encoded,'明确保留':kept,'不喜欢':neg,'保留率':rate};
    $('stats').innerHTML=Object.entries(stats).map(([k,v])=>'<div class="stat">'+k+'<b>'+v+'</b>'+(k==='保留率'?'<small>已保留 '+kept+' / 已筛选 '+reviewed+' 张</small>':'')+'</div>').join('');
    $('insightText').innerHTML=result.insights.map(line=>'<p>'+esc(line)+'</p>').join('');
    $('evidence').textContent=result.evidence;
    $('rankingMode').textContent=neg&&(c.seed||kept)?'下次生成将结合个人评分模型与视觉近邻。':
      c.seed||kept?'目前按视觉相似度匹配。积累明确的负面样本后，会加入个人评分模型。':
      neg?'目前会降低与「不喜欢」相似的作品的排名。':
      c.feedback?'下一轮推荐将参考纯养料的评分。':'可从已有收藏开始，或在每日发现中选择喜欢的作品。';
    $('keptTags').textContent=result.tags.join('　')||'等待带标签的保留样本';
    $('siteStats').innerHTML=result.sites.map(r=>'<li>'+esc(r.site)+'　保留 '+r.kept+' / '+r.n+' 张</li>').join('')||'<li>暂无已筛选的作品</li>';
    updateBatch();return;
  }
  const days=state.days.map(d=>d.day);
  if(days.length!==date.length-1||days.some((d,i)=>date.options[i+1].value!==d)){
    date.replaceChildren(new Option('全部日期',''),...days.map(d=>new Option(d,d)));
    date.value=day;
  }
  const focused=viewer.open?rows[index]?.id:null;
  rows=result;
  if(draft&&!rows.some(r=>r.id===draft.id&&r.status===draft.status&&r.stars===draft.previous&&r.modified===draft.modified)){
    draft=null;
  }
  reconcileCards(history);
  if(focused!=null){
    const pos=rows.findIndex(r=>r.id===focused);
    openImage(pos<0?index:pos);
  }
  $('empty').hidden=rows.length>0;
  if(!rows.length){
    $('begin').hidden=history;
    $('begin').textContent=state.model?'配置收藏与来源':state.download.active?'查看下载进度':'设置模型与存储';
    $('emptyTitle').textContent=history?'没有符合条件的记录':!state.model?'先准备视觉模型':state.busy?'正在准备你的推荐':state.configured?'当前没有待筛图片':'从你喜欢的画面开始';
    $('hint').textContent=history?'可以切换日期或筛选条件。':!state.model?(state.download.active?'模型下载完成后即可生成推荐。':'选择模型和缓存目录，再下载 SigLIP 2（约 355 MiB），也可以使用本地模型。'):state.configured?'查看任务详情，或选择其他日期。':'添加已有收藏，选择图站或本地候选。每天发现 50 张新作品，由你决定去留。';
  }
  footer.hidden=offset===0&&rows.length<pageSize;
  $('prev').disabled=!offset;$('next').disabled=rows.length<pageSize;$('page').textContent='第 '+(offset/pageSize+1)+' 页';
  updateBatch();
}
// Keep image nodes mounted across reviews: previews are deliberately no-store.
function reconcileCards(history){
  const gallery=$('gallery');
  const cards=new Map(Array.from(gallery.children,el=>[+el.dataset.id,el]));
  const wanted=new Set(rows.map(r=>r.id));
  for(const [id,el] of cards)if(!wanted.has(id))el.remove();
  rows.forEach((r,i)=>{
    let card=cards.get(r.id);
    if(!card||card.dataset.history!==String(history)||card.dataset.available!==String(r.available)){
      if(card)card.remove();
      card=document.createElement('article');
      Object.assign(card.dataset,{id:r.id,history,available:r.available});
      card.innerHTML=(!history?'<input type="checkbox" aria-label="选择图片" data-select="'+r.id+'">':'')+
        (r.available?'<img loading="lazy" alt="作品预览" src="/api/image/'+r.id+'">':'<div class="missing">#'+r.id+' · 预览已清理</div>')+
        '<div class="details"></div>';
    }
    if(r.available)card.querySelector('img').dataset.view=i;
    if(!history)card.querySelector('input').checked=selected.has(r.id);
    const key=JSON.stringify([r.status,r.stars,r.error,r.reason,r.day,draft?.id===r.id?draft.stars:null]);
    if(card.dataset.key!==key){
      card.dataset.key=key;
      card.querySelector('.details').innerHTML='<div class="caption"><span>'+esc(r.site)+' · '+r.day.slice(5)+'</span><span>'+esc(history?labels[r.status]:r.reason)+'</span></div>'+buttons(r)+(r.error?'<div class="error">'+esc(r.error)+'</div>':'');
    }
    if(gallery.children[i]!==card)gallery.insertBefore(card,gallery.children[i]||null);
  });
}
function editable(r){
  return tab==='pending'&&r.status==='pending';
}
let draft=null;
async function editRating(id,command){
  if(busy||tab!=='all')return;
  const r=rows.find(item=>item.id===id);
  if(!r||!['kept','rejected','feedback'].includes(r.status))return;
  if(command==='edit'){
    if(draft&&draft.id!==id){toast('请先保存或取消正在修改的评分');return}
    draft={id,status:r.status,modified:r.modified,previous:r.stars,stars:r.stars};
  }else if(draft?.id!==id)return;
  else if(command==='cancel')draft=null;
  else if(command==='save'){
    if(!draft.stars)return;
    const {id:item,...changes}=draft;
    busy=true;
    try{
      await api('items/'+item+'/rating',changes);
      draft=null;
      toast('评分已保存，下次生成推荐时生效');
      await render();
    }catch(error){toast(error.message)}
    finally{busy=false}
    return;
  }else draft.stars=+command;
  reconcileCards(true);
}
function buttons(r,preview=false){
  const edit=editable(r),deleted=['deleted','skipped'].includes(r.status);
  const editing=!preview&&draft?.id===r.id;
  let stars='';
  if(!preview||edit){
    stars='<div class="stars">'+(deleted?'不参与学习':'');
    for(let n=1;!deleted&&n<=5;n++){
      const cls=(editing?draft.stars:r.stars)>=n?'on':'';
      if(editing){
        stars+='<button class="'+cls+'" data-rating="'+n+'" aria-label="改为 '+n+' 星">★</button>';
        continue;
      }
      stars+=edit?'<button class="'+cls+'" data-id="'+r.id+'" data-star="'+n+'" aria-label="'+n+' 星">★</button>':
        '<span class="'+cls+'">★</span>';
    }
    stars+='</div>';
  }
  let actions='';
  if(edit){
    actions=(r.error?'<button data-action="retry">重试导出</button>':'')+actionButtons;
  }else if(editing){
    actions='<button class="primary" data-rating="save" '+(!draft.stars?'disabled':'')+'>保存</button><button data-rating="cancel">取消</button>';
  }else if(r.status!=='pending'){
    actions='<button data-action="undo" title="24 小时内使用预览撤销，清理后可能需要联网。已导出的文件保持不变">撤销决定</button>';
    if(!preview)actions+='<button data-rating="edit" '+(deleted?'disabled title="已删除的作品不参与学习"':r.status==='exporting'?'disabled title="请等待导出完成"':'')+'>重新打分</button>';
  }
  return stars+(actions?'<div class="actions" data-id="'+r.id+'">'+actions+'</div>':'');
}
const actionButtons='<button class="kept" data-action="kept" title="导出原图，未打星也算喜欢，5 星比 4 星更有影响">保留</button>'+
    '<button class="feedback" data-action="feedback" title="只用评分学习，不导出。1–2 星少推荐，3 星中性，4–5 星多推荐">纯养料</button>'+
    '<button class="rejected" data-action="rejected" title="作为负面样本，不导出">不喜欢</button>'+
    '<button class="deleted" data-action="deleted" title="清除评分，不学习、不导出，不动原文件">删除</button>';
function allSelected(){
  return rows.length>0&&rows.every(r=>selected.has(r.id));
}
function updateBatch(){
  $('selectAll').textContent=allSelected()?'取消全选':'全选本页';
  $('selectAll').disabled=!rows.length;
  batch.hidden=!selected.size||tab!=='pending';
  if(!batch.hidden)setText('batchCount','已选 '+selected.size);
}
batch.innerHTML='<span id="batchCount"></span>'+actionButtons+'<button id="clear">取消</button>';
$('clear').onclick=()=>selectPage(false);
function openImage(i){
  if(!rows.length){viewer.close();return}
  $('viewerHint').hidden=true;
  index=(i+rows.length)%rows.length;const r=rows[index];
  if(!r.available){viewer.close();return}
  $('caption').textContent=(index+1)+' / '+rows.length+'　'+r.site+'　'+(r.artist||r.reason);
  const src='/api/image/'+r.id;
  if($('large').getAttribute('src')!==src){
    $('large').src=src;largeLoading=!$('large').complete;syncLoader();
  }
  if(tab==='all')$('caption').textContent+='　'+(r.status==='pending'?'待筛选 · 请在每日发现中处理':labels[r.status]);
  $('shortcuts').hidden=!editable(r);
  $('viewActions').innerHTML=buttons(r,true);
  if(!viewer.open)viewer.showModal();
}
async function act(action,ids,stars=0){
  if(busy||!ids.length||(action!=='undo'&&tab!=='pending'))return;
  busy=true;
  try{
    const result=await api('review',{action,ids,stars});
    if(action==='rate'){
      toast(stars?stars+' 星已保存':'已清除评分');
      for(const r of rows)if(ids.includes(r.id))r.stars=stars;
      reconcileCards(tab==='all');
      if(viewer.open)openImage(index);
      return;
    }
    if(action==='undo'&&viewer.open&&ids.includes(rows[index]?.id))viewer.close();
    ids.forEach(id=>selected.delete(id));
    if(result.errors.length)toast(result.errors.length+' 张撤销失败。'+result.errors[0]);
    else if(result.queued)toast(result.queued.length?'已提交后台导出 · '+result.queued.length+' 张':'没有需要导出的作品',result.queued.length?result.queued:null);
    else if(action==='undo')toast('已恢复待筛，导出文件保持不变');
    else if(action==='feedback')toast('纯养料 · '+ids.length+' 张评分将用于推荐，未导出',ids);
    else if(action==='deleted')toast('已删除 · '+ids.length+' 张，不参与学习',ids);
    else toast(labels[action]+' · '+ids.length+' 张',ids);
    await render();
  }catch(error){
    if(viewer.open){$('viewerHint').textContent=error.message;$('viewerHint').hidden=false}
    else toast(error.message);
  }finally{busy=false}
}
document.addEventListener('click',e=>{
  const d=e.target.dataset;
  if(d.rating)editRating(+e.target.closest('article').dataset.id,d.rating);
  if(d.view!==undefined)openImage(+d.view);
  if(d.action){
    const item=e.target.closest('[data-id]');
    act(d.action,item?[+item.dataset.id]:[...selected]);
  }
  if(d.star)act('rate',[+d.id],rows.find(r=>r.id===+d.id).stars===+d.star?0:+d.star);
  if(d.select){if(e.target.checked)selected.add(+d.select);else selected.delete(+d.select);updateBatch()}
  if(d.tab){
    tab=d.tab;
    document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('active',b===e.target));
    // Old cards must not take clicks under the incoming tab's review rules.
    $('gallery').inert=true;
    batch.hidden=true;
    $('date').value='';$('filter').value='all';reset();
  }
});
function reset(){draft=null;selected.clear();offset=0;render()}
function selectPage(checked){
  selected.clear();
  $('gallery').querySelectorAll('input[data-select]').forEach(e=>{
    e.checked=checked;
    if(checked)selected.add(+e.dataset.select);
  });
  updateBatch();
}
$('selectAll').onclick=()=>selectPage(!allSelected());
$('date').onchange=$('filter').onchange=reset;
function changePage(delta){draft=null;offset+=delta*pageSize;selected.clear();render()}
$('next').onclick=()=>changePage(1);
$('prev').onclick=()=>changePage(-1);
$('closeView').onclick=()=>viewer.close();
function outsideViewer(e){
  const rect=viewer.getBoundingClientRect();
  return e.target===viewer&&(e.clientX<rect.left||e.clientX>=rect.right||e.clientY<rect.top||e.clientY>=rect.bottom);
}
let backdropPress=false;
viewer.onpointerdown=e=>{backdropPress=outsideViewer(e)};
viewer.onclick=e=>{
  if(backdropPress&&outsideViewer(e))viewer.close();
  backdropPress=false;
};
document.onkeydown=e=>{
  if(!viewer.open||busy||e.repeat)return;
  if(e.key==='ArrowLeft')openImage(index-1);
  if(e.key==='ArrowRight')openImage(index+1);
  const r=rows[index];
  if(!editable(r))return;
  const action={k:'kept',s:'feedback',d:'rejected',delete:'deleted'}[e.key.toLowerCase()];
  if(action)act(action,[r.id]);
  if(/^[1-5]$/.test(e.key))act('rate',[r.id],+e.key);
};
async function run(){
  if(!state?.configured||!state.model){settings();return}
  $('run').disabled=true;
  try{await api('run',{})}
  finally{await render()}
}
$('run').onclick=run;
function schedulePoll(){
  clearTimeout(pollTimer);
  pollTimer=setTimeout(poll,state?.counts.exporting?250:state?.download.active?600:2500);
}
async function poll(){
  if(loading||busy||saving||!state){schedulePoll();return}
  loading=true;
  const ticket=revision;
  try{
    const next=await api('state',null,true);
    if(ticket!==revision||busy||saving)return;
    if(state.download.active&&!next.download.active&&!prefs.open)toast(next.model?'视觉模型已就绪，可生成推荐':next.download.error);
    const changed=state.model!==next.model||state.download.active!==next.download.active||state.counts.exporting!==next.counts.exporting||state.errors!==next.errors||
      state.counts.kept!==next.counts.kept;
    if(next.errors>state.errors)toast('有 '+(next.errors-state.errors)+' 张导出失败，已返回待筛，可重试');
    if(changed||(!next.busy&&(state.busy||state.progress!==next.progress)))await render(next);
    else{state=next;info()}
  }catch(error){toast(error.message)}
  finally{loading=false;schedulePoll()}
}
render();
