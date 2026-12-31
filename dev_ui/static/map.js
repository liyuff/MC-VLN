// The map uses the same block coordinates as path_world. +Z points down.
const teal = '#087c62', blue = '#2863de', orange = '#e66c26';
const xz = p => [p[0], p.at(-1)];
const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));

export const obstacleKey = ob => ob.obstacle_id || ob.center?.join(',');

export function createMap(canvas, onSeek) {
  const ctx = canvas.getContext('2d');
  const label = document.querySelector('#building');
  const legend = document.querySelector('.legend');
  let width, height, scale, cx, cz, focus, drag;
  let path = [], track = [], buildings = [], roads = [], obstacles = [], sentences = [], turn;
  let current = 0, sentence, active, frame, landmarks = new Set();
  let bridge, forks = [], crossed = new Set();
  let ground, gridColor;
  const project = ([x, z]) => [width / 2 + (x - cx) * scale, height / 2 + (z - cz) * scale];
  const screen = p => project(xz(p));

  function fit(mode) {
    focus = mode;
    let points = path.concat(track);
    if (mode === 'world' || !points.length) {
      points = points.concat(roads.flatMap(r => r.centerline), buildings.flatMap(b => [b.min, b.max]));
    }
    let x0 = Infinity, x1 = -Infinity, z0 = Infinity, z1 = -Infinity;
    for (const p of points) {
      const [x,z] = xz(p);
      x0 = Math.min(x0, x); x1 = Math.max(x1, x);
      z0 = Math.min(z0, z); z1 = Math.max(z1, z);
    }
    cx = points.length ? (x0 + x1)/2 : 0;
    cz = points.length ? (z0 + z1)/2 : 0;
    const tiny = Math.max(x1-x0, z1-z0) < 15;
    // Fit the complete route above the legend, including the turnaround marker.
    const inset = Math.min(height/3, legend.offsetHeight + 20);
    const available = height - inset;
    scale = clamp(Math.min(width / (x1 - x0 + (tiny ? 8 : 28)),
      available / (z1 - z0 + (tiny ? 8 : 26)), (available - 40) / Math.max(1,z1-z0)), .1, 42);
    cz += inset / (2 * scale);
    draw();
  }

  function stroke(points, color, size) {
    if (!points.length) return;
    ctx.beginPath();
    points.forEach(p => ctx.lineTo(...screen(p)));
    ctx.lineWidth = size;
    ctx.strokeStyle = color;
    ctx.stroke();
  }

  function dot([x, y], radius, color, outline = '#fff', border = 2) {
    ctx.beginPath();
    ctx.arc(x, y, radius, 0, 2 * Math.PI);
    ctx.fillStyle = color;
    ctx.fill();
    ctx.lineWidth = border;
    ctx.strokeStyle = outline;
    ctx.stroke();
  }

  function text(str, x, y, color = 'white', size = 11) {
    ctx.font = 'bold ' + size + 'px "Segoe UI", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = color;
    ctx.fillText(str, x, y);
  }

  function terrain() {
    ctx.fillStyle = ground;
    ctx.fillRect(0, 0, width, height);
    const grid = scale >= 14 ? 2 : scale >= 4 ? 10 : scale >= 1 ? 25 : 100;
    const step = grid * scale;
    document.querySelector('#scale').style.width = step + 'px';
    document.querySelector('#scale').textContent = grid + ' 格';
    const [left, top] = project([0, 0]);
    ctx.fillStyle = gridColor;
    for (let x = left % step; x < width; x += step) ctx.fillRect(x, 0, 1, height);
    for (let y = top % step; y < height; y += step) ctx.fillRect(0, y, width, 1);
    ctx.lineCap = 'square';
    for (const border of [true, false]) {
      for (const r of roads) {
        stroke(r.centerline, border ? '#c9d2c5' : '#fffdf5', Math.max(2, (r.width || 1)*scale) + (border ? 2 : 0));
      }
    }
    ctx.lineCap = 'round';
    // The water channel runs across the street. Leave the walking line on top.
    if (bridge) {
      const [x,y] = screen(bridge.center);
      ctx.save();
      ctx.translate(x, y);
      if (bridge.axis === 'z') ctx.rotate(Math.PI / 2);
      ctx.fillStyle = '#58b6d7';
      ctx.fillRect(-2.5*scale, -6.5*scale, 5*scale, 13*scale);
      ctx.fillStyle = '#657a82';
      ctx.fillRect(-4.5*scale, -2.5*scale, 9*scale, 5*scale);
      ctx.fillStyle = '#e4e9ea';
      ctx.fillRect(-4.5*scale, -1.5*scale, 9*scale, 3*scale);
      ctx.restore();
    }
    for (const hub of forks) {
      dot(screen(hub.world_pos), clamp(scale*1.8,6,12), '#f0e9fc', '#8358b1', 2.5);
    }
    const mentions = new Set(sentence?.landmark_mentions?.map(m => m.building_id));
    for (const b of buildings) {
      const [x,y] = project(b.min), [x1,y1] = project(b.max);
      if (x > width || y > height || x1 < 0 || y1 < 0) continue;
      const w = x1 - x, h = y1 - y, marked = mentions.has(b.id);
      const [rim, fill, shade] = marked ? ['#aa550f','#ffbd55','#f69839'] : b.palette;
      // Shade the footprint for legibility. This is a schematic, not a voxel render.
      ctx.fillStyle = '#243e2925';
      ctx.fillRect(x + 2, y + 3, w, h);
      ctx.fillStyle = rim;
      ctx.fillRect(x, y, w, h);
      ctx.fillStyle = fill;
      ctx.fillRect(x+1, y+1, w-2, h-2);
      if (w > 9 && h > 9) {
        ctx.fillStyle = shade;
        if (h > w) ctx.fillRect(x+w/2, y+2, w/2-1, h-3);
        else ctx.fillRect(x+2, y+h/2, w-3, h/2-1);
        ctx.strokeStyle = '#ffffff66';
        ctx.lineWidth = 1;
        ctx.strokeRect(x+2, y+2, w-4, h-4);
      }
      if (landmarks.has(b.id) && w > 45 && h > 24) {
        ctx.font = 'bold 12px "Segoe UI", sans-serif';
        const lines = [''];
        for (const word of b.name.split(' ')) {
          const line = (lines.at(-1) + ' ' + word).trim();
          if (ctx.measureText(line).width > w-6) lines.push(word);
          else lines[lines.length-1] = line;
        }
        if (lines.length*15 < h && lines.every(l => ctx.measureText(l).width < w-4)) {
          lines.forEach((line,i) => text(line, x+w/2, y+h/2 + (i-(lines.length-1)/2)*15, '#48351f', 12));
        }
      }
    }
  }

  function draw() {
    if (!width || !height || !scale) return;
    ctx.lineJoin = 'round';
    terrain();
    const [from, to] = sentence?.path_span || [];
    const segment = sentence?.path_span ? path.slice(from, to + 1) : [];
    const thick = clamp(scale * 1.1, 4, 8);
    stroke(path, 'white', thick + 4);
    stroke(path, blue, thick);
    stroke(segment, teal, thick + 2);
    if (track.length) {
      ctx.setLineDash([6, 5]);
      stroke(track, '#8b43c5', 3);
      ctx.setLineDash([]);
    }
    for (const ob of obstacles) {
      if (!ob.center) continue;
      const [x, y] = screen(ob.center);
      ctx.save();
      ctx.translate(x,y);
      ctx.rotate(Math.PI / 4);
      const onPath = crossed.has(obstacleKey(ob));
      const size = onPath ? 6 : 4;
      ctx.fillStyle = onPath ? orange : '#a3aaa5';
      ctx.fillRect(-size,-size,2*size,2*size);
      ctx.strokeStyle = '#fff';
      ctx.lineWidth = 2;
      ctx.strokeRect(-size,-size,2*size,2*size);
      ctx.restore();
    }
    sentences.forEach((s, i) => {
      const p = path[s.path_span?.[1]];
      if (!p || i === sentences.length-1) return;
      const selected = i === active;
      const pos = screen(p);
      const fork = forks.some(n => n.world_pos[0] === p[0] && n.world_pos[2] === p[2]);
      if (fork) dot(pos, selected ? 14 : 12, '#fff', '#8358b1', 2.5);
      dot(pos, selected ? 11 : 9, selected ? teal : '#fff', selected ? '#fff' : blue);
      text(String(i+1), ...pos, selected ? 'white' : blue);
    });
    if (path.length) {
      const start = screen(path[0]), finish = screen(path[turn ?? path.length-1]);
      dot(start, 10, '#163f35');
      text('S', ...start);
      dot(finish, 10, '#d4503b');
      text(turn == null ? 'E' : '折', ...finish);
    }
    const pos = frame?.position || path[current];
    if (pos) {
      const [x,y] = screen(pos);
      dot([x,y], 15, '#0a8c6638', '#0a8c6655', 1);
      if (frame?.yaw != null) {
        ctx.save();
        ctx.translate(x,y);
        ctx.rotate(frame.yaw * Math.PI / 180);
        ctx.beginPath();
        ctx.moveTo(0, 13); ctx.lineTo(-9, -9); ctx.lineTo(0, -5); ctx.lineTo(9, -9);
        ctx.closePath();
        ctx.lineWidth = 2; ctx.strokeStyle = '#fff'; ctx.stroke();
        ctx.fillStyle = teal; ctx.fill();
        ctx.restore();
      } else if (current > 0 && current < path.length-1 && current !== turn && current !== to) {
        dot([x,y], 6, teal);
      }
    }
    text('N', 28, 22, '#39534a', 12);
    ctx.fillStyle = '#39534a';
    ctx.beginPath(); ctx.moveTo(28,32); ctx.lineTo(35,51); ctx.lineTo(28,47); ctx.lineTo(21,51);
    ctx.fill();
  }

  function zoom(factor, x = width/2, y = height/2) {
    const next = clamp(scale * factor, .1, 42);
    cx += (x - width/2) * (1/scale - 1/next);
    cz += (y - height/2) * (1/scale - 1/next);
    scale = next;
    focus = null;
    label.hidden = true;
    draw();
  }

  canvas.addEventListener('wheel', e => {
    e.preventDefault();
    zoom(e.deltaY < 0 ? 1.15 : 1/1.15, e.offsetX, e.offsetY);
  }, {passive:false});
  canvas.onpointerdown = e => {
    canvas.setPointerCapture(e.pointerId);
    drag = {x:e.offsetX, y:e.offsetY, cx, cz};
    label.hidden = true;
  };
  canvas.onpointermove = e => {
    if (drag) {
      cx = drag.cx - (e.offsetX-drag.x)/scale;
      cz = drag.cz - (e.offsetY-drag.y)/scale;
      focus = null;
      draw();
      return;
    }
    const x = cx + (e.offsetX - width/2)/scale, z = cz + (e.offsetY - height/2)/scale;
    const b = buildings.find(b => x >= b.min[0] && x <= b.max[0] && z >= b.min[1] && z <= b.max[1]);
    const box = bridge?.bbox_xz;
    const overBridge = box && x >= box.min[0]-.5 && x <= box.max[0]+.5 &&
      z >= box.min[1]-.5 && z <= box.max[1]+.5;
    const fork = forks.find(n => Math.hypot(x-n.world_pos[0],z-n.world_pos[2]) <= Math.max(2,6/scale));
    label.hidden = !(b || overBridge || fork);
    if (b) label.textContent = b.id + ' · ' + b.name;
    else if (overBridge) label.textContent = '水渠石桥 · ' + bridge.road_segment_id;
    else if (fork) label.textContent = 'Y 形路口 · ' + fork.node_id;
  };
  canvas.onpointerleave = () => { label.hidden = true; };
  canvas.onpointercancel = () => { drag = null; };
  canvas.onpointerup = e => {
    const click = drag && Math.hypot(e.offsetX-drag.x, e.offsetY-drag.y) < 5;
    drag = null;
    if (!click) return;
    let best = 18, idx = -1;
    (track.length ? track : path).forEach((p,i) => {
      const [x,y] = screen(p);
      const distance = Math.hypot(x-e.offsetX,y-e.offsetY);
      if (distance < best) { idx = i; best = distance; }
    });
    if (idx >= 0) {
      if (!track.length && turn != null && current > turn && idx < turn) idx = path.length - 1 - idx;
      onSeek(idx);
    }
  };
  new ResizeObserver(() => {
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    ctx.setTransform(ratio,0,0,ratio,0,0);
    if (focus) fit(focus);
    else draw();
  }).observe(canvas);

  return {
    fit, zoom,
    load(manifest, route, cues, frames) {
      [ground,gridColor] = ({snowy:['#e8f1fc','#d6e2f1'],desert:['#f8ecd4','#ebdbbc'],
        taiga:['#deeee7','#cce2d8']})[manifest?.spec?.style] || ['#e7efdf','#d9e5d3'];
      const network = manifest?.road_network;
      roads = (network?.segments || []).filter(r => r.centerline?.length);
      bridge = network?.bridge?.center ? network.bridge : null;
      forks = (network?.nodes || []).filter(n => n.junction_type === 'y_fork' && n.world_pos);
      document.querySelector('#bridge-key').hidden = !bridge;
      document.querySelector('#fork-key').hidden = !forks.length;
      obstacles = network?.obstacles || route?.obstacles || [];
      crossed = new Set((route?.obstacles || []).map(obstacleKey));
      buildings = (manifest?.buildings || []).flatMap(b => {
        const box = b.footprint_xz || b.bbox_xz;
        if (!box?.min || !box.max) return [];
        const name = b.name_en || b.building_ref || b.subcategory || '';
        const palette = /forest|tree|grove|farm|park|hill|flower/.test(name) ? ['#83a67a','#b4d2a4','#9ac18e']
          : /pond|waterfall/.test(name) ? ['#80aeba','#bbe0e7','#9cccd8']
          : name === 'house' ? ['#b69b7e','#ebd7b4','#d8c09d'] : ['#a78c78','#e4c1a5','#d2ab8c'];
        return [{id:b.instance_id, name, palette, min:box.min.map(n => n-.5), max:box.max.map(n => n+.5)}];
      });
      path = route?.path_world || [];
      turn = route?.turnaround_index;
      track = frames.map(f => f.position);
      sentences = cues;
      landmarks = new Set(cues.flatMap(s => (s.landmark_mentions || []).map(m => m.building_id)));
      current = 0;
      frame = sentence = undefined;
      label.hidden = true;
      fit('route');
    },
    update(index, cue, observation) {
      current = index;
      active = cue;
      sentence = sentences[cue];
      frame = observation;
      draw();
    }
  };
}
