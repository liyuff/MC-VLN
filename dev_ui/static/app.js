import {createMap, obstacleKey} from './map.js';

import {createCommands} from './commands.js';
import {createConsole} from './console.js';
import {createPreview, drawEvents, showScores} from './viewer.js';
import {createStudio} from './studio.js';
import {decisionReview, frameURL, sampleAt, samplesFor} from './review.js';
import {createGallery} from './gallery.js';

const $ = selector => document.querySelector(selector);
const icons = {
  route:'M6 8a2.5 2.5 0 1 1 0-5 2.5 2.5 0 1 1 0 5M9 5.5h8a3.25 3.25 0 1 1 0 6.5H7a3.25 3.25 0 1 0 0 6.5h8M18 21a2.5 2.5 0 1 1 0-5 2.5 2.5 0 1 1 0 5',
  model:'M5 7h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2zM12 7V3m-1 0h2M8 12v2m8-2v2M10 17h4M1 12v3m22-3v3',
  book:'M12 6Q7 3 2 4v15q5-1 10 2 5-3 10-2V4q-5-1-10 2v15',
  eye:'M2 12q10-16 20 0-10 16-20 0M15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  sliders:'M2 6h4m4 0h12M2 12h12m4 0h4M2 18h6m4 0h10M10 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0M18 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0M12 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  dice:'M6 3h12a3 3 0 0 1 3 3v12a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3z M8 8h.4M16 8h.4M12 12h.4M8 16h.4M16 16h.4',
  spark:'M9 3l2.1 6.9L18 12l-6.9 2.1L9 21l-2.1-6.9L1 12l5.9-2.1z M19 2v6m-3-3h6m-3 11v5m-2.5-2.5h5',
  download:'M12 3v12M7 10l5 5 5-5M4 15v5h16v-5',
  disk:'M3 6a9 3 0 1 0 18 0a9 3 0 1 0-18 0v12a9 3 0 0 0 18 0V6M3 12a9 3 0 0 0 18 0',
  map:'M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3z M9 3v15m6-12v15',
  film:'M3 4h18v16H3z M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4',
  chart:'M3 3v18h18M8 16v-4m5 4V5m5 11V9',
  plus:'M5 12h14M12 5v14', minus:'M5 12h14', x:'M5 5l14 14M5 19L19 5',
  refresh:'M20 11a8 8 0 1 0-2 6M20 5v6h-6',
  check:'M12 2l8 3v6q0 7-8 11-8-4-8-11V5z M8 12l3 3 5-6',
  file:'M5 3h9l5 5v13H5z M14 3v6h5M9 13h6M9 17h6',
  fit:'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5M9 12h6m-3-3v6',
  copy:'M9 9h12v12H9z M5 15H3V3h12v2', terminal:'M4 6l6 6-6 6M12 18h8',
  prev:'M5 5v14M18 5L8 12l10 7z', next:'M19 5v14M6 5l10 7-10 7z',
  play:'M7 4l13 8-13 8z', pause:'M7 5h3v14H7zM15 5h3v14h-3z',
  code:'M7 7l-5 5 5 5M17 7l5 5-5 5M14 4l-4 16', right:'M9 5l7 7-7 7',
  layers:'M2 7l10-5 10 5-10 5z M2 12l10 5 10-5M2 17l10 5 10-5',
};
function icon(el, name) {
  el.innerHTML = '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="' + icons[name] + '"/></svg>';
}
document.querySelectorAll('[data-icon]').forEach(el => icon(el, el.dataset.icon));
const node = (tag, text) => Object.assign(document.createElement(tag), {textContent:text});
const pretty = obj => node('pre', JSON.stringify(obj, null, 2));
const options = (el, choices) => el.replaceChildren(...choices.map(([id, text]) => new Option(text, id)));
let toastTimer;
function toast(message) {
  const el = $('#toast');
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.hidden = true, 4000);
}

async function api(name, params = {}, post = false) {
  const res = await fetch('/api/' + name + (post ? '' : '?' + new URLSearchParams(params)),
    post ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(params)} : {});
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

