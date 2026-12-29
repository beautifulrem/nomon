// A field of stones lit by one sun. Every pixel walks the field once to find the
// stone it sees, and once more towards the sun to find out whether it is lit.
export const GRID = 256;
export const PIT = 11; // deepest a stone can be pressed below the ground
const BLOCK = 8, OVERSHOOT = 2.4;

const VERT = `#version 300 es
void main(){ gl_Position = vec4(vec2(gl_VertexID << 1 & 2, gl_VertexID & 2) * 2. - 1., 0, 1); }`;

const FRAG = `#version 300 es
precision highp float;
uniform highp sampler2D field;  // height of every stone
uniform highp sampler2D blocks; // tallest and lowest stone in every ${BLOCK} x ${BLOCK} block
uniform highp sampler2D around; // r height, g dark stone, ba slope of the water
uniform bool waves;
uniform vec2 res;
uniform vec3 eye, right, up, fwd;
uniform vec3 sun, sunColor, skyColor, hazeColor;
uniform vec3 lamp, lampColor;
uniform float top, lens, soft, time, samples, far;
out vec4 color;

const float G = ${GRID}., B = ${BLOCK}., RAYS = 3., PIT = ${PIT}.;

float hash(vec2 p){ p = fract(p * vec2(.1031, .1030)); p += dot(p, p.yx + 33.33); return fract((p.x + p.y) * p.x); }

// Distance along the ray to the first stone, and which way it faces.
bool walk(vec3 o, vec3 d, int limit, out float t, out vec3 n){
  d = mix(d, vec3(1e-6), equal(d, vec3(0)));  // a ray along an axis has no inverse
  vec3 inv = 1. / d;
  vec3 lo = (vec3(0, -PIT, 0) - o) * inv, hi = (vec3(G, top, G) - o) * inv;
  vec3 a = min(lo, hi), b = max(lo, hi);
  t = max(max(a.x, a.z), max(a.y, 0.));
  float end = min(b.x, b.z);
  n = a.y > max(a.x, a.z) ? vec3(0, 1, 0) : a.x > a.z ? vec3(-sign(d.x), 0, 0) : vec3(0, 0, -sign(d.z));
  if (t > 0. && o.y + d.y * t < -1e-3) return false;  // met the open ground first
  vec2 ahead = max(sign(d.xz), 0.);
  for (int i = 0; i < limit && t < end; i++) {
    vec2 p = o.xz + d.xz * t + sign(d.xz) * 2e-3;
    ivec2 c = ivec2(floor(p));
    if (any(lessThan(c, ivec2(0))) || any(greaterThanEqual(c, ivec2(int(G))))) return false;
    float y = o.y + d.y * t;
    if (d.y > 0. && y > top) return false;

    // Cross a whole block at once when the ray passes above everything in it.
    vec2 range = texelFetch(blocks, c / int(B), 0).rg;
    vec2 exits = ((floor(p / B) + ahead) * B - o.xz) * inv.xz;
    float leave = min(exits.x, exits.y);
    if (min(y, o.y + d.y * leave) <= range.r) {
      float h = range.r;
      if (range.g < range.r) {
        h = texelFetch(field, c, 0).r;
        exits = (vec2(c) + ahead - o.xz) * inv.xz;
        leave = min(exits.x, exits.y);
      }
      if (y < h - 1e-3) {
        // At a corner the last line crossed may lie inside the wall; then it was the other one.
        ivec2 before = c - ivec2(sign(d.xz) * abs(n.xz));
        if (n.y == 0. && texelFetch(field, clamp(before, 0, int(G) - 1), 0).r > y) n = n.x != 0. ? vec3(0, 0, -sign(d.z)) : vec3(-sign(d.x), 0, 0);
        return true;
      }
      if (d.y < 0. && o.y + d.y * leave < h) { t = (h - o.y) * inv.y; n = vec3(0, 1, 0); return true; }
    }
    t = leave;
    n = exits.x < exits.y ? vec3(-sign(d.x), 0, 0) : vec3(0, 0, -sign(d.z));
  }
  return false;
}

vec3 look(vec2 frag, float seed){
  vec2 uv = (frag * 2. - res) / res.y;
  vec3 d = normalize(fwd * lens + right * uv.x + up * uv.y);
  float t; vec3 n;
  if (!walk(eye, d, 260, t, n)) {
    if (d.y > -1e-3) return hazeColor;
    t = -eye.y / d.y;
    n = vec3(0, 1, 0);
  }
  vec3 p = eye + d * t;
  vec3 normal = n;
  if (waves && n.y > 0.) {
    vec2 tilt = textureLod(around, p.xz / G, 0.).ba - 128. / 255.;
    // A high sun flattens the light. Let the sloping faces catch more of the sky.
    tilt *= 1. + 2.5 * sun.y;
    normal = normalize(vec3(tilt.x, 1., tilt.y));
  }

  // The sun is a disc, so a shadow softens with distance from what casts it.
  float facing = max(dot(normal, sun), 0.), lit = 0.;
  if (facing > 0.) {
    vec3 side = normalize(cross(sun, vec3(0, 1, .01))), over = cross(side, sun);
    float turn = 6.2831853 * hash(frag + seed);
    for (float i = 0.; i < RAYS; i++) {
      float r = soft * sqrt((i + fract(hash(frag.yx + seed) + i * .618)) / RAYS), w = turn + i * 2.4;
      vec3 ray = normalize(sun + (side * cos(w) + over * sin(w)) * r), ns;
      float ts;
      if (ray.y > 0. && !walk(p + n * .02, ray, 200, ts, ns)) lit += 1. / RAYS;
    }
  }

  vec2 front = p.xz + n.xz * .5;
  ivec2 cell = ivec2(floor(p.xz - n.xz * .5));
  float open = 1., dark = 0.;
  if (all(greaterThan(front, vec2(0))) && all(lessThan(front, vec2(G)))) {
    float near = textureLod(around, front / G, 2.).r * (top + PIT) - PIT, wide = textureLod(around, front / G, 4.).r * (top + PIT) - PIT;
    open = 1. / (1. + .55 * max(near - p.y, 0.) + .12 * max(wide - p.y, 0.));
    if (n.y < .5) open *= .55 + .45 * smoothstep(0., 5., p.y - near * .5);
    dark = texelFetch(around, cell, 0).g;
  }
  float fine = exp(-t * .0035);
  // Raised stones are a little paler, so an edge without a shadow still shows.
  float albedo = .80 + .13 * smoothstep(0., 6., p.y) + (hash(vec2(cell)) - .5) * .045 * fine + (hash(floor(p.xz * 9.) + n.xz * 7.) - .5) * .03 * fine;
  albedo = mix(albedo, .045, dark);
  vec3 bounce = sunColor * max(sun.y, 0.) * .10 * (1. - n.y);
  vec3 warm = vec3(0);
  vec3 l = lamp - p;
  float away = length(l), glow = max(dot(normal, l / away), 0.) * max(1. / (1. + away * away / 700.) - .05, 0.); // dark beyond 115 stones
  if (glow * lampColor.r > 0.) {
    vec3 ray = normalize(l / away + (vec3(hash(frag + seed), hash(frag.yx + seed), hash(frag + 9. + seed)) - .5) * .07), ns;
    float ts;
    if (!walk(p + n * .02, ray, 160, ts, ns) || ts > away) warm = lampColor * glow;
  }
  vec3 c = albedo * (warm + sunColor * facing * lit + skyColor * open * (.62 + .38 * n.y) + bounce);
  if (waves) c = mix(c, skyColor * albedo, min(.5, length(normal - n) * sun.y * 1.3));
  return mix(c, hazeColor, 1. - exp(-max(t / far - 1.15, 0.) * .55));
}

void main(){
  vec3 c = look(gl_FragCoord.xy + (samples > 1. ? vec2(-.25, .25) : vec2(0)), time);
  if (samples > 1.) c = (c + look(gl_FragCoord.xy + vec2(.25, -.25), time + 17.)) * .5;
  c = pow(1. - exp(-c * 1.55), vec3(1. / 2.2));
  c += (hash(gl_FragCoord.xy + time) - .5) * .028;
  color = vec4(c, 1);
}`;

