import importlib
import json
import multiprocessing
import os
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode
from unittest.mock import patch

from fastapi.testclient import TestClient

from tests._test_support import prepare_service_import


PORTAL_SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'self'; script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: https://img.youtube.com https://image.aladin.co.kr https://image.yes24.com "
        "https://books.google.com https://covers.openlibrary.org; "
        "font-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'; frame-src 'self' https://www.youtube.com"
    ),
    "x-frame-options": "DENY",
    "x-content-type-options": "nosniff",
    "referrer-policy": "strict-origin-when-cross-origin",
    "permissions-policy": "camera=(), microphone=(), geolocation=()",
}


def _record_book_auth_failure_in_process(
    state_path: str,
    ready,
    write_started,
    release_write,
) -> None:
    """Exercise the real rate-limit mutation from a separate interpreter."""
    service_dir = Path(__file__).resolve().parents[2] / "book-memo"
    previous_cwd = Path.cwd()
    prepare_service_import("book-memo")
    os.environ["AUTH_RATE_LIMIT_STATE_PATH"] = state_path
    os.chdir(service_dir)
    try:
        import app.main as main

        main = importlib.reload(main)
        if hasattr(main, "_persist_auth_failures"):
            persist = main._persist_auth_failures

            def delayed_persist() -> None:
                write_started.set()
                release_write.wait(timeout=5)
                persist()

            main._persist_auth_failures = delayed_persist

        ready.wait(timeout=5)
        main._record_auth_failure("203.0.113.18")
    finally:
        os.chdir(previous_cwd)


