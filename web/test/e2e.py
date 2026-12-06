"""网页版从头到尾点一遍（真浏览器 + 假谷歌服务器），出的表跟电脑版一格一格对。

跑：python web/test/e2e.py [截图放哪]
要：playwright（chromium）、openpyxl、Pillow、xlwt；可选 pillow-heif（测 HEIC）
"""
import base64
import functools
import http.server
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from datetime import datetime

from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tests'))
from bangong import engine, tables  # noqa: E402
import mock_server  # noqa: E402
from test_kb import company_book  # noqa: E402
from test_formats import to_xls  # noqa: E402

K1, K2 = 'AIzaKEY1_mock', 'AIzaKEY2_mock'
E2E_LANG = 'zh'                       # 界面语言：断言都是对着中文写的
RELAY_DIR = os.environ.get('RELAY_DIR') or os.path.join(os.path.dirname(ROOT), 'luruseng-relay')   # 中转站代码（QIANSHOULAB/luruseng-relay）
SHOTS = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix='luruseng-shots-')
os.makedirs(SHOTS, exist_ok=True)
WORK = tempfile.mkdtemp(prefix='luruseng-e2e-')
CORS = {'access-control-allow-origin': '*', 'access-control-allow-methods': 'POST, OPTIONS',
        'access-control-allow-headers': 'content-type, x-goog-api-key'}
passed = []


# 169：钥匙、来图就干搬进了 ⚙ 设置；任务状态看面板（#state 待命 / 在干活 / 干完了 / 出问题了，#nok 认完、#nbad 失败）
DONE_JS = ('([ok, bad]) => ["干完了", "出问题了"].includes(document.querySelector("#state").textContent)'
           ' && !document.querySelector("#start").disabled'
           ' && document.querySelector("#nok").textContent === String(ok) && document.querySelector("#nbad").textContent === String(bad)')


def wait_done(pg, ok, bad=0, timeout=60000):
    pg.wait_for_function(DONE_JS, arg=[ok, bad], timeout=timeout)


def board(pg):
    return pg.inner_text('#state'), int(pg.inner_text('#nok')), int(pg.inner_text('#nbad'))


def fill_key(pg, value, sel='#key1'):
    shut = not pg.is_visible(sel)
    if shut:
        pg.click('#gear')
        pg.wait_for_selector('#dlg-set[open]')
    pg.fill(sel, value)
    if shut:
        pg.click('#dlg-set [data-close]')


def toggle_auto(pg):
    pg.click('#gear')
    pg.wait_for_selector('#dlg-set[open]')
    pg.click('label:has(#auto)')
    pg.click('#dlg-set [data-close]')


def step(fn):
    @functools.wraps(fn)
    def run(*a, **kw):
        t = time.time()
        fn(*a, **kw)
        passed.append(fn.__name__)
        print(f'  ✓ {fn.__name__}  ({time.time() - t:.1f}s)', flush=True)
    return run


def make_images(folder, n, start=0, lined=False):
    os.makedirs(folder, exist_ok=True)
    out = []
    for i in range(start, start + n):
        p = os.path.join(folder, f'img_{i:02d}.jpg')
        im = Image.new('RGB', (800 + i, 600), (i * 7 % 255, 100, 150))
        if lined:                              # 163：手机那头纯色图会被当成白纸不发；画几道线（宽度不变，假谷歌靠宽度对号）
            d = ImageDraw.Draw(im)
            for y in range(60, 600, 60):
                d.line([(40, y), (760, y)], fill=(30, 30, 30), width=6)
        im.save(p)
        os.utime(p, (1_700_000_000 + i, 1_700_000_000 + i))
        out.append(p)
    return out


MARKS = [(220, 30, 30), (30, 160, 50), (30, 60, 220), (210, 140, 0)]     # 四张单子各带一个色块：左上、右上、左下、右下


def make_four(path, skip=(), size=(4032, 3024), tilt=(0, 0, 0, 0), stamp=1_700_100_000, desk=(92, 70, 52), places={}):
    """假的四联照片：深色桌面上十字摆着四张单子（表格线、字），每张一个色块，skip 里的位置空着。
    places：{第几张: (中心 x, 中心 y)}，不按十字格子摆的那几张"""
    W, H = size
    im = Image.new('RGB', size, desk)
    pw, ph = int(W * 0.40), int(H * 0.40)
    for n, (i, j) in enumerate(((0, 0), (1, 0), (0, 1), (1, 1))):
        if n in skip:
            continue
        sheet = Image.new('RGB', (pw, ph), (246, 246, 242))
        d = ImageDraw.Draw(sheet)
        for r in range(9):
            y = int(ph * (0.28 + r * 0.075))
            d.line([(pw * 0.07, y), (pw * 0.93, y)], fill=(70, 70, 70), width=max(2, W // 900))
            for c in range(5):
                x = int(pw * (0.09 + c * 0.17))
                d.rectangle([x, y - ph * 0.045, x + pw * (0.05 + 0.02 * ((r + c + n) % 3)), y - ph * 0.018], fill=(40, 40, 50))
        d.rectangle([pw * 0.08, ph * 0.07, pw * 0.30, ph * 0.18], fill=MARKS[n])
        sheet = sheet.rotate(tilt[n], expand=True, resample=Image.BICUBIC, fillcolor=desk)
        fx, fy = places.get(n, (0.27 + 0.46 * i, 0.27 + 0.46 * j))
        cx, cy = W * fx, H * fy
        im.paste(sheet, (int(cx - sheet.width / 2), int(cy - sheet.height / 2)))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im.save(path, quality=92)
    os.utime(path, (stamp, stamp))
    return path


def serve(root):
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    Quiet.extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, '.js': 'text/javascript',
                            '.mjs': 'text/javascript', '.webmanifest': 'application/manifest+json'}
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=root))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def start_relay():
    """本地起一个真的中转站（wrangler dev，不用 Cloudflare 账号）。没有中转站代码就返回 (None, None)，手机传图那项跳过。"""
    if not os.path.exists(os.path.join(RELAY_DIR, 'wrangler.jsonc')) or not os.path.isdir(os.path.join(RELAY_DIR, 'node_modules')):
        assert not os.environ.get('E2E_NEED_RELAY'), f'没有中转站代码：{RELAY_DIR}（先 npm ci）'
        return None, None
    with socket.socket() as so:
        so.bind(('127.0.0.1', 0))
        port = so.getsockname()[1]
    proc = subprocess.Popen(['npx', 'wrangler', 'dev', '--ip', '127.0.0.1', '--port', str(port), '--var', 'ALLOW_ORIGINS:*',
                             '--persist-to', tempfile.mkdtemp(prefix='luruseng-relay-')], cwd=RELAY_DIR,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                            env={**os.environ, 'WRANGLER_SEND_METRICS': 'false', 'CI': '1'})
    url = f'http://127.0.0.1:{port}'
    for _ in range(300):
        try:
            with urllib.request.urlopen(url + '/ping', timeout=2) as r:
                if r.status == 200:
                    return proc, url
        except Exception:
            time.sleep(0.3)
    os.killpg(proc.pid, signal.SIGTERM)
    raise AssertionError('中转站（wrangler dev）没起来')


def python_book(images, spec_name=None):
    """电脑版拿同样的照片、同样的假服务器出一本表：拿来跟网页版的一格一格对。"""
    d = tempfile.mkdtemp(prefix='luruseng-py-')
    for p in images:
        shutil.copy2(p, d)
    kw = {}
    if spec_name:
        cat = os.path.join(d, '_cat')
        kw['spec'] = tables.TableSpec(spec_name, os.path.join(cat, 'db.sqlite'), os.path.join(cat, 'feed'))
    res = engine.Engine(d, [K1], log=lambda m: None, **kw).run()
    assert res.ok == len(images), res
    return res.xlsx


def cells(path):
    ws = load_workbook(path).worksheets[0]
    out = {}
    for row in ws.iter_rows(min_row=1, max_row=ws.max_row, max_col=ws.max_column):
        for c in row:
            fill = c.fill.fgColor.rgb if c.fill is not None and c.fill.fill_type == 'solid' else None
            font = (c.font.name, float(c.font.sz or 11), bool(c.font.b), c.font.color.rgb if c.font.color is not None and c.font.color.type == 'rgb' else None)
            v = c.value
            out[c.coordinate] = (v, fill, font, c.alignment.horizontal, bool(c.alignment.wrap_text), c.number_format if v is not None else None,
                                 bool(c.border.left.style))
    widths = {}
    for k, v in ws.column_dimensions.items():            # <col min max> 一段算好几列
        for i in range(v.min or column_index_from_string(k), (v.max or column_index_from_string(k)) + 1):
            if v.width:
                widths[get_column_letter(i)] = round(v.width, 2)
    meta = dict(title=ws.title, merged=sorted(str(m) for m in ws.merged_cells.ranges), freeze=ws.freeze_panes,
                filter=ws.auto_filter.ref, orient=ws.page_setup.orientation, fitw=ws.page_setup.fitToWidth,
                fith=ws.page_setup.fitToHeight, fit=ws.sheet_properties.pageSetUpPr.fitToPage if ws.sheet_properties.pageSetUpPr else None,
                titles=ws.print_title_rows, height1=ws.row_dimensions[1].height)
    return out, widths, meta


def same_book(js_path, py_path, skip=()):
    a, wa, ma = cells(js_path)
    b, wb, mb = cells(py_path)
    diffs = []
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k), b.get(k)
        if x is None or y is None:            # 一边没有这个格子：只要另一边是空白就算一样
            z = x or y
            if z[0] is not None or z[1] is not None:
                diffs.append((k, x, y))
            continue
        if x[0] != y[0] and isinstance(x[0], str) and isinstance(y[0], str) and any(s in x[0] for s in skip):
            continue
        if x != y:
            diffs.append((k, x, y))
    for k in set(wa) | set(wb):
        if abs(wa.get(k, 0) - wb.get(k, 0)) > 0.01:
            diffs.append(('width ' + k, wa.get(k), wb.get(k)))
    for k in ma:
        if ma[k] != mb[k] and not (k == 'titles' and str(ma[k]).replace('$', '') == str(mb[k]).replace('$', '')):
            diffs.append((k, ma[k], mb[k]))
    assert not diffs, '网页版和电脑版的表不一样：\n' + '\n'.join(map(str, diffs[:30]))


