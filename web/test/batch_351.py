"""351 一个班一批：接着放进同一批、核对开着时又进照片、跨批翻页、删了另起、干到一半关掉重开（假谷歌）。

跑：python web/test/batch_351.py [截图放哪]
要：playwright（chromium）、Pillow、cryptography；本机只装了 Edge 就设 E2E_CHANNEL=msedge
"""
import os
import re
import sys
import tempfile
import time

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import start_why as W  # noqa: E402  （同一套：起网页、假谷歌、做图）
from start_why import mock_server  # noqa: E402

SHOTS = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix='luruseng-351-')
os.makedirs(SHOTS, exist_ok=True)
errors = []

RUNS = '''async () => { const S = await import('./store.js'); const st = await S.openStore();
    return (await st.all('runs')).sort((a, b) => a[0] < b[0] ? -1 : 1).map(([id, r]) => ({ id, total: r.total, lastIn: r.lastIn,
        nos: r.rows.map(x => x.no), kinds: r.rows.map(x => x.kind), opr: r.rows.map(x => x.values && String(x.values.opr_no)),
        photos: [...r.photos].sort((a, b) => a - b) })); }'''
AGE = '''async ([id, ms]) => { const S = await import('./store.js'); const st = await S.openStore();
    const r = await st.get('runs', id); r.lastIn = Date.now() - ms; await st.put('runs', id, r); }'''
IDLE = '() => !document.querySelector("#start").disabled'
HOUR = 3_600_000


