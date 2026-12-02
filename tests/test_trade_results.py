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
                for _ in range(2):
                    result = client.post(path, headers=headers, content=content)
                    self.assertEqual(result.json(), {"imported": 1, "total": 1, "skipped_before_cutoff": 1})
                client.post("/auth/login", headers={"Origin": env["TRADE_RESULTS_ORIGIN"]},
                            data={"password": env["TRADE_RESULTS_PASSWORD"]})
                rendered = client.get("/?day=2026-12-01")
                self.assertIn("순손익 95 USD", rendered.text)
                self.assertIn("00:00:00", rendered.text)
                self.assertNotIn("EURUSD", rendered.text)
