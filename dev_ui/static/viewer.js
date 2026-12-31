// A route is a sequence of semantic steps. The optional camera path uses the
// capture controller's lateral targets, never the recorded model trajectory.
import {createVoxelView} from './voxel-view.js';
import {drawMini} from './mini-map.js';
import {obstacleKey} from './map.js';

const $ = id => document.getElementById(id);
const heading = (a,b) => Math.atan2(a[0]-b[0], b[2]-a[2])*180/Math.PI;
const turn = (a,b) => ((b-a+540)%360)-180;
const lerp = (a,b,f) => a + (b-a)*f;
const styles = {plains:'平原', snowy:'雪地', taiga:'针叶林', desert:'沙漠'};

export function pathGeometry(route, targets) {
  const path = route.path_world;
  const camera = (targets?.length === path.length ? targets : path).map(p => p.slice());
  // Interpolate a short visual arc for jumps. Timing, collision and dynamic
  // obstacles are validated in capture, never inferred from this animation.
  for (const ob of route.obstacles || []) {
    if (ob.kind !== 'jump') continue;
    const middle = ob.path_index;
    for (let k=-2; k<=2; k++) {
      if (camera[middle+k] && middle+k > 0 && middle+k < path.length-1)
        camera[middle+k][1] += 1.25*(1-k*k/6.25);
    }
  }
  const headings = path.map((p,i) => {
    if (path.length < 2) return 0;
    const n = Math.min(i,path.length-2);
    return heading(path[n],path[n+1]);
  });
  const turns = [];
  let length = 0;
  for (let i=1; i<path.length; i++) {
    const [x,,z] = path[i-1];
    length += Math.hypot(path[i][0]-x,path[i][2]-z);
    if (Math.abs(turn(headings[i-1],headings[i])) > 1 && i < (route.turnaround_index ?? path.length))
      turns.push(i);
  }
  return {camera, headings, length, turns};
}

export function cameraAt(geo, frame) {
  const {camera, headings} = geo;
  const i = Math.min(camera.length-1, Math.max(0, Math.floor(frame)));
  const j = Math.min(i+1,camera.length-1);
  const f = Math.min(1,Math.max(0,frame-i));
  const ease = f*f*(3-2*f);
  return [...camera[i].map((p,k) => lerp(p,camera[j][k],f)),
    headings[i]+turn(headings[i],headings[j])*ease];
}

function overview(manifest, geo, route) {
  const roads = [];
  for (const s of manifest?.road_network?.segments || []) {
    const line = s.centerline || [];
    for (let i=1; i<line.length; i++)
      roads.push([line[i-1][0],line[i-1][2],line[i][0],line[i][2],s.width||3]);
  }
  const sites = [];
  for (const b of manifest?.buildings || []) {
    const box = b.footprint_xz || b.bbox_xz;
    if (box?.min && box.max) sites.push([...box.min,...box.max, b.subcategory || 'house']);
  }
  const poses = geo.camera.map(([x,,z],i) => [x,z,geo.headings[i]]);
  return {poses, roads, sites, turns:geo.turns, returning:route.turnaround_index != null,
    turnaround:route.turnaround_index, style:manifest?.spec?.style,
    obstacles:(route.obstacles||[]).map(ob => ob.path_index)};
}

function stat(container, label, text, title='') {
  const cell = document.createElement('span');
  cell.title = title;
  const number = document.createElement('strong');
  number.textContent = text;
  cell.append(label,number);
  container.append(cell);
}

function describe(batch, route, geo) {
  const stats = $('route-stats');
  stats.replaceChildren();
  const raw = batch.report?.difficulty?.routes?.find(r => r.route_id === route.route_id)?.path;
  const encounters = route.obstacles || [];
  const count = new Set(encounters.map(obstacleKey)).size;
  const returning = route.turnaround_index != null;
  stat(stats,'总步数',route.path_world.length-1);
  stat(stats,'长度 / 格',+geo.length.toFixed(1));
  stat(stats,returning?'去程转弯':'转弯',raw?.turns ?? geo.turns.length);
  stat(stats,'障碍',count + ' 处', '经过 ' + encounters.length + ' 次');
  const style = batch.manifest?.spec?.style;
  const lines = [styles[style]||style, '种子 ' + (batch.manifest?.seed ?? '—'),
    returning ? '往返' : '单程', batch.status !== 'ready' && '未完成'];
  $('batch-label').textContent = lines.filter(Boolean).join(' · ');
}

