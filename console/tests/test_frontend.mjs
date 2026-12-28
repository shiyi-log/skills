// 运行真实模块和事件处理器，只替换浏览器节点与内存中的本地 API。
import assert from 'node:assert/strict';
import {test} from 'node:test';
import {setImmediate as flush} from 'node:timers/promises';
import {decorate} from '../static/catalog.js';

const skill = {
  id:'fastapi', title:'个人试验', summary:'本地短说明', description:'核对业务数据一致性',
  source:'custom', issues:[], enabled:true, revision:'local',
};

async function mount(t, replies={}) {
  const nodes=new Map(), calls=[];
  function node(selector) {
    if(selector==='canvas')return null;
    if(!nodes.has(selector))nodes.set(selector,{
      hidden:true, classList:{remove(){}}, querySelector:node, querySelectorAll:()=>[],
      addEventListener(event,handler){this[event]=handler;},
      close(){this.open=false;},showModal(){this.open=true;},focus(){},
    });
    return nodes.get(selector);
  }
  const document=node('document');
  document.body=node('body');
  const window=node('window');
  window.scrollTo=()=>{};
  const api={library:()=>({skills:[skill],version:'v1.0.0',warning:''}),backups:()=>[],...replies};
  const globals={document,window,innerWidth:1200,fetch:async (url,params)=>{
    const action=url.slice('/api/'.length),data=JSON.parse(params.body);
    calls.push([action,data]);
    const result=api[action](data);
    return {ok:!result.error,json:async()=>result};
  }};
  for(const [name,value] of Object.entries(globals)){
    const original=Object.getOwnPropertyDescriptor(globalThis,name);
    t.after(()=>original?Object.defineProperty(globalThis,name,original):delete globalThis[name]);
    Object.defineProperty(globalThis,name,{configurable:true,value});
  }
  t.mock.method(globalThis,'setTimeout',()=>0);
  await import('../static/app.js?test='+encodeURIComponent(t.name));
  await flush();
  return {node,calls,api,html:()=>node('#main').innerHTML,
    async click(act,attrs={}){
      document.click({target:{closest:()=>({dataset:{act,...attrs}})}});
      await flush();
    },
    search(query){
      node('#search').value=query;
      node('#search').input();
    }};
}

test('名称和说明以本机为准，搜索覆盖长短说明和标识', async t=>{
  const {html,search}=await mount(t);
  assert.match(html(),/个人试验/);
  assert.match(html(),/本地短说明/);
  assert.doesNotMatch(html(),/FastAPI 开发/);
  for(const query of ['个人试验','FASTAPI','本地短说明','数据一致性']){
    search(query);
    assert.match(html(),/class="skill"/);
  }
  search('不存在');
  assert.match(html(),/没有找到/);
  assert.equal(decorate({...skill,summary:''}).summary,skill.description);
});

test('读取备份失败仍展示技能、清除旧备份，重试成功后解除提示', async t=>{
  const {html,api,click}=await mount(t,{backups:()=>[{id:'backup1',kind:'manual',skills:['fastapi']}]});
  await click('page',{page:'backups'});
  assert.match(html(),/backup1/);
  api.backups=()=>({error:'无法访问目录'});
  await click('refresh');
  assert.doesNotMatch(html(),/backup1/);
  assert.match(html(),/备份列表暂不可用/);
  await click('page',{page:'library'});
  assert.match(html(),/个人试验/);
  assert.match(html(),/无法读取备份列表/);
  api.backups=()=>[];
  await click('refresh');
  assert.doesNotMatch(html(),/无法读取备份列表/);
});

test('首次加载备份失败不会阻断技能展示', async t=>{
  const {html}=await mount(t,{backups:()=>{throw new Error('offline');}});
  assert.match(html(),/个人试验/);
  assert.match(html(),/无法读取备份列表/);
});

