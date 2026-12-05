"""349 本机认方向：照片转成标题朝上、右、下、左四个样子，交给 web/orient.js（PP-OCRv5，浏览器里跑），看认出的方向对不对。

跑：python web/test/orient_349.py <truth.json：{照片路径: 原照片标题在哪边 top/right/bottom/left}>
要：playwright（Edge：E2E_CHANNEL=msedge）、Pillow；模型从 LURU_OCR_MODELS（默认 F:/songchengmin/扒表僧/models）；ORT 从 jsdelivr 下。
照片只在本机转、本机认，不往外发。
"""
import functools
import http.server
import json
import os
import sys
import tempfile
import threading

from PIL import Image, ImageOps
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODELS = os.environ.get('LURU_OCR_MODELS', r'F:/songchengmin/扒表僧/models')
TRUTH = json.load(open(sys.argv[1], encoding='utf-8'))
WORK = tempfile.mkdtemp(prefix='luru-orient-')

# 标题原来在 base；顺时针转 cw 度以后标题在哪边
ORDER = ['top', 'right', 'bottom', 'left']
def after(base, cw):
    return ORDER[(ORDER.index(base) + cw // 90) % 4]

cases = []
for i, (p, base) in enumerate(TRUTH.items()):
    im = ImageOps.exif_transpose(Image.open(p)).convert('RGB')
    im.thumbnail((2048, 2048))
    for cw in (0, 90, 180, 270):
        name = f'{i:02d}_{cw}.jpg'
        im.rotate(-cw, expand=True).save(os.path.join(WORK, name), quality=88)
        cases.append((name, after(base, cw)))


class H(http.server.SimpleHTTPRequestHandler):
    def translate_path(self, path):
        path = path.split('?')[0]
        if path.startswith('/pabiao/models/'):
            return os.path.join(MODELS, path[len('/pabiao/models/'):])
        if path.startswith('/photos/'):
            return os.path.join(WORK, path[len('/photos/'):])
        if path.startswith('/luruseng/'):
            return os.path.join(ROOT, path[len('/luruseng/'):])
        return os.path.join(ROOT, 'nothing-here')

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def log_message(self, *a):
        pass


H.extensions_map['.mjs'] = 'text/javascript'
H.extensions_map['.js'] = 'text/javascript'
srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f'http://127.0.0.1:{srv.server_address[1]}'

RUN = """async (name) => {
  const O = await import('/luruseng/web/orient.js');
  const img = new Image(); img.src = '/photos/' + name; await img.decode();
  return await O.orient(img);
}"""

FLOW = """async ([name, mode]) => {
  const O = await import('/luruseng/web/orient.js');
  const I = await import('/luruseng/web/image.js');
  const { Engine } = await import('/luruseng/web/engine.js');
  const img = new Image(); img.src = '/photos/' + name; await img.decode();
  const rec = { date: '1/12', machine: 'VM-01', unsure: [] };
  const text = JSON.stringify(mode === 'none' ? { records: [rec] } : { title_side: 'top', records: [rec] });
  const fetchImpl = async () => new Response(JSON.stringify({ candidates: [{ content: { parts: [{ text }] }, finishReason: 'STOP' }] }), { status: 200 });
  let side = '', stamped = null;
  const eng = new Engine({ keys: ['k'], model: 'gemini-3.5-flash-lite', reads: 2, fetchImpl, sleep: async () => {},
    prepare: async () => 'AAAA', stampIt: (f, no, s) => I.stamp(img, no, s),
    orientIt: async () => (await O.orient(I.draw(img, O.SIDE))).side });
  await eng.run([{ no: 1, file: { name } }], { onPhoto: async (it, recs, err, s, st) => { side = s; stamped = st; },
    onUnfinished: async () => {}, onBatch: async () => {} });
  const back = await createImageBitmap(stamped);
  return { side, after: (await O.orient(back)).side };
}"""

ok = 0
with sync_playwright() as p:
    b = p.chromium.launch(channel=os.environ.get('E2E_CHANNEL') or None)
    pg = b.new_page()
    pg.goto(url + '/luruseng/web/test/zh.mjs')
    for name, want in cases:
        r = pg.evaluate(RUN, name)
        good = r['side'] == want
        ok += good
        tries = ' '.join(f"{t['side']}:{t['hits']}/{t['sure']}" for t in r['tries'])
        print(f"{'✓' if good else '✗'} {name} want={want} got={r['side'] or '-'} {r['ms']}ms  {tries}", flush=True)
    # 整条路：Engine（假谷歌：标题方向不说 / 说错成 top）→ 本机认方向 → 印编号的照片；再认一遍印好的那张，标题得在上边
    flow_ok = flow_n = 0
    for name, want in cases[::3]:
        for mode in ('none', 'wrong'):
            r = pg.evaluate(FLOW, [name, mode])
            good = r['side'] == want and r['after'] == 'top'
            flow_ok += good; flow_n += 1
            print(f"{'✓' if good else '✗'} 整条路 {name} 谷歌{'不说' if mode == 'none' else '说错'} -> {r['side'] or '-'}（要 {want}），印好的再认：{r['after'] or '-'}", flush=True)
    b.close()
print(f'{ok}/{len(cases)} 对；整条路 {flow_ok}/{flow_n} 对')
sys.exit(0 if ok == len(cases) and flow_ok == flow_n else 1)
