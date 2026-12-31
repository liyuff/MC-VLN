/* Offline preview of a generated VX01 surface mesh. Units are world blocks,
 * yaw is in degrees, and the 70° field of view is vertical. */
  const vertex = `#version 300 es
precision highp float;
layout(location=0) in vec3 blockPos;
layout(location=1) in vec2 faceKind;
layout(location=2) in vec3 rgb;
layout(location=3) in float shape;
uniform vec3 eye;
uniform vec2 heading;
uniform float aspect;
out vec2 uv;
out vec3 relative;
flat out vec3 shade;
flat out int kind;
flat out int face;
const vec2 corners[4] = vec2[4](vec2(0.,0.), vec2(1.,0.), vec2(0.,1.), vec2(1.,1.));
const float sun[6] = float[6](.93,.77,.63,1.045,.98,.84);
void main(){
  face = int(faceKind.x);
  kind = int(faceKind.y);
  uv = corners[gl_VertexID];
  if (face==1 || face==3 || face==4) uv.x=1.-uv.x;
  float side = float(face % 2);
  vec3 local = face<2 ? vec3(side,uv.y,uv.x)
    : face<4 ? vec3(uv.x,side,uv.y) : vec3(uv,side);
  if (shape==1.) local.y *= .5;
  if (shape==2.) local.y = .5+.5*local.y;
  if (shape==3.) local.xz = .32+.36*local.xz;
  if (shape==4.) local.z = .425+.15*local.z;
  if (shape==5.) local.x = .425+.15*local.x;
  if (shape==6.) local.y *= .1;
  if (shape==7.) { local.xz = .25+.5*local.xz; local.y *= .67; }
  relative = blockPos + local - eye;
  float depth = dot(relative.xz, heading);
  float right = dot(relative.xz, vec2(-heading.y,heading.x));
  // Perspective, near=0.04 and far=192.
  gl_Position=vec4(1.428148*right/aspect,1.428148*relative.y,
                   depth*1.00041675-.08001667,depth);
  shade = rgb * (kind==7 ? 1. : sun[face]);
}`;

  const fragment = `#version 300 es
precision highp float;
in vec2 uv;
in vec3 relative;
flat in vec3 shade;
flat in int kind;
flat in int face;
uniform vec3 eye;
out vec4 color;
float rand(vec3 p) {
  p=fract(p*vec3(.1031,.103,.0973));
  p+=dot(p,p.yzx+33.33);
  return fract((p.x+p.y)*p.z);
}
void main(){
  vec3 pos = relative + eye;
  vec2 tile = floor(uv*16.);
  float grain=rand(floor(pos*16.));
  float variation=rand(floor(pos+.001));
  vec3 tint=shade;
  float strength=.1;
  if (kind==1 || kind==2) strength=.22;
  if (kind==1 && face!=3 && uv.y<.75) tint=vec3(.55,.37,.22);
  if (kind==2 && grain<.15) tint*=.74;
  if (kind==3) {
    if(mod(tile.y,4.)==0.) tint*=.8;
    if(mod(tile.x+8.*floor(tile.y/4.),16.)==0.) tint*=.88;
  }
  if (kind==4) {
    if(mod(tile.y,8.)==0. || mod(tile.x+8.*floor(tile.y/8.),16.)==0.)
      tint=mix(tint,vec3(.74,.73,.69),.58);
  }
  if (kind==5) {
    if(min(min(tile.x,tile.y),min(15.-tile.x,15.-tile.y))>0.){
      if(mod(tile.x-tile.y+16.,13.)>1.) discard;
      tint=mix(tint,vec3(.98),.46);
    } else tint*=.94;
    strength=.015;
  }
  if (kind==6) {
    tint *= .94 + .14*rand(floor(pos*vec3(4.,8.,6.)));
    strength=.035;
  }
  if (kind==8){
    if(face==3) discard;
    if(tile.y<9.){
      if(abs(tile.x-8.)>1. && (abs(tile.x-8.)>4. || tile.y!=4.)) discard;
      tint=vec3(.29,.61,.22);
    } else if(abs(tile.x-8.)>5.) discard;
  }
  if (kind==9) {
    strength=.055;
    if(tile.x==0. || tile.y==0.) tint*=.91;
  }
  if (kind==10) {
    tint*=.64+.27*rand(vec3(tile.x,1.,2.));
  }
  tint *= 1.+strength*(grain-.5)+.055*(variation-.5);
  float fog = smoothstep(21.,104.,length(relative));
  color=vec4(mix(tint,vec3(.793,.882,.976),fog*.94),1.);
}`;

  const skyVertex = `#version 300 es
out vec2 ndc;
void main(){
  ndc=vec2(gl_VertexID==1 ? 3. : -1.,gl_VertexID==2 ? 3. : -1.);
  gl_Position=vec4(ndc,1.,1.);
}`;
  const skyFragment = `#version 300 es
precision highp float;
in vec2 ndc;
uniform vec2 heading;
uniform float aspect;
out vec4 color;
void main(){
  vec3 horizon=vec3(.793,.882,.976);
  vec3 sky=mix(horizon,vec3(.355,.628,.977),smoothstep(-.16,1.1,ndc.y));
  vec2 dir=heading*1.428148+vec2(-heading.y,heading.x)*ndc.x*aspect;
  vec2 cloud=floor(dir/max(.06,ndc.y)*22.);
  float pattern=sin(cloud.x*.081)+cos(cloud.y*.145)+sin((cloud.y+cloud.x)*.112);
  if(pattern>1.69 && ndc.y>.18)
    sky=mix(sky,vec3(.99),.51*smoothstep(.18,.65,ndc.y));
  color=vec4(sky,1.);
}`;