const eventNames = {
  JUMP:'跳过障碍', INTERACT:'操作机关', INTERACTION:'操作机关', TURNAROUND:'原路折返',
  WAYPOINT:'去程终点', RETURN_TO_START:'原路折返',
  RETURN:'原路返回', STOP:'停止', GOAL:'到达终点', CROSS_BRIDGE:'过桥', BRIDGE:'过桥',
};
const directions = {left:'左转',right:'右转',straight:'直行',back:'掉头',slight_left:'向左',slight_right:'向右'};

export function cueEvents(record, cue, route) {
  if (!cue) return [];
  const refs = new Set((cue.landmark_mentions || []).map(m=>m.event_id));
  const events = (record?.events || []).filter(e => cue.event_ids?.includes(e.event_id));
  const points = [];
  for (const e of events) {
    const i=e.route_index, s=e.slots || {};
    if (!Number.isInteger(i) || i<0 || i>=route.path_world.length) continue;
    let label=eventNames[e.type];
    if (e.type==='FOLLOW' && e.metadata?.bridge_span) {
      const [start,end]=e.metadata.bridge_span;
      if (Number.isInteger(start) && Number.isInteger(end) && start>=0 && start<end &&
          end<route.path_world.length && start>=cue.path_span?.[0] && end<=cue.path_span?.[1] &&
          !points.some(p=>p.type==='BRIDGE' && p.index===start)) {
        points.push({index:start,end,label:'过桥',type:'BRIDGE'});
      }
    } else if (e.type==='PASS_BUILDING' && (refs.has(e.event_id) || e.event_id===cue.slots?.approach_event_id)) {
      label=(s.side==='left'?'左侧 ':s.side==='right'?'右侧 ':'经过 ')+(s.building_ref||'地标').replace(/^the /i,'');
    } else if (e.type==='JUNCTION') {
      const angle=Math.abs(e.metadata?.turn_angle_degrees || 0);
      label=(directions[s.direction] || '路口') + (angle>0?' '+angle+'°':'');
    } else if (e.type==='BYPASS') {
      const ob=route.obstacles?.find(o=>o.path_index===i);
      const side=ob?.reference_side;
      label=side==='left'?'绕行 · 参考左侧':side==='right'?'绕行 · 参考右侧':'绕行';
    } else if (e.type==='RETURN_TO_START' && route.turnaround_index===i && i<route.path_world.length-1) {
      points.push({index:route.path_world.length-1,label:'回到起点',type:'STOP'});
    }
    if (label && !points.some(p=>p.index===i && p.label===label)) points.push({index:i,label,type:e.type});
  }
  return points.sort((a,b)=>a.index-b.index);
}

export function drawEvents(record, cue, route, seek) {
  const strip = $('events');
  strip.replaceChildren();
  const points = cueEvents(record,cue,route);
  for (const p of points) {
    const b = document.createElement('button');
    const number = document.createElement('b');
    number.textContent = p.end==null?p.index:p.index+'–'+p.end;
    b.dataset.type = p.type;
    b.dataset.step = p.index;
    b.dataset.end = p.end??p.index;
    b.append(number,p.label);
    b.title = '跳到第 ' + p.index + ' 步 · ' + p.label;
    b.onclick = () => seek(p.index);
    strip.append(b);
  }
  strip.hidden = !points.length;
}

export function showScores(data) {
  const box=$('run-metrics'), s=data?.summary;
  box.replaceChildren();
  box.hidden = true;
  if (!s || !data.scored) return;
  const pct = v => +(v*100).toFixed(1)+'%';
  if (data.success!=null) stat(box,'SR',data.success?'1':'0',s.score_source || 'summary.success');
  const metrics = [
    ['OSR',s.osr ?? s.oracle_success,v=>String(+v)],['NE',s.ne ?? s.final_distance,v=>Number(v).toFixed(2)],
    ['RAR',typeof s.rar==='number'?s.rar:s.rar?.overall?.rar,pct],
    ['WCR',s.wcr,pct],['进度',s.progress,pct],['nDTW',s.ndtw,pct],
    ['SDTW',s.sdtw,pct],['TA',s.ta,pct],['转向覆盖率',s.turn_coverage,pct],
  ];
  for (const [label,value,format] of metrics) {
    if (Number.isFinite(value) || (label==='OSR' && typeof value==='boolean')) stat(box,label,format(value));
  }
  box.hidden = !box.childElementCount;
}

