/* The road network, building footprints and camera path use the recorded world
 * coordinates. Roof details and scattered vegetation are decorative map symbols. */
  const layers = new WeakMap();
  const ink = "#5058f7";
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(v, hi));
  const last = list => list[list.length - 1];

  function projection(track, w, h, unit) {
    // Keep north up in both the inset and the detailed route map.
    let west = Infinity, east = -Infinity, top = Infinity, bottom = -Infinity;
    for (const [x, z] of track.poses) {
      west = Math.min(x, west);
      east = Math.max(x, east);
      top = Math.min(z, top);
      bottom = Math.max(z, bottom);
    }
    const cx = (west + east) / 2, cz = (bottom + top) / 2;
    const dx = Math.max(1,east-west), dz = Math.max(1,bottom-top);
    const pad = Math.min(h * .19, 35 * unit);
    const scale = Math.min((w - 2*pad)/dx,(h-2*pad)/dz,9);
    const project = ([x,z]) => [w/2+(x-cx)*scale,h/2+(z-cz)*scale];
    return {project,scale};
  }

  function terrain(ctx, track, { project, scale }, w, h, unit) {
    // Draw into a small, integer-pixel surface, then scale without filtering.
    const step = 1.85 * unit;
    const image = document.createElement("canvas");
    const cols = image.width = Math.ceil(w / step);
    const rows = image.height = Math.ceil(h / step);
    const g = image.getContext("2d");
    let seed = 4973;
    const random = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296);
    const integer = n => Math.floor(random() * n);
    const pick = palette => palette[integer(palette.length)];
    const box = (color, x, y, width, height) => {
      g.fillStyle = color;
      g.fillRect(x, y, width, height);
    };
    const cell = (x, z) => project([x, z]).map(v => Math.round(v / step));
    const busy = new Uint8Array(cols * rows);
    function reserve(x, y, a, b) {
      const start = Math.max(x, 0), end = Math.min(x + a, cols);
      if (start >= end) return;
      for (let j = Math.max(y, 0); j < Math.min(rows, y + b); j++)
        busy.fill(1, j * cols + start, j * cols + end);
    }
    function open(x, y, radius) {
      for (let j = Math.max(0, y - radius); j <= Math.min(y + radius, rows - 1); j++)
        for (let i = Math.max(0, x - radius); i <= Math.min(x + radius, cols - 1); i++)
          if (busy[j * cols + i]) return false;
      return true;
    }

    const sand = track.style==='desert', snow=track.style==='snowy';
    box(sand?'#f7dfb0':snow?'#e9f3ff':'#c0e4a7', 0, 0, cols, rows);
    for (let i = 0; i < cols * rows / 78; i++) {
      const x = integer(cols), y = integer(rows);
      const turf = snow ? "#d7eaf9" : sand ? "#efd39d" : pick(["#b7dfa5", "#c9e9ac", "#b8e1a6", "#c7e8af"]);
      box(turf, x, y, 4 + integer(12), 4 + integer(8));
      box(turf, x + 2, y - 2, 4 + integer(5), 6);
    }
    for (let i = 0; i < cols * rows / 23; i++) {
      const x = integer(cols), y = integer(rows);
      box(snow ? "#fcfeff" : sand ? "#ffecc6" : pick(["#abda99", "#d3efb1", "#9ed799"]), x, y, integer(2) + 1, 1);
    }

    const roads = track.roads.map(([x, z, x1, z1, width]) =>
      [...cell(x, z), ...cell(x1, z1), Math.max(width, Math.round(width * scale / step))]
    );
    // Two passes keep the filled junctions seamless, even on diagonal roads.
    for (const border of [1, 0]) {
      for (const [x, y, x1, y1, width] of roads) {
        const r = Math.floor(width / 2) + border;
        const across = width + border * 2;
        const color = snow ? (border?"#8da9c7":"#b6cce3") : border ? "#d6cb9c" : "#ffefcb";
        const stamp = (a, b, u, v) => {
          box(color, a, b, u, v);
          if (border) reserve(a, b, u, v);
        };
        const dx = x1 - x, dy = y1 - y;
        if (dx === 0 || dy === 0) {
          stamp(Math.min(x, x1) - r, Math.min(y, y1) - r, Math.abs(dx) + across, Math.abs(dy) + across);
        } else {
          const n = Math.max(Math.abs(dx), Math.abs(dy));
          for (let i = 0; i <= n; i++)
            stamp(x + Math.round(dx * i / n) - r, y + Math.round(dy * i / n) - r, across, across);
        }
      }
    }

    const foliage = [
      ["#479b78", "#67b77c", "#8dd690"], ["#479878", "#59b487", "#85cf99"],
      ["#549e71", "#72c27b", "#9adc88"], ["#57a071", "#7bc47b", "#abe68d"]
    ];
    function tree(x, y, radius) {
      if (!open(x, y, radius)) return;
      const [deep, leaf, light] = snow ? ["#6695a4", "#9bc6d4", "#eef8ff"] : pick(foliage);
      const r = radius, n = 2 * r + 1;
      box(snow?"#c7dced":sand?"#e3ba7c":"#94c68b", x - r + 2, y - r + 2, n - 1, n - 1);
      box(deep, x - r + 1, y - r, n - 2, n);
      box(deep, x - r, y - r + 1, n, n - 2);
      box(leaf, x - r, y - r + 1, n - 1, n - 3);
      box(leaf, x - r + 1, y - r, n - 3, n - 1);
      box(light, x - r + 1, y - r, r, 1);
      box(light, x - r, y - r + 1, r - 1, r - 1);
      reserve(x - r + 1, y - r + 1, n - 2, n - 2);
    }

    const roofs = [
      ["#ae6047", "#df8253", "#ffb36a", "#ffd794"],
      ["#99634d", "#ca8053", "#eaa564", "#ffda95"],
      ["#b2644e", "#e67758", "#fb9967", "#ffd68c"],
      ["#557888", "#6599a3", "#89bcbc", "#cbe6d1"],
      ["#866856", "#bb8563", "#dbab72", "#ffe2a6"],
      ["#487d78", "#49a296", "#78c4a1", "#bbebbb"]
    ];
    function house(x, y, a, b, type) {
      const colors = type === "pavilion" || type === "greenhouse" ? roofs[5] : pick(roofs);
      const [edge, dark, bright, trim] = colors;
      const ridge = y + Math.floor(b * 0.44);
      box(snow?"#b3c9e4":sand?"#d4ac79":"#8db881", x + 2, y + 2, a, b);
      box("#a27754", x + 1, y + 1, a - 2, b);
      box("#ffe1a5", x + 1, y + b - 2, a - 2, 2);
      for (let col = x + 2; col < x + a - 1; col += 4)
        box("#9a7156", col, y + b - 2, 1, 2);
      box(edge, x, y, a, b - 1);
      box(dark, x + 1, y, a - 2, b - 2);
      box(bright, x + 1, y, a - 2, ridge - y);
      box(trim, x + 1, y, a - 2, 1);
      box(edge, x + 1, ridge, a - 2, 1);
      box(bright, x + 1, ridge - 1, a - 2, 1);
      for (let col = x + 2; col < x + a - 1; col += 3) {
        if (type === "greenhouse") box("#b9e6d5", col, y + 1, 1, b - 3);
        else {
          box(dark, col, y + 1, 1, 1);
          box(bright, col, ridge + 1, 1, 1);
        }
      }
      if (a > 10 && b > 7 && type !== "greenhouse") {
        box(edge, x + a - 5, y - 1, 2, 4);
        box("#ffe0ae", x + a - 5, y - 1, 2, 1);
      }
    }
    function waterfall(x, y, a, b) {
      const mx = x + Math.floor(a / 2), my = y + Math.floor(b / 2);
      box("#94be8d", x + 1, y + 2, a, b - 1);
      box("#82969b", x, y + 2, a, b - 3);
      box("#abb9ad", x + 2, y, a - 4, b - 1);
      box("#dce0c7", x + 2, y, a - 5, 1);
      box("#819799", x + 1, my - 1, a - 3, 2);
      const span = Math.max(2, Math.floor(a / 4));
      box("#469bb5", mx - span, y + 1, 2 * span, b - 1);
      box("#82d8f3", mx - span + 1, y + 1, span, b - 2);
      box("#62bee4", x + 1, my + 1, a - 2, y + b - my - 1);
      box("#caedf4", mx - span, my + 1, 2 * span, 1);
      box("#b4eef4", x + 2, y + b - 2, span, 1);
    }
    function tower(x, y, a, b) {
      const r = Math.max(2, Math.floor(a * 0.25));
      const cx = x + Math.floor(a / 2);
      box("#88b884", cx - r + 2, y + 2, 2 * r, b);
      box("#fff8da", cx - r, y + 1, 2 * r, b - 1);
      for (let row = y + 3; row < y + b; row += 5)
        box("#e5644a", cx - r, row, 2 * r, 2);
      box("#536878", cx - r, y + 2, 2 * r, 1);
      box("#f7774d", cx - r - 1, y, 2 * r + 2, 2);
      box("#ae5948", cx - 1, y - 1, 2, 1);
    }

    for (const [x0, z0, x1, z1, type] of track.sites) {
      const [ax, ay] = cell(x0, z0), [bx, by] = cell(x1, z1);
      const a = Math.max(6, Math.round(Math.abs(ax - bx) * 0.69));
      const b = Math.max(6, Math.round(Math.abs(ay - by) * 0.65));
      const x = Math.round((ax + bx - a) / 2), y = Math.round((ay + by - b) / 2);
      if (x > cols || y > rows || x + a < 0 || y + b < 0) continue;
      if (["orchard", "mini_forest", "bamboo_grove", "pocket_park"].includes(type)) {
        for (let i = 0; i < a * b / 9; i++) tree(x + integer(a), y + integer(b), 2 + integer(2));
        continue;
      }
      reserve(x - 1, y - 1, a + 3, b + 3);
      if (type === "waterfall_rockery" || type === "pond") waterfall(x, y, a, b);
      else if (type === "lighthouse") tower(x, y, a, b);
      else if (type === "sports_field" || type === "farm") {
        box("#88b16e", x, y, a, b);
        for (let j = 1; j < b - 1; j += 3) box("#d9df85", x + 1, y + j, a - 2, 2);
      } else if (type === "boulder_cluster" || type === "statue") {
        box("#849795", x + 1, y + 1, a - 1, b - 1);
        box("#b3c2b5", x, y, a - 1, b - 1);
        box("#e9e4c5", x, y, a - 1, 1);
      } else house(x, y, a, b, type);
    }
    for (let cluster = 0; !sand && !snow && cluster < cols * rows / 285; cluster++) {
      const x = integer(cols), y = integer(rows), count = 3 + integer(5);
      for (let i = 0; i < count; i++) tree(x + integer(17) - 8, y + integer(13) - 6, 2 + integer(2));
    }
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(image, 0, 0, cols * step, rows * step);
  }

  function drawFlag(g, x, y, unit, roundtrip) {
    g.save();
    g.translate(x, y);
    g.scale(unit, unit);
    const foot = roundtrip ? -8 : 0;
    g.beginPath();
    g.moveTo(0, foot);
    g.lineTo(0, foot - 20);
    g.lineTo(15, foot - 20);
    g.lineTo(11, foot - 14);
    g.lineTo(15, foot - 9);
    g.lineTo(0, foot - 9);
    g.closePath();
    g.lineJoin = "round";
    g.lineWidth = 4;
    g.strokeStyle = "#fff";
    g.stroke();
    g.fillStyle = "#fc6348";
    g.fill();
    g.fillStyle = "#833c39";
    g.fillRect(-1, foot - 20, 2, 20);
    g.restore();
  }

  function baseLayer(track, key, width, height, ratio) {
    const image = document.createElement("canvas");
    image.width = Math.round(width * ratio);
    image.height = Math.round(height * ratio);
    const g = image.getContext("2d");
    g.scale(ratio, ratio);
    const unit = clamp(Math.min(width / 365, height / 185) ** 0.55, 0.74, 1.55);
    const view = projection(track, width, height, unit);
    terrain(g, track, view, width, height, unit);
    const points = track.poses.map(view.project);
    g.beginPath();
    points.forEach(([x, y]) => g.lineTo(x, y));
    g.lineJoin = "round";
    g.lineCap = "round";
    g.strokeStyle = "#fff";
    g.lineWidth = 8.2 * unit;
    g.stroke();
    g.strokeStyle = ink;
    g.lineWidth = 4.8 * unit;
    g.stroke();
    g.beginPath();
    g.arc(...points[0], 4.5 * unit, 0, 2 * Math.PI);
    g.fillStyle = "#fff";
    g.fill();
    g.lineWidth = 2.6 * unit;
    g.stroke();
    {
      for(const i of track.turns) {
        g.beginPath();g.arc(...points[i],4.2*unit,0,Math.PI*2);g.fill();g.stroke();
      }
    }
    for (const i of track.obstacles) {
      if (!points[i]) continue;
      g.fillStyle='#ef8125';
      g.beginPath(); g.arc(...points[i],4.8*unit,0,2*Math.PI);g.fill();
      g.strokeStyle='white';g.lineWidth=1.5;g.stroke();
    }
    drawFlag(g, ...(points[track.turnaround] || last(points)), unit, false);
    return { image, points, unit, key, width, height, ratio };
  }