export function createVoxelView(canvas, arrayBuffer) {
    const header = new DataView(arrayBuffer);
    const faces = header.getUint32(4, true);
    if (header.getUint32(0, false) !== 0x56583031 || !faces || arrayBuffer.byteLength !== 8 + 12 * faces)
      throw new Error("Invalid voxel scene");
    const gl = canvas.getContext("webgl2", { alpha: false, antialias: true, preserveDrawingBuffer: true });
    if (!gl) throw new Error("WebGL 2 unavailable");
    const cleanup = [];
    let disposed = false;

    function dispose() {
      if (disposed) return;
      disposed = true;
      gl.bindVertexArray(null);
      gl.bindBuffer(gl.ARRAY_BUFFER, null);
      gl.useProgram(null);
      for (const release of cleanup.reverse()) release();
    }
    function program(v, f) {
      const p = gl.createProgram();
      cleanup.push(() => gl.deleteProgram(p));
      for (const [type, src] of [[gl.VERTEX_SHADER, v], [gl.FRAGMENT_SHADER, f]]) {
        const shader = gl.createShader(type);
        gl.shaderSource(shader, src);
        gl.compileShader(shader);
        const compiled = gl.getShaderParameter(shader, gl.COMPILE_STATUS);
        if (compiled) gl.attachShader(p, shader);
        const error = compiled ? null : gl.getShaderInfoLog(shader);
        gl.deleteShader(shader);
        if (!compiled) throw new Error(error || "Shader failed");
      }
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
      return { p, eye: gl.getUniformLocation(p, "eye"), aspect: gl.getUniformLocation(p, "aspect"),
        heading: gl.getUniformLocation(p, "heading") };
    }
    try {
      const world = program(vertex, fragment), sky = program(skyVertex, skyFragment);
      const vao = gl.createVertexArray();
      cleanup.push(() => gl.deleteVertexArray(vao));
      gl.bindVertexArray(vao);
      const buffer = gl.createBuffer();
      cleanup.push(() => gl.deleteBuffer(buffer));
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, new Uint8Array(arrayBuffer, 8), gl.STATIC_DRAW);
      function field(index, size, offset, type = gl.UNSIGNED_BYTE, normalized = false) {
        gl.enableVertexAttribArray(index);
        gl.vertexAttribPointer(index, size, type, normalized, 12, offset);
        gl.vertexAttribDivisor(index, 1);
      }
      field(0, 3, 0, gl.SHORT);
      field(1, 2, 6);
      field(2, 3, 8, gl.UNSIGNED_BYTE, true);
      field(3, 1, 11);
      gl.bindVertexArray(null);
      function draw(x, y, z, yawDegrees) {
        if (disposed) return;
        if (gl.isContextLost()) throw new Error("WebGL context lost");
        const dpr = Math.min(1.5, window.devicePixelRatio || 1, 1600 / Math.max(1,canvas.clientWidth));
        const w = Math.max(1, Math.round(canvas.clientWidth * dpr));
        const h = Math.max(1, Math.round(canvas.clientHeight * dpr));
        if (w !== canvas.width || h !== canvas.height) {
          canvas.width = w;
          canvas.height = h;
        }
        gl.viewport(0, 0, w, h);
        const yaw = yawDegrees * Math.PI / 180;
        const setCamera = obj => {
          gl.useProgram(obj.p);
          gl.uniform1f(obj.aspect, w / h);
          gl.uniform2f(obj.heading, -Math.sin(yaw), Math.cos(yaw));
        };
        gl.clear(gl.DEPTH_BUFFER_BIT);
        gl.disable(gl.DEPTH_TEST);
        gl.disable(gl.CULL_FACE);
        setCamera(sky);
        gl.drawArrays(gl.TRIANGLES, 0, 3);
        setCamera(world);
        gl.uniform3f(world.eye, x, y + 1.62, z);
        gl.bindVertexArray(vao);
        gl.enable(gl.DEPTH_TEST);
        gl.enable(gl.CULL_FACE);
        gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, faces);
        gl.bindVertexArray(null);
      }
      return { draw, dispose };
    } catch (error) {
      dispose();
      throw error;
    }
}