function program(gl) {
  const p = gl.createProgram();
  for (const [type, src] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, FRAG]]) {
    const s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    gl.attachShader(p, s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
  }
  gl.linkProgram(p);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
  return p;
}

// How far a stone has come up: past its height, then back, so it settles flush.
function rise(progress, when) {
  const t = Math.min(1, Math.max(0, (progress * 1.35 - when) / 0.35)) - 1;
  return 1 + t * t * ((OVERSHOOT + 1) * t + OVERSHOOT);
}

// Keep the outer texels flat. The two signed slopes share the height and shade texture.
function slopes(around, wave) {
  for (let z = 1; z < GRID - 1; z++) {
    for (let i = z * GRID + 1, end = i + GRID - 2; i < end; i++) {
      around[i * 4 + 2] = 128 + (wave[i - 1] - wave[i + 1]) * 192;
      around[i * 4 + 3] = 128 + (wave[i - GRID] - wave[i + GRID]) * 192;
    }
  }
}

export function createRenderer(canvas) {
  const gl = canvas.getContext("webgl2", { antialias: false, alpha: false, powerPreference: "high-performance" });
  if (!gl) return null;
  const p = program(gl), at = {};
  gl.useProgram(p);
  for (let i = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS); i--; ) {
    const { name } = gl.getActiveUniform(p, i);
    at[name] = gl.getUniformLocation(p, name);
  }
  gl.bindVertexArray(gl.createVertexArray());

  const side = GRID / BLOCK;
  const field = new Float32Array(GRID * GRID), blocks = new Float32Array(side * side * 2), around = new Uint8ClampedArray(GRID * GRID * 4);
  around.fill(128);
  const uploads = [
    ["field", GRID, gl.R32F, gl.RED, gl.FLOAT, field, 1],
    ["blocks", side, gl.RG32F, gl.RG, gl.FLOAT, blocks, 1],
    ["around", GRID, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, around, 9],
  ].map(([name, size, internal, format, type, data, levels], unit) => {
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.texStorage2D(gl.TEXTURE_2D, levels, internal, size, size);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, levels > 1 ? gl.LINEAR_MIPMAP_LINEAR : gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, levels > 1 ? gl.LINEAR : gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.uniform1i(at[name], unit);
    return () => {
      gl.activeTexture(gl.TEXTURE0 + unit);
      gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, size, size, format, type, data);
      if (levels > 1) gl.generateMipmap(gl.TEXTURE_2D);
    };
  });

  let top = 1;
  return {
    // Layers are { scene, height, progress }; water holds loose waves over them;
    // posts are square stones of { x, z, half, height } standing on top.
    lay(layers, water, posts) {
      const parts = layers.map(({ scene, height, progress }) => ({
        scene,
        rises: Float32Array.from({ length: 256 }, (_, g) => (rise(progress, g / 255) * height) / 255),
      }));
      for (let b = 0; b < blocks.length; b += 2) { blocks[b] = -PIT; blocks[b + 1] = 1e3; }
      top = 0.5;
      for (let i = 0; i < field.length; i++) {
        let h = water.relief[i], dark = 0;
        for (const { scene, rises } of parts) {
          if (!scene[i * 4]) continue;
          const r = rises[scene[i * 4 + 1]];
          h += scene[i * 4] * r;
          if (r > 0) dark = Math.max(dark, scene[i * 4 + 2]);
        }
        const x = i % GRID, z = (i / GRID) | 0;
        for (const p of posts) if (Math.abs(x + 0.5 - p.x) < p.half && Math.abs(z + 0.5 - p.z) < p.half) h += p.height;
        field[i] = h = Math.max(h, -PIT);
        around[i * 4 + 1] = dark;
        const b = (((z / BLOCK) | 0) * side + ((x / BLOCK) | 0)) * 2;
        if (h > blocks[b]) blocks[b] = h;
        if (h < blocks[b + 1]) blocks[b + 1] = h;
        if (h > top) top = h;
      }
      for (let i = 0; i < field.length; i++) around[i * 4] = Math.floor(((field[i] + PIT) / (top + PIT)) * 255);
      gl.uniform1i(at.waves, water.live);
      if (water.live) slopes(around, water.surface);
      uploads.forEach((upload) => upload());
    },
    draw(uniforms) {
      gl.viewport(0, 0, canvas.width, canvas.height);
      for (const [name, v] of Object.entries({ res: [canvas.width, canvas.height], top: top + 0.01, ...uniforms })) {
        if (typeof v === "number") gl.uniform1f(at[name], v);
        else gl[`uniform${v.length}fv`](at[name], v);
      }
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    },
  };
}

