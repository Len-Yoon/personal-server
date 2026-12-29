import csv
import io
import unittest

from tests._test_support import prepare_service_import


def setUpModule():
    prepare_service_import("trade-results")
    from app import report_parser
    globals().update(CSV_FIELDS=report_parser.CSV_FIELDS, MAX_BYTES=report_parser.MAX_BYTES,
                     report_to_csv=report_parser.report_to_csv)


def table_row(*cells):
    return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def detailed_report(*rows):
    columns = ("Ticket", "Open Time", "Type", "Size", "Item", "Price", "S / L", "T / P",
               "Close Time", "Price", "Commission", "Taxes", "Swap", "Profit")
    return ("<html><body><b>Account: 123456</b><table><tr><td colspan=14><b>Closed Transactions:</b></td></tr>"
            + table_row(*columns) + "".join(rows) + "</table></body></html>")


def trade(ticket="10001", *, side="buy", time="2026.12.01 08:15", taxes="0.00", profit="3.50"):
    return table_row(ticket, time, side, "0.01", "EURUSD.a", "1.11", "0", "0",
                     "2026.12.01 08:20:50", "1.12", "-0.14", taxes, "-0.10", profit)


class CollectionMonitorTests(unittest.TestCase):
    def test_metrics_distinguish_source_and_apply_and_exclude_trade_data(self):
        from datetime import datetime, timezone
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from app.collection_monitor import metrics

        now = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
        with TemporaryDirectory() as directory:
            path = Path(directory, "closed-trades.json")
            path.write_text("invalid-ledger-with-private-data", encoding="utf-8")
            with patch("app.collection_monitor._path", return_value=path):
                self.assertIn(b"trade_collection_last_apply_timestamp_seconds 0", metrics(now))
                path.with_suffix(".collection.json").write_text(
                    '{"last_success":"2026-12-03T11:59:00+00:00","new_count":1,'
                    '"source_updated_at":"2026-12-03T11:30:00+00:00"}',
                    encoding="utf-8",
                )
                result = metrics(now)
            apply_stamp = int(now.timestamp()) - 60
            source_stamp = int(now.timestamp()) - 1800
            self.assertIn(f"trade_collection_last_apply_timestamp_seconds {apply_stamp}".encode(), result)
            self.assertIn(f"trade_collection_source_updated_timestamp_seconds {source_stamp}".encode(), result)
            self.assertNotIn(b"private-data", result)


class Mt4ReportParserTests(unittest.TestCase):
    def test_closed_market_rows_preserve_columns_and_exclude_other_sections(self):
        report = detailed_report(
            "<tr><td>102</td><td>2026.12.01 00:00</td><td>Balance</td><td colspan=10>Deposit</td><td>3000</td></tr>",
            trade(profit="1&nbsp;234.50"),
            trade("10002", side="SELL", profit="-0.75"),
            trade("10003", side="buy stop"),
            "<tr><td colspan=10>&nbsp;</td><td>-0.28</td><td>0</td><td>-0.20</td><td>1233.75</td></tr>",
            "<tr><td colspan=14>Open Trades:</td></tr>",
            trade("10004"),
            "<script>throw new Error('ignored')</script>",
        )
        converted = report_to_csv(report.encode(), "USD")
        rows = list(csv.reader(io.StringIO(converted.decode())))
        self.assertEqual(tuple(rows[0]), CSV_FIELDS)
        self.assertEqual(rows[1], [
            "10001", "EURUSD.a", "BUY", "2026-12-01 08:15:00", "2026-12-01 08:20:50",
            "1234.50", "-0.14", "-0.10", "USD",
        ])
        self.assertEqual(rows[2][0:3], ["10002", "EURUSD.a", "SELL"])
        self.assertEqual(len(rows), 3)

    def test_unrecognized_or_truncated_trade_tables_are_rejected(self):
        normal = detailed_report(trade())
        cases = (
            normal.replace("Closed Transactions", "Open Trades"),
            normal.replace("Swap</td>", "Other</td>"),
            normal.replace("</table>", ""),
            detailed_report(trade(side="adjustment")),
            detailed_report(trade(time="2026.12.99 08:15")),
            detailed_report(trade(time="2026.12.01 08:40")),
            detailed_report(trade(), trade()),
            detailed_report(trade(taxes="-0.01")),
            detailed_report(trade(profit="1,25")),
        )
        for index, report in enumerate(cases):
            with self.subTest(index=index), self.assertRaises(ValueError):
                report_to_csv(report.encode(), "USD")

    def test_supported_windows_and_bom_encodings(self):
        report = detailed_report(trade())
        cp1252 = report.replace("<html>", '<html><meta charset="windows-1252"><title>Résumé</title>')
        baseline = report_to_csv(report.encode(), "KRW")
        self.assertEqual(report_to_csv(cp1252.encode("cp1252"), "KRW"), baseline)
        self.assertEqual(report_to_csv(report.encode("utf-16"), "KRW"), baseline)

    def test_limits_and_explicit_currency(self):
        normal = detailed_report(trade()).encode()
        with self.assertRaises(ValueError):
            report_to_csv(b" " * (MAX_BYTES + 1), "USD")
        with self.assertRaises(ValueError):
            report_to_csv(normal, "")


