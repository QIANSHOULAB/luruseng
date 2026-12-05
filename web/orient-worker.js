// 349 本机认方向（不靠任何大脑）：照片在 0°/90°/180°/270° 四个方向各认一遍印刷的字，哪个方向认出的标题词最多、字最有把握，
// 就是正的。模型跟渡表僧、千叶共用 PP-OCRv5 mobile（Apache-2.0，/pabiao/models/，缓存同一个），找字、认字两步照抄千叶的 worker，
// 只留认方向用得上的：不擦表格线、不分词，每个方向只认最大的几十段字（标题是全页最大的印刷字）。
let ort = null, det = null, rec = null, dict = null;

async function grab(url, cacheName) {      // 下载一次，存进浏览器的 Cache Storage，下回直接拿（跟渡表僧同一个缓存）
  let cache = null;
  try { cache = await caches.open(cacheName); } catch (e) { /* 没有 Cache Storage 就每次下 */ }
  if (cache) {
    const hit = await cache.match(url);
    if (hit) return hit.arrayBuffer();
  }
  const res = await fetch(url);
  if (!res.ok) throw new Error(`${url.split('/').pop()}: HTTP ${res.status}`);
  const buf = await res.arrayBuffer();
  if (cache) { try { await cache.put(url, new Response(buf.slice(0))); } catch (e) { /* 存不下就算了 */ } }
  return buf;
}

async function init(m) {
  if (rec) return;
  ort = await import(m.ort + 'ort.wasm.min.mjs');
  ort.env.wasm.numThreads = 1;
  ort.env.logLevel = 'error';
  ort.env.wasm.wasmPaths = m.ort;
  ort.env.wasm.wasmBinary = await grab(m.ort + 'ort-wasm-simd-threaded.wasm', m.cache);
  const opt = { executionProviders: ['wasm'], graphOptimizationLevel: 'all', logSeverityLevel: 3 };
  dict = new TextDecoder().decode(await grab(m.dict, m.cache)).split(/\r?\n/);
  if (dict[dict.length - 1] === '') dict.pop();
  det = await ort.InferenceSession.create(new Uint8Array(await grab(m.det, m.cache)), opt);
  rec = await ort.InferenceSession.create(new Uint8Array(await grab(m.rec, m.cache)), opt);
}

function gray(rgba, W, H) {
  const g = new Uint8Array(W * H);
  for (let i = 0, j = 0; i < g.length; i++, j += 4) g[i] = (rgba[j] * 299 + rgba[j + 1] * 587 + rgba[j + 2] * 114) / 1000;
  return g;
}

// 顺时针转 k×90°
export function turn(g, W, H, k) {
  if (!k) return [g, W, H];
  const out = new Uint8Array(W * H);
  if (k === 2) { for (let i = 0, n = W * H; i < n; i++) out[n - 1 - i] = g[i]; return [out, W, H]; }
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const v = g[y * W + x];
    if (k === 1) out[x * H + (H - 1 - y)] = v;          // 顺时针 90°：新图宽 H、高 W
    else out[(W - 1 - x) * H + y] = v;                   // 逆时针 90°（= 顺时针 270°）
  }
  return [out, H, W];
}

function bilinear(g, W, H, x, y) {
  if (x < 0 || y < 0 || x > W - 1 || y > H - 1) return 255;
  const x0 = x | 0, y0 = y | 0, x1 = Math.min(W - 1, x0 + 1), y1 = Math.min(H - 1, y0 + 1), wx = x - x0, wy = y - y0;
  return (g[y0 * W + x0] * (1 - wx) + g[y0 * W + x1] * wx) * (1 - wy) + (g[y1 * W + x0] * (1 - wx) + g[y1 * W + x1] * wx) * wy;
}

const DET_SIDE = 960;
async function detect(g, W, H) {           // 照抄千叶：DB 概率图 > 0.3 连成块，块外扩一圈就是一段字
  const k = Math.min(1, DET_SIDE / Math.max(W, H));
  const dw = Math.max(32, Math.round(W * k / 32) * 32), dh = Math.max(32, Math.round(H * k / 32) * 32), N = dw * dh;
  const x = new Float32Array(3 * N), M = [0.485, 0.456, 0.406], S = [0.229, 0.224, 0.225], fx = W / dw, fy = H / dh;
  for (let y = 0; y < dh; y++) {
    const sy = Math.min(H - 1, Math.floor((y + 0.5) * fy));
    for (let xx = 0; xx < dw; xx++) {
      const v = g[sy * W + Math.min(W - 1, Math.floor((xx + 0.5) * fx))] / 255, i = y * dw + xx;
      x[i] = (v - M[0]) / S[0]; x[N + i] = (v - M[1]) / S[1]; x[2 * N + i] = (v - M[2]) / S[2];
    }
  }
  const out = await det.run({ [det.inputNames[0]]: new ort.Tensor('float32', x, [1, 3, dh, dw]) });
  const prob = out[det.outputNames[0]].data;
  const seen = new Uint8Array(N), stack = new Int32Array(N), boxes = [];
  for (let i = 0; i < N; i++) {
    if (seen[i] || prob[i] <= 0.3) continue;
    let sp = 0, x0 = dw, x1 = 0, y0 = dh, y1 = 0, n = 0, sum = 0;
    stack[sp++] = i; seen[i] = 1;
    while (sp) {
      const q = stack[--sp], yy = (q / dw) | 0, xq = q - yy * dw;
      n++; sum += prob[q];
      if (xq < x0) x0 = xq;
      if (xq > x1) x1 = xq;
      if (yy < y0) y0 = yy;
      if (yy > y1) y1 = yy;
      for (let dy = -1; dy <= 1; dy++) {
        const ny = yy + dy;
        if (ny < 0 || ny >= dh) continue;
        for (let dx = -1; dx <= 1; dx++) {
          const nx = xq + dx;
          if (nx < 0 || nx >= dw) continue;
          const j = ny * dw + nx;
          if (!seen[j] && prob[j] > 0.3) { seen[j] = 1; stack[sp++] = j; }
        }
      }
    }
    const bw = x1 - x0 + 1, bh = y1 - y0 + 1;
    if (Math.min(bw, bh) < 2 || sum / n < 0.6) continue;
    const d = (bw * bh * 1.5) / (2 * (bw + bh));
    boxes.push({ x0: Math.max(0, (x0 - d) * fx), y0: Math.max(0, (y0 - d) * fy), x1: Math.min(W, (x1 + 1 + d) * fx), y1: Math.min(H, (y1 + 1 + d) * fy) });
  }
  return boxes;
}