def main():
    site = W.serve(W.ROOT)
    base = f'http://127.0.0.1:{site.server_address[1]}/web/'
    mock = mock_server.start()
    mock_url = f'http://127.0.0.1:{mock.server_address[1]}'
    mock_server.STATE.update(delay=0)
    held, hold = [], {'on': False}

    def answer(route):
        request = route.request
        status, body = W.post(mock_url + request.url.split('googleapis.com', 1)[1], request.post_data_buffer)
        route.fulfill(status=status, headers={**W.CORS, 'content-type': 'application/json'}, body=body)

    def gemini(route, request):
        if request.method == 'OPTIONS':
            route.fulfill(status=204, headers=W.CORS)
        elif hold['on']:
            held.append(route)
        else:
            answer(route)

    with sync_playwright() as pw:
        channel = os.environ.get('E2E_CHANNEL')
        browser = pw.chromium.launch(**({'channel': channel} if channel else {}))
        ctx = browser.new_context(viewport={'width': 1280, 'height': 860}, locale='zh-CN')
        ctx.add_init_script("window.LURUSENG_QUAD = false; try { localStorage.setItem('luruseng.lang', 'zh') } catch (e) {}")
        p = ctx.new_page()
        p.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
        p.route('https://**', lambda route, req: errors.append(f'外网请求：{req.url}') or route.abort())
        p.route('https://generativelanguage.googleapis.com/**', gemini)

        def ready():
            p.wait_for_function('() => document.querySelector("#log p") && document.querySelector("#phinttxt").textContent',
                                timeout=60000)
            p.wait_for_timeout(500)

        def until(what, test, timeout=60):
            end = time.time() + timeout
            while True:
                runs = p.evaluate(RUNS)
                if test(runs):
                    return runs
                assert time.time() < end, f'{what}: {runs}'
                p.wait_for_timeout(200)

        def idle():
            p.wait_for_timeout(300)
            p.wait_for_function(IDLE, timeout=60000)
            p.wait_for_timeout(700)

        def close_viewer():
            if p.is_visible('#dlg-view'):
                p.click('#vclose')
                p.wait_for_selector('#dlg-view', state='hidden')

        def add(start, n=2):
            p.set_input_files('#files', W.make_images('b351', n, start))

        def info(words):
            p.wait_for_function('w => document.querySelector("#vinfo").textContent.includes(w)', arg=words, timeout=30000)

        def label():
            return p.eval_on_selector('#vruns', 's => s.options[s.selectedIndex].text')

        def release():
            hold['on'] = False
            while held:
                answer(held.pop(0))

        p.goto(base)
        ready()
        W.fill_key(p, W.KEY)

        # 头一批 2 张，再来 2 张：接成一批 4 张，编号 3、4
        add(300)
        p.click('#start')
        until('头一批', lambda r: len(r) == 1 and r[0]['nos'] == [1, 2])
        idle()
        close_viewer()
        add(302)
        p.click('#start')
        runs = until('接着放', lambda r: len(r) == 1 and r[0]['nos'] == [1, 2, 3, 4])
        assert runs[0]['total'] == 4 and runs[0]['photos'] == [1, 2, 3, 4], runs
        idle()
        assert p.inner_text('#nok') == '2', p.inner_text('#nok')                 # 面板数的是这一轮
        assert any('接着往' in x and '3–4' in x for x in p.eval_on_selector_all('#log p', 'ps => ps.map(p => p.textContent)'))
        p.wait_for_selector('#dlg-view[open]')                                    # 干完自动打开，停在这一轮头一张
        info('第 3 张 / 共 4 张')
        assert re.fullmatch(r'\d\d-\d\d \d\d:\d\d(–(\d\d-\d\d )?\d\d:\d\d)? 这批（4 张）', label()), label()
        print('  ✓ 接着放进同一批', flush=True)

        # 核对开着这批、正改着一格，又来 2 张（来图就干）：张数长上去，手上那格不动，改完两边都在
        close_viewer()
        W.toggle_auto(p)
        p.click('#check')
        p.wait_for_selector('#vpanel dd.edit')
        info('第 1 张 / 共 4 张')
        p.click('#vpanel dd.edit[data-f="opr_no"]')
        p.fill('#vpanel .cell-ed input', '999')
        hold['on'] = True
        add(304)
        p.wait_for_function('() => document.querySelector("#state").textContent === "在干活"', timeout=30000)
        p.wait_for_timeout(800)
        release()
        runs = until('开着核对又来', lambda r: r[0]['nos'] == [1, 2, 3, 4, 5, 6])
        info('第 1 张 / 共 6 张')
        assert p.input_value('#vpanel .cell-ed input') == '999'
        assert '这批（6 张）' in label(), label()
        p.screenshot(path=os.path.join(SHOTS, '351-核对开着又来照片.png'))
        p.press('#vpanel .cell-ed input', 'Enter')
        runs = until('改的格子', lambda r: r[0]['opr'][0] == '999' and r[0]['nos'] == [1, 2, 3, 4, 5, 6])
        assert len(runs) == 1, runs
        idle()
        close_viewer()
        print('  ✓ 核对开着时接着放', flush=True)

        # 隔了 9 小时：另起一批。翻过头尾进前一批、后一批
        p.evaluate(AGE, [runs[0]['id'], 9 * HOUR])
        add(306)
        runs = until('另起', lambda r: len(r) == 2 and r[1]['nos'] == [1, 2])
        idle()
        close_viewer()
        first, second = runs[0]['id'], runs[1]['id']
        p.click('#check')
        p.wait_for_selector('#vpanel dd.edit')
        info('第 1 张 / 共 2 张')
        assert p.input_value('#vruns') == second
        p.keyboard.press('ArrowLeft')
        info('第 6 张 / 共 6 张')
        assert p.input_value('#vruns') == first
        p.click('#vnext')
        info('第 1 张 / 共 2 张')
        assert p.input_value('#vruns') == second
        p.click('#vprev')
        info('第 6 张 / 共 6 张')
        p.keyboard.press('ArrowRight')
        info('第 1 张 / 共 2 张')
        print('  ✓ 跨批翻页', flush=True)

        # 删掉最近那批：下一张另起，不倒着塞回更早那批（它离现在还不到 8 小时）
        p.evaluate(AGE, [first, HOUR])
        p.click('#vdel')
        p.click('#askok')
        until('删了', lambda r: len(r) == 1)
        close_viewer()
        add(308)
        runs = until('删完另起', lambda r: len(r) == 2 and r[1]['nos'] == [1, 2])
        assert runs[0]['nos'] == [1, 2, 3, 4, 5, 6], runs
        idle()
        close_viewer()
        print('  ✓ 删掉以后另起', flush=True)

        # 接着放的那一轮干到一半页面被关：重开接着干，编号连着、照片不丢
        last = runs[1]['id']
        hold['on'] = True
        add(310)
        p.wait_for_function('() => document.querySelector("#state").textContent === "在干活"', timeout=30000)
        p.wait_for_timeout(1200)
        held.clear()
        hold['on'] = False
        p.reload()
        ready()
        runs = until('重开接着干', lambda r: len(r) == 2 and r[1]['nos'] == [1, 2, 3, 4])
        assert runs[1]['id'] == last and runs[1]['total'] == 4 and runs[1]['kinds'] == ['rec'] * 4, runs
        assert runs[1]['photos'] == [1, 2, 3, 4], runs
        idle()
        print('  ✓ 干到一半关掉重开', flush=True)
        browser.close()
    assert not errors, '\n'.join(errors)
    print(f'全过 · 截图在 {SHOTS}')


if __name__ == '__main__':
    try:
        main()
    except BaseException:                    # CI 上不登录看不到日志：挂了写一条注解
        if os.environ.get('GITHUB_ACTIONS'):
            import traceback as _tb
            msg = _tb.format_exc()[-1800:].replace('%', '%25').replace('\r', '').replace('\n', '%0A')
            print(f'::error title=batch_351::{msg}', flush=True)
        raise