class BookMemoUiContractTests(unittest.TestCase):
    def test_draft_client_restores_expired_forms_without_saving_secrets_or_other_forms(self):
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            ["node", "--test", "tests/memo_drafts_client.test.mjs"], cwd=root,
            env={**os.environ, "MEMO_DRAFT_SERVICE": "book-memo"},
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_toc_preview_selection_count_failure_and_empty_state_in_both_screens(self):
        root = Path(__file__).resolve().parents[2]
        result = subprocess.run(["node", "--test", "tests/book_memo/toc_preview_client.test.mjs"], cwd=root, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_continue_api_only_returns_a_reading_book_with_saved_progress(self):
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            from app.services import book_service
            book = book_service.create_or_get_book({"isbn": "resume-fixture", "title": "읽던 책"})
            finished = book_service.create_or_get_book({"isbn": "finished-fixture", "title": "완료한 책"})
            book_service.update_progress(book["id"], "읽는 중", 49, "2장", 30)
            book_service.update_progress(finished["id"], "완료", 200, "", 100)
            with TestClient(app) as client:
                self.assertEqual(client.get("/api/continue").status_code, 404)
                with patch.dict(os.environ, {"PORTAL_CONTINUE_TOKEN": "a" * 48}):
                    self.assertEqual(client.get("/api/continue").status_code, 404)
                    result = client.get("/api/continue", headers={"Authorization": "Bearer " + "a" * 48})
                detail = client.get(f"/books/{book['id']}")
        self.assertEqual(result.json()["items"], [{
            "id": book["id"], "title": "읽던 책", "current_page": 49,
            "current_chapter": "2장", "progress_percent": 30,
        }])
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertIn('id="reading-progress"', detail.text)

    def test_home_saved_memo_search_links_each_matching_memo(self):
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            from app.services import book_service

            parent = book_service.create_or_get_book({"isbn": "9780000000001", "title": "책 이름"})
            book_service.create_memo(parent["id"], None, "첫 50% 메모", "내용", 1)
            book_service.create_memo(parent["id"], None, "두 번째 메모", "달성률 50%", 2)
            book_service.create_memo(parent["id"], None, "제외 메모", "500 달성", 3)
            matching = [memo for memo in book_service.list_memos(parent["id"]) if memo["title"] != "제외 메모"]
            detail_path = f"/books/{parent['id']}"
            with TestClient(app) as client:
                search = client.get("/", params={"memo_q": "50%"})
                detail = client.get(detail_path)
                empty = client.get("/", params={"memo_q": "찾을 수 없는 검색어"})
                portal_api = client.get("/api/search", params={"q": "50%"})

        self.assertEqual(search.status_code, 200)
        self.assertIn("내 메모 검색", search.text)
        self.assertIn("검색 조건에 맞는 메모가 없습니다.", empty.text)
        self.assertEqual(len(matching), 2)
        for memo in matching:
            self.assertIn(f'href="{detail_path}#memo-{memo["id"]}"', search.text)
            self.assertIn(f'id="memo-{memo["id"]}"', detail.text)
        self.assertNotIn("제외 메모", search.text)
        self.assertEqual([hit["url"] for hit in portal_api.json()["results"]], [detail_path])

    def test_public_write_controls_are_disabled_and_login_restores_authenticated_forms(self):
        with patch.dict(os.environ, {"DELETE_PASSWORD": "test-draft-password"}), tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            from app.services import book_service
            book = book_service.create_or_get_book({"isbn": "draft-test", "title": "공개 책"})
            book_service.create_chapters(book["id"], ["공개 목차"])
            book_service.create_memo(book["id"], None, "공개 메모", "공개 내용", 1)
            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                public = client.get(f"/books/{book['id']}")
                client.post("/auth/login", data={"password": "test-draft-password"}, headers={"Origin": "https://books.len.pe.kr"})
                authenticated = client.get(f"/books/{book['id']}")
                helper = client.get("/static/js/form-drafts.js")
        self.assertIn("공개 내용", public.text)
        self.assertIn("공개 목차", public.text)
        self.assertIn("로그인 후 작성", public.text)
        self.assertIn("<fieldset disabled", public.text)
        self.assertNotIn("<fieldset disabled", authenticated.text)
        self.assertIn("data-draft-fields", authenticated.text)
        self.assertEqual(helper.status_code, 200)

    def test_search_results_do_not_push_export_below_the_result_list(self):
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with patch("app.main.search_books", return_value=[]):
                with TestClient(app, base_url="https://books.len.pe.kr") as client:
                    response = client.get("/?q=missing")

        self.assertEqual(response.status_code, 200)
        self.assertLess(response.text.index("책 검색"), response.text.index("전체 기록 내보내기"))
        self.assertLess(response.text.index("전체 기록 내보내기"), response.text.index("검색 결과가 없습니다."))

    def test_tag_filter_keeps_pagination_and_saved_memo_tags_are_editable_only_after_login(self):
        previous_password = os.environ.get("DELETE_PASSWORD")
        os.environ["DELETE_PASSWORD"] = "session-password"
        try:
            with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
                import app.services.book_service as service
                tagged = service.create_or_get_book({"isbn": "tagged", "title": "태그 있는 책"})
                other = service.create_or_get_book({"isbn": "other", "title": "다른 책"})
                service.create_memo(tagged["id"], None, "메모", "내용", 0, tags="공부")
                service.create_memo(other["id"], None, "메모", "내용", 0)
                memo_id = service.list_memos(tagged["id"])[0]["id"]
                with TestClient(app, base_url="https://memo.len.pe.kr") as client:
                    home = client.get("/?tag=공부")
                    detail = client.get(f"/books/{tagged['id']}")
                    headers = {"Origin": "https://memo.len.pe.kr"}
                    blocked = client.post(f"/memos/{memo_id}/tags", data={"tags": "새 태그", "expected_version": "1"}, headers=headers)
                    client.post("/auth/login", data={"password": "session-password"}, headers=headers)
                    updated = client.post(f"/memos/{memo_id}/tags", data={"tags": "새 태그", "expected_version": "1"}, headers=headers, follow_redirects=False)
                    filtered = client.get("/?tag=새 태그")
        finally:
            if previous_password is None:
                os.environ.pop("DELETE_PASSWORD", None)
            else:
                os.environ["DELETE_PASSWORD"] = previous_password
        self.assertEqual(home.status_code, 200)
        self.assertIn("태그 있는 책", home.text)
        self.assertNotIn("다른 책", home.text)
        self.assertIn('name="tag"', home.text)
        self.assertIn('action="/memos/', detail.text)
        self.assertIn("공부", detail.text)
        self.assertIn(blocked.status_code, (302, 303, 401, 403))
        self.assertEqual(updated.status_code, 303)
        self.assertIn("태그 있는 책", filtered.text)

    def test_export_requires_session_and_contains_all_saved_records(self):
        with (
            patch.dict(os.environ, {"DELETE_PASSWORD": "test-export-password"}),
            tempfile.TemporaryDirectory() as tempdir,
            self.loaded_app(tempdir) as app,
        ):
            from app.services import book_service

            books = [
                book_service.create_or_get_book({"isbn": f"isbn-{i}", "title": f"책 {i}"})
                for i in range(26)
            ]
            first = books[0]
            book_service.update_progress(first["id"], "읽는 중", 52, "2장", 40)
            book_service.create_chapters(first["id"], ["1장", "2장"])
            chapter = book_service.list_chapters(first["id"])[0]
            book_service.update_chapter(chapter["id"], True, "좋은 장")
            book_service.create_memo(first["id"], chapter["id"], "인상", "한글 내용", 52, tags="공부, 독서")
            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                unauthenticated = client.get("/api/export?format=json", headers={"Accept": "application/json"})
                home_before = client.get("/")
                login = client.post(
                    "/auth/login", data={"password": "test-export-password"},
                    headers={"Origin": "https://books.len.pe.kr"}, follow_redirects=False,
                )
                authenticated = client.get("/api/export")
                repeated = client.get("/api/export")
                home_after = client.get("/")
                second_page = client.get("/?page=2")
                invalid = client.get("/api/export?format=xml")
                client.post("/auth/logout", headers={"Origin": "https://books.len.pe.kr"})
                after_logout = client.get("/api/export", headers={"Accept": "application/json"})

        self.assertEqual(unauthenticated.status_code, 401)
        self.assertIn("전체 기록 내보내기", home_before.text)
        self.assertIn("로그인 후 내보내기", home_before.text)
        self.assertNotIn("/api/export?format=json", home_before.text)
        self.assertEqual(login.status_code, 303)
        self.assertEqual(authenticated.status_code, 200)
        self.assertEqual(authenticated.content, repeated.content)
        self.assertIn('attachment; filename="book-memo-export.json"', authenticated.headers["content-disposition"])
        self.assertEqual(authenticated.headers["cache-control"], "no-store")
        self.assertIn("/api/export?format=json", home_after.text)
        self.assertEqual(home_after.text.count('class="export-select-checkbox"'), 24)
        self.assertEqual(second_page.text.count('class="export-select-checkbox"'), 2)
        self.assertLess(home_after.text.index("책 검색"), home_after.text.index("전체 기록 내보내기"))
        self.assertLess(home_after.text.index("전체 기록 내보내기"), home_after.text.index("내 책장"))
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(after_logout.status_code, 401)
        data = authenticated.json()
        self.assertEqual(data["metadata"], {"service": "book-memo", "schema_version": 1})
        self.assertEqual(len(data["records"]), 26)
        self.assertEqual([book["id"] for book in data["records"]], sorted(book["id"] for book in books))
        record = data["records"][0]
        self.assertEqual(record["current_page"], 52)
        self.assertEqual(record["current_chapter"], "2장")
        self.assertEqual(record["chapters"][0]["comment"], "좋은 장")
        self.assertEqual(record["memos"][0]["content"], "한글 내용")
        self.assertEqual(record["memos"][0]["chapter_id"], chapter["id"])
        self.assertEqual(record["memos"][0]["tags"], ["공부", "독서"])
        self.assertNotIn("test-export-password", authenticated.text)

    def test_markdown_uses_same_records_and_preserves_literal_user_text(self):
        with (
            patch.dict(os.environ, {"DELETE_PASSWORD": "test-export-password"}),
            tempfile.TemporaryDirectory() as tempdir,
            self.loaded_app(tempdir) as app,
        ):
            from app.services import book_service

            book = book_service.create_or_get_book({
                "isbn": "md-1", "title": "# 제목 [링크]", "description": "설명\n```\n다음 줄",
            })
            book_service.create_memo(book["id"], None, "메모", "내용\n````\n끝", 3, tags="공부")
            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                client.post("/auth/login", data={"password": "test-export-password"}, headers={"Origin": "https://books.len.pe.kr"})
                markdown = client.get("/api/export?format=markdown")
                data = json.loads(client.get("/api/export?format=json").text)

        self.assertEqual(markdown.status_code, 200)
        self.assertIn("text/markdown", markdown.headers["content-type"])
        self.assertIn('filename="book-memo-export.md"', markdown.headers["content-disposition"])
        self.assertIn("## 책 1: \\# 제목 \\[링크\\]", markdown.text)
        self.assertIn("설명\n```\n다음 줄", markdown.text)
        self.assertIn("내용\n````\n끝", markdown.text)
        self.assertIn("- 태그: 공부", markdown.text)
        self.assertEqual(data["records"][0]["description"], "설명\n```\n다음 줄")

    def test_selected_export_includes_only_chosen_books_and_their_children(self):
        with (
            patch.dict(os.environ, {"DELETE_PASSWORD": "test-export-password"}),
            tempfile.TemporaryDirectory() as tempdir,
            self.loaded_app(tempdir) as app,
        ):
            from app.services import book_service

            first = book_service.create_or_get_book({"isbn": "chosen-1", "title": "첫 번째 책"})
            other = book_service.create_or_get_book({"isbn": "skip", "title": "제외할 책"})
            last = book_service.create_or_get_book({"isbn": "chosen-2", "title": "마지막 책"})
            book_service.create_chapters(first["id"], ["선택 목차"])
            book_service.create_chapters(other["id"], ["제외 목차"])
            book_service.create_memo(first["id"], None, "선택 메모", "선택 내용", 2, tags="선택")
            book_service.create_memo(other["id"], None, "제외 메모", "제외 내용", 3, tags="제외")
            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                blocked = client.get(f"/api/export?format=json&id={first['id']}")
                before_login = client.get("/")
                client.post(
                    "/auth/login", data={"password": "test-export-password"},
                    headers={"Origin": "https://books.len.pe.kr"},
                )
                home = client.get("/")
                selected = client.get(f"/api/export?format=json&id={last['id']}&id={first['id']}")
                markdown = client.get(f"/api/export?format=markdown&id={first['id']}")
                full = client.get("/api/export?format=json")
                invalid = [
                    client.get(f"/api/export?format=json&id={value}")
                    for value in ("", "0", "abc", str(2**63), "999999")
                ]
                duplicate = client.get(f"/api/export?id={first['id']}&id={first['id']}")
                too_many = client.get("/api/export?" + urlencode([("id", i) for i in range(1, 102)]))

        self.assertEqual(blocked.status_code, 401)
        self.assertNotIn('class="export-select-checkbox"', before_login.text)
        self.assertIn('class="export-select-checkbox"', home.text)
        self.assertEqual(selected.status_code, 200)
        self.assertIn('filename="book-memo-selected-export.json"', selected.headers["content-disposition"])
        self.assertEqual([record["id"] for record in selected.json()["records"]], [first["id"], last["id"]])
        self.assertEqual(selected.json()["records"][0]["chapters"][0]["title"], "선택 목차")
        self.assertEqual(selected.json()["records"][0]["memos"][0]["tags"], ["선택"])
        self.assertNotIn("제외 내용", selected.text)
        self.assertIn("첫 번째 책", markdown.text)
        self.assertNotIn("제외할 책", markdown.text)
        self.assertEqual(len(full.json()["records"]), 3)
        self.assertTrue(all(response.status_code == 400 for response in invalid))
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(too_many.status_code, 400)


    def assert_portal_security_headers(self, response):
        for name, value in PORTAL_SECURITY_HEADERS.items():
            self.assertEqual(response.headers[name], value)

    @contextmanager
    def loaded_app(self, tempdir: str):
        """Load the real app with an isolated library database."""
        service_dir = Path(__file__).resolve().parents[2] / "book-memo"
        previous_cwd = Path.cwd()
        previous_db_path = os.environ.get("BOOK_MEMO_DB_PATH")
        os.environ["BOOK_MEMO_DB_PATH"] = str(Path(tempdir) / "book_memo.sqlite3")
        prepare_service_import("book-memo")
        os.chdir(service_dir)
        try:
            import app.main as main

            yield importlib.reload(main).app
        finally:
            os.chdir(previous_cwd)
            if previous_db_path is None:
                os.environ.pop("BOOK_MEMO_DB_PATH", None)
            else:
                os.environ["BOOK_MEMO_DB_PATH"] = previous_db_path

    def test_home_keeps_original_title_book_search_and_portal_return(self):
        """Fails when the original home layout or search route is disconnected."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app, base_url="https://memo.len.pe.kr") as client:
                response = client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn('class="app-header"', response.text)
        self.assertIn("<h1>책 메모장</h1>", response.text)
        self.assertIn('<main class="container">', response.text)
        self.assertIn('href="https://len.pe.kr/"', response.text)
        self.assertIn('action="/" method="get"', response.text)
        self.assertIn('name="q"', response.text)
        self.assertIn('class="library-grid"', response.text)

    def test_home_paginates_books_preserving_search_and_chapter_context(self):
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            import app.services.book_service as book_service

            book_service.init_db()
            with book_service._connect() as connection:
                connection.executemany(
                    "INSERT INTO books (isbn, title, updated_at) VALUES (?, ?, ?)",
                    [(f"isbn-{number}", f"책 {number}", "2026-01-01 00:00:00") for number in range(25)],
                )
            book_service.create_chapter(1, "첫 책 목차")
            with patch("app.main.search_books", return_value=[]):
                with TestClient(app) as client:
                    first = client.get("/?q=검색어")
                    second = client.get("/?page=2&q=검색어")
                    beyond = client.get("/?page=999")
                    invalid = client.get("/?page=0")

        self.assertEqual((first.status_code, second.status_code, beyond.status_code, invalid.status_code), (200, 200, 200, 422))
        self.assertIn("25권의 책이 저장되어 있습니다.", first.text)
        self.assertIn('href="/?page=2&amp;q=%EA%B2%80%EC%83%89%EC%96%B4"', first.text)
        self.assertNotIn("첫 책 목차", first.text)
        self.assertIn("첫 책 목차", second.text)
        self.assertIn("책 0", beyond.text)
        self.assertIn('name="redirect_to" value="/books/1"', second.text)

    def test_book_delete_returns_to_current_page(self):
        previous_password = os.environ.get("DELETE_PASSWORD")
        os.environ["DELETE_PASSWORD"] = "session-password"
        try:
            with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
                import app.services.book_service as book_service

                book = book_service.create_or_get_book({"isbn": "page-delete", "title": "삭제할 책"})
                with TestClient(app, base_url="https://books.len.pe.kr") as client:
                    headers = {"Origin": "https://books.len.pe.kr"}
                    client.post("/auth/login", data={"password": "session-password"}, headers=headers)
                    response = client.post(
                        f"/books/{book['id']}/delete",
                        data={"redirect_to": "/?page=2"},
                        headers=headers,
                        follow_redirects=False,
                    )
        finally:
            if previous_password is None:
                os.environ.pop("DELETE_PASSWORD", None)
            else:
                os.environ["DELETE_PASSWORD"] = previous_password

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/?page=2")

    def test_unauthenticated_write_forms_redirect_to_login_before_submitting(self):
        """Fails if browser form submissions still end on a raw 401 response."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            import app.services.book_service as book_service

            book = book_service.create_or_get_book({"isbn": "9780000000018", "title": "로그인 이동 테스트 책"})
            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                home = client.get("/")
                detail = client.get(f"/books/{book['id']}")
                login = client.get("/auth/login")

        for response in (home, detail):
            self.assertIn('const redirectToWriteLogin = () =>', response.text)
            self.assertIn('window.MemoDrafts.bindDeleteForm(form)', response.text)
            self.assertIn('window.MemoDrafts.redirectToLogin()', response.text)
        self.assertNotIn('const redirectToWriteLogin = () =>', login.text)

    def test_unauthenticated_browser_write_redirects_to_login_with_current_path(self):
        """Fails if an expired session can still leave a browser on a raw 401 page."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                response = client.post(
                    "/books",
                    data={"isbn": "9780000000018", "title": "로그인 이동 테스트 책"},
                    headers={
                        "Accept": "text/html",
                        "Origin": "https://books.len.pe.kr",
                        "Referer": "https://books.len.pe.kr/?view=library",
                    },
                    follow_redirects=False,
                )

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], f"/auth/login?{urlencode({'next_path': '/?view=library'})}")

    def test_browser_write_redirect_rejects_cross_origin_referer(self):
        """Fails if a hostile Referer can choose the post-login destination."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                response = client.post(
                    "/books",
                    data={"isbn": "9780000000018", "title": "로그인 이동 테스트 책"},
                    headers={
                        "Accept": "text/html",
                        "Origin": "https://books.len.pe.kr",
                        "Referer": "https://attacker.example/redirect",
                    },
                    follow_redirects=False,
                )

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/auth/login?next_path=%2F")

    def test_health_response_has_browser_security_headers(self):
        """Fails if the book service stops applying its common browser protections."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app) as client:
                response = client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assert_portal_security_headers(response)

    def test_csp_allows_known_book_cover_hosts(self):
        """Fails if CSP blocks covers returned by the supported book providers."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app) as client:
                response = client.get("/health")

        policy = response.headers["content-security-policy"]
        self.assertIn("https://image.aladin.co.kr", policy)
        self.assertIn("https://image.yes24.com", policy)
        self.assertIn("https://books.google.com", policy)
        self.assertIn("https://covers.openlibrary.org", policy)

    def test_cross_origin_book_creation_is_rejected(self):
        """Fails if another site can submit the book creation form."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app) as client:
                response = client.post(
                    "/books",
                    data={"isbn": "9780000000018", "title": "교차 출처 테스트"},
                    headers={"Origin": "https://attacker.example"},
                )

        self.assertEqual(response.status_code, 403)

    def test_every_book_write_route_rejects_a_request_without_a_login_session(self):
        """Fails if any book, progress, chapter, or memo mutation bypasses the write-login session."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            import app.services.book_service as book_service

            book = book_service.create_or_get_book({"isbn": "9780000000018", "title": "쓰기 인증 테스트 책"})
            book_service.create_chapter(book["id"], "기존 장")
            chapter = book_service.list_chapters(book["id"])[0]
            book_service.create_memo(book["id"], chapter_id=chapter["id"], title="기존 메모", content="기존 내용", page=1)
            memo = book_service.list_memos(book["id"])[0]
            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                headers = {"Origin": "https://books.len.pe.kr"}
                responses = (
                    client.post("/books", data={"isbn": "9780000000019", "title": "새 책"}, headers=headers),
                    client.post(f"/books/{book['id']}/progress", data={"reading_status": "읽는 중"}, headers=headers),
                    client.post(f"/books/{book['id']}/chapters", data={"title": "새 장"}, headers=headers),
                    client.post(f"/books/{book['id']}/chapters/bulk", data={"titles": "여러 장"}, headers=headers),
                    client.post(f"/books/{book['id']}/chapter-statuses", data={"done_chapter_ids": str(chapter['id'])}, headers=headers),
                    client.post(f"/chapters/{chapter['id']}", data={"is_done": "1"}, headers=headers),
                    client.post(f"/chapters/{chapter['id']}/comment", data={"comment": "코멘트"}, headers=headers),
                    client.post(f"/books/{book['id']}/memos", data={"content": "새 메모"}, headers=headers),
                    client.post(f"/books/{book['id']}/delete", data={"delete_password": "secret"}, headers=headers),
                    client.post(f"/chapters/{chapter['id']}/delete", data={"delete_password": "secret"}, headers=headers),
                    client.post(f"/memos/{memo['id']}/delete", data={"delete_password": "secret"}, headers=headers),
                )

        self.assertEqual([response.status_code for response in responses], [401] * 11)

    def test_memo_route_rejects_foreign_or_missing_chapter_without_db_side_effect(self):
        previous_password = os.environ.get("DELETE_PASSWORD")
        os.environ["DELETE_PASSWORD"] = "test-password"
        try:
            with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
                import app.services.book_service as book_service

                book = book_service.create_or_get_book({"isbn": "9780000000011", "title": "HTTP 메모 책"})
                other_book = book_service.create_or_get_book({"isbn": "9780000000012", "title": "HTTP 다른 책"})
                book_service.create_chapter(book["id"], "같은 책 장")
                own_chapter = book_service.list_chapters(book["id"])[0]
                book_service.create_chapter(other_book["id"], "다른 장")
                chapter = book_service.list_chapters(other_book["id"])[0]
                with book_service._connect() as connection:
                    before_book = dict(
                        connection.execute(
                            "SELECT * FROM books WHERE id = ?", (book["id"],)
                        ).fetchone()
                    )
                before_memos = book_service.list_memos(book["id"])

                with TestClient(app, base_url="https://books.len.pe.kr") as client:
                    headers = {"Origin": "https://books.len.pe.kr"}
                    login = client.post(
                        "/auth/login",
                        data={"password": "test-password"},
                        headers=headers,
                        follow_redirects=False,
                    )
                    self.assertEqual(login.status_code, 303)
                    foreign = client.post(
                        f"/books/{book['id']}/memos",
                        data={"chapter_id": chapter["id"], "content": "외부 장 메모"},
                        headers=headers,
                    )
                    missing = client.post(
                        f"/books/{book['id']}/memos",
                        data={"chapter_id": 99999, "content": "없는 장 메모"},
                        headers=headers,
                    )
                    with book_service._connect() as connection:
                        after_invalid_book = dict(
                            connection.execute(
                                "SELECT * FROM books WHERE id = ?", (book["id"],)
                            ).fetchone()
                        )
                    after_invalid_memos = book_service.list_memos(book["id"])
                    same_book = client.post(
                        f"/books/{book['id']}/memos",
                        data={"chapter_id": own_chapter["id"], "content": "같은 책 장 메모"},
                        headers=headers,
                        follow_redirects=False,
                    )
                    without_chapter = client.post(
                        f"/books/{book['id']}/memos",
                        data={"content": "목차 미지정 메모"},
                        headers=headers,
                        follow_redirects=False,
                    )

                self.assertEqual(before_memos, after_invalid_memos)
                self.assertEqual(before_book, after_invalid_book)
                self.assertEqual(same_book.status_code, 303)
                self.assertEqual(without_chapter.status_code, 303)
                created_memos = book_service.list_memos(book["id"])
                self.assertEqual(len(created_memos), 2)
                self.assertEqual(
                    {memo["chapter_id"] for memo in created_memos},
                    {own_chapter["id"], None},
                )
        finally:
            if previous_password is None:
                os.environ.pop("DELETE_PASSWORD", None)
            else:
                os.environ["DELETE_PASSWORD"] = previous_password

        self.assertEqual(foreign.status_code, 400)
        self.assertEqual(missing.status_code, 400)

    def test_repeated_book_list_and_detail_gets_preserve_manual_progress_and_db_row(self):
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            import app.services.book_service as book_service

            book = book_service.create_or_get_book({"isbn": "9780000000013", "title": "GET 불변 책"})
            book_service.update_progress(
                book["id"],
                reading_status="보류",
                current_page=140,
                current_chapter="중간",
                progress_percent=35,
            )
            fixed_timestamp = "2020-01-02 03:04:05"
            with book_service._connect() as connection:
                connection.execute(
                    "UPDATE books SET updated_at = ? WHERE id = ?",
                    (fixed_timestamp, book["id"]),
                )
                before = dict(
                    connection.execute(
                        "SELECT * FROM books WHERE id = ?", (book["id"],)
                    ).fetchone()
                )

            with TestClient(app, base_url="https://books.len.pe.kr") as client:
                responses = [
                    client.get("/"),
                    client.get("/"),
                    client.get(f"/books/{book['id']}"),
                    client.get(f"/books/{book['id']}"),
                ]

            self.assertEqual([response.status_code for response in responses], [200] * 4)
            self.assertIn("35%", responses[0].text)
            self.assertIn("GET 불변 책", responses[2].text)
            with book_service._connect() as connection:
                after = dict(
                    connection.execute(
                        "SELECT * FROM books WHERE id = ?", (book["id"],)
                    ).fetchone()
                )
            self.assertEqual(after, before)

    def test_book_login_session_allows_writes_until_logout(self):
        """Fails if the DELETE_PASSWORD login does not grant and revoke a book write session."""
        previous_password = os.environ.get("DELETE_PASSWORD")
        os.environ["DELETE_PASSWORD"] = "session-password"
        try:
            with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
                import app.services.book_service as book_service

                book = book_service.create_or_get_book({"isbn": "9780000000018", "title": "세션 인증 테스트 책"})
                with TestClient(app, base_url="https://books.len.pe.kr") as client:
                    headers = {"Origin": "https://books.len.pe.kr"}
                    login = client.post(
                        "/auth/login",
                        data={"password": "session-password", "next_path": f"/books/{book['id']}?view=library"},
                        headers=headers,
                        follow_redirects=False,
                    )
                    created = client.post(
                        f"/books/{book['id']}/memos",
                        data={"memo_title": "세션 메모", "content": "로그인 후 작성"},
                        headers=headers,
                        follow_redirects=False,
                    )
                    memo = book_service.list_memos(book["id"])[0]
                    deleted = client.post(
                        f"/memos/{memo['id']}/delete",
                        headers=headers,
                        follow_redirects=False,
                    )
                    logout = client.post("/auth/logout", headers=headers, follow_redirects=False)
                    rejected = client.post(
                        f"/books/{book['id']}/memos",
                        data={"content": "로그아웃 후 작성"},
                        headers=headers,
                    )
        finally:
            if previous_password is None:
                os.environ.pop("DELETE_PASSWORD", None)
            else:
                os.environ["DELETE_PASSWORD"] = previous_password

        self.assertEqual(login.status_code, 303)
        self.assertIn("book_memo_write_session", login.headers["set-cookie"])
        self.assertEqual(login.headers["location"], f"/books/{book['id']}?view=library")
        self.assertEqual(created.status_code, 303)
        self.assertEqual(deleted.status_code, 303)
        self.assertEqual(logout.status_code, 303)
        self.assertEqual(rejected.status_code, 401)

    def test_write_auth_failures_survive_service_restart(self):
        """Fails if failed write-password attempts are retained only in process memory."""
        previous_password = os.environ.get("DELETE_PASSWORD")
        previous_state_path = os.environ.get("AUTH_RATE_LIMIT_STATE_PATH")
        os.environ["DELETE_PASSWORD"] = "rate-limit-password"
        try:
            with tempfile.TemporaryDirectory() as tempdir:
                state_path = Path(tempdir) / "book-rate-limit.json"
                os.environ["AUTH_RATE_LIMIT_STATE_PATH"] = str(state_path)
                with self.loaded_app(tempdir) as app:
                    with TestClient(app, base_url="https://books.len.pe.kr") as client:
                        headers = {"Origin": "https://books.len.pe.kr", "X-Forwarded-For": "203.0.113.18"}
                        responses = [
                            client.post("/auth/login", data={"password": "wrong"}, headers=headers)
                            for _ in range(6)
                        ]

                with self.loaded_app(tempdir) as restarted_app:
                    with TestClient(restarted_app, base_url="https://books.len.pe.kr") as client:
                        blocked_after_restart = client.post(
                            "/auth/login",
                            data={"password": "wrong"},
                            headers={"Origin": "https://books.len.pe.kr", "X-Forwarded-For": "203.0.113.18"},
                        )
                state_exists = state_path.exists()
        finally:
            if previous_password is None:
                os.environ.pop("DELETE_PASSWORD", None)
            else:
                os.environ["DELETE_PASSWORD"] = previous_password
            if previous_state_path is None:
                os.environ.pop("AUTH_RATE_LIMIT_STATE_PATH", None)
            else:
                os.environ["AUTH_RATE_LIMIT_STATE_PATH"] = previous_state_path

        self.assertEqual([response.status_code for response in responses], [403, 403, 403, 403, 403, 429])
        self.assertTrue(state_exists)
        self.assertEqual(blocked_after_restart.status_code, 429)

    def test_concurrent_processes_keep_all_write_auth_failures(self):
        """Fails if concurrent processes overwrite one another's persisted failures."""
        with tempfile.TemporaryDirectory() as tempdir:
            state_path = Path(tempdir) / "book-rate-limit.json"
            context = multiprocessing.get_context("spawn")
            ready = context.Event()
            write_started = context.Event()
            release_write = context.Event()
            process_count = 4
            workers = [
                context.Process(
                    target=_record_book_auth_failure_in_process,
                    args=(str(state_path), ready, write_started, release_write),
                )
                for _ in range(process_count)
            ]

            for worker in workers:
                worker.start()
            try:
                ready.set()
                self.assertTrue(write_started.wait(timeout=10))
                time.sleep(0.2)
                release_write.set()
                for worker in workers:
                    worker.join(timeout=10)
                self.assertEqual([worker.exitcode for worker in workers], [0] * process_count)
            finally:
                release_write.set()
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                    worker.join()

            state = json.loads(state_path.read_text(encoding="utf-8"))

        self.assertEqual(len(state["203.0.113.18"]), process_count)

    def test_untrusted_forwarded_headers_do_not_change_expected_origin(self):
        """Fails if a direct request can spoof forwarded headers to pass the Origin guard."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app) as client:
                response = client.post(
                    "/health",
                    headers={
                        "Origin": "https://attacker.example",
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "attacker.example",
                    },
                )

        self.assertEqual(response.status_code, 403)

    def test_caddy_public_host_accepts_https_same_origin(self):
        """Fails if Caddy's internal HTTP hop rejects a browser's same-origin HTTPS form."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app, base_url="http://books.len.pe.kr") as client:
                response = client.post("/health", headers={"Origin": "https://books.len.pe.kr"})

        self.assertEqual(response.status_code, 405)

    def test_security_headers_are_applied_to_forbidden_not_found_and_static_responses(self):
        """Fails if middleware protections are skipped for non-success or static responses."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            with TestClient(app) as client:
                responses = (
                    client.post("/health", headers={"Origin": "https://attacker.example"}),
                    client.get("/does-not-exist"),
                    client.get("/static/css/style.css"),
                )

        self.assertEqual([response.status_code for response in responses], [403, 404, 200])
        for response in responses:
            self.assert_portal_security_headers(response)

    def test_detail_keeps_original_layout_and_session_guarded_book_crud(self):
        """Fails if the detail layout keeps obsolete per-delete password prompts."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            import app.services.book_service as book_service

            book = book_service.create_or_get_book({"isbn": "9780000000018", "title": "계약 테스트 책"})
            book_service.create_chapter(book["id"], "첫 번째 장")
            chapter = book_service.list_chapters(book["id"])[0]
            book_service.create_memo(book["id"], chapter_id=chapter["id"], title="핵심 메모", content="메모 내용", page=0)
            memo = book_service.list_memos(book["id"])[0]

            with TestClient(app, base_url="https://memo.len.pe.kr") as client:
                response = client.get(f"/books/{book['id']}")

        self.assertEqual(response.status_code, 200)
        self.assertIn('class="app-header"', response.text)
        self.assertIn('<main class="container">', response.text)
        self.assertIn(f'action="/books/{book["id"]}/chapters"', response.text)
        self.assertIn(f'action="/books/{book["id"]}/chapters/bulk"', response.text)
        self.assertIn(f'action="/books/{book["id"]}/memos"', response.text)
        self.assertIn(f'action="/books/{book["id"]}/delete"', response.text)
        self.assertIn(f'action="/chapters/{chapter["id"]}"', response.text)
        self.assertIn(f'action="/chapters/{chapter["id"]}/delete"', response.text)
        self.assertIn(f'action="/memos/{memo["id"]}/delete"', response.text)
        self.assertNotIn('name="delete_password"', response.text)
        self.assertNotIn("삭제 비밀번호를 입력해주세요.", response.text)
        self.assertIn('id="toc-fetch-button"', response.text)
        self.assertIn('class="chapter-list"', response.text)
        self.assertIn('class="memo-list"', response.text)

    def test_detail_formats_stored_utc_memo_timestamp_as_compact_kst_datetime(self):
        """Fails if a stored UTC memo timestamp is rendered without KST conversion."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            import app.services.book_service as book_service

            book = book_service.create_or_get_book({"isbn": "9780000000020", "title": "시간 표시 테스트 책"})
            book_service.create_memo(book["id"], chapter_id=None, title="시간 메모", content="표시 형식 확인", page=0)
            memo = book_service.list_memos(book["id"])[0]
            raw_utc_timestamp = "2026-07-09 01:02:03"
            with sqlite3.connect(book_service.DB_PATH) as connection:
                connection.execute(
                    "UPDATE book_memos SET created_at = ? WHERE id = ?",
                    (raw_utc_timestamp, memo["id"]),
                )

            with TestClient(app, base_url="https://memo.len.pe.kr") as client:
                response = client.get(f"/books/{book['id']}")

        self.assertEqual(response.status_code, 200)
        self.assertIn("2026-07-09 10:02", response.text)
        self.assertNotIn(raw_utc_timestamp, response.text)
        self.assertNotIn("KST", response.text)
        self.assertNotIn("10:02:03", response.text)

    def test_display_datetime_hides_unparsable_values_and_keeps_valid_kst_values(self):
        """Fails if a malformed memo date is exposed instead of being hidden."""
        from app.services.datetime_format import format_display_datetime

        cases = (
            ("2026-07-09 01:02:03", "2026-07-09 10:02"),
            ("2026-07-09T01:02:03+00:00", "2026-07-09 10:02"),
            ("2026-07-09T10:02:03+09:00", "2026-07-09 10:02"),
            (None, ""),
            ("", ""),
            ("not-a-datetime", ""),
            ("2026-07-09 01:02:03 UTC", ""),
        )

        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(format_display_datetime(value), expected)

    def test_list_memos_prepares_compact_kst_display_timestamp_without_changing_raw_value(self):
        """Fails if the memo display value is not prepared in the service layer."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir):
            import app.services.book_service as book_service

            book = book_service.create_or_get_book({"isbn": "9780000000022", "title": "서비스 시간 표시 테스트 책"})
            book_service.create_memo(book["id"], chapter_id=None, title="서비스 시간 메모", content="표시 값 확인", page=0)
            memo = book_service.list_memos(book["id"])[0]
            raw_utc_timestamp = "2026-07-09 01:02:03"
            with sqlite3.connect(book_service.DB_PATH) as connection:
                connection.execute(
                    "UPDATE book_memos SET created_at = ? WHERE id = ?",
                    (raw_utc_timestamp, memo["id"]),
                )

            listed_memo = book_service.list_memos(book["id"])[0]

        self.assertEqual(listed_memo["created_at"], raw_utc_timestamp)
        self.assertEqual(listed_memo["display_created_at"], "2026-07-09 10:02")

    def test_detail_hides_unparsable_utc_like_memo_timestamp(self):
        """Fails if an invalid UTC-like stored timestamp leaks into the book detail HTML."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            import app.services.book_service as book_service

            book = book_service.create_or_get_book({"isbn": "9780000000021", "title": "오류 시간 표시 테스트 책"})
            book_service.create_memo(book["id"], chapter_id=None, title="오류 시간 메모", content="비표시 확인", page=0)
            memo = book_service.list_memos(book["id"])[0]
            raw_invalid_timestamp = "2026-07-09 01:02:03 UTC"
            with sqlite3.connect(book_service.DB_PATH) as connection:
                connection.execute(
                    "UPDATE book_memos SET created_at = ? WHERE id = ?",
                    (raw_invalid_timestamp, memo["id"]),
                )

            with TestClient(app, base_url="https://memo.len.pe.kr") as client:
                response = client.get(f"/books/{book['id']}")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(raw_invalid_timestamp, response.text)
        self.assertNotIn("UTC", response.text)
        self.assertNotIn("01:02:03", response.text)

    def test_search_api_keeps_saved_book_and_memo_results_available(self):
        """Fails if a presentation-only change accidentally removes search results."""
        with tempfile.TemporaryDirectory() as tempdir, self.loaded_app(tempdir) as app:
            import app.services.book_service as book_service

            book = book_service.create_or_get_book({"isbn": "9780000000019", "title": "검색 대상 책"})
            book_service.create_memo(book["id"], chapter_id=None, title="검색 제목", content="검색 가능한 고유 메모 내용", page=0)

            with TestClient(app) as client:
                response = client.get("/api/search", params={"q": "고유 메모"})

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            {"title": "검색 제목", "description": "검색 대상 책", "snippet": "검색 가능한 고유 메모 내용", "meta": "책 ·  · 진행률 0%", "url": f"/books/{book['id']}"},
            response.json()["results"],
        )


if __name__ == "__main__":
    unittest.main()