test('自动备份显示可换行的原件位置和核对说明，旧备份保持原样', async t=>{
  const retained='skills/.editing-skills-console-auto-v2-20261231-202020-1234567890/previous';
  const {html,click,search}=await mount(t,{backups:()=>[
    {id:'recent',kind:'auto',skills:[skill.id],retained},
    {id:'legacy',kind:'auto',skills:[skill.id]},
  ]});
  await click('page',{page:'backups'});
  assert.ok(html().replaceAll('<wbr>','').includes('$CODEX_HOME/'+retained));
  assert.match(html(),/<wbr>/);
  assert.match(html(),/先关闭外部编辑器.*核对.*手动清理/);
  assert.doesNotMatch(html(),/data-act="(?:delete|remove|clean)/);
  search('legacy');
  assert.match(html(),/legacy/);
  assert.doesNotMatch(html(),/已保留原件|undefined/);
  search('previous');
  assert.match(html(),/recent/);
  assert.doesNotMatch(html(),/legacy/);
});

test('开关用 CLI 的回读值，回读不一致时保持原状态', async t=>{
  const {api,click,html,node}=await mount(t,{toggle:()=>({enabled:false})});
  await click('toggle',{id:skill.id});
  assert.match(html(),/aria-checked="false"/);
  await click('toggle',{id:skill.id});
  assert.match(html(),/aria-checked="false"/);
  assert.match(node('#toast').innerHTML,/回读状态异常/);
  api.toggle=()=>({enabled:true});
  await click('toggle',{id:skill.id});
  assert.match(html(),/aria-checked="true"/);
});

test('恢复确认包含目录及权限，保留两侧版本并继续读取实际状态', async t=>{
  const retained='skills/.skill-restore-skills-console-auto-v2-20261231-204040-1234567890';
  let restored=false;
  const {click,node,calls,html}=await mount(t,{
    library:({refresh})=>({skills:[{...skill,enabled:!refresh,source:'modified'}],version:'v1.0.0'}),
    compare:()=>({id:skill.id,revision:'local',sourceRevision:'target',files:[
      {path:'empty/',status:'added',diff:'新增目录'},
      {path:'tool.sh',status:'changed',diff:'权限变化'},
    ]}),
    backups:()=>restored?[{id:'snapshot',kind:'auto',skills:[skill.id]}]:[],
    restore:()=>{restored=true;return {id:skill.id,backup:'snapshot',retained};},
  });
  await click('refresh');
  await click('compare',{id:skill.id});
  assert.match(node('#diff').innerHTML,/2 项差异/);
  assert.match(node('#diff').innerHTML,/新增目录/);
  assert.match(node('#diff').innerHTML,/权限变化/);
  await click('confirmRestore');
  assert.match(node('#dialog').innerHTML,/2 项变更/);
  await click('restore');
  assert.deepEqual(calls.find(([action])=>action==='restore')[1],
    {id:skill.id,source:'release',revision:'local',sourceRevision:'target'});
  assert.equal(calls.filter(([action])=>action==='library').length,3);
  assert.match(html(),/aria-checked="false"/);
  assert.match(node('#toast').innerHTML,/原件位置见「备份与恢复」/);
  await click('page',{page:'backups'});
  assert.ok(html().replaceAll('<wbr>','').includes('$CODEX_HOME/'+retained));
});

test('保存时冻结已提交的正文，失败后恢复可编辑状态，重试沿用版本号', async t=>{
  const {click,node,api,calls,html}=await mount(t,{
    library:({refresh})=>({skills:[{...skill,enabled:!refresh}],version:'v1.0.0'}),
    detail:()=>({...skill,body:'原内容'}),toggle:()=>({enabled:false}),
    edit:()=>({error:'保存失败'}),
  });
  await click('toggle',{id:skill.id});
  await click('edit',{id:skill.id});
  const field={value:'本次修改'},form=node('#edit-form'),dialog=node('#dialog');
  dialog.querySelectorAll=selector=>selector.includes('#edit-form')?[field]:[];
  t.mock.method(globalThis,'FormData',function(){return [['body',field.value]];});
  const save=()=>form.onsubmit({currentTarget:form,preventDefault(){}});
  save();
  assert.equal(field.readOnly,true);
  await flush();
  assert.equal(field.readOnly,false);
  assert.ok(dialog.open);
  assert.equal(node('.feedback').textContent,'保存失败');
  const retained='skills/.editing-skills-console-auto-v2-test/previous';
  api.edit=()=>({id:skill.id,backup:'snapshot',retained});
  api.backups=()=>[{id:'snapshot',kind:'auto',skills:[skill.id],retained}];
  field.value='再次修改';
  save();
  await flush();
  assert.equal(dialog.open,false);
  assert.deepEqual(calls.filter(([action])=>action==='edit').at(-1)[1],
    {id:skill.id,body:'再次修改',revision:'local'});
  assert.equal(calls.filter(([action])=>action==='library').at(-1)[1].refresh,true);
  assert.match(html(),/aria-checked="false"/);
  assert.match(node('#toast').innerHTML,/原件位置见「备份与恢复」/);
  await click('page',{page:'backups'});
  assert.ok(html().replaceAll('<wbr>','').includes('$CODEX_HOME/'+retained));
});

test('恢复成功但备份列表读取失败，仍显示原件的位置', async t=>{
  const {click,node,api}=await mount(t,{
    library:()=>({skills:[{...skill,source:'modified'}],version:'v1.2.3'}),
    compare:()=>({id:skill.id,revision:'local',sourceRevision:'target',
      files:[{path:'SKILL.md',status:'changed',diff:'变更'}]}),
    restore:()=>({id:skill.id,backup:'snapshot',retained:'skills/.skill-restore-example'}),
  });
  await click('compare',{id:skill.id});
  await click('confirmRestore');
  api.backups=()=>({error:'备份暂不可读'});
  await click('restore');
  assert.equal(node('#dialog').open,true);
  assert.match(node('#dialog').innerHTML,/技能已恢复/);
  assert.ok(node('#dialog').innerHTML.replaceAll('<wbr>','').includes('$CODEX_HOME/skills/.skill-restore-example'));
});

test('预发布 ZIP 在筛选、对比和恢复时都显示预发布版，正式版标签不受影响', async t=>{
  let version='v1.2.4-beta.12';
  const {click,node,html}=await mount(t,{
    library:()=>({skills:[{...skill,source:'release'}],version}),
    compare:()=>({id:skill.id,revision:'local',sourceRevision:'target',
      files:[{path:'SKILL.md',status:'changed',diff:'更新'}]}),
  });
  assert.match(html(),/预发布版 v1\.2\.4-beta\.12/);
  assert.doesNotMatch(html(),/正式版/);
  await click('page',{page:'diff'});
  assert.match(html(),/与预发布版一致/);
  assert.doesNotMatch(html(),/正式版/);
  await click('compare',{id:skill.id});
  assert.match(node('#dialog').innerHTML,/还原预发布版/);
  await click('confirmRestore');
  assert.match(node('#dialog').innerHTML,/预发布版 v1\.2\.4-beta\.12/);
  await click('close');
  version='v1.2.4';
  await click('refresh');
  assert.match(html(),/与正式版一致/);
  assert.doesNotMatch(html(),/预发布版/);
});
