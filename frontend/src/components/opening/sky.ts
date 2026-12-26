import { CLOUDS, COMPOSE } from "./shaders";
import { clamp, inOut, out, ramp, TL, type Clock } from "./timeline";

const VERTEX =
  "#version 300 es\nvoid main(){gl_Position=vec4(vec2(gl_VertexID%2,gl_VertexID/2)*4.-1.,0,1);}";

// Wordmark layout, in cap heights.
const WIDTHS = [0.8, 0.6, 0.83, 1.03, 0.635, 1.03];
const GAPS = [0.36, 0.27, 0.25, 0.34, 0.27, 0];
const WORD = [...WIDTHS, ...GAPS].reduce((a, b) => a + b);
const X = WIDTHS.map(
  (_, i) => WIDTHS.slice(0, i).reduce((a, w, j) => a + w + GAPS[j], 0) - WORD / 2,
);

const FRAME_BUDGET_MS = 11;
const MAX_CLOUDS = 432; // height in pixels the clouds are drawn at
const MIN_CLOUDS = 208;

/** Height of the wordmark's capitals in CSS pixels; the tagline is set from it too. */
export const capHeight = (w: number, h: number) =>
  Math.min(w * 0.82, w * 0.54 + 110, h * 1.25) / WORD;

/** How far below the middle the tagline starts, in cap heights. */
export const TAGLINE_DROP = 1.22;

export type Sky = { draw(clock: Clock): void; resize(): void };

function random(seed: number) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let z = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    z = (z + Math.imul(z ^ (z >>> 7), 61 | z)) ^ z;
    return ((z ^ (z >>> 14)) >>> 0) / 4294967296;
  };
}

const pause = () => new Promise((resolve) => setTimeout(resolve));

/** Tiling 3D billow noise (inverted Worley, two octaves), the raw material of the clouds. Pauses so typing never waits. */
async function billows(N: number): Promise<Float32Array> {
  const vol = new Float32Array(N ** 3);
  const rand = random(11);
  for (const [cells, amp] of [
    [4, 0.62],
    [8, 0.38],
  ]) {
    // Feature points, padded by one wrapped cell on every side so the search below needs no modulo.
    const seed = Float32Array.from({ length: cells ** 3 * 3 }, rand);
    const k = cells / N;
    const S = cells + 2;
    const pts = new Float32Array(S ** 3 * 3);
    const wrap = (v: number) => (v - 1 + cells) % cells;
    for (let z = 0, i = 0; z < S; z++)
      for (let y = 0; y < S; y++)
        for (let x = 0; x < S; x++, i += 3) {
          const j = 3 * ((wrap(z) * cells + wrap(y)) * cells + wrap(x));
          pts[i] = x - 1 + seed[j];
          pts[i + 1] = y - 1 + seed[j + 1];
          pts[i + 2] = z - 1 + seed[j + 2];
        }
    for (let z = 0, o = 0; z < N; z++) {
      if (z % 4 === 0) await pause();
      for (let y = 0; y < N; y++)
        for (let x = 0; x < N; x++, o++) {
          const [fx, fy, fz] = [x * k, y * k, z * k];
          const [cx, cy, cz] = [fx | 0, fy | 0, fz | 0];
          let m = 1;
          for (let c = cz; c < cz + 3; c++)
            for (let b = cy; b < cy + 3; b++)
              for (let i = 3 * ((c * S + b) * S + cx), e = i + 9; i < e; i += 3) {
                const dx = pts[i] - fx;
                const dy = pts[i + 1] - fy;
                const dz = pts[i + 2] - fz;
                const d = dx * dx + dy * dy + dz * dz;
                if (d < m) m = d;
              }
          vol[o] += amp * (1 - Math.sqrt(m));
        }
    }
  }
  return vol;
}

/**
 * The sky of the opening and of the sign-in page: one canvas, never replaced between the two. `calm` keeps everything
 * still and only fades. Fails where the browser cannot draw it well enough; the page then shows its plain gradient.
 */
