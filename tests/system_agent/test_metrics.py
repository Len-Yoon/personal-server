import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from tests._test_support import prepare_service_import


class SystemAgentMetricsTests(unittest.TestCase):
    def test_internal_read_tokens_keep_portal_and_scrape_routes_separate(self):
        prepare_service_import("system-agent")
        from app.main import app
        from fastapi.testclient import TestClient

        portal = "p" * 32
        scrape = "m" * 32
        settings = {
            "SYSTEM_AGENT_REQUIRE_AUTH": "true",
            "SYSTEM_AGENT_PORTAL_TOKEN": portal,
            "SYSTEM_AGENT_METRICS_TOKEN": scrape,
            "DEMO_MODE": "true",
        }
        with patch.dict(os.environ, settings), TestClient(app) as client:
            for path, expected, rejected in (
                ("/metrics", portal, scrape),
                ("/recovery-events", portal, scrape),
                ("/internal/metrics", scrape, portal),
            ):
                with self.subTest(path=path):
                    no_token = client.get(path)
                    self.assertEqual(no_token.status_code, 401)
                    self.assertEqual(no_token.headers["WWW-Authenticate"], "Bearer")
                    self.assertEqual(client.get(path, headers={"Authorization": f"Bearer {rejected}"}).status_code, 401)
                    self.assertEqual(client.get(path, headers={"Authorization": f"Bearer {expected}"}).status_code, 200)
            for path in ("/health", "/metrics/demo"):
                self.assertEqual(client.get(path).status_code, 200)

    def test_required_internal_read_auth_fails_closed_for_invalid_or_shared_tokens(self):
        prepare_service_import("system-agent")
        from app.main import app
        from fastapi.testclient import TestClient

        portal = "p" * 32
        for scrape in ("", "bad token", portal):
            settings = {
                "SYSTEM_AGENT_REQUIRE_AUTH": "1",
                "SYSTEM_AGENT_PORTAL_TOKEN": portal,
                "SYSTEM_AGENT_METRICS_TOKEN": scrape,
            }
            with self.subTest(scrape_configured=bool(scrape)), patch.dict(os.environ, settings), TestClient(app) as client:
                for path in ("/metrics", "/recovery-events", "/internal/metrics"):
                    self.assertEqual(client.get(path).status_code, 503)
                self.assertEqual(client.get("/health").status_code, 200)

    def test_recovery_events_endpoint_returns_recent_allowlisted_records(self):
        """A log's oldest entries and unapproved fields must not cross the bridge."""
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            events_path = root / "recovery-events.jsonl"
            entries = [
                {
                    "timestamp": f"2026-09-11T00:{index:02d}:00+00:00",
                    "component": f"component-{index}",
                    "event": "recovery_dispatch",
                    "status": "accepted",
                    "action": "restart",
                    "command": "must-not-leave-the-agent",
                    "secret": "must-not-leave-the-agent",
                }
                for index in range(12)
            ]
            events_path.write_text(
                "\n".join(json.dumps(entry) for entry in entries) + "\n",
                encoding="utf-8",
            )

            original_data_root = os.environ.get("DATA_ROOT")
            try:
                os.environ["DATA_ROOT"] = str(root)
                prepare_service_import("system-agent")
                from app.main import app
                from fastapi.testclient import TestClient

                with TestClient(app) as client:
                    response = client.get("/recovery-events")
            finally:
                if original_data_root is None:
                    os.environ.pop("DATA_ROOT", None)
                else:
                    os.environ["DATA_ROOT"] = original_data_root

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            [
                {
                    "timestamp": f"2026-09-11T00:{index:02d}:00+00:00",
                    "component": f"component-{index}",
                    "event": "recovery_dispatch",
                    "status": "accepted",
                    "action": "restart",
                }
                for index in range(2, 12)
            ],
        )

    def test_recovery_events_endpoint_returns_empty_list_for_absent_corrupt_or_unreadable_data(self):
        """An unreadable recovery log is not an API error and must not leak its cause."""
        with tempfile.TemporaryDirectory() as tempdir:
            root = Path(tempdir)
            events_path = root / "recovery-events.jsonl"
            original_data_root = os.environ.get("DATA_ROOT")
            try:
                os.environ["DATA_ROOT"] = str(root)
                prepare_service_import("system-agent")
                from app.main import app
                from fastapi.testclient import TestClient

                with TestClient(app) as client:
                    absent_response = client.get("/recovery-events")

                    events_path.write_text("{not-json}\n", encoding="utf-8")
                    corrupt_response = client.get("/recovery-events")

                    events_path.unlink()
                    events_path.mkdir()
                    unreadable_response = client.get("/recovery-events")
            finally:
                if original_data_root is None:
                    os.environ.pop("DATA_ROOT", None)
                else:
                    os.environ["DATA_ROOT"] = original_data_root

        for response in (absent_response, corrupt_response, unreadable_response):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), [])

    def test_demo_metrics_are_safe_and_ok(self):
        prepare_service_import("system-agent")
        from app.services.metrics import demo_metrics

        metrics = demo_metrics()

        self.assertTrue(metrics["demo_mode"])
        self.assertEqual(metrics["overall_status"], "ok")
        self.assertEqual(metrics["host"]["source"], "demo")
        self.assertGreater(metrics["host"]["cpu_percent"], 0)
        self.assertIn("status_checks", metrics)
        self.assertTrue(all(check["status"] == "ok" for check in metrics["status_checks"]))

    def test_collect_metrics_marks_stale_windows_host_file(self):
        with tempfile.TemporaryDirectory() as tempdir:
            prepare_service_import("system-agent")
            root = Path(tempdir)
            host_file = root / "system" / "host-metrics.json"
            host_file.parent.mkdir(parents=True)
            old_timestamp = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
            host_file.write_text(
                json.dumps(
                    {
                        "captured_at": old_timestamp,
                        "cpu_percent": 17.5,
                        "memory_percent": 41.2,
                        "disk_percent": 62.8,
                        "uptime_seconds": 12345,
                    }
                ),
                encoding="utf-8",
            )

            from app.services.metrics import collect_metrics

            metrics = collect_metrics(
                data_root=root,
                host_metrics_path=host_file,
                stale_after_seconds=300,
            )

            self.assertEqual(metrics["host"]["cpu_percent"], 17.5)
            self.assertIn("host_metrics_stale", metrics["warnings"])
            self.assertEqual(metrics["overall_status"], "warning")
            self.assertEqual(metrics["host"]["status"], "warning")
            self.assertTrue(any(check["key"] == "host" and check["status"] == "warning" for check in metrics["status_checks"]))

    def test_collect_metrics_uses_default_when_host_stale_setting_is_blank(self):
        with tempfile.TemporaryDirectory() as tempdir:
            prepare_service_import("system-agent")
            root = Path(tempdir)
            host_file = root / "system" / "host-metrics.json"
            host_file.parent.mkdir(parents=True)
            host_file.write_text(
                json.dumps(
                    {
                        "captured_at": datetime.now(timezone.utc).isoformat(),
                        "cpu_percent": 20.0,
                        "memory_percent": 40.0,
                        "disk_percent": 30.0,
                        "uptime_seconds": 123,
                    }
                ),
                encoding="utf-8",
            )

            from app.services.metrics import collect_metrics

            original_value = os.environ.get("HOST_METRICS_STALE_SECONDS")
            try:
                os.environ["HOST_METRICS_STALE_SECONDS"] = ""
                metrics = collect_metrics(data_root=root, host_metrics_path=host_file)
            finally:
                if original_value is None:
                    os.environ.pop("HOST_METRICS_STALE_SECONDS", None)
                else:
                    os.environ["HOST_METRICS_STALE_SECONDS"] = original_value

            self.assertEqual(metrics["host"]["status"], "ok")

    def test_collect_metrics_uses_default_when_backup_stale_setting_is_blank(self):
        with tempfile.TemporaryDirectory() as tempdir:
            prepare_service_import("system-agent")
            root = Path(tempdir)

            from app.services.metrics import collect_metrics

            original_value = os.environ.get("BACKUP_STALE_SECONDS")
            try:
                os.environ["BACKUP_STALE_SECONDS"] = ""
                metrics = collect_metrics(data_root=root)
            finally:
                if original_value is None:
                    os.environ.pop("BACKUP_STALE_SECONDS", None)
                else:
                    os.environ["BACKUP_STALE_SECONDS"] = original_value

            self.assertFalse(metrics["backup"]["exists"])

    def test_collect_metrics_accepts_utf8_bom_host_file(self):
        with tempfile.TemporaryDirectory() as tempdir:
            prepare_service_import("system-agent")
            root = Path(tempdir)
            host_file = root / "system" / "host-metrics.json"
            host_file.parent.mkdir(parents=True)
            host_file.write_bytes(
                b"\xef\xbb\xbf"
                + json.dumps(
                    {
                        "captured_at": datetime.now(timezone.utc).isoformat(),
                        "cpu_percent": 21.5,
                        "memory_percent": 37.2,
                        "disk_percent": 48.1,
                        "uptime_seconds": 5432,
                    }
                ).encode("utf-8")
            )

            from app.services.metrics import collect_metrics

            metrics = collect_metrics(
                data_root=root,
                host_metrics_path=host_file,
                stale_after_seconds=300,
            )

            self.assertEqual(metrics["host"]["source"], "windows")
            self.assertEqual(metrics["host"]["cpu_percent"], 21.5)

    def test_collect_metrics_reports_recent_backup(self):
        with tempfile.TemporaryDirectory() as tempdir:
            prepare_service_import("system-agent")
            root = Path(tempdir)
            backup = root / "backups" / "20260701-030000"
            backup.mkdir(parents=True)

            from app.services.metrics import collect_metrics

            metrics = collect_metrics(data_root=root)

            self.assertTrue(metrics["backup"]["exists"])
            self.assertEqual(metrics["backup"]["latest_name"], "20260701-030000")

    def test_collect_metrics_warns_when_latest_backup_is_old(self):
        with tempfile.TemporaryDirectory() as tempdir:
            prepare_service_import("system-agent")
            root = Path(tempdir)
            backup = root / "backups" / "20260601-030000"
            backup.mkdir(parents=True)
            old_time = (datetime.now(timezone.utc) - timedelta(days=3)).timestamp()
            os.utime(backup, (old_time, old_time))

            from app.services.metrics import collect_metrics

            metrics = collect_metrics(data_root=root, backup_stale_after_seconds=86400)

            self.assertTrue(metrics["backup"]["exists"])
            self.assertIn("backup_stale", metrics["warnings"])

    def test_collect_metrics_reports_file_usage(self):
        with tempfile.TemporaryDirectory() as tempdir:
            prepare_service_import("system-agent")
            root = Path(tempdir)
            files = root / "files"
            files.mkdir(parents=True)
            (files / "memo.txt").write_text("hello", encoding="utf-8")

            from app.services.metrics import collect_metrics

            metrics = collect_metrics(data_root=root)

            self.assertEqual(metrics["files"]["file_count"], 1)
            self.assertGreaterEqual(metrics["files"]["total_bytes"], 5)

    def test_disk_level_thresholds(self):
        prepare_service_import("system-agent")
        from app.services.metrics import disk_level

        self.assertEqual(disk_level(79.9), "ok")
        self.assertEqual(disk_level(80.0), "warning")
        self.assertEqual(disk_level(90.0), "critical")

    def test_collect_metrics_marks_critical_disk_usage(self):
        with tempfile.TemporaryDirectory() as tempdir:
            prepare_service_import("system-agent")
            root = Path(tempdir)
            (root / "system").mkdir(parents=True, exist_ok=True)
            host_file = root / "system" / "host-metrics.json"
            host_file.write_text(
                json.dumps(
                    {
                        "captured_at": datetime.now(timezone.utc).isoformat(),
                        "cpu_percent": 10.0,
                        "memory_percent": 20.0,
                        "disk_percent": 30.0,
                        "uptime_seconds": 123,
                    }
                ),
                encoding="utf-8",
            )

            from app.services import metrics as metrics_module

            original_disk_usage = metrics_module.shutil.disk_usage

            class FakeUsage:
                total = 100
                used = 95
                free = 5

            try:
                metrics_module.shutil.disk_usage = lambda target: FakeUsage()
                metrics = metrics_module.collect_metrics(
                    data_root=root,
                    host_metrics_path=host_file,
                    stale_after_seconds=300,
                )
            finally:
                metrics_module.shutil.disk_usage = original_disk_usage

            self.assertEqual(metrics["disk"]["level"], "critical")
            self.assertEqual(metrics["overall_status"], "critical")
            self.assertTrue(any(check["key"] == "disk" and check["status"] == "critical" for check in metrics["status_checks"]))