export function drawMini(canvas, track, frame, yaw) {
    const key = track;
    if (!track || !canvas) return;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    const ratio = clamp(window.devicePixelRatio || 1, 1, 3);
    let bg = layers.get(canvas);
    if (!bg || bg.key !== key || bg.width !== w || bg.height !== h || bg.ratio !== ratio) {
      bg = baseLayer(track, key, w, h, ratio);
      canvas.width = bg.image.width;
      canvas.height = bg.image.height;
      layers.set(canvas, bg);
    }
    const position=clamp(frame,0,bg.points.length-1), f=position-Math.floor(position);
    const a=bg.points[Math.floor(position)], b=bg.points[Math.ceil(position)];
    const x=a[0]+f*(b[0]-a[0]), y=a[1]+f*(b[1]-a[1]);
    const angle = yaw * Math.PI / 180 + Math.PI;
    const g = canvas.getContext("2d");
    g.drawImage(bg.image, 0, 0);
    g.save();
    g.scale(ratio, ratio);
    g.translate(x, y);
    g.rotate(angle);
    g.scale(bg.unit, bg.unit);
    g.beginPath();
    g.moveTo(0, -12);
    g.lineTo(8, 8);
    g.lineTo(0, 5);
    g.lineTo(-8, 8);
    g.closePath();
    g.lineJoin = "round";
    g.lineWidth = 4.5;
    g.strokeStyle = "#fff";
    g.shadowColor = "rgba(31,43,92,.36)";
    g.shadowBlur = 4 * ratio;
    g.stroke();
    g.shadowBlur = 0;
    g.fillStyle = "#383deb";
    g.fill();
    g.restore();
}
