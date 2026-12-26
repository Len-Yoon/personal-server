import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient
from tests.youtube_memo import test_ui_contract


class YoutubeReliabilityTests(unittest.TestCase):
    def test_logout_returns_only_to_local_library_pages(self):
        with tempfile.TemporaryDirectory() as tmp, test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp) as app:
            client = TestClient(app, headers={"Origin": "http://testserver"})
            for path in ("/import", "/?page=2&tag=a%2Fb&favorites=true", "/videos/12?trash_page=2#memo-trash"):
                response = client.post("/auth/logout", data={"next_path": path}, follow_redirects=False)
                self.assertEqual(response.headers["location"], path)
            for path in ("//example.invalid", "/\\example.invalid", "/%2Fexample.invalid", "/unknown", "/videos/bad"):
                response = client.post("/auth/logout", data={"next_path": path}, follow_redirects=False)
                self.assertEqual(response.headers["location"], "/")

    def test_library_preferences_apply_before_pagination_without_changes_to_videos(self):
        with tempfile.TemporaryDirectory() as tmp, test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp) as app:
            from app.services import memo_service as service
            from app.services.library_preferences import read_ids
            videos = [
                service.create_or_get_video(f"fixture{n:04}", title_fetcher=lambda _, n=n: f"영상 {n:02}")
                for n in range(26)
            ]
            first, last = videos[0]["id"], videos[-1]["id"]
            pins = read_ids({"pins": f"{last}.bad.{last}.9223372036854775808"}, "pins")
            self.assertEqual(pins, (last,))
            self.assertEqual(read_ids({"pins": "1." * 101}, "pins"), ())
            page, total, _, _ = service.list_home(1, sort="title", pinned_ids=pins)
            self.assertEqual((total, page[0]["id"], page[1]["id"]), (26, last, first))
            favorites, total, _, _ = service.list_home(2, sort="title", favorite_ids=(first, last), pinned_ids=pins)
            self.assertEqual((total, [row["id"] for row in favorites]), (2, [last, first]))
            self.assertEqual(service.list_home(1, favorite_ids=())[1], 0)
            with TestClient(app, base_url="https://memo.len.pe.kr") as client:
                client.cookies.set("youtube_library_favorites", str(last))
                client.cookies.set("youtube_library_pins", str(last))
                response = client.get("/?favorites=true&sort=title")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text.count('class="video-card"'), 1)
                self.assertIn(f'data-library-id="{last}"', response.text)
                self.assertIn("private, no-store", response.headers["cache-control"])
            self.assertEqual(service.list_home(1)[1], 26)

    def test_all_url_forms_validate_ids_before_fetch_and_export_remains_importable(self):
        import json
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp, test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp):
            from app.services import memo_service as service, import_service, export_service
            fetch = Mock(return_value='영상')
            for path in ['https://youtu.be/x', 'https://youtube.com/watch?v=x', 'https://youtube.com/embed/x', 'https://youtube.com/shorts/x', 'https://youtube.com/live/x', 'https://youtube.com/watch?v=dQw4w9WgXcQextra', 'https://youtube.com/watch?v=abcdefghij!']:
                with self.subTest(path=path), self.assertRaises(ValueError):
                    service.create_or_get_video(path, title_fetcher=fetch)
            fetch.assert_not_called()
            for path in ['dQw4w9WgXcQ', 'https://youtu.be/dQw4w9WgXcQ', 'https://youtube.com/watch?v=dQw4w9WgXcQ', 'https://youtube.com/embed/dQw4w9WgXcQ', 'https://youtube.com/shorts/dQw4w9WgXcQ', 'https://youtube.com/live/dQw4w9WgXcQ']:
                service.create_or_get_video(path, title_fetcher=fetch)
            payload = json.loads(export_service.export_json(service.list_export_records()))
            import_service.validate_payload(payload)
            self.assertEqual(len(payload['records']), 1)

    def test_tag_stale_form_conflicts_and_preserves_latest_tags(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'DELETE_PASSWORD': 'test'}), test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp) as app:
            from app.services import memo_service as service
            video = service.create_or_get_video('https://youtu.be/dQw4w9WgXcQ', title_fetcher=lambda *_: '영상')
            memo = service.create_memo(video['id'], '메모', '본문')
            with TestClient(app, base_url='https://memo.len.pe.kr') as client:
                headers = {'Origin': 'https://memo.len.pe.kr'}
                client.post('/auth/login', data={'password': 'test'}, headers=headers)
                page = client.get(f"/videos/{video['id']}").text
                tag_form = re.search(r'<form[^>]*action="/memos/' + str(memo['id']) + r'/tags"[^>]*>(.*?)</form>', page, re.S).group(1)
                self.assertIn('name="expected_version" value="1"', tag_form)
                path = f"/memos/{memo['id']}/tags"
                first = {'tags': '최신', 'expected_version': '1', 'request_id': 'c'*32}
                self.assertEqual(client.post(path, data=first, headers=headers, follow_redirects=False).status_code, 303)
                stale = {'tags': '오래된 입력', 'expected_version': '1', 'request_id': 'd'*32}
                self.assertEqual(client.post(path, data=stale, headers=headers).status_code, 409)
                self.assertEqual(client.post(path, data={'tags': '누락'}, headers=headers).status_code, 409)
                self.assertEqual(client.post(path, data=first, headers=headers, follow_redirects=False).status_code, 303)
                self.assertEqual(service.list_memos(video['id'])[0]['tags'], ['최신'])

    def test_unicode_password_attempt_is_rejected_and_counted_and_unicode_password_can_login(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'DELETE_PASSWORD': 'test'}), test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp) as app:
            import app.main as main
            with TestClient(app, base_url='https://memo.len.pe.kr', raise_server_exceptions=False) as client:
                headers = {'Origin': 'https://memo.len.pe.kr'}
                response = client.post('/auth/login', data={'password': '잘못된암호'}, headers=headers)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(sum(len(rows) for rows in main._AUTH_FAILURES.values()), 1)
                with patch.dict(os.environ, {'DELETE_PASSWORD': '정상암호'}):
                    response = client.post('/auth/login', data={'password': '정상암호'}, headers=headers, follow_redirects=False)
                self.assertEqual(response.status_code, 303)

    def test_old_schema_and_parallel_retry_rollback_preserve_original_rows(self):
        with tempfile.TemporaryDirectory() as tmp, test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp):
            from app.services import memo_service as service
            video = service.create_or_get_video('https://youtu.be/dQw4w9WgXcQ', title_fetcher=lambda *_: '기존 영상')
            original = service.create_memo(video['id'], '기존 메모', '보존할 내용', tags='기존')
            with service._connect() as connection:
                connection.execute('ALTER TABLE memos DROP COLUMN version')
                connection.execute('DROP TABLE write_requests')
            with ThreadPoolExecutor(max_workers=4) as executor:
                list(executor.map(lambda _: service.init_db(), range(4)))
            self.assertEqual(service.list_memos(video['id'])[0]['content'], '보존할 내용')
            self.assertEqual(service.list_memos(video['id'])[0]['version'], 1)
            with patch.object(service, 'record_result', side_effect=RuntimeError('injected transaction failure')):
                with self.assertRaises(RuntimeError):
                    service.create_memo(video['id'], '신규', '신규 내용', tags='신규', request_id='a'*32)
            self.assertEqual(len(service.list_memos(video['id'])), 1)
            with service._connect() as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM memo_tags').fetchone()[0], 1)
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM write_requests').fetchone()[0], 0)
            with ThreadPoolExecutor(max_workers=4) as executor:
                list(executor.map(lambda _: service.create_memo(video['id'], '신규', '신규 내용', request_id='a'*32), range(4)))
            self.assertEqual(len(service.list_memos(video['id'])), 2)
            def edit(content):
                try:
                    service.update_memo(original['id'], '수정', content, expected_version=1)
                    return 'saved'
                except service.WriteConflict:
                    return 'conflict'
            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = list(executor.map(edit, ['A', 'B']))
            self.assertCountEqual(outcomes, ['saved', 'conflict'])
            self.assertEqual(next(m for m in service.list_memos(video['id']) if m['id'] == original['id'])['version'], 2)

    def test_retry_once_and_stale_edit_preserve_latest_content(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'DELETE_PASSWORD': 'test', 'AUTH_RATE_LIMIT_STATE_PATH': str(Path(tmp)/'auth.json')}), test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp) as app:
            from app.services import memo_service as service
            video = service.create_or_get_video('https://youtu.be/dQw4w9WgXcQ', title_fetcher=lambda *_: '영상')
            with TestClient(app, base_url='https://youtube.len.pe.kr') as client:
                headers = {'Origin': 'https://youtube.len.pe.kr'}
                client.post('/auth/login', data={'password': 'test'}, headers=headers)
                data = {'content': '원본', 'request_id': 'a'*32}
                for _ in range(2):
                    self.assertEqual(client.post(f"/videos/{video['id']}/memos", data=data, headers=headers, follow_redirects=False).status_code, 303)
                memos = service.list_memos(video['id'])
                self.assertEqual(len(memos), 1)
                memo_id = memos[0]['id']
                html = client.get(f"/videos/{video['id']}").text
                hidden = re.search(r'name="expected_version" value="([0-9]+)"', html)
                self.assertIsNotNone(hidden, 'memo edit must submit its loaded revision')
                altered = client.post(f"/videos/{video['id']}/memos", data={**data, 'content': '변경'}, headers=headers, follow_redirects=False)
                self.assertEqual(altered.status_code, 409)
                edit = {'memo_title': '최신', 'content': '최신 본문', 'expected_version': '1', 'request_id': 'b'*32}
                for _ in range(2):
                    self.assertEqual(client.post(f'/memos/{memo_id}', data=edit, headers=headers, follow_redirects=False).status_code, 303)
                for version in ['1', '0', '-1']:
                    stale = client.post(f'/memos/{memo_id}', data={'content': '과거', 'expected_version': version}, headers=headers, follow_redirects=False)
                    self.assertEqual(stale.status_code, 409)
                missing = client.post(f'/memos/{memo_id}', data={'content': '과거'}, headers=headers, follow_redirects=False)
                self.assertEqual(missing.status_code, 409)
                self.assertEqual(service.list_memos(video['id'])[0]['content'], '최신 본문')

    def test_tag_retry_does_not_reapply_older_tags_or_advance_revision_twice(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'DELETE_PASSWORD': 'test'}), test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp) as app:
            from app.services import memo_service as service
            video = service.create_or_get_video('https://youtu.be/dQw4w9WgXcQ', title_fetcher=lambda *_: '영상')
            memo = service.create_memo(video['id'], '메모', '원본')
            with TestClient(app, base_url='https://youtube.len.pe.kr') as client:
                headers = {'Origin': 'https://youtube.len.pe.kr'}
                client.post('/auth/login', data={'password': 'test'}, headers=headers)
                path = f"/memos/{memo['id']}/tags"
                first = {'tags': '이전', 'expected_version': '1', 'request_id': 'a'*32}
                newer = {'tags': '최신', 'expected_version': '2', 'request_id': 'b'*32}
                for body in [first, newer, first]:
                    self.assertEqual(client.post(path, data=body, headers=headers, follow_redirects=False).status_code, 303)
                final = service.list_memos(video['id'])[0]
                self.assertEqual(final['tags'], ['최신'])
                self.assertEqual(final['version'], 3)

    def test_locked_database_returns_retry_form_without_losing_inputs_or_leaking_errors(self):
        import sqlite3
        import html
        import re
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'DELETE_PASSWORD': 'test'}), test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp) as app:
            from app.services import memo_service as service
            video = service.create_or_get_video('https://youtu.be/dQw4w9WgXcQ', title_fetcher=lambda *_: '영상'); item_id = video['id']
            with TestClient(app, base_url='https://memo.len.pe.kr') as client:
                headers = {'Origin': 'https://memo.len.pe.kr', 'Accept': 'text/html'}
                client.post('/auth/login', data={'password': 'test'}, headers=headers)
                original_connect = sqlite3.connect
                def short_connect(*args, **kwargs):
                    kwargs['timeout'] = 0.05
                    return original_connect(*args, **kwargs)
                lock = original_connect(service.DB_PATH)
                lock.execute('BEGIN IMMEDIATE')
                data = {'memo_title': '복구 제목', 'content': '<script>비공개 본문</script>', 'request_id': 'c'*32, 'password': 'never-echo'}
                with patch.object(service.sqlite3, 'connect', side_effect=short_connect):
                    response = client.post(f"/videos/{item_id}/memos", data=data, headers=headers, follow_redirects=False)
                lock.rollback(); lock.close()
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers['retry-after'], '2')
                self.assertEqual(response.headers['cache-control'], 'no-store')
                self.assertIn('다시 저장', response.text)
                self.assertIn('&lt;script&gt;', response.text)
                self.assertNotIn('<script>비공개', response.text)
                self.assertNotIn('never-echo', response.text)
                self.assertNotIn('database is locked', response.text)
                fields = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', response.text)
                retry = {html.unescape(k): html.unescape(v) for k,v in fields}
                self.assertEqual(retry['content'], data['content'])
                self.assertEqual(retry['request_id'], data['request_id'])
                for _ in range(2):
                    self.assertEqual(client.post(f"/videos/{item_id}/memos", data=retry, headers=headers, follow_redirects=False).status_code, 303)
                self.assertEqual(len(service.list_memos(item_id)), 1)
                self.assertEqual(service.list_memos(item_id)[0]['content'], data['content'])

    def test_import_database_work_does_not_block_health_and_busy_is_retryable(self):
        import asyncio
        import threading
        import httpx
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'DELETE_PASSWORD': 'test'}), test_ui_contract.YoutubeMemoUiContractTests().loaded_app(tmp) as app:
            from app.services import import_service, export_service
            raw = export_service.export_json([])
            with TestClient(app, base_url='https://memo.len.pe.kr') as login_client:
                login_client.post('/auth/login', data={'password': 'test'}, headers={'Origin': 'https://memo.len.pe.kr'})
                cookies = dict(login_client.cookies)
                async def check():
                    headers = {'Origin':'https://memo.len.pe.kr', 'Content-Type':'application/json', 'Accept':'application/json'}
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='https://memo.len.pe.kr', cookies=cookies) as client:
                        preview = await client.post('/api/import/preview', content=raw, headers=headers)
                        self.assertEqual(preview.status_code, 200)
                        entered, release = threading.Event(), threading.Event()
                        def slow_commit(payload):
                            entered.set()
                            release.wait(2)
                            return {'imported_count':0, 'skip_count':0}
                        with patch.object(import_service, 'commit_import', side_effect=slow_commit):
                            task = asyncio.create_task(client.post('/api/import/commit', content=raw, headers={**headers,'X-Import-Preview':preview.json()['preview_token']}))
                            try:
                                self.assertTrue(await asyncio.to_thread(entered.wait, 1))
                                self.assertFalse(task.done(), 'DB work must execute outside the event loop')
                                health = await asyncio.wait_for(client.get('/health'), timeout=0.5)
                                self.assertEqual(health.status_code, 200)
                            finally:
                                release.set()
                                await task
                        for endpoint, operation in [('preview','preview_import'),('commit','commit_import')]:
                            with patch.object(import_service, operation, side_effect=sqlite3.OperationalError('database is locked')):
                                response = await client.post('/api/import/'+endpoint, content=raw, headers={**headers,'X-Import-Preview':preview.json()['preview_token']})
                            self.assertEqual(response.status_code, 503)
                            self.assertEqual(response.json()['code'], 'database_busy')
                            self.assertEqual(response.headers['retry-after'], '2')
                asyncio.run(check())
