import {createMap} from './map.js';

import {createCommands} from './commands.js';
import {createConsole} from './console.js';

const $ = selector => document.querySelector(selector);
const icons = {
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
const selections = {};
let commands, taskConsole, datasetId = 'dataset';
const replayParams = () => view === 'episode' ? {dataset_id:datasetId} : {};
const map = createMap($('#map'), i => seek(i, true));
const source = $('#source'), items = $('#items'), slider = $('#seek');

function outcome(row) {
  if (!row.scored || row.success == null) return '未计分';
  return row.success ? '成功' : '失败';
}
function sourceLabel(row) {
  if (view === 'run') return row.id + ' · ' + outcome(row) + ' · ' + (row.model || row.episode_id || '—');
  if (view === 'episode') return row.id + ' · ' + row.route_id + ' · ' + row.capture_id;
  return [row.world_id, row.batch, row.version !== 'original' && row.version,
    row.return_to_start && '往返', {routes:'仅路线', incomplete:'未完成'}[row.status],
    row.map_dir.match(/(?:^|\/)(run_\d+)\//)?.[1]].filter(Boolean).join(' · ');
}
function placeholder(title, hint, button, fn) {
  stop();
  $('.workspace').hidden = true;
  $('#empty').hidden = false;
  $('#empty h2').textContent = title;
  $('#empty p').textContent = hint;
  $('#empty code').textContent = info?.[tabs[view].path] || '';
  $('#empty button').textContent = button;
  $('#empty button').onclick = fn;
}
function availability() {
  const formal = view === 'episode' && datasetId === 'dataset';
  $('#related').hidden = !data || !(formal || (view === 'run' && !data.reference_missing));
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
  $('#new').disabled = job.state === 'running';
}

function switchView(viewName) {
  stop();
  if (view === 'commands' && viewName !== view) {
    const password = $('#command-panel input[type=password]');
    if (password) password.value = '';
  }
  view = viewName;
  const bench = view === 'commands';
  $('#bench').hidden = !bench;
  $('.bar').hidden = bench;
  $('#empty').hidden = $('.workspace').hidden = true;
  document.querySelectorAll('nav button').forEach(el => el.setAttribute('aria-pressed', el.dataset.view === view));
  return ++request;
}

async function load(viewName, id, scan = true) {
  const ticket = switchView(viewName);
  if (view === 'commands') return;
  data = instruction = undefined;
  availability();
  const tab = tabs[view];
  $('#source-label').textContent = tab.label;
  $('#route-wrap').hidden = $('#verify').hidden = $('#configure').hidden = view !== 'batch';
  $('#dataset-wrap').hidden = view !== 'episode';
  $('#route').replaceChildren();
  $('#report span').textContent = tab.report;
  try {
    if (scan) {
      source.disabled = true;
      source.replaceChildren(new Option('正在加载…', ''));
      if (view === 'episode') {
        const roots = await api('datasets');
        if (ticket !== request) return;
        options($('#episode-root'), roots.map(r => [r.id, r.id === 'dataset' ? '正式数据集' : r.id]));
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
      options(source, rows.map(r => [r.id,sourceLabel(r)]));
      if (!rows.length) {
        source.replaceChildren(new Option('暂无数据', ''));
        return placeholder(tab.empty, tab.hint, view === 'batch' ? '新建批次' : '重新扫描',
          () => view === 'batch' ? $('#new').click() : load(view));
      }
      source.disabled = false;
      const target = id ?? selections[view];
      if (rows.some(r => r.id === target)) source.value = target;
      else if (id) return placeholder('所选记录已不可用','请重新扫描目录并确认源文件仍然存在。','重新扫描',() => load(view));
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
      chooseRoute();
    } else {
      route = data.route;
      record = undefined;
      instruction = data.instruction;
      render();
    }
  } catch (e) {
    if (ticket !== request) return;
    placeholder('无法加载数据', e.message, '重新扫描', () => load(view));
  }
}

function chooseRoute() {
  route = data.routes.find(r => r.route_id === $('#route').value);
  record = data.instructions.find(r => r.route_id === route.route_id);
  options($('#variant'), (record?.instructions || []).map((v, i) => [i,'变体 ' + v.variant_id]));
  chooseVariant();
}
function chooseVariant() {
  instruction = record?.instructions[Number($('#variant').value)];
  render();
}
function evaluationText() {
  const s = data.summary;
  const ending = {stop:'主动停止', replay:'离线回放', budget:'用尽决策次数',
    mn_early_stop:'距离早停',error:'运行异常'}[s.ending] || s.ending;
  const parts = [outcome(data), ending, s.eval_mode];
  if (Number.isFinite(s.final_distance)) parts.push('终点距离 ' + s.final_distance.toFixed(2) + ' 格');
  if (data.scored && !data.success) {
    if (s.final_distance > s.stop_radius) parts.push('超过停靠半径 ' + s.stop_radius + ' 格');
    if (s.turnaround_reached === false) parts.push('未到折返点');
    for (const [label, list] of [['障碍',s.obstacle_passages],['机关',s.interaction_passages]]) {
      const missed = list?.filter(p => !p.passed).length;
      if (missed) parts.push(missed + ' 处' + label + '未通过');
    }
  }
  for (const [label, key] of [['去程','outbound'],['返程','return']]) {
    const ratio = s.rar?.[key]?.rar;
    if (Number.isFinite(ratio)) parts.push(label + ' RAR ' + (ratio*100).toFixed(1) + '%');
  }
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
  const rows = run ? decisions : cues;
  $('#variant').hidden = !batch || !instruction;
  $('#copy').disabled = !instruction?.text;
  $('#side-title').textContent = run ? '模型决策' : '导航指令';
  $('#map-title').textContent = batch ? '路线地图' : view === 'episode' ? '专家轨迹' : '模型轨迹';
  $('#count').textContent = rows.length;
  $('#meta').textContent = batch ? [
    (route.path_world.length - 1) + ' 步', (route.obstacles?.length || 0) + ' 处障碍',
    data.return_to_start ? '往返' : '单程', data.status === 'incomplete' && '未完成',
  ].filter(Boolean).join('  ·  ') : [data.episode_id || data.id, frames.length + ' 帧'].join(' · ');
  $('#actual').hidden = !frames.length;
  $('#current').hidden = !cues.length;
  $('#media').hidden = batch || !frames.length;
  $('#summary').hidden = !run;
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
  slider.max = Math.max(0, (batch ? route.path_world.length : frames.length) - 1);
  $('#play').disabled = slider.disabled = Number(slider.max) === 0;
  map.load(data.manifest, route, cues, frames);
  active = -1;
  seek(0);
  availability();
}

function seek(value, pause = false, forceCue) {
  if (pause) stop();
  index = Math.max(0, Math.min(Number(slider.max),value));
  slider.value = index;
  $('#prev').disabled = !index;
  $('#next').disabled = index >= Number(slider.max);
  $('#counter').textContent = index + ' / ' + slider.max;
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
    items.children[active]?.removeAttribute('aria-current');
    active = cue;
    const el = items.children[cue];
    if (el) {
      el.setAttribute('aria-current','true');
      const y = el.getBoundingClientRect().top - items.getBoundingClientRect().top;
      if (y < 0 || y + el.offsetHeight > items.clientHeight) items.scrollTop += y - 12;
    }
  }
  const pos = frame?.position || route?.path_world?.[index];
  $('#location').textContent = pos ? pos.map((v,i) => 'XYZ'[i] + ' ' + +v.toFixed(2)).join('   ') : '';
  $('#action').textContent = frame ? frame.action + '  ·  yaw ' + frame.yaw.toFixed(1) + '°'
    : [record?.granularity, cues[active]?.template_id].filter(Boolean).join('  ·  ');
  if (frame) {
    const img = $('#frame'), empty = $('#no-frame');
    const missing = view === 'run' && !frame.image;
    empty.textContent = '当前游戏步没有截图';
    img.hidden = missing;
    empty.hidden = !missing;
    if (!missing) {
      img.onerror = () => { img.hidden = true; empty.hidden = false; empty.textContent = '找不到当前帧'; };
      img.src = '/api/frame?' + new URLSearchParams({kind:view, id:source.value, index, ...replayParams()});
    }
  }
  map.update(index,active,frame);
}
function stop() {
  clearInterval(timer);
  timer = null;
  icon($('#play i'),'play');
  $('#play').setAttribute('aria-label', $('#play').title = '播放');
}
function play() {
  if (timer) return stop();
  if (index >= Number(slider.max)) seek(0);
  icon($('#play i'),'pause');
  $('#play').setAttribute('aria-label',$('#play').title = '暂停');
  timer = setInterval(() => {
    seek(index+1);
    if (index >= Number(slider.max)) stop();
  }, (view === 'batch' ? 150 : 100) / Number($('#speed').value));
}

const details = $('#details'), create = $('#create');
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
$('#related').onclick = async () => {
  if (view === 'run') {
    datasetId = 'dataset';
    return load('episode', data.episode_id);
  }
  const ticket = request;
  try {
    const runs = await api('runs');
    if (request !== ticket) return;
    const links = runs.filter(r => r.episode_id === data.id).map(row => {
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
document.querySelectorAll('nav button').forEach(el => el.onclick = () => load(el.dataset.view));
$('#refresh').onclick = () => load(view);
$('#episode-root').onchange = event => {
  datasetId = event.target.value;
  delete selections.episode;
  load('episode');
};
source.onchange = () => load(view, source.value, false);
$('#route').onchange = chooseRoute;
$('#variant').onchange = chooseVariant;
$('#fit').onclick = () => map.fit('route');
$('#world').onclick = () => map.fit('world');
$('#in').onclick = () => map.zoom(1.35);
$('#out').onclick = () => map.zoom(1/1.35);
slider.oninput = () => seek(Number(slider.value),true);
$('#prev').onclick = () => seek(index-1,true);
$('#next').onclick = () => seek(index+1,true);
$('#play').onclick = play;
$('#speed').onchange = () => { if (timer) { stop(); play(); } };

function updateJob(next) {
  job = next;
  const busy = job.state === 'running';
  const label = {idle:'空闲', failed:'失败', succeeded:'完成', cancelled:'已取消'};
  $('#job-label').textContent = busy ? '运行中 ' + Math.floor(job.elapsed) + 's' : label[job.state];
  $('#job').dataset.state = job.state;
  commands.setBusy(busy);
  availability();
}

function onStart(next) {
  switchView('commands');
  taskConsole.watch(next);
  $('#task-panel').scrollIntoView({block:'nearest'});
}

async function configure(command, params) {
  const fromViewer = view !== 'commands';
  switchView('commands');
  try {
    if (fromViewer) await commands.refresh();
    await commands.select(command, params);
    $('#command-panel').scrollIntoView({block:'nearest'});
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

const form = $('#settings'), preview = $('#preview'), invalid = $('#invalid');
let planned, revision = 0;
for (const [axis,label] of Object.entries({route:'路线',instruction:'指令',environment:'环境',obstacle:'障碍',memory:'记忆'})) {
  const field = node('label',label);
  const select = document.createElement('select');
  select.name = axis + '_difficulty';
  options(select,[['','跟随基础难度'],['easy','简单'],['medium','中等'],['hard','困难']]);
  field.append(select);
  $('#axes').insertBefore(field,$('#axes').lastElementChild);
}
function invalidate() {
  planned = null;
  revision++;
  preview.hidden = invalid.hidden = $('#start').disabled = true;
  const off = form.elements.ordinal_mode.value === 'off';
  form.elements.ordinal_template.disabled = form.elements.ordinal_count.disabled = off;
}
form.oninput = invalidate;
$('#new').onclick = () => {
  stop();
  invalidate();
  const missing = info?.missing || [];
  $('#missing').hidden = !missing.length;
  $('#missing').textContent = '此 Python 环境缺少 ' + missing.join('、') +
    '。可以预览参数，生成地图前请用安装了 numpy 和 nbtlib 的环境重启工作台。';
  create.showModal();
};
form.onsubmit = async e => {
  e.preventDefault();
  invalidate();
  const current = revision;
  $('#plan').disabled = true;
  try {
    const result = await api('plan',Object.fromEntries(new FormData(form)),true);
    if (current !== revision) return;
    const {world,route,instruction} = result.plan;
    planned = result.params;
    preview.replaceChildren(node('strong','世界种子 ' + world.seed + '  ·  ' + world.building_count + ' 栋建筑'),
      node('p',[route.min_steps + '–' + route.max_steps + ' 步',route.num_routes + ' 条路线',
        instruction.num_variants + ' 个变体',instruction.granularity,instruction.return_to_start ? '往返':'单程'].join('  ·  ')));
    const full = document.createElement('details');
    full.append(node('summary','完整参数与命令'),node('pre',result.command),pretty(result.plan));
    preview.append(full);
    preview.hidden = false;
    $('#start').disabled = Boolean(info.missing.length);
    $('#start').focus();
  } catch (e) {
    invalid.hidden = false;
    invalid.textContent = e.message;
  } finally { $('#plan').disabled = false; }
};
$('#start').onclick = async () => {
  if (!planned) return;
  $('#start').disabled = true;
  try {
    const result = await api('generate',planned,true);
    create.close();
    onStart(result);
  } catch (e) {
    invalid.hidden = false;
    invalid.textContent = e.message;
    $('#start').disabled = false;
  }
};

async function init() {
  try {
    const catalog = await api('commands');
    info = await api('info');
    commands = createCommands({api, toast, catalog, onStart});
    taskConsole = createConsole({
      api, toast, openResult, onJob:updateJob,
      titles:Object.fromEntries(Object.entries(catalog.commands).map(([key,value]) => [key,value.title])),
      edit:row => configure(row.command_id, row.params),
      rerun:row => commands.rerun(row),
      refresh:() => Promise.all([commands.refresh(), view === 'commands' ? null : load(view)]),
    });
    commands.refresh().catch(e => toast(e.message));
    taskConsole.refresh();
    await load('batch');
  } catch (e) { placeholder('无法连接本地服务',e.message,'重试',init); }
}
init();