export async function createSky(canvas: HTMLCanvasElement, calm: boolean): Promise<Sky> {
  const context = canvas.getContext("webgl2", {
    antialias: false,
    alpha: false,
    powerPreference: "high-performance",
  });
  if (!context) throw new Error("WebGL 2 unavailable");
  const gl = context;

  function program(fragment: string) {
    const p = gl.createProgram();
    for (const [type, source] of [
      [gl.VERTEX_SHADER, VERTEX],
      [gl.FRAGMENT_SHADER, fragment],
    ] as const) {
      const s = gl.createShader(type)!;
      gl.shaderSource(s, source);
      gl.compileShader(s);
      gl.attachShader(p, s);
    }
    gl.linkProgram(p);
    const known = new Map<string, WebGLUniformLocation | null>();
    const at = (name: string) => {
      if (!known.has(name)) known.set(name, gl.getUniformLocation(p, name));
      return known.get(name)!;
    };
    return {
      program: p,
      use: () => gl.useProgram(p),
      f: (name: string, v: number) => gl.uniform1f(at(name), v),
      f2: (name: string, a: number, b: number) => gl.uniform2f(at(name), a, b),
      fv: (name: string, v: number[]) => gl.uniform1fv(at(name), v),
      i: (name: string, v: number) => gl.uniform1i(at(name), v),
    };
  }
  const fox = new Image();
  fox.src = "/nexoro-fox-mark.webp";
  const foxReady = fox.decode().then(
    () => true,
    () => false, // without it the wordmark still opens the page
  );
  const clouds = program(CLOUDS);
  const compose = program(COMPOSE);
  // Compiling can take a second the first time: let the browser do it aside, so the page stays responsive.
  const aside = gl.getExtension("KHR_parallel_shader_compile");
  for (const { program: p } of [clouds, compose]) {
    while (aside && !gl.isContextLost() && !gl.getProgramParameter(p, aside.COMPLETION_STATUS_KHR))
      await new Promise(requestAnimationFrame);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS))
      throw new Error(gl.getProgramInfoLog(p) || "The sky's shaders did not compile");
  }

  const N = 48;
  const noise = await billows(N);
  gl.bindTexture(gl.TEXTURE_3D, gl.createTexture());
  gl.texImage3D(gl.TEXTURE_3D, 0, gl.R16F, N, N, N, 0, gl.RED, gl.FLOAT, noise);
  gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
  gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);

  const hasFox = await foxReady;
  if (hasFox) {
    gl.activeTexture(gl.TEXTURE3);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, fox);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
    gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  }

  const fbo = gl.createFramebuffer();
  const layers = [gl.createTexture(), gl.createTexture()];
  let cloudHeight = MAX_CLOUDS;
  let [w, h, cap] = [0, 0, 0];

  function resize() {
    const d = Math.min(devicePixelRatio || 1, 2.5);
    canvas.width = Math.round(innerWidth * d);
    canvas.height = Math.round(innerHeight * d);
    cap = capHeight(innerWidth, innerHeight) * d;
    h = Math.min(cloudHeight, canvas.height);
    w = Math.max(1, Math.round((h * canvas.width) / canvas.height));
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    layers.forEach((layer, i) => {
      gl.activeTexture(gl.TEXTURE1 + i);
      gl.bindTexture(gl.TEXTURE_2D, layer);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      const slot = gl.COLOR_ATTACHMENT0 + i;
      gl.framebufferTexture2D(gl.FRAMEBUFFER, slot, gl.TEXTURE_2D, layer, 0);
    });
    gl.drawBuffers([gl.COLOR_ATTACHMENT0, gl.COLOR_ATTACHMENT1]);
  }

  function draw({ sky, story: t }: Clock) {
    const m = calm ? TL.leave[0] : t; // everything that travels; t is everything that fades
    const leave = inOut(ramp(t, ...TL.leave));
    const away = calm ? 0 : leave;

    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.viewport(0, 0, w, h);
    clouds.use();
    clouds.f2("res", w, h);
    clouds.f("t", (calm ? 0 : sky) + 20);
    clouds.f("part", inOut(ramp(m, ...TL.part)));
    gl.drawArrays(gl.TRIANGLES, 0, 3);

    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.viewport(0, 0, canvas.width, canvas.height);
    compose.use();
    compose.i("back", 1);
    compose.i("front", 2);
    compose.i("fox", 3);
    compose.f2("res", canvas.width, canvas.height);
    compose.f2("texel", 1 / w, 1 / h);
    compose.f("cap", cap);
    // an ease-out with a barely-there buoyant overshoot
    const float = (x: number) => 1.5 * (x - 1) ** 3 + 0.5 * (x - 1) ** 2;
    const shown = 1 - clamp(leave * 1.5);
    compose.f("foxRise", -float(ramp(m, ...TL.fox)) * 2.1);
    compose.f("foxShow", hasFox ? inOut(ramp(t, TL.fox[0], TL.fox[0] + 0.6)) * shown : 0);
    const letters = (at: number) =>
      X.map((_, i) => ramp(at, TL.letters + i * TL.stagger, TL.letters + i * TL.stagger + TL.rise));
    compose.fv("X", X);
    compose.fv(
      "rise",
      letters(m).map((x) => float(x) * 1.9),
    );
    compose.fv(
      "show",
      letters(t).map((x) => inOut(clamp(x * 2.4)) * shown),
    );
    compose.f("zoom", 0.93 + 0.07 * out(ramp(m, TL.letters, 2.9)) + 0.04 * away);
    compose.f("lift", -0.43 + 0.13 * inOut(ramp(m, 3.6, 4.7)) + 0.55 * away);
    const [a, b] = TL.sweep;
    compose.f(
      "sweep",
      -WORD / 2 -
        1.6 +
        (WORD + 1.1) * inOut(ramp(t, a - 0.2, b + 0.2)) +
        9 * ramp(t, b + 0.05, b + 1.1) ** 2,
    );
    compose.f(
      "sweepOn",
      inOut(ramp(t, a - 0.35, a + 0.15)) * (1 - inOut(ramp(t, b - 0.15, b + 0.2))),
    );
    compose.f(
      "glow",
      inOut(ramp(t, ...TL.lamp)) * (1 - 0.5 * inOut(ramp(t, 3.9, 5.2))) * (1 - leave),
    );
    compose.f("dim", 0.95 * inOut(ramp(t, 1.4, 2.8)) * (1 - 0.6 * leave));
    compose.f("haze", leave);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  // Before anything is on screen, pick a cloud resolution this GPU can hold: the cost grows with its square.
  async function cost(frames: number) {
    const start = performance.now();
    for (let i = 0; i < frames; i++) draw({ sky: 0, story: 0 });
    const finished = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0)!;
    gl.flush();
    while (!gl.isContextLost() && gl.clientWaitSync(finished, 0, 0) === gl.TIMEOUT_EXPIRED)
      await pause();
    gl.deleteSync(finished);
    return (performance.now() - start) / frames;
  }
  resize();
  await cost(1); // the first frame also pays for the shaders
  const ms = Math.min(await cost(3), await cost(3));
  if (ms > FRAME_BUDGET_MS) {
    const wanted = MAX_CLOUDS * Math.sqrt(FRAME_BUDGET_MS / ms);
    if (wanted < MIN_CLOUDS / 2) throw new Error(`This GPU is too slow for the sky (${ms} ms)`);
    cloudHeight = Math.max(MIN_CLOUDS, Math.round(wanted));
    resize();
  }
  return { draw, resize };
}