class Mt4StandaloneAppTests(unittest.TestCase):
    def test_review_revision_rejects_aba_after_restore_to_same_content_or_empty(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from app import ledger

        content = ("ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n"
                   "12,NAS100,BUY,2026-12-01 08:00:00,2026-12-01 09:00:00,1,0,0,USD\n").encode()
        for note in ("", "기존 복기"):
            with self.subTest(note=note), TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
            }):
                ledger.import_trades(content, "+00:00")
                if note:
                    ledger.save_review("12", note, [])
                old_revision = ledger.review_revision(ledger.get_trade("12"))
                ledger.save_review("12", "중간에 저장한 복기", [])
                intermediate = ledger.review_revision(ledger.get_trade("12"))
                ledger.save_review("12", note, [], revision=intermediate)
                newest = ledger.review_revision(ledger.get_trade("12"))
                self.assertRegex(newest, r"^[0-9a-f]{32}$")
                self.assertNotEqual(newest, old_revision)
                self.assertNotEqual(newest, intermediate)
                baseline = ledger._path().read_bytes()
                with self.assertRaises(ledger.ReviewConflict):
                    ledger.save_review("12", "오래된 화면의 덮어쓰기", [], revision=old_revision)
                self.assertEqual(ledger._path().read_bytes(), baseline)
                with patch.object(ledger, "_write", side_effect=AssertionError("same content must not write")):
                    ledger.save_review("12", note, [], revision=intermediate)
                ledger.import_trades(content, "+00:00")
                self.assertEqual(ledger.review_revision(ledger.get_trade("12")), newest)
                if not note:
                    self.assertNotIn("review", ledger.get_trade("12"))

    def test_review_compare_and_swap_preserves_stale_input_and_lost_response_retry(self):
        import os
        import re
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from app import ledger
        from app.main import app

        origin = "https://trades.example.invalid"
        headers = {"Origin": origin}
        content = ("ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n"
                   "12,NAS100,BUY,2026-12-01 08:00:00,2026-12-01 09:00:00,1,0,0,USD\n")
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
            "TRADE_RESULTS_PASSWORD": "review-fixture", "TRADE_RESULTS_ACCOUNT": "123456",
            "TRADE_RESULTS_ORIGIN": origin,
        }), TestClient(app, base_url=origin) as client:
            ledger.import_trades(content.encode(), "+00:00")
            client.post("/auth/login", headers=headers, data={"password": "review-fixture"})
            editor = "/trades/12/review"
            revision = re.search(r'name="revision" value="([0-9a-f]{64})"', client.get(editor).text)[1]
            first = {"note": "먼저 저장한 복기", "revision": revision}
            self.assertEqual(client.post(editor, headers=headers, data=first, follow_redirects=False).status_code, 303)
            path = ledger._path()
            baseline = path.read_bytes()
            with patch.object(ledger, "_write", side_effect=AssertionError("retry must not write")):
                self.assertEqual(client.post(editor, headers=headers, data=first, follow_redirects=False).status_code, 303)
            stale = {"note": "내가 작성한 <초안>", "tag": "early-exit", "revision": revision}
            conflict = client.post(editor, headers=headers, data=stale)
            self.assertEqual(conflict.status_code, 409)
            self.assertIn("먼저 저장한 복기", conflict.text)
            self.assertIn("내가 작성한 &lt;초안&gt;", conflict.text)
            self.assertIn(f'name="revision" value="{revision}"', conflict.text)
            self.assertIn('id="review-use-current"', conflict.text)
            self.assertEqual(path.read_bytes(), baseline)
            missing = client.post(editor, headers=headers, data={"note": "오래된 화면"})
            self.assertEqual(missing.status_code, 409)
            self.assertEqual(path.read_bytes(), baseline)
            stale["revision"] = ledger.review_revision(ledger.get_trade("12"))
            self.assertEqual(client.post(editor, headers=headers, data=stale).status_code, 200)
            self.assertEqual(ledger.get_trade("12")["review"], {"note": "내가 작성한 <초안>", "tags": ["early-exit"]})

    def test_review_login_returns_to_exact_editor_and_validated_filters(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from app.main import app

        origin = "https://trades.example.invalid"
        target = "/auth/login?month=2026-12-01&review_ticket=12"
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
            "TRADE_RESULTS_PASSWORD": "review-fixture", "TRADE_RESULTS_ACCOUNT": "123456",
            "TRADE_RESULTS_ORIGIN": origin,
        }), TestClient(app, base_url=origin) as client:
            login = client.get(target)
            self.assertIn("review_ticket=12", login.text)
            response = client.post(target, headers={"Origin": origin}, data={"password": "review-fixture"}, follow_redirects=False)
            self.assertEqual(response.headers["location"], "/trades/12/review?month=2026-12-01")
            response = client.get("/auth/login", params={"review_ticket": "12", "symbol": "A/B+#"}, follow_redirects=False)
            self.assertEqual(response.headers["location"], "/trades/12/review?symbol=A%2FB%2B%23")
            self.assertEqual(client.get("/auth/login?review_ticket=https://outside.invalid").status_code, 422)

    def test_ready_is_read_only_and_rejects_corrupt_or_locked_sources(self):
        import fcntl
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from app import ledger
        from app.main import app

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
        }), TestClient(app) as client:
            root = Path(tmp)
            self.assertEqual(client.get("/ready").json(), {"service": "trade-results", "status": "ready"})
            self.assertEqual(list(root.iterdir()), [])
            ledger.import_trades(("ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n"
                                  "12,NAS100,BUY,2026-12-01 08:00:00,2026-12-01 09:00:00,1,0,0,USD\n").encode(), "+00:00")
            baseline = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}
            self.assertEqual(client.get("/ready").status_code, 200)
            self.assertEqual({p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}, baseline)
            with ledger._path().with_suffix(".lock").open("r") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(client.get("/ready").status_code, 503)
            for suffix, value in ((".history.json", "{}"), (".collection.json", "{}"), (".json", "[]")):
                path = ledger._path().with_suffix(suffix)
                original = path.read_bytes() if path.exists() else None
                path.write_text(value)
                response = client.get("/ready")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"service": "trade-results", "status": "not_ready"})
                self.assertNotIn("NAS100", response.text)
                if original is None:
                    path.unlink()
                else:
                    path.write_bytes(original)
            ledger._path().with_suffix(".lock").unlink()
            restored = {p.name: p.read_bytes() for p in root.iterdir()}
            self.assertEqual(client.get("/ready").status_code, 200)
            self.assertEqual({p.name: p.read_bytes() for p in root.iterdir()}, restored)
            real_history = ledger._history

            def writer_appears(path):
                path.with_suffix(".lock").touch()
                return real_history(path)

            with patch.object(ledger, "_history", side_effect=writer_appears):
                self.assertEqual(client.get("/ready").status_code, 503)

    def test_first_history_read_locks_out_a_writer_even_without_a_lock_file(self):
        import fcntl
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from app import ledger

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "fresh" / "closed-trades.json"
            lock_path = path.with_suffix(".lock")
            self.assertFalse(lock_path.exists())
            with ledger._reader_lock(path), lock_path.open("rb") as competing:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with lock_path.open("rb") as competing:
                fcntl.flock(competing, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_history_reset_and_restore_preserve_reviews_and_future_imports(self):
        import os
        import re
        from datetime import date, datetime, timezone
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from fastapi.testclient import TestClient
        from app import ledger
        from app.main import app

        month = date(2026, 12, 1)
        origin = "https://trades.example.invalid"
        headers = {"Origin": origin}
        old = "21,NAS100,BUY,2026-12-05 01:00:00,2026-12-05 02:00:00,1,0,0,USD\n"
        late = "22,NAS100,BUY,2026-12-05 01:00:00,2026-12-05 01:30:00,2,0,0,USD\n"
        new = "23,NAS100,BUY,2026-12-05 01:00:00,2026-12-05 02:00:01,3,0,0,USD\n"

        def upload(*rows):
            return ledger.import_trades((",".join(ledger.FIELDS) + "\n" + "".join(rows)).encode(),
                                        "+00:00", from_day=month)

        def revision(page):
            return re.search(r'name="revision" value="([^"]+)"', page.text)[1]

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
            "TRADE_RESULTS_PASSWORD": "history-fixture", "TRADE_RESULTS_ACCOUNT": "123456",
            "TRADE_RESULTS_ORIGIN": origin,
        }), TestClient(app, base_url=origin) as client:
            reset = {"confirm": "reset", "revision": "initial"}
            self.assertEqual(client.get("/history").status_code, 401)
            self.assertEqual(client.post("/history/reset", headers=headers, data=reset).status_code, 401)
            client.post("/auth/login", headers=headers, data={"password": "history-fixture"})
            self.assertEqual(revision(client.get("/history")), "initial")
            self.assertEqual(client.post("/history/reset", data=reset).status_code, 403)
            self.assertEqual(client.post("/history/reset", headers=headers, data={"revision": "initial"}).status_code, 400)
            self.assertEqual(client.post("/history/reset", headers=headers, json=reset).status_code, 415)
            self.assertEqual(client.post("/history/reset", headers=headers, data={"confirm": "x" * 300}).status_code, 413)
            upload(old)
            ledger.save_review("21", "보존할 복기", ["as-planned"])
            ledger_before = ledger._path().read_bytes()
            collection_path = ledger._path().with_suffix(".collection.json")
            collection_before = collection_path.read_bytes()
            with patch.object(ledger, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 12, 5, 2, tzinfo=timezone.utc)
                page = client.post("/history/reset", headers=headers, data=reset)
            self.assertIn("거래 기록을 초기화했습니다.", page.text)
            self.assertEqual(ledger._path().read_bytes(), ledger_before)
            self.assertEqual(collection_path.read_bytes(), collection_before)
            self.assertEqual(ledger.report(None, month)["monthly_count"], 0)
            self.assertEqual(client.get("/trades/21/review").status_code, 404)
            self.assertEqual(client.post("/trades/21/review", headers=headers, data={"note": "stale"}).status_code, 404)
            self.assertEqual(client.post("/history/reset", headers=headers, data=reset).status_code, 409)

            upload(old, late, new)
            ledger.save_review("23", "새 거래 복기", [])
            report = ledger.report(None, month)
            self.assertEqual((report["monthly_count"], report["monthly_net"]), (1, 3))
            self.assertEqual([row["ticket"] for row in report["details"]], ["23"])
            exported = client.get("/reports/monthly.csv?month=2026-12-01").content.decode("utf-8-sig")
            self.assertNotIn("\n21,", exported)
            self.assertNotIn("\n22,", exported)
            self.assertIn("\n23,", exported)
            review_export_url = "/reports/monthly.csv?month=2026-12-01&include_review=true"
            review_export = client.get(review_export_url).content.decode("utf-8-sig")
            self.assertNotIn("보존할 복기", review_export)
            self.assertIn("새 거래 복기", review_export)
            restore = {"confirm": "restore", "revision": revision(client.get("/history"))}
            self.assertIn("전체 거래 기록을 복구했습니다.",
                          client.post("/history/restore", headers=headers, data=restore).text)
            self.assertEqual(client.post("/history/restore", headers=headers, data=restore).status_code, 409)
            self.assertEqual(ledger.report(None, month)["monthly_count"], 3)
            self.assertIn("보존할 복기", client.get("/trades/21/review").text)
            self.assertIn("새 거래 복기", client.get("/trades/23/review").text)
            self.assertIn("보존할 복기", client.get(review_export_url).content.decode("utf-8-sig"))

    def test_corrupt_history_state_is_not_treated_as_all_records_visible(self):
        import os
        from datetime import date
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from app import ledger

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
        }):
            ledger._path().with_suffix(".history.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                ledger.report(None)
            with self.assertRaises(ValueError):
                ledger.monthly_csv(date(2026, 12, 1))

    def test_private_review_persists_across_imports_and_combines_with_journal_filters(self):
        import os
        import tempfile
        from datetime import date
        from pathlib import Path
        from unittest.mock import patch

        from fastapi.testclient import TestClient
        from app import ledger
        from app.main import app

        content = (
            "ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n"
            "11,EURUSD,BUY,2026-11-30 08:00:00,2026-11-30 09:00:00,1,0,0,USD\n"
            "12,EURUSD,BUY,2026-11-30 16:00:00,2026-11-30 17:00:00,2,0,0,USD\n"
            "13,EURUSD,SELL,2026-12-02 08:00:00,2026-12-02 09:00:00,-3,0,0,USD\n"
        )
        origin = "https://trades.example.invalid"
        headers = {"Origin": origin}
        filters = "month=2026-12-01&symbol=EURUSD&side=BUY&tag=chased-entry"
        editor = "/trades/12/review?" + filters
        note = "  추격 진입 복기\r\n<스크립트>  "
        edit = {"note": note, "tag": ["as-planned", "chased-entry"]}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
            "TRADE_RESULTS_PASSWORD": "review-fixture", "TRADE_RESULTS_ACCOUNT": "123456",
            "TRADE_RESULTS_ORIGIN": origin,
        }), TestClient(app, base_url=origin) as client:
            month = date(2026, 12, 1)
            self.assertEqual(client.get(editor).status_code, 401)
            self.assertEqual(client.post(editor, headers=headers, data=edit).status_code, 401)
            login = client.get("/?" + filters)
            self.assertEqual(login.url.query.decode(), filters)
            client.post(str(login.url), headers=headers, data={"password": "review-fixture"})
            self.assertEqual(client.post(editor, headers=headers, data=edit).status_code, 404)
            ledger.import_trades(content.encode(), "+02:00", from_day=date(2026, 11, 1))
            self.assertEqual(client.get(editor).status_code, 200)
            edit["revision"] = ledger.review_revision(ledger.get_trade("12"))
            for denied in ({}, {"Origin": "null"}, {"Origin": "https://outside.example.invalid"}):
                self.assertEqual(client.post(editor, headers=denied, data=edit).status_code, 403)
            self.assertEqual(client.post(editor, headers=headers, json=edit).status_code, 415)
            self.assertEqual(client.post(editor, headers=headers, data={"note": "a" * 9000}).status_code, 413)
            for invalid in (
                {"note": "x" * 501}, {"note": "bad\x00"},
                {"note": "", "tag": ["invented"]}, {"note": "", "tag": ["as-planned", "as-planned"]},
                {"note": "", "tag": ["as-planned", "chased-entry", "early-exit"]},
            ):
                self.assertEqual(client.post(editor, headers=headers, data=invalid).status_code, 400)
            self.assertNotIn("review", ledger.get_trade("12"))
            path = ledger._path()
            collection = path.with_suffix(".collection.json").read_bytes()
            with patch.object(ledger, "MAX_REVIEW_BYTES", 1):
                self.assertEqual(client.post(editor, headers=headers, data=edit).status_code, 400)
            self.assertNotIn("review", ledger.get_trade("12"))

            updated = client.post(editor, headers=headers, data=edit)
            self.assertEqual(updated.url.query.decode(), filters + "&saved=true")
            self.assertIn("복기를 저장했습니다.", updated.text)
            self.assertIn("추격 진입 복기\n&lt;스크립트&gt;", updated.text)
            self.assertNotIn("<스크립트>", updated.text)
            self.assertEqual(updated.headers["cache-control"], "no-store")
            self.assertEqual(path.with_suffix(".collection.json").read_bytes(), collection)
            ledger.save_review("11", "", ["chased-entry"])
            ledger.save_review("13", "", ["chased-entry"])
            ledger.import_trades(content.replace(",2,0,0,USD", ",4,0,0,USD").encode(), "+02:00",
                                 from_day=date(2026, 11, 1))
            stored = ledger.get_trade("12")
            self.assertEqual(stored["review"], {"note": "추격 진입 복기\n<스크립트>",
                                                "tags": ["as-planned", "chased-entry"]})
            self.assertEqual(stored["profit"], "4")
            self.assertEqual(ledger.report(None, month, tag="chased-entry")["detail_count"], 2)
            filtered = ledger.report(None, month, symbol="EURUSD", side="BUY", tag="chased-entry")
            self.assertEqual([row["ticket"] for row in filtered["details"]], ["12"])
            self.assertEqual(filtered["monthly_count"], 2)
            self.assertEqual(filtered["monthly_net"], 1)
            self.assertEqual(ledger.report(date(2026, 12, 2), month, side="BUY", tag="chased-entry")["detail_count"], 0)
            journal = client.get("/?" + filters)
            self.assertIn("티켓 12 복기 편집", journal.text)
            self.assertNotIn("티켓 13 복기 편집", journal.text)
            self.assertNotIn("추격 진입 복기", journal.text)
            csv_response = client.get("/reports/monthly.csv?month=2026-12-01")
            self.assertNotIn("복기", csv_response.content.decode("utf-8-sig"))
            self.assertEqual(client.post(editor, headers=headers, data={
                "note": "", "revision": ledger.review_revision(ledger.get_trade("12")),
            }).status_code, 200)
            self.assertNotIn("review", ledger.get_trade("12"))
            self.assertIn("조회 조건에 맞는 청산 거래가 없습니다.", client.get("/?" + filters).text)

    def test_private_html_import_and_korea_close_date(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from app.main import app

        report = detailed_report(trade(time="2026.12.01 09:00")).replace(
            "2026.12.01 08:20:50", "2026.12.01 17:05:00",
        ).encode()
        with tempfile.TemporaryDirectory() as temp:
            env = {"TRADE_RESULTS_PASSWORD": "fixture-42@",
                   "TRADE_RESULTS_ORIGIN": "https://trades.example.invalid",
                   "TRADE_RESULTS_ACCOUNT": "123456",
                   "TRADE_RESULTS_LEDGER_PATH": str(Path(temp) / "ledger.json")}
            with patch.dict(os.environ, env), TestClient(app, base_url=env["TRADE_RESULTS_ORIGIN"]) as client:
                uri = "/reports?currency=USD&offset=%2B02:00"
                initial = client.get("/?day=2026-12-02")
                self.assertIn('name="password"', initial.text)
                self.assertNotIn('name="username"', initial.text)
                self.assertNotIn("www-authenticate", initial.headers)
                self.assertEqual(initial.headers["referrer-policy"], "same-origin")
                self.assertEqual(client.post(uri, content=report).status_code, 401)
                origin = {"Origin": env["TRADE_RESULTS_ORIGIN"]}
                for blocked_origin in ("null", "https://other.example.invalid"):
                    self.assertEqual(client.post("/auth/login", headers={"Origin": blocked_origin},
                                                data={"password": env["TRADE_RESULTS_PASSWORD"]}).status_code, 403)
                self.assertEqual(client.post("/auth/login", data={"password": env["TRADE_RESULTS_PASSWORD"]}).status_code, 403)
                denied = client.post("/auth/login", headers=origin, data={"password": "wrong"})
                self.assertEqual(denied.status_code, 403)
                logged_in = client.post("/auth/login?day=2026-12-02", headers=origin,
                                        data={"password": env["TRADE_RESULTS_PASSWORD"]}, follow_redirects=False)
                self.assertEqual(logged_in.headers["location"], "/?day=2026-12-02")
                for attribute in ("HttpOnly", "Secure", "SameSite=lax"):
                    self.assertIn(attribute, logged_in.headers["set-cookie"])
                self.assertEqual(client.post(uri, content=report).status_code, 403)
                wrong_account = report.replace(b"Account: 123456", b"Account: 654321")
                self.assertEqual(client.post(uri, content=wrong_account,
                    headers={"Origin": env["TRADE_RESULTS_ORIGIN"]}).status_code, 400)
                for _ in range(2):
                    result = client.post(uri, content=report,
                                         headers={"Origin": env["TRADE_RESULTS_ORIGIN"]})
                    self.assertEqual(result.json(), {"imported": 1, "total": 1})
                rendered = client.get("/?day=2026-12-02")
                self.assertEqual(rendered.headers["cache-control"], "no-store")
                self.assertIn("00:05:00", rendered.text)
                self.assertIn("순손익 3.26 USD", rendered.text)
                self.assertEqual(client.post("/auth/logout").status_code, 403)
                self.assertIn('name="password"', client.post("/auth/logout", headers=origin).text)
                self.assertEqual(client.post(uri, headers=origin, content=report).status_code, 401)

    def test_password_rotation_permanently_revokes_existing_sessions(self):
        from app import auth
        token, status = auth.login("local-session", "가나다", "가나다")
        self.assertEqual(status, 303)
        self.addCleanup(auth.logout, token)
        self.assertTrue(auth.valid(token, "가나다"))
        self.assertFalse(auth.valid(token, "변경"))
        self.assertNotIn(token, auth._sessions)
        self.assertFalse(auth.valid(token, "가나다"))

    def test_failed_login_is_limited_per_client(self):
        from uuid import uuid4
        from app import auth

        blocked, other = uuid4().hex, uuid4().hex
        for _ in range(auth.MAX_FAILURES):
            self.assertEqual(auth.login(blocked, "wrong", "configured")[1], 403)
        self.assertEqual(auth.login(blocked, "wrong", "configured")[1], 429)
        session, status = auth.login(other, "configured", "configured")
        self.assertEqual(status, 303)
        self.assertTrue(auth.valid(session, "configured"))
        self.assertFalse(auth.valid(session, "changed"))
        auth.logout(session)
        self.assertFalse(auth.valid(session, "configured"))

    def test_read_only_collector_import_enforces_account_broker_offset_and_korea_cutoff(self):
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from fastapi.testclient import TestClient
        from app.main import app

        content = (
            "ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n"
            "71,EURUSD,BUY,2026-11-30 14:00:00,2026-11-30 16:59:59,1,0,0,USD\n"
            "72,GBPUSD,SELL,2026-11-30 14:00:00,2026-11-30 17:00:00,100,-3,-2,USD\n"
        )
        with tempfile.TemporaryDirectory() as temp:
            env = {"TRADE_RESULTS_PASSWORD": "synthetic-password-only",
                   "TRADE_RESULTS_ORIGIN": "https://trades.example.invalid",
                   "TRADE_RESULTS_ACCOUNT": "123456", "MT4_IMPORT_TOKEN": "a" * 48,
                   "MT4_SERVER_OFFSET": "+02:00",
                   "TRADE_RESULTS_LEDGER_PATH": str(Path(temp) / "ledger.json")}
            with patch.dict(os.environ, env), TestClient(app, base_url=env["TRADE_RESULTS_ORIGIN"]) as client:
                headers = {
                    "Authorization": "Bearer " + env["MT4_IMPORT_TOKEN"],
                    "X-MT4-Account": env["TRADE_RESULTS_ACCOUNT"], "X-MT4-Server-Offset": "+02:00",
                    "Content-Type": "text/csv",
                }
                path = "/trades/import"
                self.assertEqual(client.post(path, content=content).status_code, 404)
                self.assertEqual(client.post(path, headers={**headers, "Origin": env["TRADE_RESULTS_ORIGIN"]},
                                             content=content).status_code, 404)
                self.assertEqual(client.post(path, headers={**headers, "X-MT4-Account": "654321"},
                                             content=content).status_code, 403)
                self.assertEqual(client.post(path, headers={**headers, "X-MT4-Server-Offset": "+03:00"},
                                             content=content).status_code, 400)
                from app import ledger
                from datetime import datetime, timedelta, timezone

                ledger_path = Path(env["TRADE_RESULTS_LEDGER_PATH"])
                self.assertIsNone(ledger.report(None)["collection"])
                first = client.post(path, headers=headers, content=content)
                self.assertEqual(first.json(), {"imported": 1, "total": 1, "skipped_before_cutoff": 1})
                self.assertEqual(ledger.report(None)["collection"]["new_count"], 1)
                previous = ledger_path.with_suffix(".collection.json").read_bytes()
                write = ledger._write
                def reject_status_write(path, data):
                    if path.name == "ledger.collection.json":
                        raise OSError("fixture storage failure")
                    write(path, data)

                new_content = content + "75,GBPUSD,SELL,2027-01-01 08:00:00,2027-01-01 09:00:00,5,0,0,USD\n"
                with patch.object(ledger, "_write", side_effect=reject_status_write), self.assertLogs(ledger.LOGGER):
                    result = client.post(path, headers=headers, content=new_content)
                self.assertEqual(result.json(), {"imported": 2, "total": 2, "skipped_before_cutoff": 1})
                self.assertIn('"75"', ledger_path.read_text())
                self.assertEqual(ledger_path.with_suffix(".collection.json").read_bytes(), previous)

                self.assertEqual(client.post(path, headers=headers, content=b"bad csv").status_code, 400)
                self.assertEqual(ledger_path.with_suffix(".collection.json").read_bytes(), previous)
                self.assertTrue(ledger._collection_status(ledger_path, datetime.now(timezone.utc)
                                                          + timedelta(minutes=7))["delayed"])
                for _ in range(2):
                    result = client.post(path, headers=headers, content=new_content)
                    self.assertEqual(result.json(), {"imported": 2, "total": 2, "skipped_before_cutoff": 1})
                client.post("/auth/login", headers={"Origin": env["TRADE_RESULTS_ORIGIN"]},
                            data={"password": env["TRADE_RESULTS_PASSWORD"]})
                self.assertEqual(ledger.report(None)["collection"]["new_count"], 0)
                stale_source = int((datetime.now(timezone.utc) - timedelta(minutes=8)).timestamp())
                sourced = client.post(path, headers={**headers, "X-MT4-Source-Updated-At": str(stale_source)},
                                      content=new_content)
                self.assertEqual(sourced.status_code, 200)
                state = ledger.report(None)["collection"]
                self.assertEqual(state["source_updated_at"].timestamp(), stale_source)
                self.assertTrue(state["source_delayed"])
                self.assertFalse(state["delayed"])
                future = str(int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()))
                self.assertEqual(client.post(path, headers={**headers, "X-MT4-Source-Updated-At": future},
                                             content=new_content).status_code, 400)
                self.assertEqual(ledger.report(None)["collection"], state)
                rendered = client.get("/?day=2026-12-01")
                self.assertIn("MT4 원본 갱신", rendered.text)
                self.assertIn("원본 갱신 지연", rendered.text)
                self.assertIn("서버 반영", rendered.text)
                self.assertIn("새 청산 없음", rendered.text)
                self.assertIn("월 누적 순손익", rendered.text)
                self.assertIn("100.0%", rendered.text)
                historical = client.get("/?month=2026-11-01")
                self.assertIn("이 달에 청산한 거래 내역이 없습니다.", historical.text)
                self.assertIn("순손익 95 USD", rendered.text)
                self.assertIn("00:00:00", rendered.text)
                self.assertNotIn("EURUSD", rendered.text)

    def test_month_totals_use_korean_close_day_and_net_wins(self):
        from datetime import date
        import os
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        from app import ledger

        content = (
            "ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n"
            "71,EURUSD,BUY,2026-11-30 14:00:00,2026-11-30 16:59:59,5,0,0,USD\n"
            "72,GBPUSD,SELL,2026-11-30 14:00:00,2026-11-30 17:00:00,10,-3,-2,USD\n"
            "73,GBPUSD,SELL,2026-12-02 14:00:00,2026-12-02 15:00:00,1,-2,0,USD\n"
            "74,GBPUSD,BUY,2026-12-02 14:00:00,2026-12-02 15:00:01,1,-1,0,USD\n"
        )
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
        }):
            ledger.import_trades(content.encode(), "+02:00")
            december = ledger.report(None, date(2026, 12, 1))
            self.assertEqual(december["monthly_count"], 3)
            self.assertEqual(december["monthly_net"], 4)
            self.assertEqual(str(december["win_rate"]), "33.3")
            self.assertEqual(december["calendar"][0]["cumulative"], 5)
            self.assertEqual(december["calendar"][1]["cumulative"], 4)
            analytics = december["analytics"]
            self.assertEqual(str(analytics["profit_factor"]), "5.00")
            self.assertEqual(analytics["average_net"], "1.33333333")
            self.assertEqual(dict(analytics["weekdays"])["화요일"]["net"], 5)
            self.assertEqual(dict(analytics["hours"])["00:00–00:59"]["count"], 1)
            self.assertIsNone(december["collection"])
            self.assertEqual(ledger.report(None, date(2026, 11, 1))["monthly_net"], 5)

    def test_performance_metrics_empty_flat_and_loss_only(self):
        from app import ledger
        from datetime import datetime
        from decimal import Decimal

        for amounts, expected_average, expected_factor in (
            ([], None, None),
            (["0"], "0", None),
            (["-3", "-1"], "-2", Decimal("0.00")),
            (["2", "4"], "3", None),
        ):
            with self.subTest(amounts=amounts):
                items = [dict(ticket=str(index), symbol="TEST", side="BUY", net=Decimal(amount),
                              closed_kst=datetime(2026, 12, 1, 9, tzinfo=ledger.KST))
                         for index, amount in enumerate(amounts, 1)]
                analytics = ledger._analytics(items)
                self.assertEqual(analytics["average_net"], expected_average)
                self.assertEqual(analytics["profit_factor"], expected_factor)
                self.assertEqual(sum(item["count"] for _, item in analytics["hours"]), len(items))

    def test_month_filters_risk_and_authenticated_csv(self):
        import os
        from pathlib import Path
        import tempfile
        from unittest.mock import patch

        from app import ledger
        from app.main import app
        from datetime import date
        from fastapi.testclient import TestClient

        content = (
            "ticket,symbol,side,opened_at,closed_at,profit,commission,swap,currency\n"
            "10,EURUSD,BUY,2026-11-30 16:00:00,2026-11-30 17:00:00,7,0,0,USD\n"
            "13,GBPUSD,BUY,2026-12-01 08:00:00,2026-12-01 09:00:00,-2,0,0,USD\n"
            "11,+TEST,SELL,2026-12-01 08:00:00,2026-12-01 09:00:00,-3,-1,0,USD\n"
            "14,GBPUSD,BUY,2026-12-01 08:00:00,2026-12-01 10:00:00,0,0,0,USD\n"
            "15,EURUSD,BUY,2026-12-02 08:00:00,2026-12-02 11:00:00,-1,0,0,USD\n"
            "16,GBPUSD,BUY,2026-11-30 14:00:00,2026-11-30 16:59:59,99,0,0,USD\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            origin = "https://trades.example.invalid"
            env = {"TRADE_RESULTS_LEDGER_PATH": str(Path(tmp) / "ledger.json"),
                   "TRADE_RESULTS_PASSWORD": "fixture-42@", "TRADE_RESULTS_ACCOUNT": "123456",
                   "TRADE_RESULTS_ORIGIN": origin}
            with patch.dict(os.environ, env), TestClient(app, base_url=origin) as client:
                ledger.import_trades(content.encode(), "+02:00")
                month = date(2026, 12, 1)
                report = ledger.report(None, month, side="BUY")
                self.assertEqual(report["analytics"]["drawdown"], 7)
                self.assertEqual(report["analytics"]["longest_loss"], 2)
                self.assertEqual(str(report["analytics"]["payoff_ratio"]), "3.00")
                self.assertEqual(report["analytics"]["average_profit"], "7")
                self.assertEqual(report["analytics"]["average_loss"], "-2.33333333")
                self.assertEqual(str(report["analytics"]["profit_factor"]), "1.00")
                self.assertEqual(report["analytics"]["average_net"], "0")
                months = dict(report["comparison"])
                self.assertEqual(months[date(2026, 11, 1)]["net"], 99)
                self.assertEqual(months[month]["drawdown"], 7)
                self.assertIsNone(ledger.report(None, date(2026, 11, 1))["analytics"]["payoff_ratio"])
                self.assertEqual(report["monthly_count"], 5)
                self.assertEqual(report["selected_summary"]["count"], 4)
                self.assertEqual(report["selected_summary"]["net"], 4)
                self.assertEqual(dict(report["analytics"]["symbols"])["EURUSD"]["win_rate"], 50)
                csv_url = "/reports/monthly.csv?month=2026-12-01"
                review_url = csv_url + "&include_review=true"
                self.assertEqual(client.get(csv_url).status_code, 401)
                self.assertEqual(client.get(review_url).status_code, 401)
                page = client.get("/?month=2026-12-01&symbol=%2BTEST")
                self.assertEqual(page.url.query, b"month=2026-12-01&symbol=%2BTEST")
                client.post(str(page.url), headers={"Origin": origin}, data={"password": env["TRADE_RESULTS_PASSWORD"]})
                page = client.get("/?month=2026-12-01&symbol=%2BTEST")
                self.assertIn("종목별 성과", page.text)
                self.assertIn("요일별 성과", page.text)
                self.assertIn("시간대별 성과", page.text)
                self.assertIn("Profit Factor", page.text)
                self.assertIn("거래당 평균 순손익", page.text)
                self.assertIn("필터 해제", page.text)
                self.assertIn("1건 · 순손익 -4 USD", page.text)
                self.assertIn('href="' + csv_url + '&amp;include_review=true">복기 포함 CSV 다운로드', page.text)
                note = ' \t=1+1\n복기 "메모", 다음 줄'
                ledger.save_review("11", note, ["as-planned", "early-exit"])
                export = client.get(csv_url)
                self.assertIn('filename="trade-results-2026-12.csv"', export.headers["content-disposition"])
                self.assertEqual(export.headers["cache-control"], "no-store")
                rows = list(csv.DictReader(io.StringIO(export.content.decode("utf-8-sig"))))
                self.assertEqual([row["티켓"] for row in rows], ["10", "11", "13", "14", "15"])
                self.assertEqual(rows[1]["종목"], "'+TEST")
                self.assertEqual(rows[1]["순손익"], "-4")
                self.assertEqual(rows[0]["청산 시각 (KST)"], "2026-12-01 00:00:00+09:00")
                self.assertNotIn("복기 메모", rows[1])
                review_export = client.get(review_url)
                self.assertEqual(review_export.status_code, 200)
                self.assertIn('filename="trade-results-2026-12-with-review.csv"', review_export.headers["content-disposition"])
                self.assertEqual(review_export.headers["cache-control"], "no-store")
                self.assertTrue(review_export.content.startswith(b"\xef\xbb\xbf"))
                extended_rows = list(csv.DictReader(io.StringIO(review_export.content.decode("utf-8-sig"))))
                self.assertEqual([{key: row[key] for key in rows[0]} for row in extended_rows], rows)
                self.assertEqual((extended_rows[0]["복기 메모"], extended_rows[0]["복기 태그"]), ("", ""))
                self.assertEqual(extended_rows[1]["복기 메모"], "'" + note.strip())
                self.assertEqual(extended_rows[1]["복기 태그"], "계획대로 · 조기 청산")

    def test_uploader_sends_mtime_from_the_read_snapshot(self):
        import os
        from pathlib import Path
        import runpy
        import tempfile
        from unittest.mock import MagicMock, patch

        uploader = runpy.run_path(str(Path(__file__).resolve().parents[1]
                                      / "trade-results/tools/mt4/upload_closed_trades.py"))
        body = (",".join(uploader["FIELDS"]) + "\n").encode()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.csv"
            path.write_bytes(body)
            stamp = 1_800_000_001
            os.utime(path, (stamp, stamp))
            payload, count, updated_at = uploader["snapshot_with_metadata"](path)
            self.assertEqual((payload, count, updated_at), (body, 0, stamp))
            self.assertEqual(uploader["csv_snapshot"](path), (body, 0))
        fake_opener = MagicMock()
        response = fake_opener.open.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'{"imported":0,"total":0,"skipped_before_cutoff":0}'
        with patch.dict(uploader["upload"].__globals__, {"build_opener": lambda *_: fake_opener}):
            self.assertEqual(uploader["upload"]("https://example.invalid/trades/import", payload,
                                               "+02:00", "a" * 48, "123", count,
                                               source_updated_at=updated_at), (0, 0, 0))
        request = fake_opener.open.call_args.args[0]
        self.assertEqual(request.get_header("X-mt4-source-updated-at"), str(stamp))

    def test_mt4_uploader_converts_both_trade_timestamps_across_dst(self):
        import runpy
        from pathlib import Path

        uploader = runpy.run_path(str(Path(__file__).resolve().parents[1]
                                      / "trade-results/tools/mt4/upload_closed_trades.py"))
        zone = uploader["broker_timezone"]("America/New_York")
        for line_ending in ("\r\n", "\n"):
            with self.subTest(line_ending=line_ending):
                header = ",".join(uploader["FIELDS"])
                snapshot = (header + line_ending
                            + "42,NAS100,BUY,2026-03-08 01:59:00,2026-03-08 03:01:00,8.5,-1,0,USD" + line_ending)
                normalized = (header + line_ending
                              + "42,NAS100,BUY,2026-03-08 06:59:00,2026-03-08 07:01:00,8.5,-1,0,USD" + line_ending)
                self.assertEqual(uploader["utc_snapshot"](snapshot.encode(), zone), normalized.encode())

    def test_mt4_uploader_rejects_ambiguous_and_nonexistent_times(self):
        import runpy
        from pathlib import Path

        uploader = runpy.run_path(str(Path(__file__).resolve().parents[1]
                                      / "trade-results/tools/mt4/upload_closed_trades.py"))
        zone = uploader["broker_timezone"]("America/New_York")
        for stamp in ("2026-11-01 01:30:00", "2026-03-08 02:30:00"):
            with self.subTest(stamp=stamp), self.assertRaises(uploader["RetryableUploadError"]):
                uploader["broker_time_to_utc"](stamp, zone)


class CollectorStartupTests(unittest.TestCase):
    def setUp(self):
        import importlib.util
        import os
        from pathlib import Path
        import sys
        from unittest.mock import patch

        tools = Path(__file__).resolve().parents[1] / "trade-results/tools/mt4"
        spec = importlib.util.spec_from_file_location("collector", tools / "launch.py")
        self.collector = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", [str(tools), *sys.path]), patch.dict(sys.modules):
            spec.loader.exec_module(self.collector)
        self.enterContext(patch.dict(os.environ, {
            "MT4_SERVER_OFFSET": "+00:00", "MT4_IMPORT_TOKEN": "x" * 32, "TRADE_RESULTS_ACCOUNT": "1",
        }, clear=True))
        self.snapshot = self.enterContext(patch.object(
            self.collector, "snapshot_with_metadata", return_value=(b"rows", 2, 42)))
        self.upload = self.enterContext(patch.object(self.collector, "upload", return_value=(2, 2, 0)))
        self.factory = self.enterContext(patch("urllib.request.build_opener"))
        self.probe = self.factory.return_value.open
        self.now = 0

    def _clock(self):
        from unittest.mock import patch
        clock = self.enterContext(patch.object(self.collector, "time"))
        clock.monotonic.side_effect = lambda: self.now
        clock.sleep.side_effect = lambda seconds: setattr(self, "now", self.now + seconds)

    @staticmethod
    def _response(body=b'{"service":"trade-results","status":"ready"}'):
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = body
        return response

    def test_boot_waits_for_service_before_reading_csv_and_uploads_once(self):
        from urllib.error import HTTPError
        from unittest.mock import patch

        self._clock()
        self.probe.side_effect = [
            ConnectionRefusedError(), HTTPError("internal", 503, "", {}, None),
            *[TimeoutError() for _ in range(6)], self._response(),
        ]
        self.snapshot.side_effect = lambda path: (b"rows", 2, self.now)
        with patch("builtins.print"):
            self.collector.main()
        self.assertEqual(self.now, 16)
        self.snapshot.assert_called_once()
        self.upload.assert_called_once_with(
            "http://trade-results.personal-server.svc.cluster.local:8004/trades/import",
            b"rows", "+00:00", "x" * 32, "1", 2, source_updated_at=16)
        proxy, redirect = self.factory.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsInstance(redirect, self.collector.NoRedirect)
        for call in self.probe.call_args_list:
            self.assertEqual(call.args, ("http://trade-results.personal-server.svc.cluster.local:8004/ready",))
            self.assertLessEqual(call.kwargs["timeout"], 1)

    def test_exhausted_readiness_budget_never_uploads(self):
        self._clock()
        self.probe.side_effect = TimeoutError()
        with self.assertRaisesRegex(SystemExit, "not ready"):
            self.collector.main()
        self.assertEqual(self.probe.call_count, 10)
        self.assertLessEqual(self.now, 20)
        self.snapshot.assert_not_called()
        self.upload.assert_not_called()

    def test_slow_response_after_deadline_cannot_start_a_write(self):
        self._clock()

        def late(*args, **kwargs):
            self.now += 21
            return self._response()

        self.probe.side_effect = late
        with self.assertRaisesRegex(SystemExit, "not ready"):
            self.collector.main()
        self.probe.assert_called_once()
        self.snapshot.assert_not_called()
        self.upload.assert_not_called()

    def test_redirect_auth_failure_or_wrong_service_stops_immediately(self):
        from urllib.error import HTTPError

        self._clock()
        for result in [HTTPError("internal", 302, "", {}, None), HTTPError("internal", 401, "", {}, None),
                       self._response(b'{"service":"other","status":"ready"}'), self._response(b"invalid")]:
            with self.subTest(result=result):
                self.probe.side_effect = [result]
                with self.assertRaises(SystemExit):
                    self.collector.main()
        self.assertEqual(self.now, 0)
        self.snapshot.assert_not_called()
        self.upload.assert_not_called()

    def test_post_failure_is_not_retried(self):
        self._clock()
        self.probe.return_value = self._response()
        self.upload.side_effect = self.collector.UploadError("delivery unknown")
        with self.assertRaisesRegex(SystemExit, "delivery unknown"):
            self.collector.main()
        self.probe.assert_called_once()
        self.upload.assert_called_once()