export function createPreview({toast, pause}) {
  const layer=$('scene'), canvas=$('voxel'), mini=$('mini-map');
  const card=layer.closest('.map-card');
  let enabled=false, active=false, batchId, track, geo, last=0;
  let renderer, loaded, pending, generation=0;
  const showBusy=on => { $('loading-scene').hidden=!on; };
  function dispose() {
    pending?.abort();
    pending=null;
    renderer?.dispose();
    renderer=loaded=null;
    generation++;
  }
  function mode(eye) {
    active=eye;
    card.classList.toggle('in-eye',eye);
    layer.hidden=!eye;
    $('eye-mode').setAttribute('aria-pressed',String(eye));
    $('map-mode').setAttribute('aria-pressed',String(!eye));
    $('fit').hidden=$('world').hidden=eye;
  }
  function fallback() {
    dispose();
    mode(false);
    showBusy(false);
    toast('体素预览不可用，已切换至路线图。请检查地图体素文件、NumPy 和浏览器 WebGL 2。');
  }
  function draw(value=last) {
    last=value;
    if (!active || !renderer || !geo || !canvas.clientWidth) return;
    try {
      const camera=cameraAt(geo,value);
      renderer.draw(...camera);
      drawMini(mini,track,value,camera[3]);
    } catch { fallback(); }
  }
  async function select(eye) {
    mode(Boolean(eye && enabled));
    if (!active) return;
    if (loaded===batchId && renderer) { draw(); return; }
    if (pending) return;
    const ticket=++generation;
    pending=new AbortController();
    showBusy(true);
    try {
      const res=await fetch('/api/scene?'+new URLSearchParams({id:batchId}), {signal:pending.signal});
      if (!res.ok) throw new Error('scene');
      const bytes=await res.arrayBuffer();
      if (generation!==ticket) return;
      renderer=createVoxelView(canvas,bytes);
      loaded=batchId;
      showBusy(false);
      draw();
    } catch (e) {
      if (generation===ticket && e.name!=='AbortError') fallback();
    } finally { if (generation===ticket) pending=null; }
  }
  function clear() {
    if (card.classList.contains('expanded')) expand(false);
    mode(false);
    dispose();
    enabled=false;
    geo=track=batchId=undefined;
    $('route-stats').hidden=$('view-mode').hidden=$('events').hidden=true;
  }
  function load(data,route,eye) {
    if (data.id!==batchId) dispose();
    batchId=data.id;
    enabled=data.status!=='incomplete';
    last=0;
    const targets=data.preview_paths?.[route.route_id];
    geo=pathGeometry(route,targets);
    track=overview(data.manifest,geo,route);
    describe(data,route,geo);
    $('route-stats').hidden=$('view-mode').hidden=false;
    $('eye-mode').disabled=!enabled;
    $('simulation').textContent=targets ? '体素模拟' : '体素模拟 · 中心线';
    select(eye);
  }
  $('mini').onclick=$('map-mode').onclick=()=>select(false);
  $('eye-mode').onclick=()=>select(true);
  function expand(fallback) {
    card.classList.toggle('expanded',fallback);
    document.body.classList.toggle('preview-focus',fallback);
    const large=fallback || document.fullscreenElement===card;
    const title=large?'退出全屏':'全屏预览';
    $('full').title=title;
    $('full').setAttribute('aria-label',title);
    $('full').setAttribute('aria-pressed',String(large));
  }
  $('full').onclick=async()=>{
    if (card.classList.contains('expanded')) return expand(false);
    try {
      if (document.fullscreenElement===card) await document.exitFullscreen();
      else await card.requestFullscreen();
    } catch {
      // Embedded browser hosts may block native fullscreen even on a click.
      if (card.offsetWidth && document.fullscreenElement!==card) expand(true);
    }
  };
  document.addEventListener('fullscreenchange',()=>expand(false));
  document.addEventListener('keydown',e=>{
    if (e.key==='Escape' && card.classList.contains('expanded')) expand(false);
  });
  canvas.addEventListener('webglcontextlost',event=>{event.preventDefault();pause();fallback();});
  new ResizeObserver(()=>draw()).observe(layer);
  return {load,clear,draw,select,get active(){return active;}};
}