const tabs = {
  batch:{list:'batches', label:'地图与批次', report:'生成报告', path:'staging',
    empty:'还没有生成批次', hint:'新建一个批次，或将带有 manifest.json 和 routes 的地图放入下方目录。'},
  episode:{list:'episodes', label:'采集样本', report:'验收记录', path:'dataset',
    empty:'还没有采集样本', hint:'从路线检查页配置采集，或选择已有的暂存数据集。放入含 index.jsonl 的数据集后可重新扫描。'},
  run:{list:'runs', label:'评测记录', report:'评测报告', path:'runs',
    empty:'还没有评测记录', hint:'在采集回放中选择样本开始评测，或将包含 summary.json 的运行目录放到下方路径后刷新。'},
};
let info, view = 'batch', data, route, record, instruction, cues = [], frames = [], decisions = [];
let index = 0, active = -1, timer, request = 0, job = {state:'idle'};
let samples = [], decisionMode = false;
const selections = {};
let commands, taskConsole, studio, datasetId='dataset', page='studio';
const cursor = new Map();
const preview = createPreview({toast,pause:stop});
const gallery = createGallery();
let demoId, selectedDataset=false;
const cursorKey = () => [view,view==='episode'?datasetId:'',source.value].join('|');
const stored = () => cursor.get(cursorKey()) || {};
const home = () => page==='studio';
const inCommands = () => view==='commands';
const replayParams = () => view === 'episode' ? {dataset_id:datasetId} : {};
const map = createMap($('#map'), i => seek(i, true));
const source = $('#source'), items = $('#items'), slider = $('#seek');

