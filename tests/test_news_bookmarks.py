import importlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from tests._test_support import prepare_service_import


class BookmarkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        env = patch.dict(os.environ, {'APP_ENV':'development', 'FILE_MANAGER_AUTH_REQUIRED':'true', 'FILE_MANAGER_ACCESS_PASSWORD':'password', 'NEWS_BOOKMARK_DB_PATH':str(root/'bookmarks.sqlite3'), 'AUTH_RATE_LIMIT_STATE_PATH':str(root/'auth.json'), 'SECURITY_LOG_PATH':str(root/'events.txt'), 'FILE_STORAGE_PATH':str(root/'files')})
        env.start()
        self.addCleanup(env.stop)
        prepare_service_import('portal-web')
        self.service = importlib.import_module('app.services.news_bookmarks')
        from fastapi.testclient import TestClient
        self.client = TestClient(importlib.import_module('app.main').app)
        self.addCleanup(self.client.close)

    def test_continue_login_and_partial_results(self):
        from unittest.mock import AsyncMock
        from app.services import continue_view

        load = AsyncMock(return_value=(
            {"items": [{"id": 4, "title": "책", "current_page": 49, "current_chapter": "", "progress_percent": 30}], "available": True},
            {"items": [], "available": False},
        ))
        with patch.object(continue_view, "load_resume_items", load):
            landing = self.client.get("/files/continue")
            self.assertIn('name="resume" value="1"', landing.text)
            load.assert_not_awaited()
            login = self.client.post("/files/login", data={"password": "password", "resume": "1"},
                                     headers={"Origin": "http://testserver"}, follow_redirects=False)
            self.assertEqual(login.headers["location"], "/files/continue")
            result = self.client.get(login.headers["location"])
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertIn("/books/4#reading-progress", result.text)
        self.assertIn("49쪽", result.text)
        self.assertIn("영상 메모를 불러오지 못했습니다.", result.text)

    def test_mt4_history_import_is_private_idempotent_and_grouped_by_kst_close(self):
        state = Path(self.temp.name) / "mt4-closed-trades.json"
        auth = {"Authorization": "Bearer " + "a" * 32, "Content-Type": "text/csv", "X-MT4-Server-Offset": "+02:00"}
        columns = "ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n"
        first = "71,EURUSD,BUY,2026-12-01 14:00:00,2026-12-01 17:05:00,100.00000000,-3.00000000,-2.00000000,USD\n"
        second = "72,GBPUSD,SELL,2026-12-01 13:00:00,2026-12-01 18:00:00,-20,-1,0,USD\n"
        with patch.dict(os.environ, {"MT4_IMPORT_TOKEN": "a" * 32, "MT4_LEDGER_PATH": str(state)}):
            landing = self.client.get("/files/trades")
            self.assertIn('name="resume" value="trades"', landing.text)
            self.assertNotIn("EURUSD", landing.text)
            self.assertIn(self.client.post("/trades/import", content=columns+first).status_code, (403, 404))
            self.assertFalse(state.exists())
            result = self.client.post("/trades/import", headers=auth, content=columns+first+second)
            self.assertEqual(result.json(), {"imported": 2, "total": 2})
            retry = self.client.post("/trades/import", headers=auth, content=columns+first)
            self.assertEqual(retry.json(), {"imported": 1, "total": 2})
            wrong_offset = {**auth, "X-MT4-Server-Offset": "+03:00"}
            self.assertEqual(self.client.post("/trades/import", headers=wrong_offset, content=columns+first).status_code, 400)
            malformed = self.client.post("/trades/import", headers=auth, content=columns+first+first)
            self.assertEqual(malformed.status_code, 400)
            self.assertNotIn("EURUSD", self.client.get("/files/trades").text)
            login = self.client.post("/files/login", data={"password": "password", "resume": "trades"},
                                     headers={"Origin": "http://testserver"}, follow_redirects=False)
            self.assertEqual(login.headers["location"], "/files/trades")
            day = self.client.get("/files/trades", params={"day": "2026-12-02"})
            self.assertEqual(day.headers["cache-control"], "no-store")
            self.assertIn("2건 · 순손익 74 USD", day.text)
            self.assertIn("00:05:00", day.text)
            self.assertIn("GBPUSD", day.text)
            self.assertNotIn("GBPUSD", self.client.get("/files/trades", params={"day": "2026-12-01"}).text)

    def test_private_routes_auth_and_csrf(self):
        self.assertEqual(self.client.get('/files/bookmarks').status_code, 401)
        self.assertEqual(self.client.post('/files/bookmarks', data={'url':'https://example.org/news', 'title':'Private'}, headers={'Origin':'http://testserver'}).status_code, 401)
        self.client.post('/files/login', data={'password':'password'}, headers={'Origin':'http://testserver'})
        self.assertEqual(self.client.post('/files/bookmarks', data={'url':'https://example.org/news','title':'Private'}).status_code,403)
        response=self.client.post('/files/bookmarks',data={'url':'https://example.org/news','title':'Private title','note':'<script>secret</script>'},headers={'Origin':'http://testserver'})
        self.assertEqual(response.status_code,200)
        self.assertIn('&lt;script&gt;secret&lt;/script&gt;', response.text)
        self.assertNotIn('Private title', self.client.get('/health').text)

    def test_url_snapshot_survives_update_and_rejects_unsafe_links(self):
        self.service.save('https://example.org/article','Original','Note')
        self.service.save('https://example.org/article','Edited','Changed')
        items=self.service.listing()
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]['note'],'Changed')

        for url in ['javascript:alert(1)','file:///etc/passwd','https://user:pass@example.org','https://example.org/\nsecret']:
            with self.assertRaises(ValueError):
                self.service.save(url,'Title','Note')
        self.service.delete(items[0]['id'])
        self.assertEqual(self.service.listing(),[])

    def test_news_prefill_survives_login_and_does_not_overwrite_existing_note(self):
        article = {'url': 'https://example.org/news?one=1&two=2', 'title': '기사 "<제목>"'}
        headers = {'Origin': 'http://testserver'}
        landing = self.client.get('/files/bookmarks/prepare', params=article)
        self.assertEqual(landing.status_code, 200)
        self.assertEqual(landing.headers['cache-control'], 'no-store')
        self.assertIn('name="article_url"', landing.text)
        self.assertEqual(self.service.listing(), [])
        login = self.client.post('/files/login', data={
            'password': 'password', 'article_url': article['url'], 'article_title': article['title'],
        }, headers=headers, follow_redirects=False)
        self.assertEqual(login.status_code, 303)
        self.assertTrue(login.headers['location'].startswith('/files/bookmarks/prepare?'))
        prefilled = self.client.get(login.headers['location'])
        self.assertIn('one=1&amp;two=2', prefilled.text)
        self.assertIn('&lt;제목&gt;', prefilled.text)
        first = self.client.post('/files/bookmarks', data={**article, 'from_news': '1', 'note': '기존 메모'},
                                 headers=headers, follow_redirects=False)
        self.assertEqual(first.status_code, 303)
        repeat = self.client.post('/files/bookmarks', data={**article, 'from_news': '1'}, headers=headers)
        self.assertEqual(repeat.status_code, 409)
        self.assertEqual(self.service.listing()[0]['note'], '기존 메모')
        self.assertEqual(self.client.get('/files/bookmarks/prepare', params={
            'url': 'javascript:alert(1)', 'title': '잘못된 주소',
        }).status_code, 400)

    def test_pagination_search_and_literal_sql_characters(self):
        with self.service._connect() as conn:
            conn.executemany('INSERT INTO bookmarks(url,title,note,saved_at) VALUES(?,?,?,?)',
                [(f'https://example.org/{i}', f'기사 {i}', '100%_literal' if i == 0 else 'memo', '2026-01-01T00:00:00+00:00') for i in range(1005)])
        result = self.service.page(page=21, page_size=50)
        self.assertEqual(result['total'], 1005)
        self.assertEqual(len(result['items']), 5)
        self.assertEqual(self.service.page(q='%_')['total'], 1)
        self.assertEqual(self.service.page(q="' OR 1=1 --")['total'], 0)
        self.assertEqual(self.service.page(page=999)['page'], 21)
        for kwargs in ({'page': 0}, {'page_size': 201}, {'q': 'x'*201}):
            with self.assertRaises(ValueError):
                self.service.page(**kwargs)
        self.client.post('/files/login', data={'password': 'password'}, headers={'Origin': 'http://testserver'})
        response = self.client.get('/files/bookmarks?page=21')
        self.assertEqual(response.status_code, 200)
        self.assertIn('1005', response.text)
        self.assertIn('기사 0', response.text)

    def test_page_count_and_rows_use_one_read_snapshot(self):
        from contextlib import contextmanager
        import sqlite3
        self.service.save('https://example.org/original', 'Original', '')
        with self.service._connect() as conn:
            conn.execute('PRAGMA journal_mode=WAL')
        original_connect = self.service._connect
        class CountCursor:
            def __init__(inner, cursor):
                inner.cursor = cursor
            def fetchone(inner):
                count = inner.cursor.fetchone()
                # Commit a concurrent write after COUNT is consumed, before rows.
                writer = sqlite3.connect(os.environ['NEWS_BOOKMARK_DB_PATH'])
                try:
                    writer.execute('INSERT INTO bookmarks(url,title,note,saved_at) VALUES(?,?,?,?)', ('https://example.org/concurrent', 'Concurrent', '', '2026-01-01T00:00:00+00:00'))
                    writer.commit()
                finally:
                    writer.close()
                return count
        class Reader:
            def __init__(inner, conn):
                inner.conn = conn
            def execute(inner, sql, params=()):
                cursor = inner.conn.execute(sql, params)
                return CountCursor(cursor) if sql.startswith('SELECT COUNT') else cursor
        @contextmanager
        def reader():
            with original_connect() as conn:
                yield Reader(conn)
        with patch.object(self.service, '_connect', reader):
            result = self.service.page()
        self.assertEqual(result['total'], 1)
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['title'], 'Original')
        self.assertEqual(len(self.service.listing()), 2)
