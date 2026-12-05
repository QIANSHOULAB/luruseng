// 349 本机认方向：哪家大脑都没说标题在哪边（或几遍说得不一样、或是谷歌说的），用本机认字在四个方向各认一遍，挑正的那个。
// 认字在 orient-worker.js 里跑（不卡页面）；模型从渡表僧的网址引（/pabiao/models/，不复制，缓存跟渡表僧、千叶共用）。
// 头一回要下约 22 MB（下过渡表僧、千叶的不用再下），以后断网也能用。下不来、认不出：回 ''，照片照旧原样摆，↺ ↻ 照样能转。
import { draw } from './image.js';

export const ORT = 'https://cdn.jsdelivr.net/npm/onnxruntime-web@1.31.1/dist/';
export const CACHE = 'pabiao-ocr-1';
export const SIDE = 1280;                  // 认方向用的图最长边：标题是大字，这么大够了
const FILES = { det: 'ppocrv5_mobile_det.onnx', rec: 'ppocrv5_mobile_rec.onnx', dict: 'ppocrv5_dict.txt' };
const base = () => globalThis.LURUSENG_OCR_MODELS || '/pabiao/models/';   // 测试时换成本地的

/** 四个方向的得分 -> 标题在哪边；拿不准（最高的没比第二高的明显高）回 '' */
export function pick(tries) {
  const s = [...(tries || [])].sort((a, b) => b.score - a.score);
  if (s.length < 2) return '';
  const [a, b] = s;
  if (a.hits < 1 && a.sure < 12) return '';            // 几乎没认出印刷字：不是单子，或糊得认不出
  if (a.score < b.score * 1.25 + 4) return '';          // 跟第二名差不多：不瞎转
  return a.side;
}

const W = { w: null, ready: null, seq: 0, wait: new Map() };
function worker() {
  if (W.w) return W.w;
  const w = W.w = new Worker(new URL('./orient-worker.js', import.meta.url), { type: 'module' });
  w.onmessage = (e) => {
    const m = e.data, p = W.wait.get(m.id);
    if (!p) return;
    W.wait.delete(m.id);
    if (m.type === 'error') p.bad(new Error(m.message)); else p.ok(m);
  };
  w.onerror = (e) => {
    if (e.preventDefault) e.preventDefault();
    for (const p of W.wait.values()) p.bad(new Error(e.message || 'orient worker died'));
    W.wait.clear(); W.w = null; W.ready = null;
  };
  return w;
}
function call(msg, transfer = []) {
  const w = worker(), id = ++W.seq;
  return new Promise((ok, bad) => { W.wait.set(id, { ok, bad }); w.postMessage({ ...msg, id }, transfer); });
}
function ready() {
  const abs = (f) => new URL(base() + f, location.href).href;
  if (!W.ready) {
    W.ready = call({ type: 'init', ort: ORT, det: abs(FILES.det), rec: abs(FILES.rec), dict: abs(FILES.dict), cache: CACHE })
      .catch((e) => { W.ready = null; throw e; });
  }
  return W.ready;
}

let chain = Promise.resolve();             // 一次只认一张（手机内存小，四个方向已经够它忙的）
/** img（<img> / ImageBitmap / canvas）-> {side, tries, ms} */
export function orient(img) {
  const run = async () => {
    await ready();
    const c = draw(img, SIDE), ctx = c.getContext('2d');
    const d = ctx.getImageData(0, 0, c.width, c.height);
    const m = await call({ type: 'run', rgba: d.data.buffer, W: c.width, H: c.height }, [d.data.buffer]);
    return { side: pick(m.tries), tries: m.tries, ms: m.ms };
  };
  const p = chain.then(run, run);
  chain = p.catch(() => {});
  return p;
}
