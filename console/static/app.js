import {decorate,groups} from './catalog.js';
import {paint} from './landscape.js';

const $=(q,el=document)=>el.querySelector(q);
const key=$('meta[name="console-key"]').content;
const main=$('#main'), dialog=$('#dialog'), menu=$('#menu'), search=$('#search');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]);
const icon=(name,size=18)=>`<svg class="ico" width="${size}" height="${size}" aria-hidden="true"><use href="/icons.svg#${name}"/></svg>`;
const button=(action,symbol,label,params='',cls='icon',size=18)=>
  `<button type="button" class="${cls}" data-act="${action}" title="${esc(label)}" aria-label="${esc(label)}" ${params}>${icon(symbol,size)}</button>`;
const textBtn=(action,label,symbol='',cls='secondary',attrs='')=>
  `<button type="button" class="btn ${cls}" data-act="${action}" ${attrs}>${symbol?icon(symbol,17):''}${esc(label)}</button>`;
const dateFmt=new Intl.DateTimeFormat('zh-CN',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const when=t=>t?dateFmt.format(t*1000):'未知';
const get=(k,def)=>{try{return JSON.parse(localStorage.getItem('local-skills:'+k))??def;}catch{return def;}};
const save=(k,v)=>{try{localStorage.setItem('local-skills:'+k,JSON.stringify(v));}catch{notify('浏览器不允许保存偏好',true);}};
const pages={library:['技能库','layout-grid'],favorites:['我的收藏','star'],diff:['版本对比','git-compare-arrows'],backups:['备份与恢复','history']};
const backupTypes={manual:'手动备份',auto:'自动备份',existing:'历史备份'};
const state={page:'library',source:'all',status:'all',group:'',query:'',view:get('view','grid'),
  favorites:new Set(get('favorites',[])),rows:[],backups:[],busy:false,sort:get('sort','default'),
  version:'',path:'',warning:'',backupWarning:'',syncRequested:false,synced:null};
const types={
  get release(){return state.version.includes('-beta.')?'预发布版':'正式版';},
  custom:'本地定制',modified:'已修改'
};
let toastTimer,modalVersion=0,refreshPending=false;
const find=id=>state.rows.find(s=>s.id===id);
const attr=(k,v)=>`data-${k}="${esc(v)}"`;
const idAttr=id=>attr('id',id);
const byText=row=>[row.title,row.id,row.summary,row.description,groups[row.group][0]]
  .join(' ').toLowerCase().includes(state.query.toLowerCase().trim());
async function api(action,data={}){
  let r;
  try{
    r=await fetch('/api/'+action,{method:'POST',headers:{'Content-Type':'application/json','X-Console-Key':key},
      body:JSON.stringify(data),credentials:'same-origin'});
  }catch{throw new Error('无法连接本地控制台，请检查服务是否运行。');}
  const result=await r.json();
  if(!r.ok)throw new Error(result.error||'操作失败，请重试。');
  return result;
}
function notify(text,error=false){
  const el=$('#toast');
  if(dialog.open&&error){
    const box=$('.feedback',dialog);
    if(box){box.textContent=text;box.hidden=false;return;}
  }
  clearTimeout(toastTimer);
  el.innerHTML=icon(error?'circle-alert':'circle-check',18)+esc(text);
  el.hidden=false;
  toastTimer=setTimeout(()=>el.hidden=true,3600);
}
function fail(e){notify(e.message||'操作未完成，请重试。',true);}
function closeMenu(){menu.hidden=true;menu.innerHTML='';}
function pop(anchor,items){
  menu.innerHTML=items;menu.hidden=false;
  const box=anchor.getBoundingClientRect();
  const top=box.bottom+6+menu.offsetHeight<innerHeight?box.bottom+6:Math.max(5,box.top-6-menu.offsetHeight);
  menu.style.left=Math.min(innerWidth-menu.offsetWidth-8,Math.max(8,box.right-menu.offsetWidth))+'px';
  menu.style.top=top+'px';
  $('button',menu)?.focus({preventScroll:true});
}
const opt=(action,label,symbol,attrs='',active=false)=>
  `<button data-act="${action}" ${attrs} class="${active?'selected':''}">${icon(symbol,16)}${esc(label)}${active?icon('check',15):''}</button>`;
const count=pred=>state.rows.filter(pred).length;
function nav(){
  const fav=count(s=>state.favorites.has(s.id));
  $('#navigation').innerHTML=`<div class="nav-block">${Object.entries(pages).map(([p,[label,symbol]])=>{
    const number={library:state.rows.length,favorites:fav}[p];
    return `<button class="nav-item ${p===state.page&&!state.group?'active':''}" data-act="page" data-page="${p}">
    ${icon(symbol,19)}<span>${label}</span>${number==null?'':`<small>${number}</small>`}</button>`;
  }).join('')}</div><div class="nav-block"><h3>技能分类</h3>${Object.entries(groups).map(([id,[label,symbol,color]])=>{
    const n=count(s=>s.group===id);
    return n?`<button class="nav-item category ${state.group===id?'active':''}" data-act="group" data-group="${id}">
    <i class="${color}">${icon(symbol,18)}</i><span>${label}</span><small>${n}</small></button>`:'';
  }).join('')}</div>`;
  $('#environment').innerHTML=`<button data-act="environment" class="env">
    <span class="env-graphic">${icon('monitor',20)}<i></i></span>
    <span class="env-copy"><strong>本地工作区</strong><small>${esc(state.path||'Codex')}</small></span>${icon('settings',17)}</button>`;
}
function header(){
  $('#collapse').innerHTML=icon('panel-left',20);
  $('#magnify').innerHTML=icon('search',18);
  search.placeholder=state.page==='backups'?'搜索备份或技能…':innerWidth<=650?'搜索技能…':'搜索技能名称、标识或描述…';
  const backups=state.page==='backups';
  $('#actions').innerHTML=`
    ${button('refresh','refresh-cw','刷新技能',refreshPending?'disabled':'','icon refresh'+(refreshPending?' rotating':''))}
    <span class="bar-divider"></span>
    ${textBtn('backup','创建备份','archive',backups?'primary':'secondary')}
    ${backups?'':textBtn('new','新建技能','plus','primary')}`;
}
function banner(){
  const on=count(s=>s.enabled===true),off=count(s=>s.enabled===false);
  return `<section class="hero">
    <canvas aria-hidden="true"></canvas>
    <div class="hero-copy"><h1>本地技能库</h1>
    <div class="stats"><span>已安装 <b>${state.rows.length}</b></span><i></i>
    <span><em class="dot"></em> 已启用 <b>${on}</b></span><i></i>
    <span><em class="dot off"></em> 已停用 <b>${off}</b></span></div></div>
  </section>`;
}
function badge(s){return `<span class="badge ${s.color}">${icon(s.icon,24)}</span>`;}
function title(s){
  return `<span class="skill-title"><strong title="${esc(s.title)}">${esc(s.title)}</strong><small>${esc(s.id)}</small></span>`;
}
function star(s){
  const checked=state.favorites.has(s.id);
  return button('favorite','star',checked?'取消收藏':'收藏技能',`${idAttr(s.id)} aria-pressed="${checked}"`,'icon star'+(checked?' starred':''),18);
}
function source(s){
  return `<span class="source ${s.source}">${icon({release:'package',custom:'laptop',modified:'file-pen-line'}[s.source],14)}${types[s.source]}${s.source==='release'?' '+esc(state.version):''}</span>`;
}
function toggle(s){
  if(s.enabled===null)return '<span class="unknown">未加载</span>';
  return `<button role="switch" aria-checked="${s.enabled}" aria-label="${esc(s.title)}" title="${s.enabled?'停用':'启用'}技能" data-act="toggle" ${idAttr(s.id)} class="switch" ${state.busy?'disabled':''}></button>`;
}
function skillCard(s){
  return `<article class="skill" ${idAttr(s.id)}>
    <div class="card-head">${badge(s)}${title(s)}
      <button class="details-link" data-act="detail" ${idAttr(s.id)} aria-label="查看${esc(s.title)}详情"></button>
      ${star(s)}
    </div>
    <p>${esc(s.summary||'暂无说明')}</p>
    <footer>${s.issues.length?`<span class="issue" title="${esc(s.issues.join('，'))}">${icon('triangle-alert',14)}需检查</span>`:source(s)}
      <div class="controls">${toggle(s)}${button('more','ellipsis','更多操作',idAttr(s.id),'icon more',19)}</div>
    </footer>
  </article>`;
}
const statuses={all:'全部状态',on:'已启用',off:'已停用',issues:'需检查'};
const sorts={default:'默认排序',recent:'最近更新',name:'名称排序'};
function filters(base){
  const tabs=[['all','全部'],['release',types.release],['custom',types.custom]];
  if(base.some(s=>s.source==='modified')||state.source==='modified')tabs.push(['modified','已修改']);
  return `<div class="tools"><div class="tabs">
  ${tabs.map(([k,v])=>`<button data-act="tab" data-tab="${k}" class="${state.source===k?'active':''}">${v}<small>${k==='all'?base.length:base.filter(s=>s.source===k).length}</small></button>`).join('')}</div>
  <div class="filters">
   <button class="select" data-act="filter">${icon('list-filter',16)}${statuses[state.status]}${icon('chevron-down',14)}</button>
   ${button('sort','arrow-down-wide-narrow',sorts[state.sort],'','icon sort')}
   <div class="views">${button('grid','layout-grid','网格视图','','icon '+(state.view==='grid'?'chosen':''),16)}${button('list','list','列表视图','','icon '+(state.view==='list'?'chosen':''),17)}</div>
  </div></div>`;
}
function empty(iconName,label,desc='',extra=''){
  return `<div class="empty">${icon(iconName,32)}<strong>${esc(label)}</strong><span>${esc(desc)}</span>${extra}</div>`;
}
function render(){
  const {page,group}=state;
  const heading=group?groups[group][0]:pages[page][0];
  document.title=heading+' · Codex Skills';
  nav();header();
  const base=state.rows.filter(s=>(!group||s.group===group)&&(page!=='favorites'||state.favorites.has(s.id)));
  const rows=base.filter(s=>(state.source==='all'||state.source===s.source)&&byText(s)&&
    (state.status==='all'||(state.status==='issues'?s.issues.length>0:s.enabled===(state.status==='on'))));
  rows.sort((a,b)=>state.sort==='name'?a.title.localeCompare(b.title,'zh-CN'):
    state.sort==='recent'?b.updated-a.updated:a.order-b.order);
  let content;
  if(page==='backups')content=backupPage();
  else if(page==='diff')content=diffPage();
  else{
    const useBanner=page==='library'&&!group;
    content=useBanner?banner():`<h1>${esc(heading)}</h1>`;
    content+=filters(base);
    if(rows.length)content+=`<section class="cards ${state.view==='list'?'as-list':''}">${rows.map(skillCard).join('')}</section>`;
    else if(page==='favorites'&&!base.length)content+=empty('star','还没有收藏','点击技能卡片右上角的星标，常用技能会显示在这里。',textBtn('home','浏览技能库'));
    else content+=empty('search-x','没有找到符合条件的技能','试试其他关键词或清除筛选。',textBtn('reset','清除筛选'));
  }
  const old=$('canvas',main);
  main.innerHTML=[state.warning,state.backupWarning].filter(Boolean).map(w=>
    `<div class="warning">${icon('triangle-alert',16)}${esc(w)}</div>`).join('')+content;
  if($('canvas',main)){
    if(old)$('canvas',main).replaceWith(old);
    else paint($('canvas',main));
  }
}
function go(page,group=''){
  Object.assign(state,{page,group,status:'all',source:'all',query:''});
  search.value='';document.body.classList.remove('mobile-open');
  render();window.scrollTo(0,0);
}
async function reload(refresh=false,announce=false){
  if(refreshPending)return;
  refreshPending=true;header();
  try{
    // 备份目录不可读时仍展示正常技能，同时清除过期的恢复目标。
    const [data,history]=await Promise.all([api('library',{refresh}),api('backups')
      .then(backups=>({backups,backupWarning:''}))
      .catch(e=>({backups:[],backupWarning:'无法读取备份列表。'+e.message}))]);
    Object.assign(state,{rows:data.skills.map(decorate),version:data.version,path:data.path,...history,
      warning:data.warning,syncRequested:refresh,synced:refresh&&!data.warning?Date.now()/1000:null});
    render();
    const warning=data.warning||state.backupWarning;
    if(announce)notify(warning||'已重新读取 Codex 技能',Boolean(warning));
  }catch(e){
    if(!state.rows.length)main.innerHTML=empty('circle-alert','无法读取技能',e.message,textBtn('refresh','重新加载'));
    else throw e;
  }finally{refreshPending=false;header();}
}


// 本地 Markdown 只呈现文本和排版，不加载远程图片、链接或执行内嵌 HTML。
function markdown(raw){
  const inline = line=>esc(line).replace(/\x60([^\x60]+)\x60/g,'<code>$1</code>')
    .replace(/\*\*(.+?)\*\*/g,'<b>$1</b>');
  return raw.split(/^\x60\x60\x60.*$/gm).map((part,i)=>{
    if(i%2) return `<pre>${esc(part.trim())}</pre>`;
    return part.split('\n').map(line=>{
      if(/^#{1,6}\s/.test(line))return `<h3>${inline(line.replace(/^#+\s+/,''))}</h3>`;
      if(/^\s*[-*] /.test(line))return `<p class="bullet">${inline(line.replace(/^\s*[-*] /,''))}</p>`;
      return line.trim()?`<p>${inline(line)}</p>`:'';
    }).join('');
  }).join('');
}
function show(heading,contents,footer='',mode=''){
  modalVersion++;
  dialog.className=mode;
  dialog.innerHTML=`<div class="dialog-head"><h2 id="dialog-title">${esc(heading)}</h2>${button('close','x','关闭')}</div>
    <div class="dialog-content">${contents}</div><div class="feedback" role="alert" hidden></div>
    ${footer?`<div class="dialog-foot">${footer}</div>`:''}`;
  if(!dialog.open)dialog.showModal();
  $('.dialog-content',dialog).scrollTop=0;
  $('input:not([type="checkbox"]),textarea',dialog)?.focus({preventScroll:true});
}
const cancel=()=>textBtn('close','取消');
function close(){
  if (state.busy) return;
  modalVersion++;dialog.close();
}
function loadModal(label){
  show(label,`<div class="empty">${icon('loader-circle',24)}读取中…</div>`);
  return modalVersion;
}
async function openSkill(id,edit=false){
  const s=find(id), idx=loadModal(edit?'编辑技能':'技能详情');
  const d=await api('detail',{id});
  if(idx!==modalVersion)return;
  if(edit){editor(d);return;}
  const prompt=d.prompt||'$'+id;
  show('技能详情',`<div class="overview">${badge(s)}${title(s)}${star(s)}</div>
    <div class="fact">${source(s)}<span>${groups[s.group][0]}</span><span>${s.enabled==null?'未加载':s.enabled?'已启用':'已停用'}</span></div>
    ${d.issues.length?`<div class="warning">${esc(d.issues.join('，'))}</div>`:''}
    <p class="long-description">${esc(d.description)}</p>
    <section class="prompt-box"><div>调用示例${button('copyPrompt','copy','复制调用示例',idAttr(id),'icon',16)}</div><p id="prompt-text">${esc(prompt)}</p></section>
    <details><summary>目录文件（${d.files.length}）</summary><code class="path">${esc(state.path)}/${esc(id)}/</code>${d.files.map(file=>`<div class="file">${icon('file-text',14)}${esc(file)}</div>`).join('')}</details>
    <div class="doc">${markdown(d.body)}</div>`,
    textBtn('oneBackup','备份','archive','secondary',idAttr(id))+
    textBtn('compare','版本对比','git-compare-arrows','secondary',idAttr(id))+
    textBtn('edit','编辑正文','pencil','primary',idAttr(id)),'drawer');
}
function editor(d=null){
  show(d?'编辑正文':'新建技能',`<form id="edit-form">
      ${d?`<strong class="mono">${esc(d.id)}/SKILL.md</strong>
        <p class="hint">仅修改 Markdown 正文，保留文件头和其他文件。保存前自动备份。</p>`:
       `<div class="field-pair"><label>技能名称<input name="title" maxlength="64" required placeholder="例如 提交审查"></label>
        <label>技能标识<input name="id" maxlength="64" required pattern="[a-z0-9]+(-[a-z0-9]+)*" title="只能使用小写字母、数字和短横线" placeholder="例如 commit-review"></label></div>
        <label>技能说明<input name="description" maxlength="1024" required placeholder="说明何时使用这项技能"></label>`}
      <label>技能正文 <span class="hint">Markdown</span>
        <textarea name="body" rows="${d?17:10}" spellcheck="false" required placeholder="写下这项技能的操作步骤和注意事项…">${esc(d?.body||'')}</textarea>
      </label>
      ${d?'':`<p class="hint">将在 ${esc(state.path)} 中创建独立的技能目录，新会话可用。</p>`}
    </form>`,cancel()+`<button type="submit" class="btn primary" form="edit-form">${d?'保存修改':'创建技能'}</button>`,'editor');
  $('#edit-form').onsubmit=event=>{
    event.preventDefault();
    const values=Object.fromEntries(new FormData(event.currentTarget));
    if(d)Object.assign(values,{id:d.id,revision:d.revision});
    change(d?'edit':'create',values,d?'已保存正文并备份原版':'技能已创建，新会话可用',{reset:!d});
  };
}
function retainedNote(path){
  if(!path)return '';
  // 仅插入可换行位置，复制路径时不夹带空格或换行。
  const wrapped=path.match(/.{1,16}/gu).map(esc).join('<wbr>');
  return `<div class="hint"><strong>已保留原件</strong><br><code>$CODEX_HOME/<wbr>${wrapped}</code>
    <p>请先关闭外部编辑器，再核对原件中是否有稍后写入的改动。保存所需内容后，可手动清理此处的原件。</p></div>`;
}
function backupPage(){
  if(state.backupWarning)return empty('archive','备份列表暂不可用','请检查备份目录后重新加载。',textBtn('refresh','重新加载'));
  const rows=state.backups.filter(b=>[b.id,b.retained,backupTypes[b.kind],when(b.created),...b.skills.flatMap(id=>[id,find(id)?.title||''])]
    .join(' ').toLowerCase().includes(state.query.toLowerCase().trim()));
  return `<div class="page-intro"><h1>备份与恢复</h1>
    <p>共 ${state.backups.length} 份校验通过的备份。选择备份中的技能，先对比差异，再恢复。</p></div>`+
    (rows.length?`<section class="backups">${rows.map(b=>`<details>
      <summary><span class="badge ${b.kind==='auto'?'violet':'green'}">${icon(b.kind==='auto'?'history':'archive',21)}</span>
        <span class="backup-name"><strong>${backupTypes[b.kind]} <span>${when(b.created)}</span></strong><small>${esc(b.id)}</small></span>
        <span class="qty">${b.skills.length} 个技能</span>${icon('chevron-down')}</summary>
      <div class="backup-skills">${b.retained?`<div class="backup-row">${retainedNote(b.retained)}</div>`:''}${b.skills.map(id=>{
        const s=find(id);
        return `<div class="backup-row">${s?badge(s)+title(s):esc(id)}
          ${s?textBtn('compare','对比与恢复','git-compare-arrows','secondary',idAttr(id)+' '+attr('source',b.id)):'<small>未安装</small>'}</div>`;
      }).join('')}</div></details>`).join('')}</section>`:empty('archive','没有匹配的备份','可创建全量或单项技能备份。'));
}
function newBackup(id){
  const selected=state.rows.filter(s=>!!s.revision).sort((a,b)=>a.order-b.order);
  const choices=id?selected.filter(s=>s.id===id):selected;
  show('创建备份',`<p class="hint">备份完整技能目录和校验清单，不包含 Codex 配置及启用状态。</p>
    <div class="check-head"><b id="checked"></b>${!id?textBtn('checkAll','全选','','plain')+textBtn('uncheckAll','清空','','plain'):''}</div>
    <div class="choices">${choices.map(s=>`<label><input type="checkbox" value="${esc(s.id)}" checked>${esc(s.title)}<small>${esc(s.id)}</small></label>`).join('')}</div>`,
    cancel()+textBtn('runBackup','立即备份','archive','primary'));
  $('.choices').onchange=updateChoice;
  updateChoice();
}
function updateChoice(){
  const n=dialog.querySelectorAll('.choices input:checked').length;
  $('#checked').textContent='已选择 '+n+' 个技能';
  $('[data-act=runBackup]',dialog).disabled=n===0;
}
function versions(s){
  return [
    ...(s.source!=='custom'&&state.version?[['release',types.release+' '+state.version]]:[]),
    ...state.backups.filter(b=>b.skills.includes(s.id)).map(b=>[b.id,backupTypes[b.kind]+'  '+when(b.created)+' · '+b.id.slice(-5)])
  ];
}
function diffPage(){
  const items=state.rows.filter(s=>versions(s).length&&byText(s)).sort((a,b)=>
    Number(b.source==='modified')-Number(a.source==='modified')||a.order-b.order);
  return `<div class="page-intro"><h1>版本对比</h1>
    <p>对比本地技能与${state.version?types.release+' '+esc(state.version)+' 或':''}历史备份。已修改的技能优先显示。</p></div>`+
    (items.length?`<section class="compare-list">${items.map(s=>`<div class="backup-row">
      ${badge(s)}${title(s)}<span class="compare-label">${s.source==='modified'?'与'+types.release+'不同':s.source==='release'?'与'+types.release+'一致':'有历史备份'}</span>
      ${textBtn('compare','查看对比','git-compare-arrows','secondary',idAttr(s.id))}</div>`).join('')}</section>`:
      empty('git-compare-arrows','没有可对比的技能','本地定制技能需要先创建备份。'));
}
let activeDiff;
async function compare(id,selected){
  const s=find(id),options=versions(s);
  if(!options.length){
    show('版本对比',empty('archive','还没有可对比的版本','先备份当前技能，修改后就可以比较两个版本。'),
      cancel()+textBtn('oneBackup','创建备份','archive','primary',idAttr(id)));return;
  }
  const src=selected||options[0][0];
  show('版本对比',`<div class="overview">${badge(s)}${title(s)}</div>
    <div class="compare-target"><span>当前本地</span>${icon('arrow-right',16)}<select id="version" aria-label="对比目标">
    ${options.map(([v,label])=>`<option value="${esc(v)}" ${src===v?'selected':''}>${esc(label)}</option>`).join('')}</select></div>
    <div id="diff">正在核对文件…</div>`,
    cancel()+textBtn('confirmRestore',src==='release'?'还原'+types.release:'恢复此版本','rotate-ccw','primary','disabled'),'wide');
  const idx=modalVersion;
  $('#version').onchange=e=>compare(id,e.target.value).catch(fail);
  const changeSet=await api('compare',{id,source:src});
  if(idx!==modalVersion)return;
  activeDiff={...changeSet,source:src,label:options.find(o=>o[0]===src)[1]};
  const files=changeSet.files;
  $('[data-act=confirmRestore]',dialog).disabled=!files.length;
  $('#diff').innerHTML=files.length?`<p class="hint">共 ${files.length} 项差异，包含文件、目录或权限的变化。红色行将移除，绿色行将写入本地。</p>`+
    files.map((f,i)=>`<details ${i===0?'open':''}><summary>${esc(f.path)}　${({added:'新增',removed:'移除',changed:'修改'})[f.status]}</summary>
    <pre class="diff">${f.diff.split('\n').map(l=>`<span class="${l.startsWith('+')?'plus':l.startsWith('-')?'minus':''}">${esc(l)||' '}</span>`).join('')}</pre></details>`).join(''):
    empty('circle-check','版本一致','当前技能与所选版本没有差异。');
}
function confirmRestore() {
  const d=activeDiff;
  show('确认恢复技能',`<p>将使用 <b>${esc(d.label)}</b> 替换 <b>${esc(find(d.id).title)}</b> 的本地目录，涉及 ${d.files.length} 项变更。</p>
    <p class="hint">恢复前会自动备份当前目录。只有在确认目标内容可信后再继续。</p>`,
    textBtn('compare','返回对比','','secondary',idAttr(d.id)+' '+attr('source',d.source))+textBtn('restore','确认恢复','rotate-ccw','primary'));
}
function environment(){
  show('本地工作区',`<dl>
   <dt>用户技能目录</dt><dd class="mono">${esc(state.path)}</dd>
   <dt>本地版本基准</dt><dd>${state.version?types.release+' '+esc(state.version):'未找到可用基准'}</dd>
   <dt>用户技能</dt><dd>${state.rows.length} 个，启用 ${count(s=>s.enabled===true)} 个</dd>
   <dt>最近刷新</dt><dd>${state.synced?when(state.synced):'按本地配置读取'}</dd>
   <dt>备份</dt><dd>${state.backupWarning?'暂不可用':state.backups.length+' 份校验通过'}</dd></dl>
   <p class="hint">仅管理当前用户目录。系统技能、插件和项目级技能不在此列表中。开关通过 Codex CLI 写入用户设置，建议在新会话中使用变更。</p>`,
   textBtn('close','完成','','primary'));
}

// 操作期间禁止重复提交。成功后从磁盘重新读取，不用乐观状态代替回读。
async function change(action,values,message,{reset=false}={}){
  if(state.busy||refreshPending)return notify('请等待当前操作完成',true);
  state.busy=true;
  const primary=dialog.open?$('.dialog-foot .primary',dialog):null;
  const oldText=primary?.innerHTML;
  if(primary){primary.disabled=true;primary.textContent='正在处理…';}
  const fields=dialog.querySelectorAll('#edit-form input, #edit-form textarea');
  fields.forEach(field=>field.readOnly=true);
  if (action==='toggle') {
    document.querySelectorAll('.switch').forEach(n=>{n.disabled=true;if(n.dataset.id===values.id)n.classList.add('waiting');});
  }
  try{
    const result=await api(action,values);
    if(action==='toggle'){
      if(result.enabled!==values.enabled)throw new Error('回读状态异常，请刷新。');
      // 开关接口已向 CLI 回读，不能再用静态配置覆盖刚确认的结果。
      find(values.id).enabled=result.enabled;
      state.syncRequested=true;
      render();
      notify(message);
      return;
    }
    dialog.close();modalVersion++;
    state.busy=false;
    if(reset)go('library');
    await reload(state.syncRequested);
    if(result.retained){
      const backup=state.backups.find(b=>b.id===result.backup);
      // 若备份列表暂时不可用，仍把本次操作返回的原件位置交给用户。
      if(!backup){
        show(message,retainedNote(result.retained),textBtn('close','知道了','','primary'));
        return;
      }
      if(!backup.retained){
        backup.retained=result.retained;
        if(state.page==='backups')render();
      }
      message+='。原件位置见「备份与恢复」。';
    }
    if(reset) {
      state.query=values.id;search.value=values.id;render();
    }
    notify(message);
  }catch(e){
    if(primary){primary.innerHTML=oldText;primary.disabled=false;}
    fail(e);
  }finally{
    state.busy=false;
    fields.forEach(field=>field.readOnly=false);
    document.querySelectorAll('.switch').forEach(n=>{n.disabled=false;n.classList.remove('waiting');});
  }
}
async function act(el){
  const {act:a,id,source:src}=el.dataset;
  const s=find(id);
  if(state.busy)return;
  switch(a){
    case 'sidebar':document.body.classList.toggle(innerWidth<=780?'mobile-open':'collapsed');break;
    case 'page':go(el.dataset.page);break;
    case 'group':go('library',el.dataset.group);break;
    case 'home':go('library');break;
    case 'reset':go(state.page,state.group);break;
    case 'environment':environment();break;
    case 'refresh':await reload(true,true);break;
    case 'tab':state.source=el.dataset.tab;render();break;
    case 'filter':pop(el,Object.entries(statuses).map(([k,v])=>opt('set-filter',v,{all:'layers',on:'circle-check',off:'circle-pause',issues:'triangle-alert'}[k],attr('key',k),state.status===k)).join(''));break;
    case 'set-filter':state.status=el.dataset.key;render();break;
    case 'sort':pop(el,Object.entries(sorts).map(([k,v])=>opt('set-sort',v,{default:'layers',recent:'clock',name:'arrow-down-a-z'}[k],attr('key',k),state.sort===k)).join(''));break;
    case 'set-sort':state.sort=el.dataset.key;save('sort',state.sort);render();break;
    case 'grid':case 'list':state.view=a;save('view',a);render();break;
    case 'favorite':
      if(state.favorites.has(id))state.favorites.delete(id);else state.favorites.add(id);
      save('favorites',[...state.favorites]);render();
      if(dialog.open)el.outerHTML=star(s);
      break;
    case 'more':pop(el,
      opt('detail','查看详情','file-text',idAttr(id))+opt('copy','复制调用标识','copy',idAttr(id))+
      opt('edit','编辑正文','pencil',idAttr(id))+opt('oneBackup','备份技能','archive',idAttr(id))+
      opt('compare','版本对比','git-compare-arrows',idAttr(id)));break;
    case 'detail':case 'edit':await openSkill(id,a==='edit');break;
    case 'new':editor();break;
    case 'toggle':await change('toggle',{id,enabled:!s.enabled},`已${s.enabled?'停用':'启用'}「${s.title}」，新会话生效`);break;
    case 'backup':case 'oneBackup':newBackup(id);break;
    case 'checkAll':case 'uncheckAll':
      dialog.querySelectorAll('input[type=checkbox]').forEach(x=>x.checked=a==='checkAll');updateChoice();break;
    case 'runBackup':{
      const ids=Array.from(dialog.querySelectorAll('.choices input:checked'),n=>n.value);
      await change('backup',{ids},`已备份 ${ids.length} 个技能，可在「备份与恢复」中查看`);break;
    }
    case 'compare':await compare(id,src);break;
    case 'confirmRestore':confirmRestore();break;
    case 'restore':{
      const {id,source,revision,sourceRevision}=activeDiff;
      await change('restore',{id,source,revision,sourceRevision},'技能已恢复，原目录已自动备份');break;
    }
    case 'copyPrompt':case 'copy':{
      await navigator.clipboard.writeText(a==='copy'?'$'+id:$('#prompt-text').textContent);
      if(a==='copy')notify('已复制 $'+id);
      else {el.innerHTML=icon('check',16);setTimeout(()=>el.innerHTML=icon('copy',16),1500);}
      break;
    }
    case 'close':close();break;
  }
}
document.addEventListener('click',e=>{
  const el=e.target.closest('[data-act]');
  if(!menu.hidden){const same=menu.anchor===el;closeMenu();if(same)return;}
  if(el){menu.anchor=el;act(el).catch(fail);}
  else if(e.target===dialog&&!dialog.classList.contains('editor')){
    const r=dialog.getBoundingClientRect();
    if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)close();
  }
});
search.addEventListener('input',()=>{state.query=search.value;render();window.scrollTo(0,0);});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'){
    closeMenu();document.body.classList.remove('mobile-open');
    if(!dialog.open&&document.activeElement===search)search.blur();
  }
  if(!dialog.open&&((e.key.toLowerCase()==='k'&&(e.metaKey||e.ctrlKey))||(e.key==='/'&&document.activeElement!==search))){
    e.preventDefault();search.focus();search.select();
  }
});
dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
window.addEventListener('scroll',closeMenu,{passive:true});
window.addEventListener('resize',()=>{closeMenu();header();});
main.innerHTML=empty('loader-circle','正在读取本地技能…');
reload().catch(fail);
