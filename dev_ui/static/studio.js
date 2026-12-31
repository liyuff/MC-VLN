import {fillQuickLayout, presets} from './commands.js';
import {tiles} from './landscape.js';

const $ = id => document.getElementById(id);
const element = (tag,text) => Object.assign(document.createElement(tag),{textContent:text});
const biomes={plains:'平原',desert:'沙漠',snowy:'雪地',taiga:'针叶林'};

export function createStudio({api,info,catalog,started,configure,details,openLog,stop}) {
  const form=$('settings'), preview=$('preview'), invalid=$('invalid');
  const field=name=>form.elements.namedItem(name);
  const values=()=>Object.fromEntries(new FormData(form));
  const missing=info.missing||[];
  let revision=0, planned, pending=false, busy=false, own, cancel=false;
  for (const [key,name] of Object.entries(biomes)) {
    const b=element('button','');
    b.type='button'; b.dataset.style=key;
    b.innerHTML=tiles(key);
    b.append(element('span',name));
    $('themes').append(b);
  }
  for (const [axis,label] of Object.entries({route:'路线难度',instruction:'指令难度',environment:'环境难度',obstacle:'障碍难度'})) {
    const wrapper=element('label',label), select=document.createElement('select');
    select.name=axis+'_difficulty';
    for (const [id,text] of [['','跟随难度'],['easy','简单'],['medium','中等'],['hard','困难']])
      select.add(new Option(text,id));
    wrapper.append(select);
    $('axes').insertBefore(wrapper,$('axes').lastElementChild);
  }
  fillQuickLayout($('quick-layout'),catalog);
  $('missing').hidden=!missing.length;
  $('missing').textContent='此环境缺少 '+missing.join('、')+'。可以预览参数和查看已有地图。';

  function buttons() {
    $('start').disabled=busy || pending || Boolean(missing.length);
    $('start').querySelector('span').textContent=pending?'正在准备…':busy&&own?'正在生成…':'生成路线';
    $('plan').disabled=pending;
    $('advanced-cmd').disabled=pending;
    $('plan').textContent=planned && !preview.hidden ? '查看命令' : '预览参数';
  }
  function update() {
    planned=null; revision++;
    preview.hidden=invalid.hidden=true;
    const off=field('ordinal_mode').value==='off';
    field('ordinal_template').disabled=field('ordinal_count').disabled=off;
    const level=field('difficulty').value;
    const path=catalog.levels[field('route_difficulty').value || level];
    const memory=catalog.levels[field('memory_difficulty').value || level];
    const turns=path.max_turns?path.min_turns+'–'+path.max_turns:'至少 '+path.min_turns;
    $('limits').textContent='去程 '+path.min_steps+'–'+path.max_steps+' 步 · '+turns+' 次转弯 · '+(memory.return_to_start?'原路返回':'单程');
    for(const b of form.querySelectorAll('[data-style],[data-level]')) {
      b.setAttribute('aria-pressed',String(b.dataset.style===field('style').value || b.dataset.level===level));
    }
    buttons();
  }
  function reset(params={}) {
    form.reset();
    for (const [key,value] of Object.entries({style:'plains',difficulty:'medium',...params})) {
      const control=field(key);
      if (control) control.value=Array.isArray(value)?value.join(','):String(value);
    }
    for (const group of form.querySelectorAll('details')) group.open=false;
    update();
  }
  $('reset-form').onclick=()=>reset();
  field('seed').addEventListener('input',e=>e.target.setCustomValidity(''));
  $('dice').onclick=()=>{
    field('seed').value=String(crypto.getRandomValues(new Uint32Array(1))[0]);
    update();
  };
  form.oninput=update;
  for (const b of form.querySelectorAll('[data-style],[data-level]')) {
    b.onclick=()=>{
      if ('style' in b.dataset) field('style').value=b.dataset.style;
      else field('difficulty').value=b.dataset.level;
      update();
    };
  }
  for (const b of form.querySelectorAll('[data-preset]')) {
    const p=presets.find(p=>p.command_id==='difficulty' && p.params.require_feature===b.dataset.preset);
    b.onclick=()=>{
      reset(p.params);
      form.querySelector('#quick-layout').closest('details').open=true;
      planOnly();
    };
  }
  function error(e) {
    invalid.hidden=false;
    invalid.textContent=e.message;
  }
  function showDetails(result) {
    const command=element('pre',result[catalog.platform] || result.command);
    details('本次参数与命令',command,element('pre',JSON.stringify(result.plan,null,2)));
  }
  async function plan() {
    if (!form.reportValidity()) return;
    if (planned) return planned;
    const ticket=revision;
    const result=await api('plan',values(),true);
    if (ticket!==revision) return;
    planned=result;
    return result;
  }
  async function planOnly() {
    if (pending) return;
    if (planned && !preview.hidden) return showDetails(planned);
    pending=true; invalid.hidden=true; buttons();
    try {
      const result=await plan();
      if (!result) return;
      const {world,route,instruction}=result.plan;
      const opts=[...$('quick-layout').querySelectorAll('select')].filter(s=>s.value && s.selectedIndex>0)
        .map(s=>({landmark_set:'地标',wording_set:'措辞'}[s.name] || '')+s.selectedOptions[0].textContent);
      if (result.params.reserve_seeds?.length) opts.push('备用种子 '+result.params.reserve_seeds.join('、'));
      preview.replaceChildren(
        element('strong','种子 '+world.seed+' · '+world.building_count+' 栋建筑'),
        element('p',[route.num_routes+' 条路线','每条 '+instruction.num_variants+' 版指令',instruction.return_to_start?'往返':'单程'].join(' · ')));
      if (opts.length) preview.append(element('p',opts.join(' · ')));
      preview.hidden=false;
    } catch(e) { error(e); }
    finally {pending=false;buttons();}
  }
  $('plan').onclick=planOnly;
  $('advanced-cmd').onclick=async()=>{
    if (!form.reportValidity()) return;
    // Leave optional seeds empty so that the command editor keeps its own seed policy.
    const params=Object.fromEntries(Object.entries(values()).filter(([,v])=>v!==''));
    await configure('difficulty',planned?.params || params);
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if (pending || busy || missing.length) return;
    pending=true; invalid.hidden=true; stop(); buttons();
    try {
      const result=await plan();
      if (!result) return;
      const job=await api('generate',result.params,true);
      own=job.id; cancel=false;
      $('progress').hidden=false;
      planned=null;
      preview.hidden=true;
      started(job);
    } catch(e) { error(e); }
    finally {pending=false;buttons();}
  };
  $('job-link').onclick=openLog;
  $('cancel-generation').onclick=async()=>{
    if (!own || !busy || cancel) return;
    cancel=true; $('cancel-generation').disabled=true;
    try { await api('jobs/cancel',{id:own},true); }
    catch(e) {cancel=false; error(e);}
  };

  function updateJob(job) {
    busy=job.state==='running';
    if (!own && busy && job.kind==='generate') own=job.id;
    if (own && own===job.id) {
      const area=$('progress');
      area.hidden=false;
      area.dataset.state=job.state;
      const button=$('cancel-generation');
      button.hidden=!busy; button.disabled=cancel;
      let text;
      if (busy) text=(cancel?'正在停止':'正在生成')+' · '+Math.floor(job.elapsed)+' s';
      else if (job.state==='succeeded' && job.batch_id) text='生成完成 · '+Number(job.elapsed).toFixed(1)+' s';
      else if (job.state==='cancelled') text='已停止生成';
      else text='生成未完成';
      area.querySelector('span').textContent=text;
      if (!busy) {
        if (job.state==='failed') error(new Error(job.error||'生成未完成，请查看任务日志。'));
        own=null;
      }
    } else if (busy || !job.id) $('progress').hidden=true;
    buttons();
  }

  update();
  return {updateJob};
}
