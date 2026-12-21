#!/usr/bin/env python3
"""Run explicit isolated Chromium smoke: login, upload, move, trash, search retry.

Setup: pip install -r tests/browser/requirements.browser.txt -r portal-web/requirements.txt
       python -m playwright install chromium
Run:   python tests/browser/run_smoke.py
No URL option exists: the runner owns a loopback server and disposable state.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]


def completed_write(page, url, action):
    """Observe the specific write response, independent of DOM reload timing."""
    with page.expect_response(lambda response: response.url == url and response.request.method == 'POST') as pending:
        action()
    response = pending.value
    assert response.ok and response.status == 200, f'write request failed: {urlsplit(url).path} HTTP {response.status}'
    # Product JS reloads immediately; response bodies may be evicted on navigation.
    # Routes write before responding; verify the persisted bytes and DOM below.
    # Immediate reload can abort requestfinished, so it is not a success signal.
    return response.status


def smoke(page, base, scratch, expect):
    assert page.request.get(base + '/files/analysis').status == 401
    page.goto(base + '/files')
    expect(page.locator('#file-manager-password')).to_be_visible()
    page.locator('#file-manager-password').fill('wrong-smoke-password')
    page.get_by_role('button', name='파일함 들어가기').click()
    expect(page.locator('.auth-error')).to_contain_text('올바르지')
    page.locator('#file-manager-password').fill('smoke-access-only')
    page.get_by_role('button', name='파일함 들어가기').click()
    expect(page.locator('#file-upload-input')).to_be_attached()
    # The DOM can appear while the external helper still blocks inline handlers.
    page.wait_for_function("() => typeof uploadFiles === 'function'")
    destination = scratch / 'files/archive'
    destination.mkdir()
    (destination / 'conflict.txt').write_bytes(b'keep existing file')
    completed_write(page, base + '/files/uploads', lambda: page.locator('#file-upload-input').set_input_files({
        'name': 'smoke-upload.txt', 'mimeType': 'text/plain', 'buffer': b'isolated browser fixture',
    }))
    tile = page.locator('[data-item-path="smoke-upload.txt"]')
    expect(tile).to_be_visible()
    assert (scratch / 'files/smoke-upload.txt').read_bytes() == b'isolated browser fixture', 'uploaded file content mismatch'
    # Upload reloads the document; wait for its new handlers before selecting.
    page.wait_for_function("() => typeof uploadFiles === 'function'")
    move = page.locator('#move-selection')
    expect(move).to_be_disabled()
    tile.click()
    expect(move).to_be_enabled()
    folder = page.locator('[data-item-path="archive"]')
    folder.click()
    expect(move).to_be_disabled()
    folder.click()
    move.click()
    dialog = page.locator('#move-selection-dialog')
    expect(dialog.locator('input[name="path"]')).to_have_value('smoke-upload.txt')
    expect(dialog.locator('input[name="destination"]')).to_have_value('')
    expect(dialog.locator('input[name="name"]')).to_have_value('smoke-upload.txt')
    dialog.get_by_role('button', name='취소', exact=True).click()
    expect(dialog).to_be_hidden()
    move.click()
    dialog.locator('input[name="destination"]').fill('archive')
    dialog.locator('input[name="name"]').fill('conflict.txt')
    with page.expect_response(lambda response: response.url == base + '/files/move') as collision:
        dialog.get_by_role('button', name='적용', exact=True).click()
    assert collision.value.status == 409
    expect(page.locator('#move-error')).to_contain_text('이미 같은 이름')
    retry = page.locator('form[action="/files/move"]')
    expect(retry.locator('input[name="path"]')).to_have_value('smoke-upload.txt')
    expect(retry.locator('input[name="destination"]')).to_have_value('archive')
    expect(retry.locator('input[name="name"]')).to_have_value('conflict.txt')
    retry.locator('input[name="name"]').fill('renamed.txt')
    retry.get_by_role('button', name='이동·이름 변경', exact=True).click()
    tile = page.locator('[data-item-path="archive/renamed.txt"]')
    expect(tile).to_be_visible()
    assert not (scratch / 'files/smoke-upload.txt').exists(), 'source file remains after move'
    assert (destination / 'renamed.txt').read_bytes() == b'isolated browser fixture', 'moved file content mismatch'
    assert (destination / 'conflict.txt').read_bytes() == b'keep existing file', 'collision overwrote file'
    page.wait_for_function("() => typeof uploadFiles === 'function'")
    tile.click()
    def answer(dialog):
        if dialog.type == 'prompt':
            dialog.accept('smoke-delete-only')
        elif dialog.type == 'confirm':
            dialog.accept()
        else:
            dialog.dismiss()
    page.on('dialog', answer)
    completed_write(page, base + '/files/trash', lambda: page.locator('#delete-selection').click())
    expect(tile).to_have_count(0)
    assert not (destination / 'renamed.txt').exists(), 'deleted tile disappeared but file remains'
    entries = list((scratch / 'files/.trash').glob('*/metadata.json'))
    assert len(entries) == 1, f'expected one trash entry, found {len(entries)}'
    assert json.loads(entries[0].read_text())['path'] == 'archive/renamed.txt', 'trash metadata path mismatch'
    assert (entries[0].parent / 'item').read_bytes() == b'isolated browser fixture', 'trashed file content mismatch'
    (scratch / 'files/duplicate.txt').write_bytes(b'keep existing file')
    page.goto(base + '/files')
    page.get_by_role('link', name='용량 분석', exact=True).click()
    expect(page.locator('.file-analysis-summary')).to_contain_text('36 B')
    duplicates = page.locator('.file-analysis article')
    expect(duplicates).to_have_count(1)
    expect(duplicates.get_by_role('link', name='archive/conflict.txt')).to_be_visible()
    expect(duplicates.get_by_role('link', name='duplicate.txt')).to_be_visible()
    page.get_by_role('link', name='archive', exact=True).click()
    expect(page.locator('.file-analysis-summary')).to_contain_text('18 B')
    expect(page.get_by_text('중복 파일이 없습니다.', exact=True)).to_be_visible()
    viewport = page.viewport_size
    page.set_viewport_size({'width': 390, 'height': 844})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'analysis layout overflows mobile viewport'
    if viewport:
        page.set_viewport_size(viewport)
    page.goto(base + '/files')
    page.locator('#descendant-search').fill('conflict.txt')
    page.get_by_role('search', name='하위 폴더 포함 검색').get_by_role('button', name='검색').click()
    expect(page.get_by_text('archive/conflict.txt', exact=True)).to_be_visible()
    page.goto(base + '/files?path=archive')
    page.get_by_role('link', name='이 폴더 고정 관리').click()
    expect(page.get_by_text('저장된 영상 메모가 없습니다.')).to_be_visible()
    page.locator('#pin-current-folder').click()
    pinned = page.locator('#pinned-folders')
    expect(pinned.get_by_role('link', name='archive', exact=True)).to_have_attribute('href', '/files?path=archive')
    page.reload()
    expect(pinned.get_by_role('link', name='archive', exact=True)).to_be_visible()
    pinned.get_by_role('button', name='archive 고정 해제').click()
    expect(pinned.get_by_role('link', name='archive', exact=True)).to_have_count(0)

    page.goto(base + '/?q=fixture&source=all')
    news = page.locator('[data-search-source="news"]')
    expect(news.get_by_role('status')).to_have_text('현재 응답 없음')
    expect(page.locator('[data-search-source="books"]')).to_contain_text('격리 검색 복구 성공')
    news.locator('[data-search-retry]').click()
    expect(news).to_contain_text('격리 검색 복구 성공')
    expect(news.locator('[data-search-retry]')).to_have_count(0)


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path, help='save synthetic failure screenshot and HTML here')
    return parser


def main(argv=None):
    args = argument_parser().parse_args(argv)
    try:
        from playwright.sync_api import sync_playwright, expect
    except ImportError:
        print('portal_browser_smoke=UNAVAILABLE dependency=playwright')
        return 2
    with tempfile.TemporaryDirectory(prefix='portal-browser-smoke-') as directory, closing(socket.socket()) as listener:
        scratch = Path(directory).resolve()
        listener.bind(('127.0.0.1', 0))
        listener.listen(128)
        listener.set_inheritable(True)
        port = listener.getsockname()[1]
        base = f'http://127.0.0.1:{port}'
        environment = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'TMPDIR') if key in os.environ}
        environment['PYTHONDONTWRITEBYTECODE'] = '1'
        process = subprocess.Popen([sys.executable, str(Path(__file__).with_name('isolated_server.py')),
                                    '--root', str(scratch), '--fd', str(listener.fileno())],
                                   pass_fds=(listener.fileno(),), cwd=scratch, env=environment,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError('isolated server failed')
                try:
                    with urlopen(base + '/health', timeout=0.3) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(0.05)
            else:
                raise RuntimeError('isolated server readiness timeout')
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True,
                    executable_path=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'))
                try:
                    context = browser.new_context(service_workers='block')
                    # Browser-origin requests can reach only this owned server.
                    context.route('**/*', lambda route: route.continue_()
                                  if (urlsplit(route.request.url).scheme == 'http' and
                                      urlsplit(route.request.url).netloc == f'127.0.0.1:{port}') else route.abort())
                    page = context.new_page()
                    try:
                        smoke(page, base, scratch, expect)
                    except Exception:
                        if args.artifacts is not None:
                            args.artifacts.mkdir(parents=True, exist_ok=True)
                            page.screenshot(path=str(args.artifacts / 'failure.png'), full_page=True)
                            (args.artifacts / 'failure.html').write_text(page.content(), encoding='utf-8')
                            (args.artifacts / 'failure.txt').write_text(traceback.format_exc(), encoding='utf-8')
                        raise
                finally:
                    browser.close()
            print('portal_browser_smoke=PASS login=PASS upload=PASS move=PASS trash=PASS analysis=PASS search_retry=PASS isolated=true')
            return 0
        except Exception as error:
            print(f'portal_browser_smoke=FAIL type={type(error).__name__} reason={error}')
            traceback.print_exc()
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