async function recognize(g, W, H, boxes) { // 每段字 -> [{s, p}]（CTC 贪心解码）
  const RH = 48, MAXW = 1600, BATCH = 8, lines = [];
  const jobs = boxes.map((b) => ({ b, cw: b.x1 - b.x0, ch: b.y1 - b.y0 })).filter((j) => j.cw >= 2 && j.ch >= 2);
  for (const j of jobs) j.w = Math.max(16, Math.min(MAXW, Math.round(RH * j.cw / j.ch)));
  jobs.sort((p, q) => p.w - q.w);
  for (let k = 0; k < jobs.length; k += BATCH) {
    const batch = jobs.slice(k, k + BATCH), mw = Math.ceil(batch[batch.length - 1].w / 8) * 8, plane = RH * mw;
    const x = new Float32Array(batch.length * 3 * plane);
    batch.forEach((j, bi) => {
      const base = bi * 3 * plane, sx = j.cw / j.w, sy = j.ch / RH;
      for (let oy = 0; oy < RH; oy++) {
        const fy = j.b.y0 + (oy + 0.5) * sy - 0.5;
        for (let ox = 0; ox < j.w; ox++) {
          const v = bilinear(g, W, H, j.b.x0 + (ox + 0.5) * sx - 0.5, fy) / 127.5 - 1, i = base + oy * mw + ox;
          x[i] = v; x[i + plane] = v; x[i + 2 * plane] = v;
        }
      }
    });
    const out = await rec.run({ [rec.inputNames[0]]: new ort.Tensor('float32', x, [batch.length, 3, RH, mw]) });
    const o = out[rec.outputNames[0]], [, T, C] = o.dims, d = o.data;
    batch.forEach((j, bi) => {
      const off = bi * T * C, valid = Math.min(T, Math.ceil(T * j.w / mw) + 1), chars = [];
      let prev = 0;
      for (let t = 0; t < valid; t++) {
        const q = off + t * C;
        let best = 0, bp = -1;
        for (let c = 0; c < C; c++) if (d[q + c] > bp) { bp = d[q + c]; best = c; }
        if (best !== 0 && best !== prev) chars.push({ s: best === C - 1 ? ' ' : dict[best - 1] || '', p: bp });
        else if (best !== 0 && chars.length) chars[chars.length - 1].p = Math.max(chars[chars.length - 1].p, bp);
        prev = best;
      }
      lines.push(chars);
    });
  }
  return lines;
}

// 单子上印的字：标题（TOOL REQUEST FORM 换刀调试单、TOOL BROKEN RECORD）和表头。认出一个算一个
export const WORDS = ['TOOL', 'REQUEST', 'FORM', 'BROKEN', 'RECORD', 'MACHINE', 'NUMBER', 'DATE', 'TIME', 'SHIFT', 'PART',
  'SETTER', 'QUANTITY', 'REASON', 'REMARK', 'INFORMATION', 'SCREEN', 'VERIFICATION', 'CONTAINMENT',
  '换刀', '调试', '刀具', '破损', '机器', '日期', '班次', '产品', '型号', '数量', '号码', '信息', '原因', '确认'];
const GOOD = /[A-Za-z0-9一-鿿]/;

export function score(lines) {             // -> {hits, sure, score}
  const text = lines.map((cs) => cs.map((c) => c.s).join('')).join(' ').toUpperCase().replace(/\s+/g, '');
  let hits = 0;
  for (const w of WORDS) if (text.includes(w)) hits++;
  let sure = 0;
  for (const cs of lines) for (const c of cs) if (c.p >= 0.9 && GOOD.test(c.s)) sure++;
  return { hits, sure, score: hits * 20 + sure };
}

const TOP = 30;                            // 每个方向只认最大的这么多段（标题、表头都是大字）
const SIDE_OF = ['top', 'left', 'bottom', 'right'];   // 顺时针转 k×90° 以后是正的：标题原来在这一边

self.onmessage = async (e) => {
  const m = e.data;
  try {
    if (m.type === 'init') { await init(m); postMessage({ type: 'ok', id: m.id }); return; }
    const t0 = performance.now();
    const g0 = gray(new Uint8ClampedArray(m.rgba), m.W, m.H), tries = [];
    for (let k = 0; k < 4; k++) {
      const [g, W, H] = turn(g0, m.W, m.H, k);
      const boxes = (await detect(g, W, H)).filter((b) => b.x1 - b.x0 >= 1.2 * (b.y1 - b.y0))   // 横着的才是这个方向上的一行字
        .sort((a, b) => (b.y1 - b.y0) - (a.y1 - a.y0)).slice(0, TOP);
      tries.push({ side: SIDE_OF[k], ...score(await recognize(g, W, H, boxes)) });
    }
    postMessage({ type: 'ok', id: m.id, tries, ms: Math.round(performance.now() - t0) });
  } catch (err) {
    postMessage({ type: 'error', id: m.id, message: String((err && err.message) || err) });
  }
};
