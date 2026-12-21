#!/usr/bin/env python3
"""Test actual trade login, reviews, history and import on disposable HTTPS."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import traceback
from urllib.parse import urlsplit
from urllib.request import urlopen


def is_owned_request(url, base):
    parsed, owned = urlsplit(url), urlsplit(base)
    return (parsed.scheme == owned.scheme == 'https' and parsed.netloc == owned.netloc
            and parsed.hostname == '127.0.0.1' and parsed.username is None and parsed.password is None)


def assert_layout(page, selectors=()):
    # A viewport update can precede the responsive layout and ResizeObserver
    # paint. Require the actual document to settle within the requested width.
    page.wait_for_function('''() => Math.max(document.documentElement.scrollWidth,
        document.body.scrollWidth) <= innerWidth + 1''', timeout=5000)
    size = page.evaluate('''() => ({viewport: innerWidth,
        document: document.documentElement.scrollWidth, body: document.body.scrollWidth})''')
    assert max(size['document'], size['body']) <= size['viewport'] + 1, size
    for selector in selectors:
        box = page.locator(selector).bounding_box()
        assert box and box['width'] > 0 and box['height'] > 0, selector
        assert box['x'] >= -1 and box['x'] + box['width'] <= size['viewport'] + 1, selector


def login(page, expect):
    expect(page.get_by_label('비밀번호')).to_be_visible()
    page.get_by_label('비밀번호').fill('trade-smoke-only')
    page.get_by_role('button', name='로그인', exact=True).click()
    expect(page.get_by_role('button', name='로그아웃', exact=True)).to_be_visible()


def smoke(page, base, context, expect):
    assert page.request.get(base + '/ready').json() == {'service': 'trade-results', 'status': 'ready'}
    page.goto(base + '/?month=2000-01-01')
    for width in (390, 1440):
        page.set_viewport_size({'width': width, 'height': 900})
        assert_layout(page, ('input[name="password"]', 'button[type="submit"]'))
    login(page, expect)
    expect(page.locator('.monthly-panel')).to_contain_text('2건')
    expect(page.get_by_role('region', name='요일별 성과')).to_contain_text('토요일')
    expect(page.get_by_role('region', name='시간대별 성과')).to_contain_text('09:00–09:59')
    expect(page.get_by_text('Profit Factor', exact=True).locator('..')).to_contain_text('1.73배')
    expect(page.get_by_text('거래당 평균 순손익', exact=True).locator('..')).to_contain_text('0.4 USD')
    for width in (390, 1440):
        page.set_viewport_size({'width': width, 'height': 900})
        assert_layout(page)
    page.goto(base + '/trades/21/review')
    expect(page.get_by_label('복기 메모')).to_have_value('격리 보존 복기')
    for width in (390, 1440):
        page.set_viewport_size({'width': width, 'height': 900})
        assert_layout(page, ('#review-note', '#trade-review-form button[type="submit"]'))
    second = context.new_page()
    second.goto(base + '/trades/21/review')
    page.get_by_label('복기 메모').fill('먼저 저장한 복기')
    page.get_by_role('button', name='저장', exact=True).click()
    expect(page.locator('p.gain[role="status"]')).to_contain_text('복기를 저장했습니다')
    second.get_by_label('복기 메모').fill('오래된 탭의 작성 내용')
    with second.expect_response(lambda r: r.request.method == 'POST' and r.url.split('?')[0] == base + '/trades/21/review') as pending:
        second.get_by_role('button', name='저장', exact=True).click()
    assert pending.value.status == 409
    expect(second.locator('#review-conflict')).to_contain_text('먼저 저장한 복기')
    expect(second.get_by_label('복기 메모')).to_have_value('오래된 탭의 작성 내용')
    second.locator('#review-use-current').click()
    assert '먼저 저장한 복기' in page.request.get(base + '/trades/21/review').text()
    second.get_by_role('button', name='저장', exact=True).click()
    expect(second.locator('p.gain[role="status"]')).to_contain_text('복기를 저장했습니다')
    second.close()
    page.reload()
    expect(page.get_by_label('복기 메모')).to_have_value('오래된 탭의 작성 내용')

    # A failed draft write keeps the editor open and sends no review request.
    page.evaluate('''() => {
        window.tradeSmokeSetItem = Storage.prototype.setItem;
        Storage.prototype.setItem = () => { throw new DOMException('fixture storage full', 'QuotaExceededError'); };
    }''')
    page.get_by_label('복기 메모').fill('초안 저장 공간이 부족할 때의 작성 내용')
    submitted = []
    def record_submit(request):
        if request.method == 'POST' and request.url.split('?')[0] == base + '/trades/21/review':
            submitted.append(request.url)
    page.on('request', record_submit)
    page.get_by_role('button', name='저장', exact=True).click()
    expect(page.locator('#review-feedback')).to_contain_text('초안을 보관할 수 없습니다')
    expect(page.get_by_label('복기 메모')).to_have_value('초안 저장 공간이 부족할 때의 작성 내용')
    assert urlsplit(page.url).path == '/trades/21/review' and not submitted
    page.remove_listener('request', record_submit)
    page.evaluate('''() => {
        Storage.prototype.setItem = window.tradeSmokeSetItem;
        delete window.tradeSmokeSetItem;
    }''')

    # Expire only the disposable session while the editor retains unsaved input.
    page.get_by_label('복기 메모').fill('로그인 만료 뒤에도 보존할 복기')
    tags = page.locator('#trade-review-form input[name="tag"]')
    for index in range(3):
        tags.nth(index).check()
    logout = page.request.post(base + '/auth/logout', headers={'Origin': base}, max_redirects=0)
    assert logout.status == 303
    page.get_by_role('button', name='저장', exact=True).click()
    expect(page.get_by_label('비밀번호')).to_be_visible()
    page.get_by_label('비밀번호').fill('trade-smoke-only')
    page.get_by_role('button', name='로그인', exact=True).click()
    expect(page.get_by_label('복기 메모')).to_have_value('로그인 만료 뒤에도 보존할 복기')
    expect(page.locator('#trade-review-form input[name="tag"]:checked')).to_have_count(3)
    with page.expect_response(lambda r: r.request.method == 'POST' and r.url.split('?')[0] == base + '/trades/21/review') as invalid:
        page.get_by_role('button', name='저장', exact=True).click()
    assert invalid.value.status == 400
    expect(page.get_by_label('복기 메모')).to_have_value('로그인 만료 뒤에도 보존할 복기')
    expect(page.locator('#trade-review-form input[name="tag"]:checked')).to_have_count(3)
    page.locator('#trade-review-form input[name="tag"]').nth(2).uncheck()
    page.get_by_role('button', name='저장', exact=True).click()
    expect(page.locator('p.gain[role="status"]')).to_contain_text('복기를 저장했습니다')

    page.goto(base + '/history')
    expect(page.locator('main')).to_contain_text('표시 중 2건 · 숨겨진 기록 0건')
    page.locator('form[action="/history/reset"] input[type="checkbox"]').check()
    page.get_by_role('button', name='기록 초기화', exact=True).click()
    expect(page.locator('main')).to_contain_text('표시 중 0건 · 숨겨진 기록 2건')
    expect(page.get_by_role('button', name='기록 복구', exact=True)).to_be_visible()
    assert page.request.get(base + '/trades/21/review').status == 404
    # Normal automatic imports continue after reset. Old imports stay hidden.
    headers = {'Authorization': 'Bearer isolated-trade-import-token-' + 'a' * 32,
               'X-MT4-Account': '123456', 'X-MT4-Server-Offset': '+00:00', 'Content-Type': 'text/csv'}
    # Wait until second-resolution MT4 timestamps are strictly after the cutoff.
    time.sleep(1.05)
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    payload = ('ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n'
               '21,TEST,BUY,2000-01-01 00:00:00,2000-01-01 00:01:00,2,-0.1,0,USD\n'
               f'23,TEST,BUY,{stamp},{stamp},1,0,0,USD\n')
    imported = page.request.post(base + '/trades/import', data=payload, headers=headers)
    assert imported.status == 200 and imported.json()['total'] == 3
    page.reload()
    expect(page.locator('main')).to_contain_text('표시 중 1건 · 숨겨진 기록 2건')
    page.locator('form[action="/history/restore"] input[type="checkbox"]').check()
    page.get_by_role('button', name='기록 복구', exact=True).click()
    expect(page.locator('main')).to_contain_text('표시 중 3건 · 숨겨진 기록 0건')
    page.goto(base + '/trades/21/review')
    expect(page.get_by_label('복기 메모')).to_have_value('로그인 만료 뒤에도 보존할 복기')
    expect(page.get_by_label('계획대로', exact=True)).to_be_checked()


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path, help='save synthetic failure screenshot and HTML here')
    return parser


def main(argv=None):
    args = argument_parser().parse_args(argv)
    try:
        from playwright.sync_api import sync_playwright, expect
    except ImportError:
        print('trade_browser_smoke=UNAVAILABLE dependency=playwright')
        return 2
    with tempfile.TemporaryDirectory(prefix='trade-browser-smoke-') as directory, closing(socket.socket()) as listener:
        scratch = Path(directory).resolve()
        listener.bind(('127.0.0.1', 0))
        listener.listen(128)
        listener.set_inheritable(True)
        base = f'https://127.0.0.1:{listener.getsockname()[1]}'
        environment = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'TMPDIR') if key in os.environ}
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=127.0.0.1', '-keyout', str(scratch / 'key.pem'),
                        '-out', str(scratch / 'cert.pem')], check=True, env=environment,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        with (scratch / 'server.log').open('w+') as server_log:
            process = subprocess.Popen([sys.executable, str(Path(__file__).with_name('isolated_trade_server.py')),
                                        '--root', str(scratch), '--fd', str(listener.fileno())],
                                       pass_fds=(listener.fileno(),), cwd=scratch, env=environment,
                                       stdout=server_log, stderr=server_log)
            try:
                for _ in range(100):
                    if process.poll() is not None:
                        server_log.flush()
                        raise RuntimeError('isolated trade server failed: ' +
                                           (scratch / 'server.log').read_text()[-4000:])
                    try:
                        with urlopen(base + '/ready', context=ssl._create_unverified_context(), timeout=0.3) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(0.05)
                else:
                    raise RuntimeError('isolated trade readiness timeout')
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True,
                        executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'))
                    try:
                        context = browser.new_context(ignore_https_errors=True, service_workers='block')
                        context.route('**/*', lambda route: route.continue_()
                                      if is_owned_request(route.request.url, base) else route.abort())
                        page = context.new_page()
                        try:
                            smoke(page, base, context, expect)
                        except Exception:
                            if args.artifacts is not None:
                                args.artifacts.mkdir(parents=True, exist_ok=True)
                                page.screenshot(path=str(args.artifacts / 'failure.png'), full_page=True)
                                (args.artifacts / 'failure.html').write_text(page.content(), encoding='utf-8')
                                (args.artifacts / 'failure.txt').write_text(traceback.format_exc(), encoding='utf-8')
                            raise
                    finally:
                        browser.close()
                print('trade_browser_smoke=PASS login=PASS reviews=PASS draft_failure=PASS expiry=PASS reset_restore=PASS import=PASS layout=PASS isolated=true')
                return 0
            except Exception as error:
                print(f'trade_browser_smoke=FAIL type={type(error).__name__} reason={error}')
                return 1
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == '__main__':
    raise SystemExit(main())