def main():
    site = serve(ROOT)
    base = f'http://127.0.0.1:{site.server_address[1]}/web/'
    mock = mock_server.start()
    mock_url = f'http://127.0.0.1:{mock.server_address[1]}'
    engine.API_BASE = mock_url + '/v1beta'
    engine.RETRY_WAITS = [0.01, 0.01, 0.01]
    mock_server.STATE.update(delay=0)
    errors = []
    relay_proc, relay_url = start_relay()

    def gemini(route, request):
        if request.method == 'OPTIONS':
            route.fulfill(status=204, headers=CORS)
            return
        u = request.url.split('googleapis.com', 1)[1]
        req = urllib.request.Request(mock_url + u, data=request.post_data_buffer, method='POST',
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                status, body = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, body = e.code, e.read()
        try:
            route.fulfill(status=status, headers={**CORS, 'content-type': 'application/json'}, body=body)
        except Exception:                     # 页面已经被关了（测「页面被杀」的时候）
            pass

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        # 界面默认英文；这份测试对着中文的字写：每个浏览器环境一开就把语言拨成中文（英文那套在 web/test/bilingual.cjs）
        # 155：「一张拍四份」默认开着；这份测试拿纯色图当单子，没点过开关时拨成关（默认开着那套在 start_why.py）
        # 351：这份测试一轮当一批（「一个班一批」那套在 web/test/batch_351.py）
        pin = f"window.LURUSENG_QUAD = false; window.LURUSENG_JOIN = false; try {{ localStorage.setItem('luruseng.lang', '{E2E_LANG}') }} catch (e) {{}}"
        _new_context, _persistent = browser.new_context, pw.chromium.launch_persistent_context

        def new_context(**kw):
            c = _new_context(**kw)
            c.add_init_script(pin)
            return c

        def launch_persistent_context(*a, **kw):
            c = _persistent(*a, **kw)
            c.add_init_script(pin)
            return c
        browser.new_context = new_context
        pw.chromium.launch_persistent_context = launch_persistent_context
        ctx = browser.new_context(viewport={'width': 1280, 'height': 860}, accept_downloads=True, locale='zh-CN')
        ctx.grant_permissions(['clipboard-read', 'clipboard-write'], origin=base.rsplit('/web/', 1)[0])
        page = ctx.new_page()
        page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
        page.on('console', lambda m: errors.append(f'console.{m.type}: {m.text}')
                if m.type == 'error' and 'Failed to load resource' not in m.text else None)
        def offline(pg):                     # 除了（假的）谷歌，别的外网一概不许碰：网页版不靠 CDN
            pg.route('https://**', lambda route, req: errors.append(f'外网请求：{req.url}') or route.abort())
            pg.route('https://generativelanguage.googleapis.com/**', gemini)
        offline(page)

        def logs():
            return page.eval_on_selector_all('#log p', 'ps => ps.map(p => p.textContent)')

        def wait_log(text, timeout=60000):
            page.wait_for_function('t => [...document.querySelectorAll("#log p")].some(p => p.textContent.includes(t))',
                                   arg=text, timeout=timeout)

        def last_logs(n=8):
            return '\n'.join(logs()[-n:])

        def add_photos(paths):
            page.set_input_files('#files', paths)

        def run_and_wait(paths, until='成功', timeout=60000):
            before = len(logs())
            add_photos(paths)
            page.click('#start')
            page.wait_for_function('([t, n]) => [...document.querySelectorAll("#log p")].slice(n).some(p => p.textContent.includes(t))',
                                   arg=[until, before], timeout=timeout)
            page.wait_for_function('() => !document.querySelector("#start").disabled', timeout=timeout)
            return logs()[before:]

        def download(selector):
            with page.expect_download() as d:
                page.click(selector)
            path = os.path.join(WORK, d.value.suggested_filename)
            d.value.save_as(path)
            return path

        BYTES_B64 = 'buf => { let s = ""; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode(...buf.subarray(i, i + 0x8000)); return btoa(s); }'

        def marked_book(name='标了颜色的.xlsx'):   # 带编号、颜色、核对提示的那本（跟电脑版一样）：「下载」给的是干净的，对照电脑版用这本
            b64 = page.evaluate('''async () => {
                const [B, S] = await Promise.all([import('./book.js'), import('./store.js')]);
                const run = await (await S.openStore()).get('runs', document.querySelector('#vruns').value);
                return (%s)(new Uint8Array(await (await B.xlsx(run)).arrayBuffer()));
            }''' % BYTES_B64)
            path = os.path.join(WORK, name)
            with open(path, 'wb') as f:
                f.write(base64.b64decode(b64))
            return path

        def clean_matches(clean, marked):     # 「下载」：只有公司那 13 列，没编号、没颜色、没核对提示，认失败的空行也没有
            c, m = load_workbook(clean).worksheets[0], load_workbook(marked).worksheets[0]
            assert c['A1'].value == 'TOOL BROKEN RECORD' and c.max_column == 13, (c['A1'].value, c.max_column)
            heads = [c.cell(row=2, column=k).value for k in (1, 2, 3, 4, 5, 6, 8, 9, 12, 13)]
            assert heads == ['DATE', 'MACHINE', 'PART NUMBER', 'MO', 'OPR NO.', 'TOOL', 'BTMP', 'CONTAINMENT/SCREENING DETAIL', 'SHIFT', 'SETTER'], heads
            want = [[m.cell(row=r, column=k).value for k in range(2, 15)] for r in range(4, m.max_row + 1)]
            want = [w for w in want if any(v not in (None, '') for v in w)]
            got = [[c.cell(row=r, column=k).value for k in range(1, 14)] for r in range(4, c.max_row + 1)]
            assert got == want, (got[:2], want[:2])
            for row in c.iter_rows():
                for cell in row:
                    assert cell.fill.fill_type is None and cell.comment is None, cell.coordinate
            return got

        def wait_viewer():                    # 核对窗口开了、这批也读出来了
            page.wait_for_selector('#dlg-view[open]')
            page.wait_for_function('() => !!document.querySelector("#vpanel h3") || !document.querySelector("#vempty").hidden')

        def close_viewer():
            if page.is_visible('#dlg-view'):
                page.click('#vclose')

        @step
        def opens_clean():
            page.goto(base)
            page.wait_for_function('() => document.querySelectorAll("#log p").length >= 2')
            assert page.title().startswith('录入僧网页版')
            assert page.inner_text('#state') == '待命' and page.inner_text('#ngot') == '0', board(page)
            text = '\n'.join(logs())
            assert '第一次用' in text and '数据库还是空的' in text, text
            assert page.inner_text('#cathint') == '内置 · 专属优化'
            assert page.inner_text('#feed').strip() == '放入样板资料'
            page.screenshot(path=os.path.join(SHOTS, '1-打开.png'))

        @step
        def no_key_no_start():
            add_photos(make_images(os.path.join(WORK, 'none'), 1, start=90))
            page.click('#start')
            wait_log('✗ 先填钥匙')
            page.click('#dlg-dagj [data-close]')                 # 146：对暗号的框自己弹出来，原因贴在开始上面
            assert page.is_visible('#why') and '开不了工' in page.inner_text('#whytxt'), page.inner_text('#why')
            page.click('#clear')
            assert not page.is_visible('#why')
            assert page.inner_text('#state') == '待命' and page.inner_text('#ngot') == '0', board(page)

        imgs = make_images(os.path.join(WORK, 'a'), 12)
        runs = {}

        @step
        def twelve_photos_match_desktop_book():
            fill_key(page, K1, '#key1')
            out = run_and_wait(imgs, '成功 12 张')
            text = '\n'.join(out)
            assert '按拍摄顺序编号 1–12' in text and '每张认两遍对答案' in text, text
            assert sum(1 for m in out if m.startswith('✓ ')) >= 12, text
            wait_viewer()                                        # 干完自动打开核对
            assert '第 1 张 / 共 12 张' in page.inner_text('#vinfo')
            panel = page.inner_text('#vpanel')
            assert 'No. 1' in panel and '800' in panel and 'VM-07' in panel, panel
            page.wait_for_function('() => { const i = document.querySelector("#vphoto img"); return i && i.naturalWidth > 0; }')
            page.screenshot(path=os.path.join(SHOTS, '2-核对.png'))
            page.keyboard.press('ArrowRight')                                    # 一打开就能用 ←→ 翻页
            page.wait_for_function('() => document.querySelector("#vinfo").textContent.includes("第 2 张")')
            page.keyboard.press('ArrowLeft')
            page.wait_for_function('() => document.querySelector("#vinfo").textContent.includes("第 1 张")')
            js = marked_book('识别结果_对照电脑版.xlsx')
            same_book(js, python_book(imgs))
            clean = download('#vxlsx')                                         # 「下载」：干净的，贴进公司表就行
            assert os.path.basename(clean).startswith('识别结果_') and clean.endswith('.xlsx')
            assert len(clean_matches(clean, js)) == 12
            runs['twelve'] = page.input_value('#vruns')
            assert len(mock_server.STATE['log']) >= 12 * 2 * 2      # 网页 24 次 + 电脑版 24 次

        @step
        def viewer_pages_rotates_copies_zips():
            page.keyboard.press('ArrowRight')
            page.wait_for_function('() => document.querySelector("#vinfo").textContent.includes("第 2 张")')
            page.wait_for_function('() => document.querySelector("#vpanel").textContent.includes("801")')   # 右边那栏比顶上那行晚一拍画好
            w0 = page.eval_on_selector('#vphoto img', 'i => [i.naturalWidth, i.naturalHeight]')
            page.click('#vcw')
            page.wait_for_function('w => { const i = document.querySelector("#vphoto img"); return i && i.naturalWidth === w[1] && i.naturalHeight === w[0]; }', arg=w0)
            page.fill('#vnum', '12')
            page.press('#vnum', 'Enter')
            page.wait_for_function('() => document.querySelector("#vinfo").textContent.includes("第 12 张")')
            page.fill('#vnum', '40')
            page.click('#vgo')
            assert '没有第 40 张（这批是 1–12）' in page.inner_text('#vinfo')
            page.click('#vcopy')
            page.wait_for_function('() => document.querySelector("#vinfo").textContent.includes("复制好了")')
            clip = page.evaluate('navigator.clipboard.readText()').split('\r\n')
            assert len(clip) == 12 and clip[0].split('\t')[:6] == ['2026-10-28', 'VM-07', 'TD-524613-5', '82664580', '800', 'T4'], clip[0]
            z = download('#vzip')
            names = sorted(zipfile.ZipFile(z).namelist())
            assert names[:12] == [f'{i:02d}.jpg' for i in range(1, 13)] and names[12].endswith('.xlsx'), names
            im = Image.open(io.BytesIO(zipfile.ZipFile(z).read('01.jpg'))).convert('RGB')
            reds = sum(1 for x in range(im.width) for y in range(0, im.height, 4)
                       if (lambda p: p[0] > 170 and p[1] < 60 and p[2] < 60)(im.getpixel((x, y))))
            assert im.size == (800, 600) and reds > 100, (im.size, reds)        # 印了红编号，没被放大
            close_viewer()

        @step
        def same_photos_again_are_skipped():
            out = run_and_wait(imgs, '收工')
            text = '\n'.join(out)
            assert text.count('以前干过') == 12 and '第 1 张' in text and '列表里没有新照片，收工。' in text, text

        @step
        def result_button_downloads_latest():
            path = download('#result')
            assert load_workbook(path).worksheets[0].max_row == 15

        @step
        def feed_database_xlsx_xls_csv_html():
            book = company_book(os.path.join(WORK, 'TOOL BROKEN RECORD.xlsx'))
            xls = to_xls(book, os.path.join(WORK, '老表.xls'))
            csv_ = os.path.join(WORK, '刀单.csv')
            with open(csv_, 'wb') as f:
                f.write('DATE,MACHINE,PART NUMBER,MO,OPR NO.,T NO.,DESCRIPTION,BTMP,TOTAL SCREENED,PASSED,FAILED,SHIFT,SETTER\n'
                        '28/10,VM-31,TD-1,82660000,150,T4,EM2.5,1,1,1,0,D,700/Ah Seng\n'.encode('gbk'))
            html = os.path.join(WORK, '系统导出.xls')
            with open(html, 'w', encoding='utf-8') as f:
                f.write('<html><body><table><tr><td>DATE</td><td>MACHINE</td><td>PART NUMBER</td><td>MO</td><td>T NO.</td>'
                        '<td>DESCRIPTION</td><td>SETTER</td></tr><tr><td>29/10</td><td>VM-32</td><td>TD-2</td><td>82660001</td>'
                        '<td>T5</td><td>EM3</td><td>701/Kumar</td></tr></table></body></html>')
            broken = os.path.join(WORK, '坏表.xls')
            with open(broken, 'wb') as f:
                f.write(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1' + b'xx' * 50)
            pdf = os.path.join(WORK, 'scan.pdf')
            with open(pdf, 'wb') as f:
                f.write(b'%PDF-1.4')
            ours = [p for p in os.listdir(WORK) if p.startswith('识别结果_') and p.endswith('.xlsx')][0]
            before = len(logs())
            page.click('#feed')
            assert '一条都不吃' in page.inner_text('#feeddesc') and '公司' not in page.inner_text('#feeddesc')
            assert page.inner_text('#dlg-feed h2') == '放入样板资料'
            page.set_input_files('#feedfiles', [os.path.join(WORK, ours), book, xls, csv_, html, broken, pdf])
            page.wait_for_function('n => [...document.querySelectorAll("#log p")].slice(n).some(p => p.textContent.startsWith("数据库："))', arg=before)
            out = '\n'.join(logs()[before:])
            assert f'✓ 吃进 {ours}：读到 12 行记录，新增 12 行' in out, out
            assert '✓ 吃进 TOOL BROKEN RECORD.xlsx：读到 8 行记录，新增 8 行' in out, out
            assert '✓ 吃进 老表.xls：读到 8 行记录，新增 0 行' in out, out
            assert '✓ 吃进 刀单.csv：读到 1 行记录，新增 1 行' in out, out
            assert '✓ 吃进 系统导出.xls：读到 1 行记录，新增 1 行' in out, out
            assert '✗ 坏表.xls：这本表坏了' in out and '✗ scan.pdf：只认' in out, out
            assert '数据库：22 条记录' in out, out
            page.reload()                                         # 关掉页面再打开：样板资料还在，左边名单那行一眼看得出
            page.wait_for_function('() => [...document.querySelectorAll("#log p")].some(p => p.textContent.startsWith("数据库：22 条记录"))')
            assert re.fullmatch(r'名单：\d+ 人', page.inner_text('#nhead')), page.inner_text('#nhead')
            assert '样板资料里认识的' in page.inner_text('#npath'), page.inner_text('#npath')

        @step
        def database_fixes_confusable_letters():
            mock_server.STATE['modes'] = {K1: 'confusable'}
            try:
                run_and_wait(make_images(os.path.join(WORK, 'c'), 1, start=20), '成功 1 张')
            finally:
                mock_server.STATE['modes'] = {}
            wait_viewer()
            fixed = page.eval_on_selector_all('#vpanel dd.fixed', 'ds => ds.map(d => d.textContent)')
            assert 'VM-07' in fixed and 'TD-524613-5' in fixed, fixed
            assert 'MACHINE VM-O7→VM-07（按数据库改）' in page.inner_text('#vpanel')
            page.screenshot(path=os.path.join(SHOTS, '3-按数据库改.png'))
            close_viewer()

        def idb(store, key):
            return page.evaluate("""([s, k]) => new Promise((ok, bad) => {
                const r = indexedDB.open('luruseng-web');
                r.onsuccess = () => { const q = r.result.transaction(s).objectStore(s).get(k); q.onsuccess = () => ok(q.result); q.onerror = () => bad(q.error); };
                r.onerror = () => bad(r.error);
            })""", [store, key])

        def cell_of(f):
            return tuple(page.eval_on_selector(f'#vpanel dd[data-f="{f}"]', 'd => [d.className, d.textContent]'))

        def vinfo_has(text):
            page.wait_for_function('t => document.querySelector("#vinfo").textContent.includes(t)', arg=text)

        @step
        def edit_cells_in_viewer():
            mock_server.STATE['modes'] = {K1: 'chaos'}                     # 几遍认出的机台都不一样：红，底下给候选
            try:
                run_and_wait(make_images(os.path.join(WORK, 'e'), 1, start=110), '成功 1 张')
            finally:
                mock_server.STATE['modes'] = {}
            wait_viewer()
            cls, text = cell_of('machine')
            assert 'red' in cls, (cls, text)
            page.click('#vpanel dd[data-f="machine"]')
            page.wait_for_selector('#vpanel .cell-ed .alt')
            alts = page.eval_on_selector_all('#vpanel .cell-ed .alt', 'bs => bs.map(b => b.textContent)')
            assert 'VM-02' in alts and len(alts) >= 2, alts
            assert page.input_value('#vpanel .cell-ed input') == text
            page.screenshot(path=os.path.join(SHOTS, '4-核对改格子.png'))
            page.click('#vpanel dd[data-f="machine"]')                     # 再点一下：收起
            assert page.query_selector('#vpanel .cell-ed') is None
            page.click('#vpanel dd[data-f="part_number"]')
            page.press('#vpanel .cell-ed input', 'Escape')                  # Esc 只收起格子，核对窗口不关
            assert page.query_selector('#vpanel .cell-ed') is None and page.is_visible('#dlg-view')
            page.click('#vpanel dd[data-f="machine"]')
            page.click('#vpanel .cell-ed .alt >> text=VM-02')
            vinfo_has('MACHINE 改成 VM-02')
            assert cell_of('machine') == ('edit human', 'VM-02'), cell_of('machine')
            assert '✓ 人核过' in page.inner_text('#vpanel')
            assert '进了样板资料' in page.inner_text('#vinfo'), page.inner_text('#vinfo')
            kb = idb('kv', 'kb')
            mine = [r for r in kb['records'] if r['source'].startswith('核对 ')]
            assert len(mine) == 1 and mine[0]['machine'] == 'VM-02' and mine[0]['sheet'] == '核对', mine
            js = marked_book()
            ws = load_workbook(js).worksheets[0]
            assert ws['C4'].value == 'VM-02' and ws['C4'].fill.fgColor.rgb.endswith('E2EFDA'), (ws['C4'].value, ws['C4'].fill.fgColor.rgb)
            assert ws['C4'].font.color.rgb.endswith('375623') and ws['O4'].value == '✓ 人核过', ws['O4'].value
            assert not ws['D4'].fill.fgColor.rgb.endswith('E2EFDA')                # 没动的格子不染
            close_viewer()

            mock_server.STATE['modes'] = {K1: 'mismatch'}                  # 10 张里 9 合格 0 不合格：三格都红
            try:
                run_and_wait(make_images(os.path.join(WORK, 'e2'), 1, start=111), '成功 1 张')
            finally:
                mock_server.STATE['modes'] = {}
            wait_viewer()
            assert all('red' in cell_of(f)[0] for f in ('total_screened', 'passed', 'failed'))
            page.click('#vpanel dd[data-f="total_screened"]')
            page.click('#vpanel .cell-ed >> text=对的')
            vinfo_has('TOTAL_SCREENED 核过了'.replace('_', ' '))
            assert cell_of('total_screened') == ('edit human', '10') and 'red' in cell_of('failed')[0]
            assert 'PASSED 9 + FAILED 0 ≠ TOTAL 10' in page.inner_text('#vpanel')
            page.click('#vpanel dd[data-f="failed"]')
            page.fill('#vpanel .cell-ed input', '1o')
            page.press('#vpanel .cell-ed input', 'Enter')
            vinfo_has('还不对')
            assert 'red' in cell_of('failed')[0] and 'FAILED 不是数字：1o' in page.inner_text('#vpanel')
            page.click('#vpanel dd[data-f="failed"]')
            page.fill('#vpanel .cell-ed input', '1')
            page.press('#vpanel .cell-ed input', 'Enter')
            vinfo_has('FAILED 改成 1')
            assert [cell_of(f)[0] for f in ('total_screened', 'passed', 'failed')] == ['edit human', 'edit', 'edit human']
            assert '✓ 人核过' in page.inner_text('#vpanel') and '进了样板资料' in page.inner_text('#vinfo')
            run_id = page.input_value('#vruns')
            close_viewer()
            page.click('#check')                                           # 关了再开：改过的还在
            wait_viewer()
            assert page.input_value('#vruns') == run_id
            assert cell_of('failed') == ('edit human', '1'), cell_of('failed')
            kb = idb('kv', 'kb')
            assert len([r for r in kb['records'] if r['source'].startswith('核对 ')]) == 2
            close_viewer()

        @step
        def btmp_copies_total():
            mock_server.STATE['modes'] = {K1: 'nobtmp'}                    # 换刀调试单：单子上没有 BTMP
            try:
                run_and_wait(make_images(os.path.join(WORK, 'b'), 1, start=112), '成功 1 张')
            finally:
                mock_server.STATE['modes'] = {}
            wait_viewer()
            assert page.query_selector('#vpanel dd[data-f="btmp"]') is None
            text = page.inner_text('#vpanel')
            assert 'BTMP' not in text and 'TOTAL SCREENED' in text, text
            hs = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#vpanel dt')]
                .map(d => [d.textContent, Math.round(d.getBoundingClientRect().height)]))""")
            assert hs['TOTAL SCREENED'] == hs['MACHINE'], hs                  # 一行，不折成两行
            runs['btmp'] = page.input_value('#vruns')
            ws = load_workbook(marked_book()).worksheets[0]
            assert ws['I2'].value == 'BTMP' and ws['I4'].value == 1 == ws['J4'].value   # 表里 BTMP 抄 TOTAL SCREENED，贴进公司表就齐了
            assert (ws['I4'].fill.fgColor.rgb or '').endswith('FFE699')
            page.click('#vpanel dd[data-f="total_screened"]')              # 核对里改 TOTAL：BTMP 跟着变
            page.fill('#vpanel .cell-ed input', '3')
            page.press('#vpanel .cell-ed input', 'Enter')
            vinfo_has('TOTAL_SCREENED 改成 3'.replace('_', ' '))
            assert page.query_selector('#vpanel dd[data-f="btmp"]') is None
            ws = load_workbook(marked_book()).worksheets[0]
            assert ws['I4'].value == 3 == ws['J4'].value, (ws['I4'].value, ws['J4'].value)
            close_viewer()

        @step
        def names_dialog():
            page.click('#names')
            page.fill('#namestxt', '639/Lee Ah Kow\n# 注释\n232/Tan Mei Ling')
            page.click('#namesok')
            wait_log('✓ 名单存好了：2 人')
            total = int(re.fullmatch(r'名单：(\d+) 人', page.inner_text('#nhead')).group(1))   # 名单文本 2 人 + 样板资料里认识的
            assert total > 2 and page.inner_text('#npath') == f'其中 {total - 2} 人是样板资料里认识的', page.inner_text('#npath')

        @step
        def fill_into_company_book():                   # Song 2026-11-01：核完一点「填进公司表」，接着公司表最后一条往下写
            co = os.path.join(WORK, 'co')
            os.makedirs(co, exist_ok=True)
            book = company_book(os.path.join(co, 'TOOL BROKEN RECORD.xlsx'))   # OCT 页 8 条：第 4–11 行
            with open(book, 'rb') as f:
                original = f.read()
            # 选文件的窗口换成假的：交出浏览器自己那块地方（OPFS）里的一本，跟真文件一样能读能写
            page.evaluate('''async (b64) => {
                const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
                const root = await navigator.storage.getDirectory();
                const h = await root.getFileHandle('TOOL BROKEN RECORD.xlsx', { create: true });
                const w = await h.createWritable(); await w.write(bytes); await w.close();
                window.__picks = 0;
                window.showOpenFilePicker = async () => { window.__picks++; return [h]; };
            }''', base64.b64encode(original).decode())

            def company(name):
                b64 = page.evaluate('''async () => {
                    const root = await navigator.storage.getDirectory();
                    const f = await (await root.getFileHandle('TOOL BROKEN RECORD.xlsx')).getFile();
                    return (%s)(new Uint8Array(await f.arrayBuffer()));
                }''' % BYTES_B64)
                path = os.path.join(co, name)
                with open(path, 'wb') as f:
                    f.write(base64.b64decode(b64))
                return path

            def fill(expect, ask=None):
                page.evaluate('() => { document.querySelector("#vinfo").textContent = ""; }')
                page.click('#vfill')
                if ask:
                    page.wait_for_selector('#dlg-ask[open]')
                    text = page.inner_text('#dlg-ask')
                    assert ask in text and '没核对完，你确定要写入吗？看来阁下摸鱼心切啊' in text, text
                    page.click('#dlg-ask [data-close]' if expect is None else '#askok')
                    if expect is None:
                        return
                vinfo_has(expect)

            page.click('#check')
            wait_viewer()
            page.select_option('#vruns', runs['twelve'])
            vinfo_has('共 12 张')
            assert page.is_visible('#vfill') and 'primary' in page.get_attribute('#vfill', 'class')   # 没红的：按钮是蓝的
            clean = clean_matches(download('#vxlsx'), marked_book())
            fill('✓ 填进 TOOL BROKEN RECORD.xlsx：OCT 第 12–23 行（12 条）')
            assert page.evaluate('window.__picks') == 1
            first = company('填了一回.xlsx')
            wb = load_workbook(first)
            ws, old = wb['OCT'], load_workbook(book)['OCT']
            assert ws.max_row == 23 and [[ws.cell(row=r, column=k).value for k in range(1, 14)] for r in range(12, 24)] == clean
            for r in range(1, 12):                                               # 原来那几行一格不动
                assert [ws.cell(row=r, column=k).value for k in range(1, 14)] == [old.cell(row=r, column=k).value for k in range(1, 14)], r
            assert ws['A12'].number_format == ws['A11'].number_format and wb.sheetnames == ['SEPT', 'OCT', 'NAME']
            assert all(ws.cell(row=r, column=k).fill.fill_type is None for r in range(12, 24) for k in range(1, 14))   # 不标颜色
            fill('这批都已经在 TOOL BROKEN RECORD.xlsx 里了：一条没填')               # 再点一下：不重复填，也不再问选哪本
            assert page.evaluate('window.__picks') == 1
            page.fill('#vnum', '1')
            page.press('#vnum', 'Enter')
            vinfo_has('第 1 张')
            failed = cell_of('failed')[1]
            page.click('#vpanel dd[data-f="failed"]')                            # 弄出一格红的：提醒一句，点「取消」一条不写
            page.fill('#vpanel .cell-ed input', '1o')
            page.press('#vpanel .cell-ed input', 'Enter')
            vinfo_has('还不对')
            assert 'secondary' not in (page.get_attribute('#vfill', 'class') or '') and 'primary' not in page.get_attribute('#vfill', 'class')
            fill(None, ask='还有 1 格红的没核')
            with open(company('取消.xlsx'), 'rb') as f, open(first, 'rb') as g:
                assert f.read() == g.read()
            fill('✓ 填进 TOOL BROKEN RECORD.xlsx：上回填的改了 1 条（OCT 第 12 行）', ask='还有 1 格红的没核')   # 「写入」：照样填，红的那格照原样写
            assert load_workbook(company('摸鱼心切.xlsx'))['OCT']['K12'].value == '1o'
            page.click('#vpanel dd[data-f="failed"]')                            # 核完了再点：上回填的那一行就地改，不另起一行
            page.fill('#vpanel .cell-ed input', failed)
            page.press('#vpanel .cell-ed input', 'Enter')
            vinfo_has(f'FAILED 改成 {failed}')
            page.click('#vpanel dd[data-f="setter"]')
            assert cell_of('setter')[1] != '232/Tan Mei Ling'
            page.fill('#vpanel .cell-ed input', '232')                            # 只写工号：名字自己补上
            page.press('#vpanel .cell-ed input', 'Enter')
            page.wait_for_function('() => document.querySelector(\'#vpanel dd[data-f="setter"]\').textContent === "232/Tan Mei Ling"')
            fill('✓ 填进 TOOL BROKEN RECORD.xlsx：上回填的改了 1 条（OCT 第 12 行）')
            ws = load_workbook(company('核完再填.xlsx'))['OCT']
            assert ws.max_row == 23 and ws['M12'].value == '232/Tan Mei Ling' and ws['K12'].value == int(failed), (ws['M12'].value, ws['K12'].value)
            assert '填进过 TOOL BROKEN RECORD.xlsx' in page.get_attribute('#vfill', 'title')
            close_viewer()
            page.click('#gear')                                                  # ⚙ 里：记着哪本、能退回上一版
            page.wait_for_selector('#dlg-set[open]')
            assert page.is_visible('#corow') and 'TOOL BROKEN RECORD.xlsx' in page.inner_text('#coname')
            assert page.inner_text('#copick') == '换一本' and page.is_visible('#coundo')
            page.click('#coundo')
            page.wait_for_selector('#dlg-ask[open]')
            assert '退回上一版' in page.inner_text('#dlg-ask')
            page.click('#askok')
            page.wait_for_function('() => document.querySelector("#setnote").textContent.includes("填之前的样子了")')
            ws = load_workbook(company('退回.xlsx'))['OCT']
            assert ws['M12'].value != '232/Tan Mei Ling' and ws['K12'].value == '1o', (ws['M12'].value, ws['K12'].value)   # 退回到「核完再填」之前
            page.click('#dlg-set [data-close]')
            page.click('#check')                                                 # 退回以后再点：照样认得上回填的那一行，就地改回来
            wait_viewer()
            page.select_option('#vruns', runs['twelve'])
            vinfo_has('共 12 张')
            fill('✓ 填进 TOOL BROKEN RECORD.xlsx：上回填的改了 1 条（OCT 第 12 行）')
            ws = load_workbook(company('退回再填.xlsx'))['OCT']
            assert ws.max_row == 23 and ws['M12'].value == '232/Tan Mei Ling'
            page.screenshot(path=os.path.join(SHOTS, '5-填进公司表.png'))
            # 手机那种不能直接改文件的：先选表，填好的那本下载下来（这批没填过：照样接着往下填）
            page.select_option('#vruns', runs['btmp'])
            vinfo_has('共 1 张')
            page.evaluate('() => { delete window.showOpenFilePicker; window.showOpenFilePicker = undefined; }')
            reds = 'primary' not in page.get_attribute('#vfill', 'class')           # 这批还有红的：照样先问一声
            with page.expect_download() as d:
                with page.expect_file_chooser() as fc:
                    page.click('#vfill')
                fc.value.set_files(book)
                if reds:
                    page.wait_for_selector('#dlg-ask[open]')
                    page.click('#askok')
            assert d.value.suggested_filename == 'TOOL BROKEN RECORD.xlsx'
            phone = os.path.join(co, '手机填的.xlsx')
            d.value.save_as(phone)
            vinfo_has('填好的 TOOL BROKEN RECORD.xlsx 下载了，拿它换掉原来那本。OCT 第 12 行（1 条）')
            ws = load_workbook(phone)['OCT']
            assert ws.max_row == 12 and ws['C12'].value is not None
            close_viewer()

        @step
        def fill_after_reopening():                     # 选一回、以后点一下：关了页面再开，还记得是哪本（真浏览器的普通窗口那样）
            # Playwright 默认的浏览器环境跟无痕窗口一样，从浏览器存储里取回「选过的那本」会把整个浏览器弄崩；普通窗口没事，这里就开个普通的
            prof = tempfile.mkdtemp(prefix='luruseng-prof-')
            k = pw.chromium.launch_persistent_context(prof, viewport={'width': 1280, 'height': 860}, accept_downloads=True, locale='zh-CN')
            try:
                pg = k.new_page()
                pg.on('pageerror', lambda e: errors.append(f'reopen pageerror: {e}'))
                offline(pg)
                pg.goto(base)
                pg.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
                fill_key(pg, K1, '#key1')
                pg.set_input_files('#files', make_images(os.path.join(WORK, 'reopen'), 1, start=170))
                pg.click('#start')
                pg.wait_for_selector('#dlg-view[open]', timeout=60000)
                book = company_book(os.path.join(WORK, 'reopen-co.xlsx'))
                with open(book, 'rb') as f:
                    b64 = base64.b64encode(f.read()).decode()
                pg.evaluate('''async (b64) => {                 // 当成昨天选过：那本的「把手」存在浏览器里
                    const S = await import('./store.js');
                    const st = await S.openStore();
                    const root = await navigator.storage.getDirectory();
                    const h = await root.getFileHandle('TOOL BROKEN RECORD.xlsx', { create: true });
                    const w = await h.createWritable(); await w.write(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))); await w.close();
                    await st.put('kv', 'cohandle', h); await st.put('kv', 'coname', h.name);
                }''', b64)
                pg.reload()
                pg.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
                pg.evaluate('() => { window.__picks = 0; window.showOpenFilePicker = async () => { window.__picks++; throw new DOMException("no", "AbortError"); }; }')
                pg.click('#check')
                pg.wait_for_selector('#dlg-view[open]')
                pg.wait_for_function('() => document.querySelector("#vinfo").textContent.includes("共 1 张")')
                pg.click('#vfill')
                pg.wait_for_function('() => document.querySelector("#vinfo").textContent.includes("✓ 填进 TOOL BROKEN RECORD.xlsx：OCT 第 12 行（1 条）")')
                assert pg.evaluate('window.__picks') == 0                      # 没再问选哪本
                out = pg.evaluate('''async () => {
                    const f = await (await (await navigator.storage.getDirectory()).getFileHandle('TOOL BROKEN RECORD.xlsx')).getFile();
                    return (%s)(new Uint8Array(await f.arrayBuffer()));
                }''' % BYTES_B64)
                path = os.path.join(WORK, 'reopen-filled.xlsx')
                with open(path, 'wb') as f:
                    f.write(base64.b64decode(out))
                ws = load_workbook(path)['OCT']
                assert ws.max_row == 12 and ws['B12'].value, (ws.max_row, ws['B12'].value)
            finally:
                k.close()

        cat_imgs = make_images(os.path.join(WORK, 'q'), 2, start=30)

        @step
        def own_category_matches_desktop_book():
            page.click('#newcat')
            page.fill('#newname', '刀单')
            page.click('#newok')
            assert page.inner_text('#newerr') == '已经有「刀单」了'
            page.fill('#newname', '质检单')
            page.click('#newok')
            wait_log('「质检单」还没放过表')
            assert page.input_value('#cat') == '质检单' and page.inner_text('#cathint') == '自建 · 还没放过表'
            assert page.is_hidden('#names')
            out = run_and_wait(cat_imgs, '成功 2 张')
            assert any('类别「质检单」（还没定列：认全部内容）' in m for m in out), out
            wait_viewer()
            assert 'M/C No.' in page.inner_text('#vpanel')
            js = download('#vxlsx')
            assert js.endswith('_质检单.xlsx'), js
            same_book(js, python_book(cat_imgs, '质检单'))
            close_viewer()
            before = len(logs())
            page.click('#feed')
            assert page.input_value('#feedcat') == '质检单'
            page.set_input_files('#feedfiles', [js])
            page.wait_for_function('n => [...document.querySelectorAll("#log p")].slice(n).some(p => p.textContent.startsWith("「质检单」数据库："))', arg=before)
            out = '\n'.join(logs()[before:])
            assert '✓ 放进去' in out and '新增 2 行' in out and '新列：Date、M/C No.、Qty、Remark' in out, out
            assert page.inner_text('#cathint') == '自建 · 4 列 · 2 条记录'
            out = run_and_wait(make_images(os.path.join(WORK, 'q2'), 1, start=40), '成功 1 张')
            assert any('类别「质检单」（4 列）' in m for m in out), out
            close_viewer()
            page.select_option('#cat', '刀单')
            wait_log('数据库：')

        @step
        def bad_key_stops_and_keeps_photos():
            mock_server.STATE['modes'] = {K1: 'invalid'}
            try:
                out = run_and_wait(make_images(os.path.join(WORK, 'bad'), 2, start=50), '停工')
            finally:
                mock_server.STATE['modes'] = {}
            assert any('■ 停工：钥匙1 · HTTP 400：API key not valid' in m for m in out), out
            assert page.inner_text('#ngot') == '2' and page.inner_text('#state') == '出问题了', board(page)     # 照片还在列表里
            out = run_and_wait([], '成功 2 张')                                   # 钥匙好了再点开始：接着干
            assert any('成功 2 张' in m for m in out)
            close_viewer()

        @step
        def stop_button_marks_unfinished():
            mock_server.STATE['delay'] = 0.25
            try:
                add_photos(make_images(os.path.join(WORK, 's'), 12, start=60))
                page.click('#start')
                page.wait_for_function('() => Number(document.querySelector("#nok").textContent) >= 5', timeout=30000)
                page.click('#stop')
                wait_log('■ 已停止，没干完的下次接着干', timeout=60000)
                page.wait_for_function('() => !document.querySelector("#start").disabled')
            finally:
                mock_server.STATE['delay'] = 0
            left = page.inner_text('#droptxt')
            assert left.startswith('7 张：img_65.jpg'), left                     # 没干完的还在列表里
            page.click('#check')
            wait_viewer()
            page.fill('#vnum', '6')
            page.press('#vnum', 'Enter')
            page.wait_for_function('() => document.querySelector("#vpanel").textContent.includes("No. 6")')
            assert '未完成：已停止' in page.inner_text('#vpanel'), page.inner_text('#vpanel')
            close_viewer()
            page.click('#clear')

        @step
        def photos_of_all_kinds():
            d = os.path.join(WORK, 'kinds')
            os.makedirs(d, exist_ok=True)
            big = os.path.join(d, 'big.png')
            Image.new('RGBA', (4032, 3024), (0, 0, 0, 0)).save(big)
            rot = os.path.join(d, 'rot.jpg')
            im = Image.new('RGB', (900, 600), 'white')
            ex = im.getexif()
            ex[0x0112] = 6                                  # 横着拍的：看的时候要转 90°
            im.save(rot, exif=ex)
            paths = [big, rot]
            try:
                import pillow_heif
                pillow_heif.register_heif_opener()
                heic = os.path.join(d, 'iphone.heic')
                Image.new('RGB', (1000, 700), (200, 220, 240)).save(heic, format='HEIF')
                paths.append(heic)
            except ImportError:
                print('    （没装 pillow-heif，HEIC 不测）')
            out = run_and_wait(paths, f'成功 {len(paths)} 张', timeout=120000)
            wait_viewer()
            js = marked_book()
            ws = load_workbook(js).worksheets[0]
            widths = sorted(ws.cell(row=r, column=6).value for r in range(4, 4 + len(paths)))
            want = sorted([2048, 600] + ([1000] if len(paths) == 3 else []))
            assert widths == want, (widths, out)
            close_viewer()

        @step
        def title_on_the_right_turns_upright_number_in_top_right():
            d = os.path.join(WORK, 'side')
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, 'side.jpg')
            Image.new('RGB', (900, 600), 'white').save(p)
            mock_server.STATE['modes'] = {K1: 'side_right'}
            try:
                run_and_wait([p], '成功 1 张')
            finally:
                mock_server.STATE['modes'] = {}
            wait_viewer()
            page.wait_for_function('() => { const i = document.querySelector("#vphoto img"); return i && i.complete && i.naturalWidth > 0; }')
            fits = page.evaluate('''() => { const b = document.querySelector("#vphoto").getBoundingClientRect();
                const i = document.querySelector("#vphoto img"), r = i.getBoundingClientRect();
                const s = Math.min(r.width / i.naturalWidth, r.height / i.naturalHeight);   // object-fit: contain 实际画多大
                return [i.naturalWidth * s <= b.width + 1, i.naturalHeight * s <= b.height + 1, r.top >= b.top - 1, r.bottom <= b.bottom + 1]; }''')
            assert all(fits), fits                                               # 竖的照片整张放得下，不被裁掉
            z = download('#vzip')
            im = Image.open(io.BytesIO(zipfile.ZipFile(z).read('01.jpg'))).convert('RGB')
            assert im.size == (600, 900), im.size                                 # 标题在右边：转成竖的
            red = [(x, y) for x in range(0, im.width, 2) for y in range(0, im.height, 2)
                   if (lambda q: q[0] > 170 and q[1] < 70 and q[2] < 70)(im.getpixel((x, y)))]
            corner = [1 for x, y in red if x > im.width * 0.6 and y < im.height * 0.3]
            assert red and len(corner) / len(red) > 0.95, (len(red), len(corner))   # 编号印在右上角，字是正的
            close_viewer()

        @step
        def settings_backup_restore_and_forget_keys():
            page.click('#gear')
            page.wait_for_selector('#dlg-set[open]')
            assert '录入僧网页版 v' in page.inner_text('#setver') and '千手院方丈释手' in page.inner_text('#setver')
            assert '数据库 25 条' in page.inner_text('#usage'), page.inner_text('#usage')   # 22 条放进去的 + 核对里核完的 3 条（改格子那步 2 条、填公司表那步 1 条）
            page.screenshot(path=os.path.join(SHOTS, '4-设置.png'))
            assert page.get_attribute('#hub', 'href') == 'https://qianshoulab.github.io/'
            assert page.inner_text('#setcontact') == ('要什么新功能、有修改建议，或洽谈商业合作请直接找方丈飞鸽传书：oilsongchengmin@gmail.com\n'
                                                      '千手院总舵：qianshoulab.github.io')    # Song 2026-11-01 给的原话
            assert page.get_attribute('#setcontact a', 'href') == 'https://qianshoulab.github.io/'
            assert page.get_attribute('#setcontact a', 'target') == '_blank'
            page.eval_on_selector('#mail', 'a => a.addEventListener("click", e => e.preventDefault())')   # 测试里不真去开邮件程序
            page.click('#mail')                                                   # 方丈邮箱：先复制邮箱，底下一行写出来
            page.wait_for_function('() => document.querySelector("#setnote").textContent.includes("已复制")')
            assert page.get_attribute('#mail', 'href') is None                    # 只复制、亮出邮箱，不开邮件程序
            assert page.text_content('#setnote').startswith(page.get_attribute('#mail', 'title'))
            assert page.evaluate('navigator.clipboard.readText()') == page.get_attribute('#mail', 'title')
            assert page.get_attribute('#mail', 'title').startswith('oilsongchengmin@')
            path = download('#backup')
            data = json.load(open(path, encoding='utf-8'))
            assert data['app'] == 'luruseng-web' and len(data['kb']['records']) == 25 and '质检单' in data['cats']
            assert K1 not in json.dumps(data)                                     # 钥匙不进备份
            page.set_input_files('#restorefile', path)
            wait_log('✓ 恢复好了（合并进来，原来的一条没删）：数据库新增 0 条')
            page.click('#gear')
            page.wait_for_selector('#dlg-set[open]')
            page.click('#setrows label:nth-child(2) .switch')                    # 关掉「记住钥匙」
            page.click('#dlg-set [data-close]')
            page.reload()
            page.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
            assert page.input_value('#key1') == ''
            fill_key(page, K1, '#key1')
            page.click('#gear')
            page.wait_for_selector('#dlg-set[open]')
            page.click('#setrows label:nth-child(2) .switch')
            page.click('#dlg-set [data-close]')
            page.reload()
            page.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
            assert page.input_value('#key1') == K1

        @step
        def delete_a_batch():
            page.click('#check')
            wait_viewer()
            n0 = page.eval_on_selector('#vruns', 's => s.options.length')
            page.click('#vdel')
            page.click('#dlg-ask [data-close]')
            assert page.eval_on_selector('#vruns', 's => s.options.length') == n0
            page.click('#vdel')
            page.click('#askok')
            page.wait_for_function('n => document.querySelector("#vruns").options.length === n - 1', arg=n0)
            close_viewer()

        @step
        def redo_switch_does_done_photos_again():   # Song 2026-11-02：「加个做过的也可以做的设置开关方便测试」
            def flip():
                page.click('#gear')
                page.wait_for_selector('#dlg-set[open]')
                row = page.locator('#setrows label:nth-child(3)')
                assert row.inner_text().startswith('干过的照片也重干'), row.inner_text()
                row.locator('.switch').click()
                page.click('#dlg-set [data-close]')
            close_viewer()
            two = imgs[:2]
            out = '\n'.join(run_and_wait(two, '收工'))
            assert out.count('以前干过') == 2 and '列表里没有新照片' in out, out           # 关着（默认）：照旧跳过
            flip()
            wait_log('干过的照片也重干：开了')
            out = '\n'.join(run_and_wait(two))
            assert '↻ 2 张以前干过，⚙ 开着「干过的照片也重干」，这回照样认' in out and '2 张，按拍摄顺序编号 1–2' in out, out
            assert '跳过' not in out, out
            wait_viewer()                                                         # 干完照样自动打开核对
            close_viewer()
            add_photos(two)                                                       # 放进来还没开工页面就被关了：重新打开照样拿回来
            page.wait_for_function('''async () => { const S = await import('./store.js');
                return (await (await S.openStore()).prefixed('photos', 'pending/')).length === 2; }''')
            page.reload()
            wait_log('上回留下的 2 张照片还在列表里')
            before = len(logs())
            page.click('#start')
            page.wait_for_function('n => [...document.querySelectorAll("#log p")].slice(n).some(p => p.textContent.includes("成功"))', arg=before, timeout=60000)
            page.wait_for_function('() => !document.querySelector("#start").disabled')
            assert '↻ 2 张以前干过' in '\n'.join(logs()[before:]), logs()[before:]
            wait_viewer()
            close_viewer()
            flip()
            wait_log('干过的照片也重干：关了')
            out = '\n'.join(run_and_wait(two, '收工'))
            assert out.count('以前干过') == 2 and '列表里没有新照片' in out, out           # 关回去：又跳过了

        @step
        def progress_counts_up_and_says_go_slack():
            m = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
            p = m.new_page()
            p.on('pageerror', lambda e: errors.append(f'progress pageerror: {e}'))
            offline(p)
            # 谷歌慢一点、快慢不一（在浏览器里等，别堵住这边转发请求的线程）：看得见 0、1、2、3 往上跳
            p.add_init_script('''(() => { const of = window.fetch; let k = 0;
              window.fetch = async (u, o) => { if (String(u).includes('googleapis.com')) await new Promise(r => setTimeout(r, 900 + 500 * (k++ % 3))); return of(u, o); };
            })()''')
            p.goto(base)
            p.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
            p.evaluate('''() => { window.__seq = []; new MutationObserver(() => {
                const t = document.querySelector("#nok").textContent; if (window.__seq.at(-1) !== t) window.__seq.push(t);
              }).observe(document.querySelector("#nok"), {childList: true, subtree: true, characterData: true}); }''')
            try:
                p.set_input_files('#files', make_images(os.path.join(WORK, 'prog'), 3, start=70))
                fill_key(p, K1, '#key1')
                p.click('#start')
                p.wait_for_function('() => document.querySelector("#status").textContent === "你可以去摸鱼了，剩下的交给老衲。"', timeout=5000)
                assert p.inner_text('#state') == '在干活' and p.inner_text('#nok') == '0', board(p)
                p.wait_for_function('() => parseFloat(document.querySelector("#bar").style.width) > 3', timeout=4000)   # 还没认完一张，条已经在爬
                p.wait_for_timeout(700)
                top = p.evaluate('() => document.querySelector("#board").getBoundingClientRect().top')
                assert 0 <= top < 844, top                                         # 手机上自己滚到任务状态
                p.screenshot(path=os.path.join(SHOTS, '7-手机干活中.png'))
                wait_done(p, 3)
                seq = p.evaluate('() => window.__seq')
                assert seq in (['1', '2', '3'], ['0', '1', '2', '3']), seq   # 一张一张往上跳，不跳格
                assert p.inner_text('#status') == '3 条记录到手。干完你核对就好了。', p.inner_text('#status')
                if p.is_visible('#dlg-view'):
                    p.click('#vclose')
                p.screenshot(path=os.path.join(SHOTS, '7-手机干完.png'))
            finally:
                m.close()

        def idb_get(pg, store, key):
            return pg.evaluate("""([s, k]) => new Promise((ok, bad) => {
                const r = indexedDB.open('luruseng-web');
                r.onsuccess = () => { const q = r.result.transaction(s).objectStore(s).get(k);
                  q.onsuccess = () => { r.result.close(); ok(q.result === undefined ? null : q.result); }; q.onerror = () => bad(q.error); };
                r.onerror = () => bad(r.error);
            })""", [store, key])

        PENDING = """() => new Promise((ok) => { const r = indexedDB.open('luruseng-web');
            r.onsuccess = () => { const q = r.result.transaction('photos').objectStore('photos').getAllKeys(IDBKeyRange.bound('pending/', 'pending/\\uffff'));
              q.onsuccess = () => { r.result.close(); ok(q.result.map(k => k.slice(8).split('|')[0])); }; q.onerror = () => ok(null); };
            r.onerror = () => ok(null); })"""

        def wait_pending(pg, n, timeout=10):  # 等存着的原照片（还没干完的）正好 n 张（wait_for_function 不等 Promise，只能自己轮询）
            end = time.time() + timeout
            while True:
                left = pg.evaluate(PENDING)
                if left is not None and len(left) == n:
                    return left
                assert time.time() < end, f'存着的照片应该是 {n} 张，现在是 {left}'
                pg.wait_for_timeout(100)

        @step
        def killed_midway_comes_back_and_finishes():
            k = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2, is_mobile=True,
                                    has_touch=True, accept_downloads=True)
            # 谷歌回得有快有慢（在浏览器里等）：一批 5 张陆续认完，好在中间把页面杀掉
            k.add_init_script("""(() => { const of = window.fetch; let n = 0;
              window.fetch = async (u, o) => { if (String(u).includes('googleapis.com')) await new Promise(r => setTimeout(r, [150, 600, 1100, 1600, 2100][n++ % 5])); return of(u, o); };
            })()""")
            k.add_init_script("""document.addEventListener('DOMContentLoaded', () => { const el = document.querySelector('#status'); window.__slogans = [];
              new MutationObserver(() => { if (window.__slogans.at(-1) !== el.textContent) window.__slogans.push(el.textContent); })
                .observe(el, { childList: true, characterData: true, subtree: true }); })""")       # 进度条底下那句话先后说过啥

            def open_app():
                pg = k.new_page()
                pg.on('pageerror', lambda e: errors.append(f'kill pageerror: {e}'))
                pg.on('console', lambda m: errors.append(f'kill console.{m.type}: {m.text}')
                      if m.type == 'error' and 'Failed to load resource' not in m.text else None)
                offline(pg)
                pg.goto(base)
                pg.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
                return pg

            def peek(fn):                     # 页面被杀之后，浏览器里到底存下了什么（开个不跑录入僧的页面看）
                q = k.new_page()
                q.goto(base + 'icon-180.png')
                try:
                    return fn(q)
                finally:
                    q.close()

            def logs_of(pg):
                return pg.eval_on_selector_all('#log p', 'ps => ps.map(p => p.textContent)')

            try:
                p = open_app()
                fill_key(p, K1, '#key1')
                p.set_input_files('#files', make_images(os.path.join(WORK, 'kill'), 8, start=140))
                p.click('#start')
                p.wait_for_function('() => Number(document.querySelector("#nok").textContent) >= 2', timeout=30000)
                p.screenshot(path=os.path.join(SHOTS, '9-被杀之前.png'))
                p.close()                                                       # 手机把页面杀了
                work, run, left = peek(lambda q: (lambda w: (w, idb_get(q, 'runs', w['run']), q.evaluate(PENDING)))(idb_get(q, 'kv', 'work')))
                done = sorted({r['no'] for r in run['rows']})
                assert 2 <= len(done) < 8 and len(work['items']) == 8, (done, work)
                todo = {f'img_{139 + no}.jpg' for no in range(1, 9) if no not in done}
                assert todo <= set(left), (sorted(left), done)                  # 没干完的照片都还存着
                calls = dict(mock_server.STATE['calls'])

                p = open_app()                                                  # 重新打开：不点、不选，自己接着干
                p.wait_for_function('() => document.querySelector("#state").textContent === "干完了"', timeout=60000)
                text = '\n'.join(logs_of(p))
                assert f'老衲诈尸接着干：还剩 {8 - len(done)} 张，接着写进 {run["xlsx"]}，编号不变' in text, text
                assert '以前干过' not in text and '没存住' not in text, text
                assert board(p) == ('干完了', 8, 0), board(p)
                assert p.inner_text('#status') == '8 条记录到手。干完你核对就好了。', p.inner_text('#status')
                said = p.evaluate('() => window.__slogans')
                assert '页面被关了一回，老衲诈尸接着干，你接着摸鱼。' in said and said[-1] == '8 条记录到手。干完你核对就好了。', said
                for no in done:                                                 # 被杀之前干完的：一张都没重干
                    assert mock_server.STATE['calls'][939 + no] == calls[939 + no] == 2, (no, calls.get(939 + no))
                after = idb_get(p, 'runs', work['run'])
                assert sorted(r['no'] for r in after['rows']) == list(range(1, 9)), after['rows']   # 同一本表，1–8 各一行
                assert all(r['kind'] == 'rec' and not r.get('left') for r in after['rows'])
                assert idb_get(p, 'kv', 'work') is None                         # 这一笔了结了
                wait_pending(p, 0)                                              # 干完了：存的原照片清掉
                assert not re.match(r'\d+ 张', p.inner_text('#droptxt')), p.inner_text('#droptxt')
                p.wait_for_selector('#dlg-view[open]')
                with p.expect_download() as d:
                    p.click('#vxlsx')
                assert d.value.suggested_filename == run['xlsx']
                path = os.path.join(WORK, 'kill-' + d.value.suggested_filename)
                d.value.save_as(path)
                ws = load_workbook(path).worksheets[0]                          # 「下载」是干净的那本：没编号，OPR 在第 5 列
                assert ws.max_row == 11 and ws.max_column == 13, (ws.max_row, ws.max_column)
                assert [int(ws.cell(row=r, column=5).value) for r in range(4, 12)] == [940 + i for i in range(8)], \
                    [ws.cell(row=r, column=5).value for r in range(4, 12)]          # 照片和编号对得上，一条不少
                p.click('#vclose')
                p.screenshot(path=os.path.join(SHOTS, '9-诈尸干完.png'))

                # 点了开始、照片还没存完页面就被杀（在 iPhone 上：切走马上被冻住，后来被杀）：存住的自己干完，没存住的点名
                p.set_input_files('#files', make_images(os.path.join(WORK, 'half'), 1, start=160))
                kept = wait_pending(p, 1)
                ids = p.evaluate("""() => new Promise((ok) => { const r = indexedDB.open('luruseng-web');
                    r.onsuccess = () => { const q = r.result.transaction('photos').objectStore('photos').getAllKeys(IDBKeyRange.bound('pending/', 'pending/\\uffff'));
                      q.onsuccess = () => { r.result.close(); ok(q.result.map(k => k.slice(8))); }; }; })""")
                p.evaluate("""want => new Promise((ok) => { const r = indexedDB.open('luruseng-web');
                    r.onsuccess = () => { const t = r.result.transaction('kv', 'readwrite');
                      t.objectStore('kv').put({ at: Date.now(), auto: false, stuck: 0, want }, 'work'); t.oncomplete = () => { r.result.close(); ok(); }; }; })""",
                           ids + ['ghost.jpg|12345|1700000000000'])
                p.close()
                p = open_app()
                p.wait_for_function('() => document.querySelector("#state").textContent === "干完了"', timeout=60000)
                text = '\n'.join(logs_of(p))
                assert '▶ 上回刚开工页面就被关了，老衲诈尸重新开工' in text and '⚠ 这 1 张还没存进浏览器页面就被关了，得重选：ghost.jpg' in text, text
                assert kept == ['img_160.jpg'] and board(p) == ('干完了', 1, 0), board(p)
                assert idb_get(p, 'kv', 'work') is None
                wait_pending(p, 0)
                if p.is_visible('#dlg-view'):
                    p.click('#vclose')

                p.set_input_files('#files', make_images(os.path.join(WORK, 'keep'), 2, start=150))   # 选了没开工就被关
                assert sorted(wait_pending(p, 2)) == ['img_150.jpg', 'img_151.jpg']
                p.close()
                p = open_app()
                p.wait_for_function('() => [...document.querySelectorAll("#log p")].some(p => p.textContent.includes("上回留下的 2 张照片还在列表里"))')
                assert p.inner_text('#droptxt').startswith('2 张：img_150.jpg'), p.inner_text('#droptxt')
                p.click('#clear')
                wait_pending(p, 0)
                p.close()
                p = open_app()
                assert not re.match(r'\d+ 张', p.inner_text('#droptxt'))
                assert not any('上回' in m for m in logs_of(p)), logs_of(p)
            finally:
                k.close()

        @step
        def phone_sends_and_pc_starts_by_itself():
            if not relay_url:
                print('    （没有中转站代码，手机传图不测）')
                return
            # 顺带装成锁了屏：页面看不见的时候 img.decode() 一直不回来（Song 电脑上真遇到过），两头照样得干完
            init = (f"window.LURUSENG_RELAY = '{relay_url}';"
                    "HTMLImageElement.prototype.decode = function () { return new Promise(() => {}); };")
            pc = browser.new_context(viewport={'width': 1280, 'height': 860}, accept_downloads=True, locale='zh-CN')
            ph = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
            for c in (pc, ph):
                c.add_init_script(init)

            def opened(ctx, url, wait_log=True):
                pg = ctx.new_page()
                pg.on('pageerror', lambda e: errors.append(f'phone-test pageerror: {e}'))
                pg.on('console', lambda m: errors.append(f'phone-test console.{m.type}: {m.text}')
                      if m.type == 'error' and 'Failed to load resource' not in m.text else None)
                offline(pg)
                pg.goto(url)
                if wait_log:
                    pg.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
                return pg

            def logs_of(pg):
                return '\n'.join(pg.eval_on_selector_all('#log p', 'ps => ps.map(p => p.textContent)'))

            try:
                a = opened(pc, base)
                assert a.is_visible('#phone') and '手机扫个码' in a.inner_text('#phinttxt')
                fill_key(a, K1, '#key1')
                a.click('#phone')
                a.wait_for_selector('#dlg-phone[open]')
                a.wait_for_function('() => !!document.querySelector("#qr svg")')
                link = a.get_attribute('#qr', 'data-link')
                assert '/web/send.html#r=' in link and '&k=' in link, link
                room = link.split('#r=')[1].split('&')[0]
                a.wait_for_function('() => document.querySelector("#pstate").textContent.includes("已配对")', timeout=15000)
                a.screenshot(path=os.path.join(SHOTS, '10-手机传图二维码.png'))

                b = opened(ph, link, wait_log=False)                            # 手机扫码打开的那一页
                b.wait_for_function('() => document.querySelector("#pcstate").textContent.includes("电脑在线")', timeout=15000)
                a.wait_for_selector('#dlg-phone:not([open])', state='attached', timeout=15000)   # 手机一连上，二维码自己收起来，不用人点
                assert '📱 手机连上了，二维码收起来了' in logs_of(a), logs_of(a)
                assert not b.is_visible('#tipwait')                                # 不是 iPhone：不提相册会愣
                ip = browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True,
                                         user_agent='Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 '
                                                    '(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1')
                ip.add_init_script(init)
                c = opened(ip, link, wait_log=False)
                c.wait_for_selector('#tipwait', state='visible')                  # iPhone：先说相册点完「添加」会愣一会儿，不是死机
                assert '不是死机' in c.inner_text('#tipwait')
                ip.close()
                b.set_input_files('#files', make_images(os.path.join(WORK, 'ph'), 3, start=170, lined=True))
                b.wait_for_function('() => document.querySelector("#st").textContent.includes("电脑收齐 3 张")', timeout=30000)
                a.wait_for_function('() => document.querySelector("#state").textContent === "干完了"', timeout=60000)
                text = logs_of(a)
                assert '📱 手机传来 3 张，收齐了，开工' in text, text
                assert board(a) == ('干完了', 3, 0), board(a)
                b.wait_for_function('() => document.querySelector("#say").textContent.includes("干完了，成功 3 · 失败 0")', timeout=15000)
                b.screenshot(path=os.path.join(SHOTS, '10-手机传完.png'))
                run_id = a.evaluate("""() => new Promise((ok) => { const r = indexedDB.open('luruseng-web');
                    r.onsuccess = () => { const q = r.result.transaction('kv').objectStore('kv').get('cfg'); q.onsuccess = () => ok(q.result.lastRun); }; })""")
                rows = a.evaluate("""id => new Promise((ok) => { const r = indexedDB.open('luruseng-web');
                    r.onsuccess = () => { const q = r.result.transaction('runs').objectStore('runs').get(id); q.onsuccess = () => ok(q.result.rows.map(x => [x.no, x.values.opr_no])); }; })""", run_id)
                assert [[n, str(v)] for n, v in rows] == [[1, '970'], [2, '971'], [3, '972']], rows   # 按拍摄顺序编号，一张不少
                left = a.evaluate(f"fetch('{relay_url}/r/{room}/items').then(r => r.json())")
                assert left == [], left                                                # 取走就删
                if a.is_visible('#dlg-view'):
                    a.click('#vclose')
                assert b.locator('#thumbs img').count() == 3                           # 163：每发一张手机上留个小图

                # 163 白纸：手机量出来是白的就不发照片，只报「第 N 张是白纸」；电脑弹提示条，不开工、不查重
                wp = os.path.join(WORK, 'white', 'image.jpg')
                os.makedirs(os.path.dirname(wp), exist_ok=True)
                Image.new('RGB', (4032, 3024), (255, 255, 255)).save(wp, quality=90)
                b.set_input_files('#files', [wp])
                b.wait_for_function('() => document.querySelector("#thumbs figure.blank")', timeout=30000)
                assert '从相册选着传' in b.inner_text('#thumbs'), b.inner_text('#thumbs')
                a.wait_for_function('() => !document.querySelector("#why").hidden && '
                                    'document.querySelector("#whytxt").textContent.includes("第 1 张是白纸")', timeout=30000)
                assert 'image.jpg 是白纸' in logs_of(a), logs_of(a)
                b.wait_for_function('() => document.querySelector("#st").textContent.includes("电脑收齐 1 张")', timeout=15000)
                assert a.evaluate(f"fetch('{relay_url}/r/{room}/items').then(r => r.json())") == []
                a.wait_for_timeout(1500)
                tail = logs_of(a).split('\n')[-3:]
                assert '📱 手机这趟 1 张全是白纸，不开工' in tail, tail
                assert not any('以前干过' in x or '收齐了' in x or x.startswith('▶') for x in tail), tail
                b.screenshot(path=os.path.join(SHOTS, '10-手机白纸不发.png'))
                a.screenshot(path=os.path.join(SHOTS, '10-电脑白纸提示.png'))

                a.close()                                                              # 电脑关了：照片先存在中转站
                b.wait_for_function('() => document.querySelector("#pcstate").textContent.includes("电脑没开")', timeout=15000)
                b.set_input_files('#files', make_images(os.path.join(WORK, 'ph2'), 2, start=175, lined=True))
                b.wait_for_function('() => document.querySelector("#st").textContent.includes("送出 2/2")', timeout=30000)
                assert '照片在中转站等着' in b.inner_text('#say'), b.inner_text('#say')
                a = opened(pc, base)                                                   # 电脑再打开：自己取、自己干
                a.wait_for_function('() => document.querySelector("#state").textContent === "干完了"', timeout=60000)
                assert '📱 手机传来 2 张，收齐了，开工' in logs_of(a), logs_of(a)
                b.wait_for_function('() => document.querySelector("#st").textContent.includes("电脑收齐 2 张")', timeout=15000)
                assert a.evaluate(f"fetch('{relay_url}/r/{room}/items').then(r => r.json())") == []
            finally:
                pc.close()
                ph.close()

        @step
        def phone_layout():
            m = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
            p = m.new_page()
            p.on('pageerror', lambda e: errors.append(f'phone pageerror: {e}'))
            offline(p)
            p.goto(base)
            p.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
            sw = p.evaluate('() => [document.documentElement.scrollWidth, window.innerWidth]')
            assert sw[0] <= sw[1], sw                                             # 不横着滚
            p.screenshot(path=os.path.join(SHOTS, '5-手机.png'), full_page=True)
            for btn, dlg in (('#gear', '#dlg-set'), ('#names', '#dlg-names'), ('#feed', '#dlg-feed'), ('#newcat', '#dlg-new')):
                p.click(btn)
                p.wait_for_selector(f'{dlg}[open]')
                box = p.evaluate('d => { const r = document.querySelector(d + " .dcard").getBoundingClientRect(); return [r.left, r.right, innerWidth]; }', dlg)
                assert 0 <= box[0] and box[1] <= box[2], (dlg, box)              # 对话框整个在屏幕里，左边不被切掉
                if dlg == '#dlg-set':
                    p.screenshot(path=os.path.join(SHOTS, '5-手机设置.png'))
                p.click(f'{dlg} [data-close]')
                p.wait_for_selector(f'{dlg}:not([open])', state='attached')
            p.set_input_files('#files', imgs[:3])
            fill_key(p, K1, '#key1')
            p.click('#start')
            p.wait_for_selector('#dlg-view[open]', timeout=60000)
            p.wait_for_function('() => { const i = document.querySelector("#vphoto img"); return i && i.naturalWidth > 0; }')
            sw = p.evaluate('() => [document.documentElement.scrollWidth, window.innerWidth]')
            assert sw[0] <= sw[1], sw
            p.screenshot(path=os.path.join(SHOTS, '6-手机核对.png'))
            hs = p.evaluate("""() => Object.fromEntries([...document.querySelectorAll('#vpanel dt')]
                .map(d => [d.textContent, Math.round(d.getBoundingClientRect().height)]))""")
            assert hs['TOTAL SCREENED'] == hs['MACHINE'], hs                  # 手机上 TOTAL SCREENED 也是一行
            p.click('#vpanel dd[data-f="machine"]')                            # 手机上点格子改
            p.wait_for_selector('#vpanel .cell-ed input')
            sw = p.evaluate('() => [document.documentElement.scrollWidth, window.innerWidth]')
            assert sw[0] <= sw[1], sw
            p.eval_on_selector('#vpanel .cell-ed', 'e => e.scrollIntoView({block: "center"})')
            p.screenshot(path=os.path.join(SHOTS, '6-手机改格子.png'))
            m.close()

        @step
        def phone_one_tap():                    # 183：红格子后面直接「对的」和猜的值，点一下就定
            mock_server.STATE['modes'] = {K1: 'quick'}
            m = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=2, is_mobile=True, has_touch=True)
            try:
                p = m.new_page()
                p.on('pageerror', lambda e: errors.append(f'quick pageerror: {e}'))
                offline(p)
                p.goto(base)
                p.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
                p.set_input_files('#files', make_images(os.path.join(WORK, 'q1'), 1, start=193))
                fill_key(p, K1, '#key1')
                p.click('#start')
                p.wait_for_selector('#dlg-view[open]', timeout=60000)
                p.wait_for_selector('#vpanel .cellrow .quick')

                def quick():
                    return p.eval_on_selector_all('#vpanel .cellrow', 'rs => Object.fromEntries(rs.map(r => '
                                                  '[r.querySelector("dd").dataset.f, [...r.querySelectorAll(".quick")].map(b => b.textContent)]))')

                def cell(f):
                    return tuple(p.eval_on_selector(f'#vpanel dd[data-f="{f}"]', 'd => [d.className, d.textContent]'))

                def said(text):
                    p.wait_for_function('t => document.querySelector("#vinfo").textContent.includes(t)', arg=text)
                    p.wait_for_timeout(500)      # 连着两下隔开点（太快的第二下页面故意不认）

                got = quick()
                assert got == {'machine': ['对的', 'VM-01'], 'shift': ['对的', 'N'], 'setter': ['对的']}, got
                boxes = p.eval_on_selector_all('#vpanel .cellrow .quick', 'bs => bs.map(b => { const r = b.getBoundingClientRect(); return [r.width, r.height, r.right]; })')
                assert all(w >= 44 and h >= 44 and right <= 390 for w, h, right in boxes), boxes
                sw = p.evaluate('() => [document.documentElement.scrollWidth, window.innerWidth]')
                assert sw[0] <= sw[1], sw
                assert cell('shift') == ('edit red', 'D') and cell('machine') == ('edit red', 'VM-07'), (cell('shift'), cell('machine'))
                p.eval_on_selector('#vpanel dd[data-f="machine"]', 'e => e.scrollIntoView({block: "start"})')
                p.screenshot(path=os.path.join(SHOTS, '11-手机一下就定.png'))
                p.tap('#vpanel dd[data-f="shift"]')                        # 点值本身照旧打开改，D、N 都在
                p.wait_for_selector('#vpanel .cell-ed .alt')
                assert p.eval_on_selector_all('#vpanel .cell-ed .alt', 'bs => bs.map(b => b.textContent)') == ['D', 'N']
                assert p.input_value('#vpanel .cell-ed input') == 'D'
                p.eval_on_selector('#vpanel .cell-ed', 'e => e.scrollIntoView({block: "center"})')
                p.screenshot(path=os.path.join(SHOTS, '11-手机点开的猜.png'))
                p.tap('#vpanel dd[data-f="shift"]')                        # 再点一下收起
                p.tap('#vpanel button.qalt[data-f="shift"]')               # D 错了点 N
                said('SHIFT 改成 N')
                assert cell('shift') == ('edit human', 'N'), cell('shift')
                p.tap('#vpanel button.qok[data-f="machine"]')              # 「对的」一下就定
                said('MACHINE 核过了')
                assert cell('machine') == ('edit human', 'VM-07'), cell('machine')
                assert quick() == {'setter': ['对的']}, quick()
                p.eval_on_selector('#vpanel dd[data-f="shift"]', 'e => e.scrollIntoView({block: "center"})')
                p.screenshot(path=os.path.join(SHOTS, '11-手机点完变绿.png'))
                p.tap('#vpanel button.qok[data-f="setter"]')
                said('SETTER 核过了')
                assert quick() == {} and '✓ 人核过' in p.inner_text('#vpanel'), p.inner_text('#vpanel')
            finally:
                mock_server.STATE['modes'] = {}
                m.close()

        @step
        def quad_one_photo_four_forms():
            m = browser.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=3, is_mobile=True, has_touch=True,
                                    user_agent='Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 '
                                               '(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1', accept_downloads=True)
            def opened():
                q = m.new_page()
                q.on('pageerror', lambda e: errors.append(f'quad pageerror: {e}'))
                q.on('console', lambda msg: errors.append(f'quad console.{msg.type}: {msg.text}')
                     if msg.type == 'error' and 'Failed to load resource' not in msg.text else None)
                offline(q)
                q.goto(base)
                q.wait_for_function('() => document.querySelectorAll("#log p").length >= 1')
                return q

            def text(q):
                return '\n'.join(q.eval_on_selector_all('#log p', 'ps => ps.map(p => p.textContent)'))

            def said(q, word, timeout=60000):
                q.wait_for_function('w => [...document.querySelectorAll("#log p")].some(p => p.textContent.includes(w))', arg=word, timeout=timeout)

            def pending(q):                      # 浏览器里存着、还没干完的照片
                return q.evaluate("""() => new Promise((ok) => { const r = indexedDB.open('luruseng-web');
                    r.onsuccess = () => { const g = r.result.transaction('photos').objectStore('photos').getAllKeys(IDBKeyRange.bound('pending/', 'pending/\\uffff'));
                      g.onsuccess = () => ok(g.result); }; })""")

            def stored(q, n):                    # 存是一张一张慢慢存的：等它存到这个数
                for _ in range(100):
                    if len(pending(q)) == n:
                        return pending(q)
                    q.wait_for_timeout(100)
                raise AssertionError((n, pending(q)))

            def colours(q):                      # 最后那批：每个编号认的那张图里是哪个色块 -> {编号: 0..3}
                return q.evaluate("""marks => new Promise((ok) => { const r = indexedDB.open('luruseng-web');
                    r.onsuccess = () => { const db = r.result, c = db.transaction('kv').objectStore('kv').get('cfg');
                      c.onsuccess = () => { const id = c.result.lastRun, st = db.transaction('photos').objectStore('photos');
                        const range = IDBKeyRange.bound(id + '/', id + '/\\uffff'), ks = st.getAllKeys(range), vs = st.getAll(range);
                        vs.onsuccess = async () => { const out = {};
                          for (let i = 0; i < ks.result.length; i++) {
                            const b = await createImageBitmap(vs.result[i]), cv = new OffscreenCanvas(200, Math.round(200 * b.height / b.width));
                            const g = cv.getContext('2d'); g.drawImage(b, 0, 0, cv.width, cv.height);
                            const d = g.getImageData(0, 0, cv.width, cv.height).data, n = marks.map(() => 0);
                            for (let p = 0; p < d.length; p += 4) marks.forEach((mk, k) => {
                              if (Math.abs(d[p] - mk[0]) + Math.abs(d[p + 1] - mk[1]) + Math.abs(d[p + 2] - mk[2]) < 60) n[k]++; });
                            const seen = n.map((v, k) => [v, k]).filter(([v]) => v > 40);
                            out[ks.result[i].split('/')[1]] = seen.map(([, k]) => k).join('+');
                          }
                          ok(out); }; }; }; })""", MARKS)

            def done(q, want):
                ok, bad = map(int, re.findall(r'\d+', want))
                wait_done(q, ok, bad)
                if not q.is_checked('#auto'):             # 手动开工的干完会自己打开核对：等它开出来再关
                    q.wait_for_selector('#dlg-view[open]')
                if q.is_visible('#dlg-view'):
                    q.click('#vclose')

            def finger(q, selector, dx, dy, hold=0):     # 真的手指：按住抓手拖过去
                box = q.locator(selector).bounding_box()
                x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
                cdp = m.new_cdp_session(q)
                cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
                for k in range(1, 9):
                    cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x + dx * k / 8, 'y': y + dy * k / 8}]})
                if hold:
                    q.wait_for_timeout(hold)
                cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
                cdp.detach()

            try:
                d = os.path.join(WORK, 'quad')
                p = opened()
                assert not p.is_checked('#quad') and not p.is_visible('#quadbox')
                fill_key(p, K1, '#key1')
                p.click('label:has(#quad)')
                p.wait_for_timeout(700)
                p.close()
                p = opened()
                assert p.is_checked('#quad'), '开关要记住'

                # ① 没开「来图就干」：切好进列表，等人点开始
                one = make_four(os.path.join(d, 'cross.jpg'), tilt=(1.5, -2, 2, -1))
                p.set_input_files('#files', one)
                p.wait_for_selector('#quadbox:not([hidden])')
                p.wait_for_function('() => document.querySelector("#droptxt").textContent.startsWith("4 张：cross_1.jpg、cross_2.jpg、cross_3.jpg、cross_4.jpg")', timeout=15000)
                ms = int(p.get_attribute('#quadbox', 'data-shown-ms'))
                print(f'    1200 万像素的四联图：{ms} 毫秒摆出四块小图和十字', flush=True)
                assert ms < 1500, ms
                assert p.eval_on_selector_all('.qthumbs figcaption', 'e => e.map(x => x.textContent)') == ['1 左上', '2 右上', '3 左下', '4 右下']
                assert p.inner_text('.qnote') == '切得不对就拖十字，好了点开始'
                assert sorted(k.split('|')[0] for k in stored(p, 4)) == [f'pending/cross_{i}.jpg' for i in range(1, 5)], pending(p)
                sw = p.evaluate('() => [document.documentElement.scrollWidth, window.innerWidth]')
                assert sw[0] <= sw[1], sw
                p.eval_on_selector('#quadbox', 'e => e.scrollIntoView({block: "center"})')
                p.screenshot(path=os.path.join(SHOTS, '11-四份-切好.png'))

                def centre():
                    b = p.locator('.q-center').bounding_box()
                    s = p.locator('.qstage').bounding_box()
                    return ((b['x'] + b['width'] / 2 - s['x']) / s['width'], (b['y'] + b['height'] / 2 - s['y']) / s['height'])
                x0, y0 = centre()
                assert abs(x0 - 0.5) < 0.04 and abs(y0 - 0.5) < 0.04, (x0, y0)
                top = p.evaluate('() => window.scrollY')
                finger(p, '.q-center', 30, 24)                                    # 拖十字：照拖的重切，页面不跟着滚
                said(p, 'cross.jpg 按拖过的十字重切了：4 张')
                x1, y1 = centre()
                assert x1 - x0 > 0.05 and y1 - y0 > 0.05 and p.evaluate('() => window.scrollY') == top, (x0, y0, x1, y1)
                assert p.inner_text('#droptxt').startswith('4 张：cross_1.jpg'), p.inner_text('#droptxt')
                p.screenshot(path=os.path.join(SHOTS, '11-四份-拖过.png'))
                finger(p, '.q-center', -30, -24)
                p.wait_for_function('() => [...document.querySelectorAll("#log p")].filter(p => p.textContent.includes("重切了")).length === 2')
                stored(p, 4)
                p.click('#start')
                done(p, '干完：成功4·失败0')
                assert colours(p) == {'1': '0', '2': '1', '3': '2', '4': '3'}, colours(p)    # 编号 = 左上、右上、左下、右下
                assert not p.is_visible('#quadbox') and pending(p) == []
                p.screenshot(path=os.path.join(SHOTS, '11-四份-认完.png'), full_page=True)

                # 同一张照片再放一次：切出来的认得出，不白认
                p.set_input_files('#files', one)
                p.wait_for_function('() => document.querySelector("#droptxt").textContent.startsWith("4 张")', timeout=15000)
                p.click('#start')
                said(p, '没有新照片')
                assert 'cross_1.jpg 以前干过' in text(p) and not p.is_visible('#quadbox'), text(p)

                # ② 「来图就干」+ 右下空着：跳过那块，等几秒自己开工
                toggle_auto(p)
                two = make_four(os.path.join(d, 'three.jpg'), skip=(3,), stamp=1_700_100_100)
                before = p.evaluate('() => performance.now()')
                p.set_input_files('#files', two)
                said(p, 'three.jpg 右下是空的，跳过')
                p.wait_for_function('() => /秒后开始认/.test(document.querySelector(".qnote").textContent)', timeout=10000)
                assert p.inner_text('#droptxt').startswith('3 张：three_1.jpg、three_2.jpg、three_3.jpg'), p.inner_text('#droptxt')
                assert p.eval_on_selector_all('.qthumbs figcaption', 'e => e.map(x => x.textContent)')[3] == '4 右下：空'
                p.eval_on_selector('#quadbox', 'e => e.scrollIntoView({block: "center"})')
                p.screenshot(path=os.path.join(SHOTS, '11-四份-空一块.png'))
                done(p, '干完：成功3·失败0')
                took = p.evaluate('() => performance.now()') - before
                assert took > 2900, took
                assert colours(p) == {'1': '0', '2': '1', '3': '2'}, colours(p)

                # ③ 倒数的时候按着十字不放：不开工；放手才重新数
                three = make_four(os.path.join(d, 'hold.jpg'), stamp=1_700_100_200, desk=(40, 44, 60))
                p.set_input_files('#files', three)
                p.wait_for_function('() => /秒后开始认/.test(document.querySelector(".qnote").textContent)', timeout=10000)
                starts = text(p).count('来图就干，自己开工')
                finger(p, '.q-left', 0, 6, hold=4500)
                assert text(p).count('来图就干，自己开工') == starts, '手没放开就开工了'
                done(p, '干完：成功4·失败0')

                # ④ 正在干着又来一张：排在后面接着干
                mock_server.STATE['delay'] = 1.0
                p.set_input_files('#files', make_four(os.path.join(d, 'busy1.jpg'), stamp=1_700_100_300, desk=(30, 30, 30)))
                p.wait_for_function('() => document.querySelector("#start").disabled', timeout=20000)
                p.set_input_files('#files', make_four(os.path.join(d, 'busy2.jpg'), stamp=1_700_100_400, desk=(70, 90, 70)))
                said(p, 'busy2_4.jpg')
                mock_server.STATE['delay'] = 0.05
                done(p, '干完：成功4·失败0')
                assert pending(p) == [] and not p.is_visible('#quadbox'), pending(p)

                # ⑤ 没开工就把页面关了：四张还在；清空：什么都不留
                toggle_auto(p)
                p.set_input_files('#files', make_four(os.path.join(d, 'keep.jpg'), stamp=1_700_100_500, desk=(60, 40, 40)))
                p.wait_for_function('() => document.querySelector("#droptxt").textContent.startsWith("4 张：keep_1.jpg")', timeout=15000)
                p.wait_for_timeout(800)
                p.close()
                p = opened()
                said(p, '上回留下的 4 张照片还在列表里')
                assert p.inner_text('#droptxt').startswith('4 张：keep_1.jpg'), p.inner_text('#droptxt')
                p.click('#clear')
                p.set_input_files('#files', make_four(os.path.join(d, 'gone.jpg'), stamp=1_700_100_600))
                p.wait_for_selector('#quadbox:not([hidden])')
                p.click('#clear')
                p.wait_for_timeout(800)
                assert pending(p) == [] and not p.is_visible('#quadbox') and p.inner_text('#droptxt') == '还没选照片', (pending(p), p.inner_text('#droptxt'))

                # 切不开的（打不开的文件）：整张照认，照片不丢
                bad = os.path.join(d, 'broken.jpg')
                with open(bad, 'wb') as f:
                    f.write(b'not a photo at all')
                p.set_input_files('#files', bad)
                said(p, 'broken.jpg 没切成')
                p.wait_for_function('() => document.querySelector("#droptxt").textContent === "1 张：broken.jpg"')
                assert not p.is_visible('#quadbox')
                p.click('#clear')

                # 148 最后只剩两三张：摆成什么样就切几张，一张也不切两半
                def few(name, want, caps, **kw):
                    p.set_input_files('#files', make_four(os.path.join(d, name), **kw))
                    p.wait_for_function('w => document.querySelector("#droptxt").textContent.startsWith(w + " 张：")', arg=str(want), timeout=15000)
                    p.wait_for_selector('#quadbox:not([hidden])')
                    got = p.eval_on_selector_all('.qthumbs figure:not([hidden]) figcaption', 'e => e.map(x => x.textContent)')
                    assert got == caps, got
                    p.eval_on_selector('#quadbox', 'e => e.scrollIntoView({block: "center"})')
                    p.screenshot(path=os.path.join(SHOTS, f'12-少几张-{name[:-4]}.png'))

                # 上两张、下一张摆正中：竖缝只到一半，拖胳膊照样能改
                few('f.jpg', 3, ['1 左上', '2 右上', '3 下面'], skip=(3,), places={2: (0.5, 0.74)}, stamp=1_700_100_700)
                said(p, 'f.jpg 找到 3 张纸，切成 3 张')
                assert not p.is_visible('.q-bottom') and p.is_visible('.q-top') and p.is_visible('.q-left')
                n = text(p).count('重切了')
                finger(p, '.q-top', 14, 0)
                p.wait_for_function('n => [...document.querySelectorAll("#log p")].filter(p => p.textContent.includes("重切了")).length > n', arg=n)
                assert p.inner_text('#droptxt').startswith('3 张：f_1.jpg、f_2.jpg、f_3.jpg'), p.inner_text('#droptxt')
                p.click('#start')
                done(p, '干完：成功3·失败0')
                assert colours(p) == {'1': '0', '2': '1', '3': '2'}, colours(p)
                # 并排两张摆在上下正中：只切中间一刀
                few('c.jpg', 2, ['1 左边', '2 右边'], skip=(2, 3), places={0: (0.27, 0.5), 1: (0.73, 0.5)}, stamp=1_700_100_800)
                assert not p.is_visible('.q-left') and not p.is_visible('.q-center') and p.is_visible('.q-top')
                p.click('#start')
                done(p, '干完：成功2·失败0')
                assert colours(p) == {'1': '0', '2': '1'}, colours(p)
                # 只剩一张：整张留着，不按十字切
                few('one.jpg', 1, ['第 1 张'], skip=(1, 2, 3), places={0: (0.5, 0.5)}, stamp=1_700_100_900)
                assert p.inner_text('.qnote') == '好了点开始' and not p.is_visible('.q-top')
                p.click('#start')
                done(p, '干完：成功1·失败0')
                assert colours(p) == {'1': '0'}, colours(p)

                # ⑥ 关掉开关：一张照片还是一张单子
                p.click('label:has(#quad)')
                p.set_input_files('#files', one)
                p.wait_for_function('() => document.querySelector("#droptxt").textContent === "1 张：cross.jpg"')
                assert not p.is_visible('#quadbox')
                p.click('#clear')
            finally:
                mock_server.STATE['delay'] = 0.05
                m.close()

        for fn in (opens_clean, no_key_no_start, twelve_photos_match_desktop_book, viewer_pages_rotates_copies_zips,
                   same_photos_again_are_skipped, result_button_downloads_latest, feed_database_xlsx_xls_csv_html,
                   database_fixes_confusable_letters, edit_cells_in_viewer, btmp_copies_total, names_dialog, fill_into_company_book, fill_after_reopening,
                   own_category_matches_desktop_book,
                   bad_key_stops_and_keeps_photos, stop_button_marks_unfinished, photos_of_all_kinds,
                   title_on_the_right_turns_upright_number_in_top_right, settings_backup_restore_and_forget_keys, delete_a_batch, redo_switch_does_done_photos_again,
                   progress_counts_up_and_says_go_slack,
                   killed_midway_comes_back_and_finishes, phone_sends_and_pc_starts_by_itself, phone_layout, phone_one_tap,
                   quad_one_photo_four_forms):
            if os.environ.get('E2E_ONLY') and fn.__name__ not in os.environ['E2E_ONLY'].split(','):
                continue                      # 只跑某几项：E2E_ONLY=项名,项名
            try:
                fn()
            except Exception:
                print(f'  ✗ {fn.__name__}', flush=True)
                traceback.print_exc()                 # 先把真正的错印出来：页面要是已经崩了，下面两句也会挂
                try:
                    print(last_logs(12))
                    page.screenshot(path=os.path.join(SHOTS, f'失败-{fn.__name__}.png'))
                except Exception as e2:
                    print(f'  （页面已经没了：{e2.__class__.__name__}）')
                raise
        page.screenshot(path=os.path.join(SHOTS, '8-最后.png'))
        browser.close()
    if relay_proc:
        os.killpg(relay_proc.pid, signal.SIGTERM)
    bad = [e for e in errors if 'favicon' not in e]
    assert not bad, '\n'.join(bad)
    print(f'全过：{len(passed)} 项 · 截图在 {SHOTS}')


if __name__ == '__main__':
    try:
        if not os.environ.get('E2E_ONLY'):       # 146：点开始干不了时的原因条，单独一份验收
            subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'start_why.py'), SHOTS], check=True)
            # 163：手机「拍照」传成白纸——诊断页、画法、白纸不发不认
            subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'blank_163.py'), SHOTS], check=True)
            # 184：越用越准——配了大管家才有开关、改过的格子打包交、提醒进请求、「不用标红」
            subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'learn_184.py'), SHOTS], check=True)
            # 351：一个班一批——接着放、核对开着又进照片、跨批翻页、删了另起、关掉重开
            subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'batch_351.py'), SHOTS], check=True)
        main()
    except BaseException:                    # CI 上不登录看不到日志：挂了写一条注解，运行页上直接看得见
        if os.environ.get('GITHUB_ACTIONS'):
            import traceback as _tb
            msg = _tb.format_exc()[-1800:].replace('%', '%25').replace('\r', '').replace('\n', '%0A')
            print(f'::error title=e2e::{msg}', flush=True)
        raise