if __name__ == "__main__":
    unittest.main()


class HostDiskPrometheusTests(unittest.TestCase):
    def render(self, mutation=None, raw=None):
        prepare_service_import('system-agent')
        from app.services.host_disk_metrics import render_host_disk_metrics
        self.now = datetime(2026, 10, 19, 0, 0, tzinfo=timezone.utc)
        self.payload = {'captured_at': self.now.isoformat(), 'host_disk': {
            'source': 'windows-cim', 'volume': 'C:', 'total_bytes': 1000,
            'available_bytes': 700}, 'private': 'never-export-this'}
        if mutation:
            mutation(self.payload)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'host.json'
            path.write_text(raw if raw is not None else json.dumps(self.payload))
            return render_host_disk_metrics(path, self.now)

    def test_identified_capacity_and_original_measurement_time_are_exported(self):
        text = self.render()
        self.assertIn('capacity_bytes{host="windows",volume="C:"} 1000', text)
        self.assertIn('available_bytes{host="windows",volume="C:"} 700', text)
        self.assertIn(f'sample_timestamp_seconds{{host="windows",volume="C:"}} {self.now.timestamp()}', text)
        self.assertIn('collection_ok{host="windows",volume="C:"} 1', text)
        self.assertNotIn('never-export', text)

    def test_invalid_source_capacity_or_time_never_becomes_zero_space_or_healthy(self):
        mutations = [
            lambda p: p.update(host_disk=[]),
            lambda p: p['host_disk'].update(source='untrusted-private-host'),
            lambda p: p['host_disk'].update(volume='private-path'),
            lambda p: p['host_disk'].update(total_bytes=0),
            lambda p: p['host_disk'].update(available_bytes=-1),
            lambda p: p['host_disk'].update(available_bytes=1001),
            lambda p: p['host_disk'].update(available_bytes=True),
            lambda p: p['host_disk'].update(total_bytes=float('nan')),
            lambda p: p.update(captured_at='2026-10-19T01:00:00+00:00'),
            lambda p: p.update(captured_at='2026-10-19T00:00:00'),
        ]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                text = self.render(mutation)
                self.assertIn('collection_ok{host="windows",volume="C:"} 0', text)
                self.assertNotIn('available_bytes', text)
                self.assertNotIn('capacity_bytes', text)
                self.assertNotIn('private', text)
        for raw in ('[]', 'null', '{', 'x' * 16385):
            text = self.render(raw=raw)
            self.assertNotIn('available_bytes', text)
            self.assertIn('collection_ok{host="windows",volume="C:"} 0', text)

    def test_stale_source_keeps_its_original_timestamp_and_marks_collection_failed(self):
        text = self.render(lambda p: p.update(captured_at=(self.now - timedelta(seconds=2101)).isoformat()))
        self.assertIn('collection_ok{host="windows",volume="C:"} 0', text)
        self.assertIn(str((self.now - timedelta(seconds=2101)).timestamp()), text)
        self.assertNotIn(str(self.now.timestamp()), text)

    def test_missing_source_is_unhealthy_and_endpoint_preserves_existing_json_contract(self):
        prepare_service_import('system-agent')
        from app.services.host_disk_metrics import render_host_disk_metrics
        from app.main import app
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'absent'
            text = render_host_disk_metrics(path)
            self.assertIn('collection_ok{host="windows",volume="C:"} 0', text)
            with patch.dict(os.environ, {'HOST_METRICS_PATH': str(path)}), TestClient(app) as client:
                response = client.get('/internal/metrics')
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers['content-type'].startswith('text/plain; version=0.0.4'))
                self.assertEqual(response.text, text)
                self.assertIsInstance(client.get('/metrics/demo').json(), dict)