function outcome(row) {
  if (!row.scored) return '未计分';
  if (row.success == null) return '已计分 · 缺少结果';
  return row.success ? '成功' : '失败';
}
function sourceLabel(row) {
  if (view === 'run') {
    const title=row.archived?'历史 · '+row.id.slice(8,-6):row.id;
    return title+' · '+outcome(row)+' · '+(row.model || row.episode_id || '—');
  }
  if (view === 'episode') return row.id + ' · ' + row.route_id + ' · ' + row.capture_id;
  return [row.map_dir.startsWith('studio_example/') && '示例', row.world_id, row.batch, row.version !== 'original' && row.version,
    row.return_to_start && '往返', {routes:'仅路线', incomplete:'未完成'}[row.status],
    row.map_dir.match(/(?:^|\/)(run_\d+)\//)?.[1]].filter(Boolean).join(' · ');
}
function placeholder(title, hint, button, fn) {
  stop();
  $('.workspace').hidden = true;
  $('#empty').hidden = false;
  $('#empty h2').textContent = title;
  $('#empty p').textContent = hint;
  $('#empty code').textContent = info?.[tabs[view]?.path] || '';
  $('#empty button').textContent = button;
  $('#empty button').onclick = fn;
}
function availability() {
  const formal = view === 'episode' && datasetId === 'dataset';
  $('#related').hidden = !data || !(formal || (view === 'run' && !data.archived && !data.reference_missing && data.reference_source!=='task'));
  $('#eval-episode').hidden = !formal;
  $('#eval-episode').disabled = !data;
  $('#related').textContent = view === 'episode' ? '查看关联评测' : '查看专家回放';
  $('#verify').disabled = data?.status !== 'ready' || job.state === 'running';
  $('#configure').disabled = !data;
  $('#configure option[value="instruction_gen"]').disabled = data?.status === 'incomplete';
  $('#configure option[value="verify"]').disabled = data?.status !== 'ready';
  for (const choice of ['capture','export']) {
    $('#configure option[value="'+choice+'"]').disabled = data?.status !== 'ready' || !instruction?.capture_command;
  }
  $('#report').disabled = !data;
  $('#inspect-route').disabled = !data?.routes?.length;
  $('#save-batch').disabled = data?.status!=='ready';
  $('#new').disabled = job.state === 'running';
  $('#large-frame').disabled = !data || $('#frame').hidden;
}

function switchView(name) {
  stop();
  gallery.clear();
  const oldPage=page;
  page=name;
  const bench=['commands','evaluation','capture'].includes(page);
  const target=bench?'commands':home()?'batch':page;
  if (inCommands() && page!==oldPage) {
    const password = $('#command-panel input[type=password]');
    if (password) password.value = '';
  }
  if (target!=='batch') preview.clear();
  view=target;
  document.body.dataset.page=page;
  $('#bench').hidden=!bench;
  $('#desk').hidden=bench;
  $('#creator').hidden=$('#skyline').hidden=$('#hero').hidden=!home();
  $('#workflow').hidden=page!=='evaluation' && page!=='capture';
  if (!$('#workflow').hidden) {
    const capture=page==='capture';
    $('#workflow h1').textContent=capture?'配置采集':'模型评测';
    $('#workflow p').textContent=capture?'从路线批次选择样本，查看环境与采集参数。':'默认离线回放。在线模式会发送样本并消耗额度。';
    $('#workflow-back').textContent=capture?'查看采集回放':'查看实验分析';
    $('#workflow-back').onclick=()=>load(capture?'episode':'run');
  }
  $('#commands').setAttribute('aria-pressed',String(page==='commands'));
  document.querySelectorAll('nav button').forEach(el=>
    el.setAttribute('aria-pressed',String(el.dataset.view===(page==='capture'?'episode':page))));
  if (oldPage!==name) window.scrollTo({top:0});
  if (bench) return ++request;
  const batch=view==='batch';
  $('#viewer-title').hidden=$('#inspect-route').hidden=!home();
  $('#new').hidden=!batch || home();
  $('#collect').hidden=view!=='episode';
  $('#new-eval').hidden=view!=='run';
  $('#route-wrap').hidden=$('#batch-label').hidden=$('#save-batch').hidden=!batch;
  $('#verify').hidden=$('#configure').hidden=!batch || home();
  $('#report').hidden=home();
  $('#map-title').hidden=batch;
  $('#dataset-wrap').hidden=view!=='episode';
  $('#empty').hidden=$('.workspace').hidden=true;
  return ++request;
}

function showExamples(id) {
  datasetId='examples';
  $('#episode-root').value=datasetId;
  $('#source-label').textContent='示例录像';
  $('#report').hidden=true;
  source.disabled=false;
  options(source,info.demos.map(row=>[row.id,row.title]));
  demoId=info.demos.some(row=>row.id===id)?id:info.demos[0].id;
  source.value=demoId;
  source.title='本机已有录像，不启动游戏';
  gallery.show(info.demos,demoId,showExamples);
  availability();
}

async function load(viewName, id, scan = true) {
  const keep=view==='batch' && ['batch','studio'].includes(viewName) && viewName!==page
    && data?.routes?.length && route && !id && !$('.workspace').hidden;
  const ticket = switchView(viewName);
  if (inCommands()) return;
  if (keep) {
    $('.workspace').hidden=false;
    preview.select(home());
    revealActive();
    availability();
    return;
  }
  preview.clear();
  data=route=record=instruction=undefined;
  availability();
  const tab = tabs[view];
  $('#source-label').textContent = tab.label;
  $('#route').replaceChildren();
  $('#report span').textContent = tab.report;
  try {
    if (scan) {
      source.disabled = true;
      source.title='';
      source.replaceChildren(new Option('正在加载…', ''));
      if (view === 'episode') {
        const roots = await api('datasets');
        if (ticket !== request) return;
        const names=roots.map(r => [r.id, r.id === 'dataset' ? '正式数据集' : r.id]);
        if (info.demos?.length) {
          names.push(['examples','专家演示']);
          if (datasetId==='dataset' && !id && !selectedDataset && !roots.some(r=>r.id==='dataset' && r.indexed))
            datasetId='examples';
        }
        options($('#episode-root'), names);
        if (datasetId==='examples' && info.demos?.length) return showExamples(demoId);
        if (!roots.some(r => r.id === datasetId)) {
          toast('所选暂存数据集已不可用，已切换到正式数据集');
          datasetId = 'dataset';
          id = undefined;
        }
        $('#episode-root').value = datasetId;
        availability();
      }
      const rows = await api(tab.list, replayParams());
      if (ticket !== request) return;
      // Put the most recent generated batch before the local startup example.
      if (view==='batch') rows.sort((a,b)=>{
        const rank=r=>r.map_dir.startsWith('studio_example/')?-1:
          Number(r.map_dir.match(/(?:^|\/)run_(\d+)\//)?.[1] || 0);
        return rank(b)-rank(a) || b.batch.localeCompare(a.batch);
      });
      const labels = rows.map(sourceLabel);
      const used = new Set(), duplicates = new Set();
      for (const label of labels) {
        if (used.has(label)) duplicates.add(label);
        used.add(label);
      }
      options(source, rows.map((r,i) => {
        const parent = r.map_dir?.split('/').slice(0,-1).join('/');
        const suffix = duplicates.has(labels[i]) && parent ? ' · ' + parent : '';
        return [r.id, labels[i] + suffix];
      }));
      if (!rows.length) {
        source.replaceChildren(new Option('暂无数据', ''));
        if (home()) return placeholder('预览你的第一条路线','选择左侧参数后点击生成。地图、第一视角与导航指令会显示在这里。','生成路线',()=>$('#start').click());
        if (view==='episode') return placeholder(tab.empty,tab.hint,'配置采集',()=>$('#collect').click());
        if (view==='run') return placeholder(tab.empty,tab.hint,'配置评测',()=>$('#new-eval').click());
        return placeholder(tab.empty,tab.hint,'新建批次',()=>load('studio'));
      }
      source.disabled = false;
      const target = id ?? selections[view];
      if (rows.some(r => r.id === target)) source.value = target;
      else if (id) return placeholder('所选记录已不可用','请重新扫描目录并确认源文件仍然存在。','重新扫描',() => load(page));
    }
    selections[view] = source.value;
    source.title = source.value;
    const detail = await api(view, {id:source.value, ...replayParams()});
    if (ticket !== request) return;
    data = detail;
    availability();
    if (view === 'batch') {
      options($('#route'), data.routes.map(r => [r.route_id,r.route_id]));
      if (!data.routes.length) {
        return placeholder('此批次没有可用路线', '打开生成报告查看采样结果和拒绝原因。', '生成报告', showReport);
      }
      if (data.routes.some(r=>r.route_id===stored().route)) $('#route').value=stored().route;
      chooseRoute();
    } else {
      route = data.route;
      record = undefined;
      instruction = data.instruction;
      render();
    }
  } catch (e) {
    if (ticket !== request) return;
    placeholder('无法加载数据', e.message, '重新扫描', () => load(page));
  }
}

function chooseRoute() {
  route = data.routes.find(r => r.route_id === $('#route').value);
  record = data.instructions.find(r => r.route_id === route.route_id);
  options($('#variant'), (record?.instructions || []).map((v, i) => [i,'变体 ' + v.variant_id]));
  if (route.route_id===stored().route && record?.instructions?.[stored().variant])
    $('#variant').value=stored().variant;
  chooseVariant();
}
function chooseVariant() {
  instruction = record?.instructions[Number($('#variant').value)];
  render();
}
function evaluationText() {
  const s = data.summary;
  const ending = {stop:'主动停止', replay:'离线回放', budget:'用尽决策次数',
    mn_early_stop:'距离早停',manual_pause:'人工暂停',off_route:'偏离路线',error:'运行异常'}[s.ending] || s.ending;
  const parts = [outcome(data), ending, s.eval_mode];
  if (Number.isFinite(s.final_distance)) parts.push('终点距离 ' + s.final_distance.toFixed(2) + ' 格');
  if (data.scored && data.success===false) {
    if (s.final_distance > s.stop_radius) parts.push('超过停靠半径 ' + s.stop_radius + ' 格');
    if (s.turnaround_reached === false) parts.push('未到折返点');
    for (const [label, list] of [['障碍',s.obstacle_passages],['机关',s.interaction_passages]]) {
      const missed = list?.filter(p => !p.passed).length;
      if (missed) parts.push(missed + ' 处' + label + '未通过');
    }
  }
  for (const [label, key] of [['去程','outbound'],['返程','return']]) {
    const ratio = s.rar?.[key]?.rar ?? s.rar_legs?.[key]?.rar;
    if (Number.isFinite(ratio)) parts.push(label + ' RAR ' + (ratio*100).toFixed(1) + '%');
  }
  if (s.score_source==='metrics.sr') parts.push('沿用历史 SR');
  if (data.archived) parts.push('历史只读');
  if (data.reference_source==='task') parts.push(data.manifest?'已匹配原任务':'已匹配原路线和指令，缺少地图底图');
  if (data.reference_missing) parts.push('缺少对应的参考样本');
  if (s.error) parts.push(s.error);
  return parts.filter(Boolean).join(' · ') + (instruction?.text ? '\n'+instruction.text : '');
}

function render() {
  stop();
  $('.workspace').hidden = false;
  $('#empty').hidden = true;
  const run = view === 'run', batch = view === 'batch';
  frames = data.frames || data.steps || [];
  cues = run ? [] : instruction?.sentences || [];
  decisions = run ? frames.flatMap((f,i) => f.detail?.step != null ? [{...f, index:i}] : []) : [];
  samples = run ? samplesFor(frames,decisions) : [];
  $('#play-mode').hidden=$('#context-view').hidden=!samples.length;
  $('#play-mode').value=stored().unit || 'decision';
  const rows = run ? decisions : cues;
  $('#variant').hidden = !batch || !instruction;
  $('#copy').disabled = !instruction?.text;
  $('#side-title').textContent = run ? '模型决策' : '导航指令';
  $('#map-title').textContent = batch ? '路线地图' : view === 'episode' ? '专家轨迹' : '模型轨迹';
  $('#count').textContent = rows.length;
  const encounters = route?.obstacles || [];
  const unique = new Set(encounters.map(obstacleKey)).size;
  const repeats = encounters.length > unique ? '（经过 ' + encounters.length + ' 次）' : '';
  $('#meta').textContent = batch ? [
    (route.path_world.length - 1) + ' 步', unique + ' 处障碍' + repeats,
    data.return_to_start ? '往返' : '单程', data.status === 'incomplete' && '未完成',
  ].filter(Boolean).join('  ·  ') : [data.episode_id || data.id, frames.length + ' 帧'].join(' · ');
  $('#actual').hidden = !frames.length;
  $('#current').hidden = !cues.length;
  $('#media').hidden = batch || !frames.length;
  $('#frame-kind').textContent=run?'模型观察':'采集画面';
  $('#summary').hidden = !run;
  showScores(run?data:null);
  $('#summary').textContent = run ? evaluationText() : '';
  $('#inspect span').textContent = run ? '检查当前游戏步' : '检查句段与事件';
  $('#inspect').disabled = run ? !frames.length : !rows.length;
  items.replaceChildren();
  rows.forEach((row,i) => {
    const button = node('button','');
    button.className = 'item';
    const number = node('span',String(i+1).padStart(2,'0'));
    number.className = 'number';
    const text = node('span',run ? row.action : row.text);
    const frameSpan = data.alignment?.sentences?.[i]?.frame_span;
    const meta = run ? 'Step ' + row.index + '  ·  ' + (row.detail.elapsed_ms ?? '—') + ' ms'
      : [row.path_span && 'Step ' + row.path_span.join('–'),
         frameSpan && 'Frame ' + frameSpan[0] + '–' + (frameSpan[1]-1),
         row.group_id].filter(Boolean).join('  ·  ');
    text.append(node('small', meta));
    button.append(number,text);
    button.onclick = () => seek(run ? row.index : frameSpan?.[0] ?? row.path_span?.[0] ?? 0, true, i);
    items.append(button);
  });
  if (!rows.length) items.append(node('p',run ? '没有保存模型决策。' : instruction?.text || '此批次尚未生成指令。'));
  items.scrollTop = 0;
  setTimeline();
  map.load(data.manifest, route, cues, frames);
  if (batch) preview.load(data,route,home() && data.status==='ready');
  else preview.clear();
  active = -1;
  const remembered=stored();
  $('#events').hidden=true;
  seek((!batch || remembered.route===route.route_id) ? remembered.index||0 : 0);
  availability();
}

function setTimeline() {
  decisionMode=Boolean(samples.length && $('#play-mode').value==='decision');
  const size=decisionMode?samples.length:view==='batch'?route.path_world.length:frames.length;
  slider.max=Math.max(0,size-1);
  $('#play').disabled=slider.disabled=Number(slider.max)===0;
  for (const [id,text] of [['prev',decisionMode?'上一个观察点':'后退一步'],['next',decisionMode?'下一个观察点':'前进一步']]) {
    const b=$('#'+id);
    b.setAttribute('aria-label',b.title=text);
  }
}

function scrub(slot,pause=true) {
  const next=Math.min(Math.max(slot,0),Number(slider.max));
  seek(decisionMode?samples[next]:next,pause);
}

function revealActive() {
  const el=items.children[active];
  if (!el || !items.clientHeight) return;
  const y=el.getBoundingClientRect().top-items.getBoundingClientRect().top;
  if (y<0 || y+el.offsetHeight>items.clientHeight) items.scrollTop+=y-10;
}
new ResizeObserver(revealActive).observe(items);

function seek(value, pause = false, forceCue) {
  if (pause) stop();
  const slot=decisionMode?sampleAt(samples,value):Math.max(0,Math.min(Number(slider.max),value));
  index=decisionMode?samples[slot]:slot;
  slider.value=slot;
  $('#prev').disabled=slot===0;
  $('#next').disabled=slot>=Number(slider.max);
  $('#counter').textContent=decisionMode ? (slot<decisions.length?(slot+1)+' / '+decisions.length:'结束帧')
    : index+' / '+slider.max;
  const frame = frames[index];
  let cue = -1;
  if (view === 'batch') {
    cue = cues.findIndex(s => s.path_span && s.path_span[0] <= index && index <= s.path_span[1]);
  } else if (view === 'episode') {
    cue = data.alignment.sentences.findIndex(s => s.frame_span[0] <= index && index < s.frame_span[1]);
  } else {
    for (const d of decisions) {
      if (d.index > index) break;
      cue++;
    }
  }
  cue = forceCue ?? cue;
  if (active !== cue) {
    if (view==='batch') drawEvents(record,cues[cue],route,i=>seek(i,true,cue));
    items.children[active]?.removeAttribute('aria-current');
    active = cue;
    const el = items.children[cue];
    if (el) {
      el.setAttribute('aria-current','true');
      revealActive();
    }
  }
  const pos = frame?.position || route?.path_world?.[index];
  $('#location').textContent = pos ? pos.map((v,i) => 'XYZ'[i] + ' ' + +v.toFixed(2)).join('   ') : '';
  if (decisionMode) $('#location').prepend('游戏步 '+index+'  ·  ');
  $('#context-view').disabled=!decisions[cue];
  $('#action').textContent = frame ? frame.action + '  ·  yaw ' + frame.yaw.toFixed(1) + '°'
    : [record?.granularity, cues[active]?.template_id].filter(Boolean).join('  ·  ');
  if (frame) {
    const img = $('#frame'), empty = $('#no-frame');
    const missing = view === 'run' && !frame.image;
    $('#large-frame').disabled=missing;
    empty.textContent = '当前游戏步没有截图';
    img.hidden = missing;
    empty.hidden = !missing;
    if (!missing) {
      img.onerror = () => { $('#large-frame').disabled = true; img.hidden = true; empty.hidden = false; empty.textContent = '找不到当前帧'; };
      img.src=frameURL(view,source.value,index,replayParams());
    }
  }
  if (view==='batch') {
    preview.draw(index);
    for (const b of $('#events').children)
      b.setAttribute('aria-current',String(+b.dataset.step<=index && index<=+b.dataset.end));
    currentSelection={map_dir:data.map_dir, batch_id:data.id, route_ids:[route.route_id],
      variant_id:instruction?.variant_id,return_to_start:data.return_to_start};
  }
  cursor.set(cursorKey(),{route:route?.route_id,variant:$('#variant').value,index,unit:$('#play-mode').value});
  map.update(index,active,frame);
}
let currentSelection;
function stop() {
  if (timer) cancelAnimationFrame(timer);
  timer = null;
  icon($('#play i'),'play');
  $('#play').setAttribute('aria-label', $('#play').title = '播放');
}
function play() {
  if (timer) return stop();
  if (+slider.value>=+slider.max) scrub(0);
  icon($('#play i'),'pause');
  $('#play').setAttribute('aria-label',$('#play').title = '暂停');
  const rate=Number($('#speed').value)/(decisionMode?1400:view==='batch'?200:100);
  let last=performance.now(), position=+slider.value;
  function advance(now) {
    position=Math.min(+slider.max,position+Math.min(160,now-last)*rate);
    last=now;
    if (Math.floor(position)!==+slider.value) scrub(Math.floor(position),false);
    else if (preview.active) preview.draw(position);
    if (+slider.value>=+slider.max) stop();
    else timer=requestAnimationFrame(advance);
  }
  timer=requestAnimationFrame(advance);
}

const details = $('#details');
function show(title, ...elements) {
  stop();
  $('#details h2').textContent = title;
  $('#content').replaceChildren(...elements);
  if (!details.open) details.showModal();
}
function showReport() {
  const report = data.report || data.validation || data.summary;
  const info = [];
  if (data.report) {
    info.push(node('p', data.id));
    const reasons = Object.entries(report.failure_reasons || {}).sort((a,b) => b[1]-a[1]);
    if (report.generated_routes != null) info.push(node('strong','已生成 ' + report.generated_routes + ' / ' + report.requested_routes + ' 条路线'));
    if (reasons.length) info.push(node('p','拒绝原因（次数）'),pretty(Object.fromEntries(reasons)));
  }
  show(tabs[view].report, ...info, pretty(report));
}
async function copy(text,button) {
  try {
    await navigator.clipboard.writeText(text);
    if (button) button.textContent = '已复制';
    else toast('已复制指令');
  } catch {
    show('请手动复制',node('pre',text));
  }
}
function commandButton(command) {
  const button = node('button','复制命令');
  button.onclick = () => copy(command,button);
  return button;
}
function exportCapture() {
  const cmd = instruction.capture_command;
  show('采集当前路线',node('p','在已配置 MineStudio 的 Linux 环境中，从 MC-VLN 根目录运行。请核对迁移后的目录。' +
    (cmd.includes('--append') ? '检测到已有索引，命令会追加采集。' : '') +
    (route.dynamic_obstacles?.length ? '动态障碍需要另加 --backend-factory 指定支持相位的后端。' : '')),
    node('pre',cmd),commandButton(cmd));
}
$('#inspect').onclick = () => {
  const cue = cues[active];
  if (view === 'run') return show('游戏步 ' + index, pretty(frames[index]));
  const events = record?.events?.filter(e => cue?.event_ids?.includes(e.event_id));
  const alignment = data.alignment?.sentences?.[active];
  const landmarks = data.alignment?.landmark_visibility?.filter(e => cue?.event_ids?.includes(e.event_id));
  show('句段与事件', pretty({sentence:cue,events,alignment,landmarks}));
};
$('#copy').onclick = () => copy(instruction.text);
function reviewDecision(position) {
  if (view!=='run' || !decisions[position]) return;
  seek(decisions[position].index,true);
  decisionReview({data,rows:decisions,position,instruction,select:reviewDecision,show});
}
$('#context-view').onclick=()=>reviewDecision(active);
$('#large-frame').onclick=()=>{
  const img=$('#frame');
  if (img.hidden || !img.src) return;
  const full=img.cloneNode(false);
  full.removeAttribute('id'); full.className='frame-large';
  const label=view==='run'?'模型观察':'采集画面';
  const step=frames[index]?.detail?.step;
  show(label + (step?' · 决策 '+step:'')+' · 游戏步 '+index,full,node('p',$('#action').textContent));
};
$('#save-batch').onclick=async()=>{
  const button=$('#save-batch'), id=source.value;
  button.disabled=true;
  try {
    const response=await fetch('/api/export?'+new URLSearchParams({id}));
    if(!response.ok) throw new Error((await response.json()).error);
    const link=document.createElement('a');
    link.download='MC-VLN-'+id.replace(/[^a-zA-Z0-9_-]+/g,'-').slice(-115)+'.zip';
    link.href=URL.createObjectURL(await response.blob());
    link.click();
    toast('已打包原始文件。指令配置可能含本机路径，分享前请检查。');
    setTimeout(()=>URL.revokeObjectURL(link.href),60000);
  } catch(e) {toast(e.message);}
  finally {availability();}
};
$('#related').onclick = async () => {
  if (view === 'run') {
    datasetId = 'dataset';
    return load('episode', data.episode_id);
  }
  const ticket = request;
  try {
    const runs = await api('runs');
    if (request !== ticket) return;
    const links = runs.filter(r => !r.archived && r.episode_id === data.id).map(row => {
      const link = node('button',row.id + ' · ' + outcome(row));
      link.onclick = () => { details.close(); load('run',row.id); };
      return link;
    });
    if (links.length) show('关联评测',...links);
    else toast('此样本还没有对应的本地评测记录');
  } catch (e) { toast(e.message); }
};
$('#report').onclick = showReport;
document.querySelectorAll('.close').forEach(el => el.onclick = () => el.closest('dialog').close());
document.querySelectorAll('nav button').forEach(el => el.onclick = () => {
  const name=el.dataset.view;
  if (name==='evaluation') return $('#new-eval').click();
  return load(name);
});
$('#new-eval').onclick=()=>configure('api_eval',{mode:'mock_replay'});
$('#collect').onclick=()=>configure('capture',currentSelection?.variant_id!=null ? currentSelection : {});
$('#new').onclick=$('.brand').onclick=()=>load('studio');
$('#inspect-route').onclick=()=>load('batch');
$('#commands').onclick=()=>switchView('commands');
$('#refresh').onclick = () => load(page);
$('#episode-root').onchange = event => {
  datasetId = event.target.value;
  selectedDataset=true;
  delete selections.episode;
  load('episode');
};
source.onchange = () => view==='episode' && datasetId==='examples' ? showExamples(source.value)
  : load(page, source.value, false);
$('#route').onchange = chooseRoute;
$('#variant').onchange = chooseVariant;
$('#fit').onclick = () => map.fit('route');
$('#world').onclick = () => map.fit('world');
$('#in').onclick = () => map.zoom(1.35);
$('#out').onclick = () => map.zoom(1/1.35);
$('#play-mode').onchange=()=>{stop();setTimeline();seek(index);};
slider.oninput = () => scrub(Number(slider.value));
$('#prev').onclick = () => scrub(+slider.value-1);
$('#next').onclick = () => scrub(+slider.value+1);
$('#play').onclick = play;
$('#speed').onchange = () => { if (timer) { stop(); play(); } };

let observed;
function updateJob(next) {
  job = next;
  const busy = job.state === 'running';
  const label = {idle:'空闲', failed:'失败', succeeded:'完成', cancelled:'已取消'};
  $('#job-label').textContent = busy ? '运行中 ' + Math.floor(job.elapsed) + 's' : label[job.state];
  $('#job').dataset.state = job.state;
  commands.setBusy(busy);
  studio?.updateJob(next);
  if (next.kind==='generate' && next.state==='succeeded' && next.batch_id && observed===next.id) {
    selections.batch=next.batch_id;
    observed=null;
  }
  if (busy && next.kind==='generate') observed=next.id;
  availability();
}

function onStart(next) {
  if (!inCommands()) switchView('commands');
  taskConsole.watch(next);
  $('#task-panel').scrollIntoView({block:'nearest'});
}

async function configure(command, params) {
  const fromViewer = !inCommands();
  const target=command==='api_eval'?'evaluation':command==='capture'?'capture':'commands';
  const ticket=switchView(target);
  try {
    if (fromViewer) await commands.refresh();
    if (request!==ticket) return;
    await commands.select(command, params);
    if (request!==ticket) return;
    window.scrollTo({top:0});
  } catch (e) { toast(e.message); }
}

function openResult(name, id, row) {
  if (name === 'map') return configure('route_gen', {map_dir:row.map_id});
  if (name === 'episode') {
    datasetId = row.dataset_id || 'dataset';
    delete selections.episode;
  }
  return load(name, id);
}

$('#configure').onchange = event => {
  const action = event.target.value;
  event.target.value = '';
  if (!action) return;
  if (action === 'export') return exportCapture();
  const map_dir = data.map_dir;
  if (action === 'route_gen') return configure(action, {map_dir});
  const selection = {map_dir, batch_id:data.id, return_to_start:data.return_to_start};
  if (action === 'capture') {
    return configure(action, {...selection, route_ids:[route.route_id], variant_id:instruction.variant_id});
  }
  if (action !== 'verify' && instruction?.wording_set) selection.wording_set = instruction.wording_set;
  configure('instruction_gen', {...selection, mode:action === 'verify' ? 'verify' : 'generate'});
};
$('#eval-episode').onclick = () => configure('api_eval', {episode_id:data.id, mode:'mock_replay'});
$('#job').onclick = () => {
  switchView('commands');
  taskConsole.focus();
};
$('#cache').onclick = () => {
  stop();
  taskConsole.showCache();
};
$('#verify').onclick = async () => {
  $('#verify').disabled = true;
  try { onStart(await api('verify',{id:source.value},true)); }
  catch (e) { toast(e.message); availability(); }
};

async function init() {
  try {
    const catalog = await api('commands');
    info = await api('info');
    commands = createCommands({api, toast, catalog, onStart, onSelect:id=>{
      if ((page==='evaluation' && id!=='api_eval') || (page==='capture' && id!=='capture'))
        switchView('commands');
    }});
    studio=createStudio({api,info,catalog,configure,details:show,stop,
      openLog:()=>$('#job').click(),started:next=>taskConsole.watch(next)});
    taskConsole = createConsole({
      api, toast, openResult, onJob:updateJob,
      titles:Object.fromEntries(Object.entries(catalog.commands).map(([key,value]) => [key,value.title])),
      edit:row => configure(row.command_id, row.params),
      rerun:row => commands.rerun(row),
      refresh:() => Promise.all([commands.refresh(), inCommands() ? null : load(page)]),
    });
    commands.refresh().catch(e => toast(e.message));
    taskConsole.refresh();
    await load('studio');
  } catch (e) { placeholder('无法连接本地服务',e.message,'重新加载',()=>location.reload()); }
}
init();
