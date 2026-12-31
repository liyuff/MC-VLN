// Offline unit tests. Run from the project root with recent Node.js.
import test from 'node:test';
import assert from 'node:assert/strict';
import {pathGeometry, cameraAt, cueEvents} from './static/viewer.js';
import {samplesFor, sampleAt, frameURL, reviewWindow} from './static/review.js';

test('camera uses lateral targets without rewriting semantic steps', () => {
  const path=[[0,5,0],[1,5,0],[2,5,0],[3,5,1]];
  const targets=[[0,5,0],[1,5,-1],[2,5,0],[3,5,1]];
  const route={path_world:path};
  const geo=pathGeometry(route,targets);
  assert.deepEqual(geo.turns,[2]);
  assert.ok(Math.abs(geo.length-2-Math.SQRT2)<1e-8);
  assert.deepEqual(cameraAt(geo,1),[1,5,-1,-90]);
  assert.deepEqual(cameraAt(geo,1.5),[1.5,5,-.5,-67.5]);
  assert.deepEqual(pathGeometry(route,targets.slice(1)).camera,path);
  assert.equal(path[1][2],0);
});

test('jumps, return turns and old elevations retain endpoints', () => {
  const path=[[1,7,1],[1,7,2],[1,8,3],[2,8,3],[3,8,3],[2,8,3],[1,8,3],[1,7,2],[1,7,1]];
  const geo=pathGeometry({path_world:path,turnaround_index:4,obstacles:[{kind:'jump',path_index:2}]});
  assert.deepEqual(geo.turns,[2]);
  assert.equal(cameraAt(geo,2)[1],9.25);
  assert.deepEqual(cameraAt(geo,-1).slice(0,3),path[0]);
  assert.deepEqual(cameraAt(geo,50).slice(0,3),path.at(-1));
  assert.equal(path[2][1],8);
  assert.equal(Math.abs(cameraAt({camera:path,headings:[170,-170]},.5)[3]),180);
});

test('event chips reflect referenced landmarks, bypass side and exact turn angle', () => {
  const route={path_world:Array(100),obstacles:[{path_index:63,reference_side:'left'}]};
  const record={events:[
    {event_id:'a',type:'PASS_BUILDING',route_index:62,slots:{side:'left',building_ref:'the flower garden'}},
    {event_id:'b',type:'PASS_BUILDING',route_index:62,slots:{building_ref:'not mentioned'}},
    {event_id:'c',type:'BYPASS',route_index:63},
    {event_id:'d',type:'JUNCTION',route_index:76,slots:{direction:'right'},metadata:{turn_angle_degrees:45}},
    {event_id:'e',type:'JUNCTION',route_index:100,slots:{direction:'right'}},
  ]};
  const points=cueEvents(record,{event_ids:['a','b','c','d','e'],landmark_mentions:[{event_id:'a'}]},route);
  assert.deepEqual(points.map(p=>p.index),[62,63,76]);
  assert.deepEqual(points.map(p=>p.label),['左侧 flower garden','绕行 · 参考左侧','右转 45°']);
  assert.deepEqual(cueEvents(record,null,route),[]);
});

test('bridge navigation points to the deck rather than the beginning of the approach', () => {
  const record={events:[{event_id:'e',type:'FOLLOW',route_index:28,metadata:{bridge_span:[49,59]}}]};
  const route={path_world:Array(177)};
  const cue={event_ids:['e'],path_span:[28,80]};
  assert.deepEqual(cueEvents(record,cue,route),[{index:49,end:59,label:'过桥',type:'BRIDGE'}]);
  assert.deepEqual(cueEvents(record,{...cue,path_span:[28,43]},route),[]);
});

test('decision playback retains the last frame without duplicating a decision', () => {
  const steps=Array.from({length:16},(_,i)=>({image:i===15}));
  const rows=[{index:0},{index:8},{index:13}];
  assert.deepEqual(samplesFor(steps,rows),[0,8,13,15]);
  assert.deepEqual(samplesFor(steps,[...rows,{index:15}]),[0,8,13,15]);
  assert.deepEqual(samplesFor(steps,[]),[]);
  assert.equal(sampleAt([0,8,13,15],12),1);
  assert.equal(sampleAt([0,8,13,15],13),2);
  assert.equal(sampleAt([0,8,13,15],15),3);
});

test('one return cue reaches both the turnaround and the last point', () => {
  const route={path_world:Array(471),turnaround_index:235};
  const record={events:[{event_id:'end',type:'RETURN_TO_START',route_index:235}]};
  const cue={event_ids:['end'],path_span:[235,470]};
  assert.deepEqual(cueEvents(record,cue,route).map(p=>p.index),[235,470]);
});

test('history includes at most four previous observations, never future ones', () => {
  const rows=Array.from({length:15},(_,i)=>i+1);
  assert.deepEqual(reviewWindow(rows,9,'decision4'),[6,7,8,9,10]);
  assert.deepEqual(reviewWindow(rows,1,'decision4'),[1,2]);
  assert.deepEqual(reviewWindow(rows,9,'single'),[10]);
  assert.deepEqual(reviewWindow(rows,-1,'decision4'),[]);
  assert.equal(frameURL('run','history:batch/trial',3075),'/api/frame?kind=run&id=history%3Abatch%2Ftrial&index=3075');
});