const sub = (a, b) => a.map((v, i) => v - b[i]);
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const unit = (a) => a.map((v) => v / Math.hypot(...a));

// Azimuth 0 looks from the south (screen bottom), 90 from the east.
export function direction(azimuth, elevation) {
  const a = (azimuth * Math.PI) / 180, e = (elevation * Math.PI) / 180;
  return [Math.cos(e) * Math.sin(a), Math.sin(e), Math.cos(e) * Math.cos(a)];
}

export function camera({ x, z, azimuth, elevation, distance, lens, shiftX = 0, shiftY = 0 }) {
  const from = direction(azimuth, elevation);
  const fwd = from.map((v) => -v), right = unit(cross(fwd, [0, 1, 0])), up = cross(right, fwd);
  // Shift the target off the middle of the frame, measured in half screen heights.
  const slide = right.map((r, i) => (-(r * shiftX + up[i] * shiftY) * distance) / lens);
  const eye = [x, 0, z].map((v, i) => v + from[i] * distance + slide[i]);
  return {
    eye, fwd, right, up, lens,
    project(p, w, h) {
      const v = sub(p, eye), d = dot(v, fwd);
      return [w / 2 + ((dot(v, right) / d) * lens * h) / 2, h / 2 - ((dot(v, up) / d) * lens * h) / 2];
    },
    // Where the ray through a screen point meets the ground.
    ground(px, py, w, h) {
      const u = (px * 2 - w) / h, v = (h - py * 2) / h;
      const d = fwd.map((f, i) => f * lens + right[i] * u + up[i] * v), t = -eye[1] / d[1];
      return t > 0 ? [eye[0] + d[0] * t, eye[2] + d[2] * t] : null;
    },
  };
}
