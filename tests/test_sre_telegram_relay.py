import hashlib
import json
import subprocess
import sys
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "sre-telegram-relay"))

from app import main as relay_main  # noqa: E402
from app.main import (  # noqa: E402
    BACKUP_STATUS_CONFIGMAP,
    BOOK_BACKUP_STATUS_CONFIGMAP,
    BOOK_BACKUP_NAMESPACE,
    CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY,
    CONFIGMAP_YOUTUBE_BACKUP_DELIVERED_RUN_IDS_KEY,
    CONFIGMAP_CRAWLER_BACKUP_DELIVERED_RUN_IDS_KEY,
    YOUTUBE_BACKUP_STATUS_CONFIGMAP,
    CRAWLER_BACKUP_STATUS_CONFIGMAP,
    QUARTERLY_AUDIT_STATUS_CONFIGMAP,
    MAX_BACKUP_DELIVERED_RUN_IDS,
    MAX_QUARTERLY_AUDIT_DELIVERED_RUN_IDS,
    ConfigMapBackupDeliveryStore,
    ConfigMapQuarterlyAuditDeliveryStore,
    ConfigMapAlertStateStore,
    ConfigMapOffsetStore,
    MemoryAlertStateStore,
    MemoryOffsetStore,
    PROMETHEUS_API_URL,
    PrometheusClient,
    RELAY_NAMESPACE,
    RELAY_STATE_CONFIGMAP,
    RelayService,
    TelegramClient,
    TelegramPollingError,
    build_status_summary,
    handle_http_request,
    run_polling,
    _read_pvc_backup_job_failures,
    _read_pvc_backup_missed_schedules,
    _read_pvc_backup_report,
)


class FakeK8s:
    def list_nodes(self):
        return [{"status": {"conditions": [{"type": "Ready", "status": "True"}]}}]

    def list_pods(self, namespace):
        if namespace == "monitoring":
            return [
                {"status": {"conditions": [{"type": "Ready", "status": "True"}]}},
                {"status": {"conditions": [{"type": "Ready", "status": "False"}]}},
            ]
        return [{"status": {"conditions": [{"type": "Ready", "status": "True"}]}}]

    def list_deployments(self, namespace):
        return [{"spec": {"replicas": 1}, "status": {"availableReplicas": 1}}]

    def list_pvcs(self, namespace):
        return [{"status": {"phase": "Bound"}}]


class FailingK8s(FakeK8s):
    def list_nodes(self):
        raise OSError("cluster unavailable")


class FakePrometheus:
    def active_targets(self):
        return [{"health": "up"}, {"health": "down"}]


class FailingPrometheus(FakePrometheus):
    def active_targets(self):
        raise OSError("prometheus unavailable")


class FakeConfigMapK8s:
    def __init__(self):
        self.data = {}

    def get_config_map(self, namespace, name):
        return {"data": dict(self.data)}

    def patch_config_map(self, namespace, name, data):
        self.data.update(data)


class FakeBackupStatusK8s(FakeConfigMapK8s):
    def __init__(self, backup_data):
        super().__init__()
        self.backup_data = backup_data

    def get_config_map(self, namespace, name):
        if name == BACKUP_STATUS_CONFIGMAP:
            return {"data": dict(self.backup_data)}
        return super().get_config_map(namespace, name)


class FakeBookBackupStatusK8s(FakeConfigMapK8s):
    def __init__(self, backup_data, name=BOOK_BACKUP_STATUS_CONFIGMAP):
        super().__init__()
        self.backup_data = backup_data
        self.name = name

    def get_config_map(self, namespace, name):
        if namespace == BOOK_BACKUP_NAMESPACE and name == self.name:
            return {"data": dict(self.backup_data)}
        return super().get_config_map(namespace, name)


class FakeSequenceK8s(FakeConfigMapK8s):
    def __init__(self, sequence_data=None):
        super().__init__()
        self.sequence_data = sequence_data
        self.sequence_reads = []

    def get_config_map(self, namespace, name):
        if name == "pvc-backup-sequence-state":
            self.sequence_reads.append((namespace, name))
            if self.sequence_data is None:
                raise HTTPError("https://kubernetes.invalid", 404, "missing", {}, None)
            return {"metadata": {"name": name, "namespace": namespace}, "data": dict(self.sequence_data)}
        return super().get_config_map(namespace, name)

    def patch_config_map(self, namespace, name, data):
        for key, value in data.items():
            if value is None:
                self.data.pop(key, None)
            else:
                self.data[key] = value


def sequence_state(*, run_date="2026-09-29", status="running", current="portal", results=None,
                   updated_at="2026-09-28T15:30:00Z", active_from="2026-09-29"):
    return {
        "run_date": run_date, "status": status, "current": current,
        "updated_at": updated_at,
        "results": json.dumps({} if results is None else results),
        "active_from": active_from,
    }


class FakePvcJobK8s(FakeConfigMapK8s):
    def __init__(self, cronjobs, jobs):
        super().__init__()
        self.cronjobs = cronjobs
        self.jobs = jobs
        self.cronjob_reads = []
        self.job_lists = []

    def get_cron_job(self, namespace, name):
        self.cronjob_reads.append((namespace, name))
        if name not in self.cronjobs:
            raise HTTPError("https://kubernetes.invalid", 404, "missing", {}, None)
        return self.cronjobs[name]

    def list_jobs(self, namespace):
        self.job_lists.append(namespace)
        return self.jobs


def backup_cronjob(name, uid):
    return {
        "apiVersion": "batch/v1", "kind": "CronJob",
        "metadata": {"name": name, "namespace": "personal-server", "uid": uid},
    }


def scheduled_backup_cronjob(name, uid, schedule, *, last_schedule=None, suspend=False):
    cronjob = backup_cronjob(name, uid)
    cronjob["spec"] = {
        "schedule": schedule,
        "timeZone": "Asia/Seoul",
        "startingDeadlineSeconds": 300,
        "suspend": suspend,
    }
    cronjob["status"] = {} if last_schedule is None else {"lastScheduleTime": last_schedule}
    return cronjob


def backup_job(name, uid, owner_name, owner_uid, *, conditions=None, owner_kind="CronJob",
               controller=True, namespace="personal-server", annotations=None):
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {
            "name": name, "namespace": namespace, "uid": uid,
            "creationTimestamp": "2026-09-27T01:00:00Z",
            "annotations": ({"batch.kubernetes.io/cronjob-scheduled-timestamp": "2026-09-27T01:00:00Z"}
                            if annotations is None else annotations),
            "labels": {"batch.kubernetes.io/job-name": name},
            "ownerReferences": [{
                "apiVersion": "batch/v1", "kind": owner_kind, "name": owner_name,
                "uid": owner_uid, "controller": controller,
            }],
        },
        "status": {
            "failed": 1,
            "conditions": conditions if conditions is not None else [{
                "type": "Failed", "status": "True", "reason": "BackoffLimitExceeded",
            }],
        },
    }


class FakeQuarterlyAuditStatusK8s(FakeConfigMapK8s):
    def __init__(self, audit_data):
        super().__init__()
        self.audit_data = audit_data

    def get_config_map(self, namespace, name):
        if name == QUARTERLY_AUDIT_STATUS_CONFIGMAP:
            return {"data": dict(self.audit_data)}
        return super().get_config_map(namespace, name)


class UnavailableBackupStatusK8s(FakeConfigMapK8s):
    def __init__(self, error):
        super().__init__()
        self._error = error

    def get_config_map(self, namespace, name):
        if name == BACKUP_STATUS_CONFIGMAP:
            raise self._error
        return super().get_config_map(namespace, name)


class FailingOffsetStore:
    def load(self):
        raise OSError("ConfigMap unavailable")

    def save(self, offset):
        raise OSError("ConfigMap unavailable")


class WriteFailingOffsetStore:
    def load(self):
        return None

    def save(self, offset):
        raise OSError("ConfigMap write unavailable")


class FailOnceBackupDeliveryStore:
    def __init__(self):
        self.run_ids = set()
        self.save_attempts = 0

    def contains(self, run_id):
        return run_id in self.run_ids

    def save(self, run_id):
        self.save_attempts += 1
        if self.save_attempts == 1:
            raise OSError("ConfigMap write unavailable")
        self.run_ids.add(run_id)


class FailOnceQuarterlyAuditDeliveryStore:
    def __init__(self):
        self.run_ids = set()
        self.save_attempts = 0

    def contains(self, run_id):
        return run_id in self.run_ids

    def save(self, run_id):
        self.save_attempts += 1
        if self.save_attempts == 1:
            raise OSError("ConfigMap write unavailable")
        self.run_ids.add(run_id)


class FakePollingTelegram:
    def __init__(self, updates, send_result=True):
        self._updates = updates
        self._send_result = send_result
        self.sent_messages = []

    def get_updates(self, offset):
        updates, self._updates = self._updates, []
        return updates

    def send_message(self, chat_id, text):
        self.sent_messages.append((chat_id, text))
        return self._send_result


class SequencePollingTelegram(FakePollingTelegram):
    def __init__(self, updates, send_results):
        super().__init__(updates)
        self._send_results = iter(send_results)

    def send_message(self, chat_id, text):
        self.sent_messages.append((chat_id, text))
        return next(self._send_results)


class FailingPollingTelegram:
    def __init__(self):
        self.calls = 0

    def get_updates(self, offset):
        self.calls += 1
        raise TelegramPollingError("getUpdates failed")

    def send_message(self, chat_id, text):
        raise AssertionError("failed poll must not send a message")


class SecretLeakingPollingTelegram(FailingPollingTelegram):
    def get_updates(self, offset):
        self.calls += 1
        raise TelegramPollingError("token=super-secret-token")


class ControlledTelegramClient(TelegramClient):
    def __init__(self, response):
        super().__init__("test-token")
        self._response = response

    def _post(self, method, payload):
        return self._response


class IssueOnlyDeliveryTests(unittest.TestCase):
    @staticmethod
    def relay(k8s, **kwargs):
        return RelayService(allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                            issues_only=True, **kwargs)

    def test_production_enables_issue_only_reports(self):
        with (patch.object(relay_main, "_read_configured_secret", return_value="test"),
              patch.object(relay_main, "KubernetesClient"), patch.object(relay_main, "TelegramClient"),
              patch.object(relay_main, "RelayService", side_effect=SystemExit) as service,
              self.assertRaises(SystemExit)):
            relay_main.main()
        self.assertIs(service.call_args.kwargs["issues_only"], True)

    def test_portal_silent_success_failure_then_one_recovery_across_restart(self):
        data = {"run_id": "first", "completed_at": "2026-12-28T01:02:03Z",
                "status": "completed", "stage": "completed"}
        k8s = FakeBackupStatusK8s(data)
        telegram = FakePollingTelegram([])

        def poll(send=None):
            store = ConfigMapBackupDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
            return self.relay(k8s, backup_delivery_store=store).deliver_backup_report(send or telegram.send_message)

        with patch.object(relay_main, "_log_notification_delivery_receipt") as receipt:
            self.assertTrue(poll())
            data.update(run_id="second", status="unchanged", stage="unchanged")
            self.assertTrue(poll())
            self.assertEqual(k8s.data, {})
            receipt.assert_not_called()
            data.update(run_id="third", status="restore_failed", stage="restore")
            self.assertFalse(poll(lambda *_: False))
            self.assertEqual(k8s.data, {})
            self.assertTrue(poll())
            self.assertTrue(poll())
            data.update(run_id="fourth", status="completed", stage="completed")
            self.assertFalse(poll(lambda *_: False))
            self.assertNotIn("backup_delivered_run_ids_recovery", k8s.data)
            self.assertTrue(poll())
            data.update(run_id="fifth")
            self.assertTrue(poll())
            self.assertEqual(receipt.call_count, 2)
        self.assertEqual(json.loads(k8s.data["backup_delivered_run_ids"]), ["third", "fourth"])
        self.assertEqual(k8s.data["backup_delivered_run_ids_recovery"], "fourth")
        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertIn("복원 검증 실패", telegram.sent_messages[0][1])
        self.assertIn("백업 완료", telegram.sent_messages[1][1])

    def test_monthly_only_issues_and_one_recovery(self):
        data = {"run_id": "first", "completed_at": "2026-12-28T01:02:03Z", "status": "passed",
                "health_audit": "passed", "backup_check": "passed", "recovery_lab": "passed"}
        k8s = FakeQuarterlyAuditStatusK8s(data)
        telegram = FakePollingTelegram([])

        def poll():
            store = ConfigMapQuarterlyAuditDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
            relay = self.relay(k8s, quarterly_audit_delivery_store=store)
            self.assertTrue(relay.deliver_quarterly_audit_report(telegram.send_message))

        poll()
        self.assertEqual(k8s.data, {})
        data.update(run_id="second", slo_evidence="unobservable", slo_days_recorded="29", slo_days_ok="29",
                    slo_days_unobservable="0")
        poll()
        poll()
        # Simulate a receipt written before the open-issue marker existed.
        marker = "quarterly_audit_delivered_run_ids_open"
        k8s.data.pop(marker)
        poll()
        self.assertEqual(k8s.data[marker], "1")
        self.assertEqual(len(telegram.sent_messages), 1)
        data.update(run_id="third", slo_evidence="failed", slo_days_recorded="30")
        poll()
        data.update(run_id="fourth", slo_evidence="passed", slo_days_ok="30")
        poll()
        data.update(run_id="fifth")
        poll()
        self.assertEqual(len(telegram.sent_messages), 3)
        self.assertIn("판단 보류", telegram.sent_messages[0][1])
        self.assertIn("기준 미충족", telegram.sent_messages[1][1])
        self.assertIn("추가 조치 없음", telegram.sent_messages[2][1])

    def test_pvc_reports_are_independent_and_do_not_record_silent_success(self):
        for service, spec in relay_main.PVC_BACKUP_SERVICES.items():
            with self.subTest(service=service):
                evidence = f"schema_version=1\nscope={spec.scope}\nbackup_status=success\nrestore_status=success"
                data = {"lock_run_id": "", "evidence": evidence, "run_id": "20260927T010203Z-101",
                        "status": "completed", "completed_at": "2026-09-27T01:02:03Z", "stage": "completed"}
                k8s = FakeBookBackupStatusK8s(data, spec.configmap)
                telegram = FakePollingTelegram([])

                def poll():
                    store = ConfigMapBackupDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                                                         storage_key=spec.state_key)
                    relay = self.relay(k8s, **{service + "_backup_delivery_store": store})
                    self.assertTrue(relay.deliver_pvc_backup_reports(telegram.send_message))

                poll()
                self.assertEqual(k8s.data, {})
                data.update(run_id="20260928T010203Z-102", status="failed", stage="remote-restore", evidence="")
                poll()
                poll()
                data.update(run_id="20260929T010203Z-103", status="completed", stage="completed", evidence=evidence)
                poll()
                data.update(run_id="20260930T010203Z-104")
                poll()
                self.assertEqual(len(telegram.sent_messages), 2)
                self.assertIn("백업 실패", telegram.sent_messages[0][1])
                self.assertIn("백업 완료", telegram.sent_messages[1][1])
                self.assertEqual(len(json.loads(k8s.data[spec.state_key])), 2)
                self.assertEqual(k8s.data[spec.state_key + "_recovery"], "20260929T010203Z-103-completed")
                report = _read_pvc_backup_report(k8s, service, include_completed_at=True)
                self.assertEqual(report["completed_at"], data["completed_at"])

    def test_daily_recovery_marker_tracks_accepted_day_across_receipt_retry(self):
        k8s = FakeBackupStatusK8s({})
        k8s.data["backup_daily_from"] = "2026-12-27"
        store = ConfigMapBackupDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                                             storage_key="pvc_backup_sequence_delivered_ids")
        relay = self.relay(k8s, sequence_delivery_store=store,
                           now_fn=lambda: datetime(2026, 12, 28, 0, 10, tzinfo=timezone.utc))
        accepted = []

        def poll(ok=True):
            relay._daily_check_after = 0
            return relay.deliver_daily_backup_check(lambda chat, text: ok and not accepted.append(text))

        results = dict.fromkeys(relay_main.DAILY_TARGETS, "verified")
        with patch.object(relay_main, "_daily_results", return_value=results):
            self.assertTrue(poll())
            self.assertNotIn("backup_daily_sent", k8s.data)
            results["car"] = "missing"
            self.assertTrue(poll())
            results["car"] = "verified"
            self.assertFalse(poll(False))
            self.assertNotIn("backup_daily_recovery", k8s.data)
            with patch.object(k8s, "patch_config_map", side_effect=OSError):
                with self.assertRaises(OSError):
                    poll()
            self.assertTrue(poll())
            self.assertTrue(poll())
        self.assertEqual(len(accepted), 2)
        self.assertEqual(k8s.data["backup_daily_recovery"], "2026-12-28")
        self.assertEqual(json.loads(k8s.data["backup_daily_sent"])["results"], results)


class NotificationDeliveryReceiptTest(unittest.TestCase):
    def make_delivery(self, kind, report=None):
        if report is None:
            report = {"run_id": "20261021T010203Z-receipt", "completed_at": "2026-10-21T01:02:03Z"}
            if kind == "portal_backup":
                report.update(status="completed", stage="completed")
            else:
                report.update(status="passed", health_audit="passed", backup_check="passed", recovery_lab="passed")
        if kind == "portal_backup":
            k8s = FakeBackupStatusK8s(report)
            store = ConfigMapBackupDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
            option = {"backup_delivery_store": store}
            method = "deliver_backup_report"
        else:
            k8s = FakeQuarterlyAuditStatusK8s(report)
            store = ConfigMapQuarterlyAuditDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
            option = {"quarterly_audit_delivery_store": store}
            method = "deliver_quarterly_audit_report"
        relay = RelayService(allowed_chat_id="private-chat", k8s_client=k8s,
                             prometheus_client=FakePrometheus(), **option)
        return getattr(relay, method), store, report

    def test_receipts_hash_actual_payload_and_validated_report_for_all_format_branches(self):
        cases = []
        for status, stage in (("completed", "completed"), ("unchanged", "unchanged"),
                              ("failed", "restore-verify"), ("restore_failed", "restore-verify"),
                              ("failed", "retention"), ("failed", "retention-cleanup"),
                              ("restore_failed", "portal-health")):
            cases.append(("portal_backup", {"status": status, "stage": stage}))
        for fields in ({"status": "passed"}, {"status": "failed", "health_audit": "failed"},
                       {"slo_evidence": "passed", "slo_days_recorded": "30", "slo_days_ok": "30",
                        "slo_days_unobservable": "0", "slo_criteria": "freshness_1800", "slo_evidence_reason": "none"},
                       {"slo_evidence": "unobservable", "slo_evidence_reason": "read_failed",
                        "slo_days_recorded": "unknown", "slo_days_ok": "unknown",
                        "slo_days_unobservable": "unknown"}):
            cases.append(("quarterly_audit", fields))
        for kind, fields in cases:
            with self.subTest(kind=kind, fields=fields):
                _, _, report = self.make_delivery(kind)
                report.update(fields)
                deliver, store, report = self.make_delivery(kind, report)
                messages = []
                def send(chat, message):
                    self.assertFalse(store.contains(report["run_id"]))
                    messages.append((chat, message))
                    return True
                before = datetime.now(timezone.utc)
                with patch.object(relay_main.LOGGER, "info") as log:
                    def capture(_template, encoded):
                        self.assertFalse(store.contains(report["run_id"]))
                    log.side_effect = capture
                    self.assertTrue(deliver(send))
                    self.assertTrue(deliver(send))
                after = datetime.now(timezone.utc)
                self.assertEqual(len(messages), 1)
                log.assert_called_once()
                template, encoded = log.call_args.args
                self.assertEqual(template, "notification_delivery_receipt %s")
                receipt = json.loads(encoded)
                self.assertEqual(set(receipt), {"schema_version", "kind", "run_id", "report_sha256", "message_sha256", "sent_at"})
                self.assertEqual(receipt["schema_version"], 1)
                self.assertEqual(receipt["kind"], kind)
                self.assertEqual(receipt["run_id"], report["run_id"])
                self.assertEqual(receipt["report_sha256"], hashlib.sha256(json.dumps(
                    report, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")).hexdigest())
                self.assertEqual(receipt["message_sha256"], hashlib.sha256(messages[0][1].encode("utf-8")).hexdigest())
                sent_at = datetime.fromisoformat(receipt["sent_at"])
                self.assertEqual(sent_at.utcoffset(), timedelta(0))
                self.assertLessEqual(before, sent_at)
                self.assertLessEqual(sent_at, after)
                self.assertEqual(encoded, json.dumps(receipt, sort_keys=True, separators=(",", ":")))
                for private in ("private-chat", messages[0][1], report["completed_at"], "health_audit", "stage"):
                    self.assertNotIn(private, encoded)
                self.assertTrue(store.contains(report["run_id"]))

    def test_runtime_main_enables_receipt_output_on_stderr_with_default_logging(self):
        script = """
import json
from unittest.mock import patch
from app import main
try:
    with patch.object(main, "_read_configured_secret", side_effect=SystemExit):
        main.main()
except SystemExit:
    pass
main._log_notification_delivery_receipt("portal_backup", {"run_id": "safe-run"}, "비공개 메시지")
"""
        before = datetime.now(timezone.utc)
        result = subprocess.run([sys.executable, "-c", script],
                                cwd=REPO_ROOT / "sre-telegram-relay", capture_output=True,
                                text=True, check=True)
        after = datetime.now(timezone.utc)
        self.assertEqual(result.stdout, "")
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("notification_receipt_session_start "))
        marker_json = lines[0].split(" ", 1)[1]
        marker = json.loads(marker_json)
        self.assertEqual(set(marker), {"schema_version", "started_at"})
        self.assertEqual(marker["schema_version"], 1)
        self.assertEqual(marker_json, json.dumps(marker, sort_keys=True, separators=(",", ":")))
        started_at = datetime.fromisoformat(marker["started_at"])
        self.assertEqual(started_at.utcoffset(), timedelta(0))
        self.assertLessEqual(before, started_at)
        self.assertLessEqual(started_at, after)
        self.assertTrue(lines[1].startswith("notification_delivery_receipt "))
        receipt = json.loads(lines[1].split(" ", 1)[1])
        self.assertEqual(receipt["kind"], "portal_backup")
        self.assertEqual(receipt["run_id"], "safe-run")
        self.assertEqual(receipt["message_sha256"], hashlib.sha256("비공개 메시지".encode("utf-8")).hexdigest())
        self.assertNotIn("비공개 메시지", result.stderr)
        for private in ("TELEGRAM_BOT_TOKEN_FILE", "ALLOWED_CHAT_ID_FILE", "ALERTMANAGER_AUTH_TOKEN_FILE"):
            self.assertNotIn(private, result.stderr)

    def test_startup_marker_logging_failure_still_reaches_secret_configuration(self):
        with patch.object(relay_main.LOGGER, "info", side_effect=RuntimeError("private-token")) as info, patch.object(
            relay_main, "_read_configured_secret", side_effect=SystemExit
        ) as secret, patch.object(relay_main.logging, "basicConfig"):
            with self.assertRaises(SystemExit):
                relay_main.main()
        info.assert_called_once()
        self.assertEqual(info.call_args.args[0], "notification_receipt_session_start %s")
        secret.assert_called_once_with("TELEGRAM_BOT_TOKEN_FILE")

    def test_rejected_or_exceptional_callbacks_never_emit_receipts_or_save_delivery(self):
        for kind in ("portal_backup", "quarterly_audit"):
            for raises in (False, True):
                with self.subTest(kind=kind, raises=raises):
                    deliver, store, report = self.make_delivery(kind)
                    def send(_chat, _message):
                        if raises:
                            raise RuntimeError("private-token")
                        return False
                    with patch.object(relay_main.LOGGER, "info") as info:
                        if raises and kind == "portal_backup":
                            with self.assertRaises(RuntimeError):
                                deliver(send)
                        else:
                            self.assertFalse(deliver(send))
                    info.assert_not_called()
                    self.assertFalse(store.contains(report["run_id"]))

    def test_invalid_reports_never_emit_receipts(self):
        for kind in ("portal_backup", "quarterly_audit"):
            deliver, _, report = self.make_delivery(kind)
            report["status"] = "private-token"
            deliver, store, _ = self.make_delivery(kind, report)
            with patch.object(relay_main.LOGGER, "info") as info, patch.object(relay_main.LOGGER, "warning") as warning:
                self.assertTrue(deliver(lambda *_: self.fail("invalid report sent")))
            info.assert_not_called()
            self.assertNotIn("private-token", str(warning.call_args_list))
            self.assertFalse(store.contains(report["run_id"]))

    def test_receipt_logging_failure_keeps_successful_delivery_and_deduplication(self):
        for kind in ("portal_backup", "quarterly_audit"):
            with self.subTest(kind=kind):
                deliver, store, report = self.make_delivery(kind)
                messages = []
                with patch.object(relay_main.LOGGER, "info", side_effect=RuntimeError("private-token")) as log:
                    self.assertTrue(deliver(lambda chat, message: messages.append(message) or True))
                    self.assertTrue(deliver(lambda chat, message: self.fail("duplicate send")))
                self.assertEqual(len(messages), 1)
                self.assertEqual(log.call_count, 1)
                self.assertTrue(store.contains(report["run_id"]))

    def test_receipt_precedes_state_write_failure_after_accepted_send(self):
        for kind in ("portal_backup", "quarterly_audit"):
            with self.subTest(kind=kind):
                deliver, store, report = self.make_delivery(kind)
                with patch.object(store, "save", side_effect=OSError("private-token")), patch.object(relay_main.LOGGER, "info") as info:
                    if kind == "portal_backup":
                        with self.assertRaises(OSError):
                            deliver(lambda *_: True)
                    else:
                        self.assertFalse(deliver(lambda *_: True))
                info.assert_called_once()
                self.assertFalse(store.contains(report["run_id"]))


class IncidentHistoryTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeConfigMapK8s()
        self.sent = []
        self.start = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(hours=2)
        self.end = self.start + timedelta(minutes=17, seconds=4)
        self.alert = {"fingerprint": "hidden-id", "labels": {"alertname": "hidden-name"},
                      "annotations": {"message": "hidden-text"}, "startsAt": self.start.isoformat()}
        from app.incident_diagnostics import Snapshot
        self.snapshot = patch("app.alert_notifications.bounded_snapshot", return_value=Snapshot({"memory": 95}))
        self.fetch = self.snapshot.start()
        self.addCleanup(self.snapshot.stop)

    def notify(self, status, accepted=True):
        # A fresh receiver must recover both deduplication and the original diagnosis.
        relay = RelayService(
            alertmanager_auth_token="expected", k8s_client=self.client, prometheus_client=FakePrometheus(),
            alert_state_store=ConfigMapAlertStateStore(self.client, namespace=RELAY_NAMESPACE,
                                                       name=RELAY_STATE_CONFIGMAP),
            alert_callback=lambda msg: self.sent.append(msg) or accepted,
        )
        return relay.handle_alert({"status": status, "alerts": [self.alert]}, "Bearer expected")

    def test_pressure_details_are_transient_and_resolution_requires_collection_check(self):
        from app.incident_diagnostics import Snapshot
        from app.incident_history import HISTORY_KEY
        self.fetch.return_value = Snapshot(dict(memory_psi=3, io_psi=12, cpu=91, restarts=4))
        for name in ("N100MemoryPressureWarning", "N100DiskIOPressureWarning",
                     "N100SwapSurgeWarning", "N100HealthLatencyWarning"):
            self.alert["labels"]["alertname"] = name
            self.alert["fingerprint"] = name
            self.alert.pop("endsAt", None)
            self.assertIn("메모리 대기 증가·디스크 입출력 지연", self.notify("firing")[1])
            for row in json.loads(self.client.data[HISTORY_KEY])["rows"]:
                self.assertEqual(row["codes"], ["cpu", "restarts"])
            self.alert["endsAt"] = self.end.isoformat()
            message = self.notify("resolved")[1]
            self.assertIn("[경고 해제]", message)
            self.assertIn("수집 상태 확인 필요", message)
            self.assertIn("→ 경고 해제", message)
            self.assertNotIn("정상으로", message)
            self.assertNotIn("복구", message)

    def test_recovery_across_restart_and_report_boundary(self):
        from app.incident_history import HISTORY_KEY, weekly_incidents

        self.assertEqual(self.notify("firing", False)[0], 503)
        self.assertNotIn(HISTORY_KEY, self.client.data)
        self.assertEqual(self.notify("firing")[0], 200)
        self.assertEqual(self.notify("firing"), (200, "duplicate suppressed"))
        self.alert["endsAt"] = self.end.isoformat()
        from app.incident_diagnostics import Snapshot
        self.fetch.return_value = Snapshot({"disk": 99})
        self.assertEqual(self.notify("resolved", False)[0], 503)
        self.assertEqual(weekly_incidents(self.client.data, self.start, self.end + timedelta(days=1))["resolved"], 0)
        status, message = self.notify("resolved")
        self.assertEqual(status, 200)
        self.assertEqual(self.notify("resolved"), (200, "duplicate suppressed"))
        self.assertEqual(self.fetch.call_count, 2)
        for stamp in (self.start, self.end):
            self.assertIn(stamp.astimezone(relay_main.PVC_BACKUP_TIME_ZONE).strftime("%Y-%m-%d %H:%M"), message)
        self.assertIn("소요 17분 4초", message)
        self.assertIn("발생 당시 추정 원인: 메모리 부족 가능성", message)
        self.assertNotIn("hidden-", message + self.client.data[HISTORY_KEY])
        before = weekly_incidents(self.client.data, self.start, self.end)
        self.assertEqual((before["firing"], before["resolved"], before["causes"]), (1, 0, {"메모리 부족": 1}))
        after = weekly_incidents(self.client.data, self.end, self.end + timedelta(days=1))
        self.assertEqual(after, {"firing": 0, "resolved": 1, "duration_seconds": 1024,
                                 "timed": 1, "causes": {}, "truncated": False})

    def test_corruption_and_write_failure_do_not_block_notifications(self):
        from app.incident_history import HISTORY_KEY, weekly_incidents

        write = self.client.patch_config_map

        def fail_history(namespace, name, data):
            if HISTORY_KEY in data:
                raise OSError("hidden-error")
            write(namespace, name, data)

        with self.assertLogs(level="WARNING") as logs:
            with patch.object(self.client, "patch_config_map", side_effect=fail_history):
                self.assertEqual(self.notify("firing")[0], 200)
                self.assertEqual(self.notify("firing"), (200, "duplicate suppressed"))
            self.client.data[HISTORY_KEY] = '{"rows":[{"codes":["hidden-injected"]}],"truncated_at":null}'
            with self.assertRaises(ValueError):
                weekly_incidents(self.client.data, self.start, self.end)
            self.assertEqual(self.notify("resolved")[0], 200)
        self.assertNotIn("hidden-", str(logs.output) + str(self.sent))

    def test_test_alerts_excluded_and_missing_timestamps_not_averaged(self):
        from app.incident_history import HISTORY_KEY, weekly_incidents

        self.alert = {"labels": {"alertname": "HostDiskNotificationTest"}}
        self.notify("firing")
        self.notify("resolved")
        self.assertNotIn(HISTORY_KEY, self.client.data)
        self.alert = {"fingerprint": "hidden-id", "startsAt": "invalid"}
        self.notify("firing")
        message = self.notify("resolved")[1]
        self.assertIn("수신 시각 포함", message)
        total = weekly_incidents(self.client.data, self.start, self.end + timedelta(days=1))
        self.assertEqual((total["firing"], total["resolved"], total["timed"]), (1, 1, 0))

    def test_missing_start_then_exact_repeat_and_new_outage(self):
        from app.incident_history import HISTORY_KEY, weekly_incidents

        del self.alert["startsAt"]
        with patch("app.alert_notifications.datetime") as clock:
            clock.now.return_value = self.start + timedelta(minutes=1)
            self.notify("firing")
        self.alert.update(startsAt=self.start.isoformat(), endsAt=self.end.isoformat())
        self.assertIn("메모리 부족 가능성", self.notify("resolved")[1])
        self.client.data.pop(relay_main.CONFIGMAP_ALERT_STATE_KEY)
        self.notify("resolved")
        self.alert["startsAt"] = (self.end + timedelta(minutes=1)).isoformat()
        self.notify("firing")
        self.assertEqual(len(json.loads(self.client.data[HISTORY_KEY])["rows"]), 2)
        total = weekly_incidents(self.client.data, self.start, self.end + timedelta(hours=1))
        self.assertEqual((total["firing"], total["resolved"], total["timed"]), (2, 1, 1))

    def test_delayed_recovery_does_not_close_newer_incident(self):
        from app.incident_history import HISTORY_KEY

        current = self.end + timedelta(minutes=10)
        for missing in ("firing", "resolved"):
            with self.subTest(missing=missing):
                self.client.data.clear()
                self.alert = {"fingerprint": "hidden-id"}
                if missing != "firing":
                    self.alert["startsAt"] = current.isoformat()
                with patch("app.alert_notifications.datetime") as clock:
                    clock.now.return_value = current
                    self.notify("firing")
                self.alert = {"fingerprint": "hidden-id", "endsAt": self.end.isoformat()}
                if missing != "resolved":
                    self.alert["startsAt"] = self.start.isoformat()
                message = self.notify("resolved")[1]
                self.assertNotIn("메모리 부족", message)
                older, newer = json.loads(self.client.data[HISTORY_KEY])["rows"]
                self.assertEqual((older["end"], older["codes"]), (self.end.isoformat(), []))
                self.assertEqual((newer["start"], newer["end"], newer["codes"]),
                                 (current.isoformat(), None, ["memory"]))

                self.assertEqual(self.notify("resolved"), (200, "duplicate suppressed"))
                self.alert = {"fingerprint": "hidden-id", "startsAt": current.isoformat(),
                              "endsAt": (current + timedelta(minutes=1)).isoformat()}
                self.assertEqual(self.notify("firing"), (200, "duplicate suppressed"))
                self.assertIn("메모리 부족", self.notify("resolved")[1])
                self.assertEqual(self.notify("resolved"), (200, "duplicate suppressed"))
                self.assertEqual(json.loads(self.client.data[HISTORY_KEY])["rows"][-1]["end"],
                                 self.alert["endsAt"])

    def test_trim_limit_age_and_preserve_unrelated_keys(self):
        from app.incident_history import (HISTORY_KEY, MAX_ROWS, MAX_BYTES, load_history, prepare_history,
                                          prune_history, save_history, weekly_incidents)

        self.client.data["other"] = "unchanged"
        keys = [str(index) for index in range(MAX_ROWS + 1)]
        history, _ = prepare_history(load_history(self.client, self.end), "firing",
                                     [self.alert] * len(keys), keys, ["cpu"], self.end)
        save_history(self.client, history, self.end)
        self.assertLessEqual(len(self.client.data[HISTORY_KEY].encode()), MAX_BYTES)
        total = weekly_incidents(self.client.data, self.start, self.end)
        self.assertEqual(total["firing"], MAX_ROWS)
        self.assertTrue(total["truncated"])
        prune_history(self.client, self.client.data, self.end + timedelta(days=14))
        self.assertEqual(json.loads(self.client.data[HISTORY_KEY]), {"rows": [], "truncated_at": None})
        self.assertEqual(self.client.data["other"], "unchanged")


class IncidentDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.client = PrometheusClient()
        self.relay = RelayService(
            alertmanager_auth_token="expected", k8s_client=FakeK8s(),
            prometheus_client=self.client, alert_callback=lambda msg: self.sent.append(msg) is None,
        )

    def notify(self, *names, status="firing", auth="Bearer expected"):
        return self.relay.handle_alert({
            "status": status, "alerts": [
                {"fingerprint": name, "labels": {"alertname": name, "instance": "hidden-target"},
                 "annotations": {"summary": "hidden-text"}} for name in names
            ],
        }, auth)

    @staticmethod
    def response(**signals):
        rows = [{"metric": {"signal": key, "instance": "hidden-target"}, "value": [123, value]}
                for key, value in signals.items()]
        return json.dumps({"status": "success", "data": {"resultType": "vector", "result": rows}}).encode()

    @patch("app.incident_diagnostics.urlopen")
    def test_fixed_query_once_for_multiple_batches_and_no_raw_data(self, request):
        from urllib.parse import parse_qs, urlsplit
        from app.incident_diagnostics import QUERY

        request.return_value.__enter__.return_value.read.return_value = self.response(
            cpu="92.23", memory="40", disk="95", restarts="4.1", unknown="hidden-label")
        names = ("N100DiskExhaustionPredicted", "PortalLatencyRegression", "PortalObservationGap",
                 "PortalUnavailable", "hidden-alert")
        self.assertEqual(self.notify(*names, auth="Bearer wrong")[0], 401)
        request.assert_not_called()
        self.assertEqual(self.notify(*names)[0], 200)
        self.assertEqual(len(self.sent), 2)
        for message in self.sent:
            for expected in ("CPU(5분) 92.2%", "메모리 40.0%", "Windows C: 디스크 사용률 95.0%", "약 4회",
                             "추정 원인: CPU 과부하·디스크 공간 부족·서비스 반복 재시작 가능성"):
                self.assertIn(expected, message)
            self.assertNotIn("hidden-", message)
        for title in ("디스크 공간 소진 예상", "Portal 응답 속도 저하", "서비스 관측 공백"):
            self.assertIn(title, self.sent[0])
        self.assertEqual(self.notify(*names), (200, "duplicate suppressed"))
        self.assertEqual(self.notify(*names, status="resolved")[0], 200)
        self.assertEqual(self.notify("HostDiskNotificationTest")[0], 200)
        for message in self.sent[2:]:
            self.assertNotIn("추정 원인", message)
        request.assert_called_once()
        url = request.call_args.args[0]
        self.assertEqual(url.split("?")[0], PROMETHEUS_API_URL + "/api/v1/query")
        self.assertEqual(parse_qs(urlsplit(url).query), {"query": [QUERY], "timeout": ["400ms"]})
        self.assertNotIn("hidden-", QUERY)
        for metric in ("available_bytes", "capacity_bytes", "collection_ok", "sample_timestamp_seconds"):
            self.assertIn('personal_server_host_disk_' + metric + '{host="windows",volume="C:"}', QUERY)
        self.assertIn("== 1", QUERY)
        self.assertIn(">= 0) <= 2100", QUERY)
        self.assertLessEqual(request.call_args.kwargs["timeout"], 0.5)

    @patch("app.incident_diagnostics.urlopen")
    def test_pressure_warnings_report_stalls_without_forwarding_labels(self, request):
        request.return_value.__enter__.return_value.read.return_value = self.response(
            memory_psi="2.3", io_psi="14", memory="86")
        status, message = self.notify("N100MemoryPressureWarning", "N100DiskIOPressureWarning",
                                      "N100SwapSurgeWarning", "N100HealthLatencyWarning")
        self.assertEqual(status, 200)
        for part in ("메모리 사전 경보", "디스크 입출력 사전 경보", "메모리 2.3% · 입출력 14.0%",
                     "스왑 급증 사전 경보", "Portal 응답 지연 사전 경보", "256 MiB", "0.5초",
                     "메모리 대기 증가·디스크 입출력 지연 가능성"):
            self.assertIn(part, message)
        self.assertNotIn("hidden-", message)

    @patch("app.incident_diagnostics.urlopen")
    def test_restart_cause_is_scoped_to_the_exact_container_and_never_inferred_from_exit_code(self, request):
        from app.incident_diagnostics import QUERY
        self.assertIn("increase(kube_pod_container_status_restarts_total", QUERY)
        self.assertIn("[15m]) > 0", QUERY)
        self.assertIn("time() - kube_pod_container_status_last_terminated_timestamp", QUERY)
        self.assertIn(">= 0) < 900", QUERY)
        identity = dict(namespace="personal-server", pod="hidden-pod", uid="hidden-id", container="portal-web")
        labels = dict(identity, alertname="PodRestartIncrease")
        rows = [
            {"metric": dict(identity, signal="reason", reason="OOMKilled"), "value": [123, "1"]},
            {"metric": dict(identity, signal="exit"), "value": [123, "137"]},
            {"metric": dict(identity, uid="new", signal="reason", reason="hidden-reason"), "value": [123, "1"]},
            {"metric": dict(identity, uid="new", signal="exit"), "value": [123, "137"]},
        ]
        request.return_value.__enter__.return_value.read.return_value = json.dumps({
            "status": "success", "data": {"resultType": "vector", "result": rows}
        }).encode()
        alerts = [{"labels": labels}, {"labels": dict(labels, uid="new")}, {"labels": dict(labels, container="sidecar")}]
        status, message = self.relay.handle_alert({"status": "firing", "alerts": alerts}, "Bearer expected")
        self.assertEqual(status, 200)
        self.assertEqual(message.count("OOMKilled"), 1)
        self.assertIn("원인 확인 필요 · 종료 코드 137", message)
        self.assertIn("최근 15분 마지막 종료: 원인 확인 필요\n", message)
        self.assertNotIn("hidden-", message)
        self.assertNotIn("hidden-", request.call_args.args[0])
        _, recovery = self.relay.handle_alert({"status": "resolved", "alerts": alerts}, "Bearer expected")
        self.assertNotIn("마지막 종료", recovery)
        request.assert_called_once()

    @patch("app.incident_diagnostics.urlopen")
    def test_invalid_or_missing_samples_never_imply_normal_or_cause(self, request):
        request.return_value.__enter__.return_value.read.return_value = self.response(
            cpu="NaN", memory="101", disk="3", restarts="-4")
        status, message = self.notify("PortalUnavailable")
        self.assertEqual(status, 200)
        self.assertIn("Windows C: 디스크 사용률 3.0%", message)
        for label in ("CPU(5분)", "메모리", "재시작(15분)", "추정 원인:"):
            self.assertIn(label + " 확인 필요", message)

    @patch("app.incident_diagnostics.urlopen")
    def test_unavailable_prometheus_still_delivers_original_and_deduplicates(self, request):
        request.side_effect = [TimeoutError("hidden-error"), ValueError("hidden-payload")]
        for name in ("PortalUnavailable", "PodRestartIncrease"):
            status, message = self.notify(name)
            self.assertEqual(status, 200)
            self.assertTrue(message.startswith("[장애 감지]"))
            self.assertIn("추정 원인: 확인 필요", message)
            self.assertNotIn("hidden-", message)
            self.assertEqual(self.notify(name), (200, "duplicate suppressed"))
        self.assertTrue(self.relay.is_healthy())
        self.assertEqual(len(self.sent), 2)

    def test_slow_fetch_is_bounded_and_does_not_spawn_more_workers(self):
        from app import incident_diagnostics

        release = threading.Event()
        def slow_fetch():
            release.wait(3)
            return {"cpu": 90}

        with patch.object(self.client, "incident_snapshot", side_effect=slow_fetch) as fetch, \
                patch.object(incident_diagnostics, "_WAIT_SECONDS", 0.05):
            try:
                for name in ("PortalUnavailable", "PodRestartIncrease"):
                    self.assertIn("CPU(5분) 확인 필요", self.notify(name)[1])
                fetch.assert_called_once()
            finally:
                release.set()
                self.assertTrue(incident_diagnostics._SLOT.acquire(timeout=1))
                incident_diagnostics._SLOT.release()


class RelayServiceTest(unittest.TestCase):
    def test_quarterly_audit_saves_delivery_only_after_sending(self):
        run_id = "20260912T010203Z-reserved-audit"
        k8s = FakeQuarterlyAuditStatusK8s(
            {
                "run_id": run_id,
                "status": "passed",
                "completed_at": "2026-09-12T01:02:03Z",
                "health_audit": "passed",
                "backup_check": "passed",
                "recovery_lab": "passed",
            }
        )
        store = ConfigMapQuarterlyAuditDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
        )
        relay = RelayService(
            allowed_chat_id="123",
            k8s_client=k8s,
            prometheus_client=FakePrometheus(),
            quarterly_audit_delivery_store=store,
        )

        def send_message(_chat_id, _message):
            self.assertFalse(store.contains(run_id))
            return True

        self.assertTrue(relay.deliver_quarterly_audit_report(send_message))
        self.assertTrue(store.contains(run_id))

    def test_quarterly_audit_retries_after_post_send_state_write_failure_and_allows_duplicate(self):
        k8s = FakeQuarterlyAuditStatusK8s(
            {
                "run_id": "20260912T010203Z-reservation-failure",
                "status": "passed",
                "completed_at": "2026-09-12T01:02:03Z",
                "health_audit": "passed",
                "backup_check": "passed",
                "recovery_lab": "passed",
            }
        )
        store = FailOnceQuarterlyAuditDeliveryStore()
        relay = RelayService(
            allowed_chat_id="123",
            k8s_client=k8s,
            prometheus_client=FakePrometheus(),
            quarterly_audit_delivery_store=store,
        )
        telegram = SequencePollingTelegram([], [True, True])
        delays = []

        run_polling(relay, telegram, "123", max_cycles=2, sleep_fn=delays.append)

        self.assertTrue(relay.is_healthy())
        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertEqual(delays, [1])
        self.assertTrue(store.contains("20260912T010203Z-reservation-failure"))

    def test_quarterly_audit_failed_send_is_retried_by_polling_backoff(self):
        run_id = "20260912T010203Z-send-failure"
        k8s = FakeQuarterlyAuditStatusK8s(
            {
                "run_id": run_id,
                "status": "passed",
                "completed_at": "2026-09-12T01:02:03Z",
                "health_audit": "passed",
                "backup_check": "passed",
                "recovery_lab": "passed",
            }
        )
        store = ConfigMapQuarterlyAuditDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
        )
        relay = RelayService(
            allowed_chat_id="123",
            k8s_client=k8s,
            prometheus_client=FakePrometheus(),
            quarterly_audit_delivery_store=store,
        )
        telegram = SequencePollingTelegram([], [False, True])
        delays = []

        run_polling(relay, telegram, "123", max_cycles=2, sleep_fn=delays.append)

        self.assertTrue(store.contains(run_id))
        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertEqual(delays, [1])

    def test_quarterly_audit_delivery_state_keeps_only_bounded_recent_run_ids(self):
        k8s = FakeConfigMapK8s()
        store = ConfigMapQuarterlyAuditDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
        )

        for index in range(MAX_QUARTERLY_AUDIT_DELIVERED_RUN_IDS + 1):
            store.save(f"audit-{index}")

        persisted = json.loads(k8s.data["quarterly_audit_delivered_run_ids"])
        self.assertEqual(len(persisted), MAX_QUARTERLY_AUDIT_DELIVERED_RUN_IDS)
        self.assertEqual(persisted[0], "audit-1")
        self.assertTrue(store.contains(f"audit-{MAX_QUARTERLY_AUDIT_DELIVERED_RUN_IDS}"))
        self.assertFalse(store.contains("audit-0"))

    def test_quarterly_audit_report_delivers_safe_summaries_once_without_raw_report_values(self):
        reports = (
            (
                {
                    "run_id": "20260912T010203Z-audit",
                    "status": "passed",
                    "completed_at": "2026-09-12T01:02:03Z",
                    "health_audit": "passed",
                    "backup_check": "passed",
                    "recovery_lab": "passed",
                },
                "[월간 SRE 점검 완료]",
            ),
            (
                {
                    "run_id": "20260912T010203Z-failed-audit",
                    "status": "failed",
                    "completed_at": "2026-09-12T01:02:03Z",
                    "health_audit": "passed",
                    "backup_check": "failed",
                    "recovery_lab": "passed",
                },
                "[월간 SRE 점검 실패]",
            ),
        )
        for audit_data, heading in reports:
            with self.subTest(status=audit_data["status"]):
                k8s = FakeQuarterlyAuditStatusK8s(audit_data)
                telegram = FakePollingTelegram([])
                relay = RelayService(
                    allowed_chat_id="123",
                    k8s_client=k8s,
                    prometheus_client=FakePrometheus(),
                    quarterly_audit_delivery_store=ConfigMapQuarterlyAuditDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )

                run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                restarted_relay = RelayService(
                    allowed_chat_id="123",
                    k8s_client=k8s,
                    prometheus_client=FakePrometheus(),
                    quarterly_audit_delivery_store=ConfigMapQuarterlyAuditDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )
                run_polling(restarted_relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

                self.assertEqual(len(telegram.sent_messages), 1)
                message = telegram.sent_messages[0][1]
                self.assertIn(heading, message)
                self.assertNotIn("[분기 SRE 점검", message)
                self.assertIn("상태 점검: 통과", message)
                self.assertIn("백업 검증 상태: " + ("실패" if audit_data["backup_check"] == "failed" else "통과"), message)
                self.assertIn("격리 Pod 복구 훈련: 통과", message)
                self.assertNotIn(audit_data["run_id"], message)
                self.assertNotIn(audit_data["completed_at"], message)

    def test_quarterly_audit_accepts_complete_slo_summary_and_preserves_delivery_deduplication(self):
        for result, recorded, ok, unknown, label in (
            ("passed", "30", "30", "0", "통과"),
            ("failed", "30", "29", "0", "기준 미충족"),
            ("unobservable", "30", "29", "1", "판단 보류 (데이터 미관측 포함)"),
            # Stale, gapped, or future dates invalidate coverage despite all records being healthy.
            ("unobservable", "30", "30", "0", "판단 보류 (평가 기간 검증 미충족)"),
            ("unobservable", "30", "2", "0", "판단 보류 (평가 기간 검증 미충족)"),
            ("unobservable", "3", "3", "0", "판단 보류 (일일 기록 30일 미충족)"),
            ("unobservable", "3", "2", "1", "판단 보류 (일일 기록 30일 미충족, 데이터 미관측 포함)"),
            ("unobservable", "0", "0", "0", "판단 보류 (일일 기록 30일 미충족)"),
        ):
            with self.subTest(result=result, recorded=recorded, unknown=unknown):
                audit_data = {
                    "run_id": "20260912T010203Z-slo-audit",
                    "status": "passed",
                    "completed_at": "2026-09-12T01:02:03Z",
                    "health_audit": "passed", "backup_check": "passed", "recovery_lab": "passed",
                    "slo_evidence": result, "slo_days_recorded": recorded,
                    "slo_days_ok": ok, "slo_days_unobservable": unknown,
                }
                k8s = FakeQuarterlyAuditStatusK8s(audit_data)
                telegram = FakePollingTelegram([])
                relay = RelayService(
                    allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                    quarterly_audit_delivery_store=ConfigMapQuarterlyAuditDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )
                self.assertTrue(relay.deliver_quarterly_audit_report(telegram.send_message))
                relay.deliver_quarterly_audit_report(telegram.send_message)
                self.assertEqual(len(telegram.sent_messages), 1)
                message = telegram.sent_messages[0][1]
                self.assertIn("[월간 SRE 점검 완료]", message)
                self.assertIn(f"SLO 평가: {label}", message)
                self.assertIn(f"일일 기록 {recorded}/30일, 전체 상태 조건 충족 {ok}일, 데이터 미관측 {unknown}일", message)
                self.assertNotIn("관측 불가", message)
                self.assertIn("SLO는 과거 관측이며 계획된 백업 정지가 포함될 수 있습니다.", message)
                self.assertIn("현재 상태 점검과 별도입니다.", message)
                self.assertNotIn("계획 정지 후 가용 상태 복귀 확인", message)
                self.assertNotIn(audit_data["run_id"], message)
                self.assertNotIn(audit_data["completed_at"], message)
                if result != "passed":
                    self.assertNotIn("추가 조치 없음", message)

    def test_quarterly_current_health_failure_is_not_explained_away_by_historical_slo(self):
        for slo_result, ok, criteria in (("passed", "30", "freshness_1800"),
                                         ("failed", "29", "freshness_1800"),
                                         ("unobservable", "2", "mixed"),
                                         ("unobservable", "30", "freshness_1800")):
            with self.subTest(slo_result=slo_result, criteria=criteria):
                data = {"run_id": "20261021T010203Z-health-failed", "status": "failed",
                        "completed_at": "2026-10-21T01:02:03Z", "health_audit": "failed",
                        "backup_check": "passed", "recovery_lab": "passed", "slo_evidence": slo_result,
                        "slo_days_recorded": "30", "slo_days_ok": ok, "slo_days_unobservable": "0",
                        "slo_criteria": criteria, "slo_evidence_reason": "none"}
                report = relay_main._read_quarterly_audit_report(FakeQuarterlyAuditStatusK8s(data))
                self.assertIsNotNone(report)
                message = relay_main._format_quarterly_audit_message(report)
                self.assertIn("[월간 SRE 점검 실패]", message)
                self.assertIn("상태 점검: 실패", message)
                self.assertIn("실패 항목이 있으면 운영 문서에 따라 확인 필요", message)
                self.assertIn(f"전체 상태 조건 충족 {ok}일", message)
                self.assertIn("계획된 백업 정지가 포함될 수 있습니다.", message)
                self.assertNotIn("추가 조치 없음", message)
                self.assertNotIn("계획 정지 후 가용 상태 복귀 확인", message)

    def test_quarterly_audit_unknown_counts_explain_failure_and_are_deduplicated(self):
        for reason, explanation in (("read_failed", "증적 읽기 실패"), ("invalid_records", "증적 형식 검증 실패"), ("not_collected", "집계 미실행")):
            with self.subTest(reason=reason):
                report = {
                    "run_id": "20261019T010203Z-audit", "status": "passed",
                    "completed_at": "2026-10-19T01:02:03Z", "health_audit": "passed",
                    "backup_check": "passed", "recovery_lab": "passed", "slo_evidence": "unobservable",
                    "slo_days_recorded": "unknown", "slo_days_ok": "unknown",
                    "slo_days_unobservable": "unknown", "slo_evidence_reason": reason,
                }
                k8s = FakeQuarterlyAuditStatusK8s(report)
                telegram = FakePollingTelegram([])
                relay = RelayService(allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                    quarterly_audit_delivery_store=ConfigMapQuarterlyAuditDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP))
                self.assertTrue(relay.deliver_quarterly_audit_report(telegram.send_message))
                relay.deliver_quarterly_audit_report(telegram.send_message)
                self.assertEqual(len(telegram.sent_messages), 1)
                message = telegram.sent_messages[0][1]
                self.assertIn(explanation, message)
                self.assertIn(f"SLO 평가: 판단 보류 ({explanation})", message)
                self.assertIn("일수: 확인 불가", message)
                self.assertNotIn("일일 기록 0/30", message)
                self.assertNotIn("데이터 미관측 0일", message)
                self.assertNotIn("추가 조치 없음", message)

    def test_quarterly_audit_mixed_criteria_are_visible_and_not_full_period_pass(self):
        report = {"run_id": "20261019T010203Z-mixed", "status": "passed",
                  "completed_at": "2026-10-19T01:02:03Z", "health_audit": "passed",
                  "backup_check": "passed", "recovery_lab": "passed", "slo_evidence": "unobservable",
                  "slo_days_recorded": "30", "slo_days_ok": "30", "slo_days_unobservable": "0",
                  "slo_evidence_reason": "none", "slo_criteria": "mixed"}
        client = FakeQuarterlyAuditStatusK8s(report)
        checked = relay_main._read_quarterly_audit_report(client)
        self.assertIsNotNone(checked)
        message = relay_main._format_quarterly_audit_message(checked)
        self.assertIn("15분·30분 혼합", message)
        self.assertIn("SLO 평가: 판단 보류 (동일 기준 30일 미충족)", message)
        self.assertIn("일일 기록 30/30일, 전체 상태 조건 충족 30일, 데이터 미관측 0일", message)
        self.assertNotIn("관측 불가", message)
        self.assertNotIn("추가 조치 없음", message)
        for recorded, ok, unknown, pending in (
            ("30", "2", "0", "동일 기준 30일 미충족"),
            ("30", "28", "1", "동일 기준 30일 미충족, 데이터 미관측 포함"),
            ("3", "2", "1", "동일 기준 30일 미충족, 일일 기록 30일 미충족, 데이터 미관측 포함"),
        ):
            with self.subTest(recorded=recorded, ok=ok, unknown=unknown):
                combined_report = dict(report, slo_days_recorded=recorded, slo_days_ok=ok,
                                       slo_days_unobservable=unknown)
                checked = relay_main._read_quarterly_audit_report(FakeQuarterlyAuditStatusK8s(combined_report))
                self.assertIsNotNone(checked)
                message = relay_main._format_quarterly_audit_message(checked)
                self.assertIn(f"SLO 평가: 판단 보류 ({pending})", message)
                self.assertIn(f"일일 기록 {recorded}/30일, 전체 상태 조건 충족 {ok}일, 데이터 미관측 {unknown}일", message)
                self.assertNotIn("관측 불가", message)
        client.audit_data["slo_evidence"] = "passed"
        self.assertIsNone(relay_main._read_quarterly_audit_report(client))

    def test_quarterly_audit_rejects_partial_unknown_and_malformed_slo_summaries(self):
        valid = {
            "run_id": "20260912T010203Z-slo-audit", "status": "passed",
            "completed_at": "2026-09-12T01:02:03Z",
            "health_audit": "passed", "backup_check": "passed", "recovery_lab": "passed",
            "slo_evidence": "passed", "slo_days_recorded": "30",
            "slo_days_ok": "30", "slo_days_unobservable": "0",
        }
        invalid_reports = [{key: value for key, value in valid.items() if key != missing} for missing in valid]
        invalid_reports += [dict(valid, **change) for change in (
            {"records.json": "private-raw-record"}, {"slo_evidence": "private-raw-record"},
            {"slo_days_recorded": "31"}, {"slo_days_ok": "-1"}, {"slo_days_ok": "1.0"},
            {"slo_days_ok": "03"}, {"slo_days_ok": "３０"}, {"slo_days_ok": " 30"},
            {"slo_days_ok": 30}, {"slo_days_unobservable": "1"},
            {"slo_days_recorded": "29"}, {"slo_days_ok": "29"},
            {"slo_evidence": "failed"},
            {"slo_evidence_reason": "private-raw-record"},
            {"slo_evidence_reason": "read_failed"},
            {"slo_days_recorded": "unknown", "slo_evidence": "unobservable"},
            {"slo_evidence_reason": "none", "slo_days_recorded": "unknown"},
            {"slo_evidence_reason": "read_failed", "slo_evidence": "passed", "slo_days_recorded": "unknown", "slo_days_ok": "unknown", "slo_days_unobservable": "unknown"},
            {"slo_evidence": "unobservable", "slo_days_recorded": "29"},
            {"slo_evidence": "unobservable", "slo_days_unobservable": "1"},
            {"slo_evidence": "unobservable", "slo_days_recorded": "31"},
            {"slo_evidence": "failed", "slo_days_ok": "28", "slo_days_unobservable": "1"},
        )]
        for index, audit_data in enumerate(invalid_reports):
            with self.subTest(case=index):
                k8s = FakeQuarterlyAuditStatusK8s(audit_data)
                telegram = FakePollingTelegram([])
                relay = RelayService(
                    allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                    quarterly_audit_delivery_store=ConfigMapQuarterlyAuditDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )
                with self.assertLogs("app.main", level="WARNING") as captured:
                    relay.deliver_quarterly_audit_report(telegram.send_message)
                self.assertEqual(telegram.sent_messages, [])
                self.assertEqual(k8s.data, {})
                self.assertNotIn("private-raw-record", "\n".join(captured.output))

    def test_malformed_quarterly_audit_report_is_ignored_without_delivery_or_state_write(self):
        invalid_reports = (
            {"run_id": "20260912T010203Z-audit", "status": "passed", "completed_at": "2026-09-12T01:02:03Z", "health_audit": "passed", "backup_check": "passed"},
            {"run_id": "../../unsafe", "status": "passed", "completed_at": "2026-09-12T01:02:03Z", "health_audit": "passed", "backup_check": "passed", "recovery_lab": "passed"},
            {"run_id": "20260912T010203Z-audit", "status": "unexpected", "completed_at": "2026-09-12T01:02:03Z", "health_audit": "passed", "backup_check": "passed", "recovery_lab": "passed"},
            {"run_id": "20260912T010203Z-audit", "status": "passed", "completed_at": "2026-09-12T01:02:03Z", "health_audit": "unsafe;output", "backup_check": "passed", "recovery_lab": "passed"},
            {"run_id": "20260912T010203Z-audit", "status": "passed", "completed_at": "2026-09-12T01:02:03Z", "health_audit": "failed", "backup_check": "passed", "recovery_lab": "passed"},
            {"run_id": "20260912T010203Z-audit", "status": "failed", "completed_at": "2026-09-12T01:02:03Z", "health_audit": "passed", "backup_check": "passed", "recovery_lab": "passed"},
            {"run_id": "20260912T010203Z-audit", "status": "passed", "completed_at": "2026-9-12T01:02:03Z", "health_audit": "passed", "backup_check": "passed", "recovery_lab": "passed"},
            {"run_id": "20260912T010203Z-audit", "status": "passed", "completed_at": "2026-09-2T01:02:03Z", "health_audit": "passed", "backup_check": "passed", "recovery_lab": "passed"},
        )
        for audit_data in invalid_reports:
            with self.subTest(audit_data=audit_data):
                k8s = FakeQuarterlyAuditStatusK8s(audit_data)
                telegram = FakePollingTelegram([])
                relay = RelayService(
                    allowed_chat_id="123",
                    k8s_client=k8s,
                    prometheus_client=FakePrometheus(),
                    quarterly_audit_delivery_store=ConfigMapQuarterlyAuditDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )

                run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

                self.assertEqual(telegram.sent_messages, [])
                self.assertEqual(k8s.data, {})

    def test_disk_capacity_alerts_have_secret_free_korean_presentation(self):
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        for name, title in (("NodeDiskPressure", "노드 디스크 공간 압박"), ("PVCSpaceLow", "저장 공간 부족")):
            message = relay._format_alert("firing", [{"labels": {"alertname": name,
                "instance": "private-host", "node": "private-node", "persistentvolumeclaim": "private-volume"}}])
            self.assertIn(title, message)
            self.assertNotIn("private-host", message)
            self.assertNotIn("private-node", message)
            self.assertNotIn("private-volume", message)

    def test_trade_collection_alerts_identify_distinct_failures(self):
        relay = RelayService(k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        presentations = {
            "TradeCollectionMonitorUnavailable": "거래 수집 감시 응답 없음",
            "TradeCollectionApplyStale": "거래 결과지 서버 반영 지연",
            "TradeCollectionSourceStale": "MT4 원본 갱신 시각 누락 또는 지연",
        }
        for name, title in presentations.items():
            with self.subTest(name=name):
                message = relay._format_alert("firing", [{"labels": {
                    "alertname": name, "instance": "private-host",
                }}])
                self.assertIn(title, message)
                self.assertIn("대상: 자동매매 결과지", message)
                self.assertNotIn("private-host", message)

    def test_host_disk_alerts_use_fixed_presentations_without_external_metadata(self):
        relay = RelayService(k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        presentations = {
            "HostDiskSpaceLow": "Windows 호스트 디스크 가용 공간 부족",
            "HostDiskMetricsStale": "Windows 호스트 디스크 수집 중단",
        }
        for name, title in presentations.items():
            for status, heading in (("firing", "[장애 감지]"), ("resolved", "[복구 확인]")):
                with self.subTest(name=name, status=status):
                    message = relay._format_alert(status, [{
                        "labels": {"alertname": name, "instance": "private-host-address",
                                   "volume": "private-volume", "deployment": "portal-web",
                                   "injected": "arbitrary-label"},
                        "annotations": {"summary": "arbitrary-summary", "description": "arbitrary-description"},
                    }])
                    self.assertTrue(message.startswith(heading))
                    self.assertIn("문제: " + title, message)
                    self.assertIn("대상: Windows 호스트 디스크", message)
                    for forbidden in ("private-host-address", "private-volume", "arbitrary-label",
                                      "arbitrary-summary", "arbitrary-description", "대상: Portal"):
                        self.assertNotIn(forbidden, message)

    def test_host_disk_notification_test_has_test_only_firing_and_ended_headings(self):
        relay = RelayService(k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        alert = {"labels": {"alertname": "HostDiskNotificationTest", "instance": "private-host-address",
                            "volume": "private-volume", "injected": "portal-web"},
                 "annotations": {"summary": "arbitrary-summary"}}
        for status, heading in (("firing", "[알림 시험]"), ("resolved", "[알림 시험 종료]")):
            with self.subTest(status=status):
                message = relay._format_alert(status, [alert])
                self.assertTrue(message.startswith(heading))
                self.assertIn("Windows 호스트 디스크 알림 시험", message)
                self.assertIn("운영 장애가 아님", message)
                self.assertIn("대상: Windows 호스트 디스크", message)
                self.assertNotIn("정상으로 돌아왔습니다", message)
                for forbidden in ("private-host-address", "private-volume", "arbitrary-summary", "대상: Portal"):
                    self.assertNotIn(forbidden, message)

    def test_mixed_host_test_and_real_alerts_preserve_operational_heading(self):
        relay = RelayService(k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        test = {"labels": {"alertname": "HostDiskNotificationTest"}}
        real = {"labels": {"alertname": "HostDiskSpaceLow"}}
        for status, heading in (("firing", "[장애 감지]"), ("resolved", "[복구 확인]")):
            for alerts in ([test, real], [real, test], [test] * relay_main.MAX_ALERT_ITEMS + [real]):
                with self.subTest(status=status, real_first=alerts[0] is real, count=len(alerts)):
                    message = relay._format_alert(status, alerts)
                    self.assertTrue(message.startswith(heading))
                    self.assertIn("Windows 호스트 디스크 알림 시험", message)
                    self.assertIn("운영 장애가 아님", message)

    def test_host_disk_test_failed_callback_retries_before_persisting_and_deduplicates_resolve(self):
        k8s = FakeConfigMapK8s()
        store = ConfigMapAlertStateStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
        deliveries = []
        responses = iter((False, True, False, True))

        def callback(message):
            deliveries.append(message)
            return next(responses)

        relay = RelayService(alertmanager_auth_token="expected", k8s_client=k8s,
                             prometheus_client=FakePrometheus(), alert_state_store=store,
                             alert_callback=callback)

        def request(status, authorization="Bearer expected"):
            body = json.dumps({"status": status, "alerts": [{"fingerprint": "host-disk-test-fixture",
                              "labels": {"alertname": "HostDiskNotificationTest"}}]}).encode()
            return handle_http_request(relay, method="POST", path="/alertmanager",
                                       authorization=authorization, content_length=str(len(body)), body=body)

        self.assertEqual(request("firing", "Bearer wrong"), (401, b"unauthorized\n"))
        self.assertEqual(deliveries, [])
        self.assertIsNone(store.load("host-disk-test-fixture"))
        with self.assertLogs("app.main", level="WARNING"):
            self.assertEqual(request("firing"), (503, b"delivery failed\n"))
        self.assertIsNone(store.load("host-disk-test-fixture"))
        self.assertEqual(request("firing")[0], 200)
        self.assertEqual(store.load("host-disk-test-fixture")[0], "firing")
        self.assertEqual(request("firing"), (200, b"duplicate suppressed\n"))
        with self.assertLogs("app.main", level="WARNING"):
            self.assertEqual(request("resolved"), (503, b"delivery failed\n"))
        self.assertEqual(store.load("host-disk-test-fixture")[0], "firing")
        self.assertEqual(request("resolved")[0], 200)
        self.assertEqual(store.load("host-disk-test-fixture")[0], "resolved")
        restarted = ConfigMapAlertStateStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
        self.assertEqual(restarted.load("host-disk-test-fixture")[0], "resolved")
        self.assertEqual(request("resolved"), (200, b"duplicate suppressed\n"))
        self.assertEqual(len(deliveries), 4)
        self.assertTrue(all(message.startswith("[알림 시험]") for message in deliveries[:2]))
        self.assertTrue(all(message.startswith("[알림 시험 종료]") for message in deliveries[2:]))

    def test_news_collection_alert_has_korean_secret_free_presentation(self):
        relay = RelayService(
            allowed_chat_id="123",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
        )
        message = relay._format_alert(
            "firing",
            [
                {
                    "labels": {
                        "alertname": "NewsCollectionStale",
                        "job": "compose-crawler",
                        "instance": "172.17.0.1:18001",
                    }
                }
            ],
        )
        self.assertTrue(message.startswith("[뉴스 수집 지연]\n"))
        self.assertIn("뉴스 수집 지연 또는 실패", message)
        self.assertIn("최신 뉴스가 갱신되지 않을 수 있음", message)
        self.assertIn("대상: News Hub 뉴스 수집기", message)
        self.assertIn("상태: 다음 수집 상태를 확인 중입니다.", message)
        self.assertNotIn("상태: 자동 복구를 확인 중입니다.", message)
        self.assertNotIn("crawler-worker", message)
        self.assertNotIn("compose-crawler", message)
        self.assertNotIn("172.17.0.1", message)
        self.assertNotIn("token", message.lower())
        self.assertNotIn("http", message.lower())

        resolved_message = relay._format_alert(
            "resolved",
            [{"labels": {"alertname": "NewsCollectionStale"}}],
        )
        self.assertTrue(resolved_message.startswith("[뉴스 수집 경고 해제]\n"))
        self.assertIn("상태: 수집 지연 경고 조건이 해제됐습니다.", resolved_message)
        mixed_message = relay._format_alert("firing", [
            {"labels": {"alertname": "NewsCollectionStale"}},
            {"labels": {"alertname": "PortalUnavailable"}},
        ])
        self.assertTrue(mixed_message.startswith("[장애 감지]\n"))
        self.assertIn("뉴스 수집 지연 또는 실패", mixed_message)
        self.assertIn("Portal 접속 불가", mixed_message)

    def test_absent_or_unreadable_backup_status_configmap_keeps_relay_healthy(self):
        for error in (
            HTTPError("https://kubernetes.invalid/backup-status", 404, "not found", None, None),
            OSError("forbidden"),
        ):
            with self.subTest(error=type(error).__name__):
                k8s = UnavailableBackupStatusK8s(error)
                relay = RelayService(
                    allowed_chat_id="123",
                    k8s_client=k8s,
                    prometheus_client=FakePrometheus(),
                    backup_delivery_store=ConfigMapBackupDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )

                run_polling(relay, FakePollingTelegram([]), "123", max_cycles=1, sleep_fn=lambda _: None)
                status, body = handle_http_request(relay, method="GET", path="/healthz")

                self.assertTrue(relay.is_healthy())
                self.assertEqual((status, body), (200, b"ok\n"))

    def test_backup_delivery_state_keeps_only_bounded_recent_run_ids(self):
        k8s = FakeConfigMapK8s()
        store = ConfigMapBackupDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)

        for index in range(MAX_BACKUP_DELIVERED_RUN_IDS + 1):
            store.save(f"run-{index}")

        persisted = json.loads(k8s.data["backup_delivered_run_ids"])
        self.assertEqual(len(persisted), MAX_BACKUP_DELIVERED_RUN_IDS)
        self.assertEqual(persisted[0], "run-1")
        self.assertTrue(store.contains(f"run-{MAX_BACKUP_DELIVERED_RUN_IDS}"))
        self.assertFalse(store.contains("run-0"))

    def test_backup_report_delivers_each_allowed_status_once_and_persists_run_id(self):
        returned = "\nPortal: 백업을 위한 계획 정지 후 가용 상태 복귀 확인\n복귀 확인은 백업 완료 시각 기준입니다."
        unconfirmed = "\n구분: 계획 정지 정상 종료 확인 전 또는 서비스 상태 별도 확인 필요"
        expected_messages = {
            "completed": "[백업 완료]\n상태: 암호화 백업과 복원 검증을 완료했습니다.\n대상: Portal 데이터" + returned,
            "unchanged": "[백업 확인] 변경 없음\n상태: 백업 대상에 변경이 없습니다.\n대상: Portal 데이터" + returned,
            "failed": "[백업 실패]\n상태: 백업 실행에 실패했습니다.\n대상: Portal 데이터" + unconfirmed,
            "restore_failed": "[복원 검증 실패]\n상태: 백업의 복원 검증에 실패했습니다.\n대상: Portal 데이터" + unconfirmed,
        }
        for status, expected_message in expected_messages.items():
            with self.subTest(status=status):
                k8s = FakeBackupStatusK8s(
                    {
                        "run_id": f"20260905T010203Z-{status}",
                        "status": status,
                        "completed_at": "2026-09-05T01:02:03Z",
                        "stage": status if status in {"completed", "unchanged"} else "restore-verify",
                    }
                )
                telegram = FakePollingTelegram([])
                relay = RelayService(
                    allowed_chat_id="123",
                    k8s_client=k8s,
                    prometheus_client=FakePrometheus(),
                    backup_delivery_store=ConfigMapBackupDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )

                run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                restarted_relay = RelayService(
                    allowed_chat_id="123",
                    k8s_client=k8s,
                    prometheus_client=FakePrometheus(),
                    backup_delivery_store=ConfigMapBackupDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )
                run_polling(restarted_relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

                self.assertEqual(telegram.sent_messages, [("123", expected_message)])

    def test_backup_success_stage_contradictions_and_legacy_success_are_not_delivered(self):
        pairs = [(status, stage) for status in ("completed", "unchanged")
                 for stage in ("portal-readiness", "portal_readiness", "portal-health", "restore-verify")]
        pairs.extend((("completed", "unchanged"), ("unchanged", "completed"),
                      ("failed", "completed"), ("restore_failed", "unchanged")))
        for status, stage in pairs:
            with self.subTest(status=status, stage=stage):
                report = {"run_id": "20261021T010203Z-contradiction", "status": status,
                          "completed_at": "2026-10-21T01:02:03Z", "stage": stage}
                k8s = FakeBackupStatusK8s(report)
                store = ConfigMapBackupDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
                relay = RelayService(allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                                     backup_delivery_store=store)
                messages = []
                self.assertTrue(relay.deliver_backup_report(lambda chat, message: messages.append(message) or True))
                self.assertEqual(messages, [])
                self.assertFalse(store.contains(report["run_id"]))

    def test_backup_failures_distinguish_return_check_from_remote_restore_without_current_outage_claim(self):
        for stage in ("portal-readiness", "portal-rollout-timeout", "portal-rollout-command", "portal-health",
                      "remote-restore", "restore-validation", "restore-verify"):
            with self.subTest(stage=stage):
                k8s = FakeBackupStatusK8s({"run_id": "20261021T010203Z-failed", "status": "restore_failed",
                                          "completed_at": "2026-10-21T01:02:03Z", "stage": stage})
                relay = RelayService(allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                    backup_delivery_store=ConfigMapBackupDeliveryStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP))
                messages = []
                relay.deliver_backup_report(lambda chat, message: messages.append(message) or True)
                relay.deliver_backup_report(lambda chat, message: messages.append(message) or True)
                self.assertEqual(len(messages), 1)
                self.assertIn("[Portal 복귀 확인 실패]" if stage.startswith("portal-") else "[복원 검증 실패]", messages[0])
                self.assertIn("서비스 상태 별도 확인 필요", messages[0])
                self.assertNotIn("계획 정지 후 가용 상태 복귀 확인", messages[0])
                self.assertNotIn("Portal 접속 불가", messages[0])

    def test_sequence_missing_today_alerts_once_at_0300_kst_across_restart(self):
        self.assertTrue(hasattr(RelayService, "deliver_pvc_backup_sequence_alerts"))
        k8s = FakeSequenceK8s(sequence_state(run_date="2026-09-28"))
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )

        def relay(now):
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                sequence_delivery_store=store, now_fn=lambda: now,
            )

        before = datetime(2026, 9, 28, 17, 59, tzinfo=timezone.utc)
        due = datetime(2026, 9, 28, 18, 0, tzinfo=timezone.utc)
        run_polling(relay(before), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])
        run_polling(relay(due), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(due), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("03:00 KST", telegram.sent_messages[0][1])
        self.assertIn("정기 백업 시작이 확인되지", telegram.sent_messages[0][1])
        self.assertEqual(k8s.sequence_reads, [("personal-server", "pvc-backup-sequence-state")] * 3)

    def test_sequence_alerts_remain_inactive_until_activation_date(self):
        k8s = FakeSequenceK8s(sequence_state(
            status="blocked", current="book", results={"book": "skipped"},
            active_from="2026-09-30",
        ))
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_sequence_delivered_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 28, 16, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])
        del k8s.sequence_data["active_from"]
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])
        self.assertTrue(relay.is_healthy())

    def test_sequence_absent_state_does_not_alert_before_activation(self):
        k8s = FakeSequenceK8s()
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_sequence_delivered_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 28, 16, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])

    def test_sequence_state_deleted_after_activation_alerts_once_across_restart(self):
        k8s = FakeSequenceK8s(sequence_state(
            results={service: "skipped" for service in ("portal", "book", "youtube", "crawler")},
        ))
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )
        now = datetime(2026, 9, 28, 15, 35, tzinfo=timezone.utc)

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                sequence_delivery_store=store, now_fn=lambda: now,
            )

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])
        self.assertEqual(k8s.data["pvc_backup_sequence_active_from"], "2026-09-29")
        k8s.sequence_data = None
        now = datetime(2026, 9, 28, 16, 1, tzinfo=timezone.utc)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("순차 백업 상태 확인 불가", telegram.sent_messages[0][1])

    def test_sequence_empty_state_after_activation_alerts_missing_state(self):
        k8s = FakeSequenceK8s(sequence_state())
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_sequence_delivered_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 28, 16, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        k8s.sequence_data = {}
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("순차 백업 상태 확인 불가", telegram.sent_messages[0][1])

    def test_sequence_explicit_deactivation_clears_activation_history_without_alert(self):
        k8s = FakeSequenceK8s(sequence_state())
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )
        now = datetime(2026, 9, 28, 15, 35, tzinfo=timezone.utc)

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                sequence_delivery_store=store, now_fn=lambda: now,
            )

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(k8s.data["pvc_backup_sequence_active_from"], "2026-09-29")
        del k8s.sequence_data["active_from"]
        k8s.sequence_data["deactivated_at"] = "2026-09-28T15:45:00Z"
        now = datetime(2026, 9, 28, 16, 5, tzinfo=timezone.utc)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertNotIn("pvc_backup_sequence_active_from", k8s.data)
        self.assertEqual(telegram.sent_messages, [])
        k8s.sequence_data = None
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])

    def test_sequence_deactivation_preserves_undelivered_blocked_failure_after_midnight(self):
        data = sequence_state(
            run_date="2026-09-29", status="blocked", current="book",
            results={"portal": "passed", "book": "failed_before_runner", "youtube": "skipped", "crawler": "skipped"},
        )
        del data["active_from"]
        data["deactivated_at"] = "2026-09-29T15:05:00Z"
        k8s = FakeSequenceK8s(data)
        k8s.data["pvc_backup_sequence_active_from"] = "2026-09-29"
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                sequence_delivery_store=store,
                now_fn=lambda: datetime(2026, 9, 29, 16, 5, tzinfo=timezone.utc),
            )

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertNotIn("pvc_backup_sequence_active_from", k8s.data)
        self.assertEqual(len(telegram.sent_messages), 2)
        messages = [message for _, message in telegram.sent_messages]
        self.assertTrue(any("Book Memo" in message and "실행 전 실패" in message for message in messages))
        self.assertTrue(any("Book Memo" in message and "순차 백업 중단" in message for message in messages))
        self.assertFalse(any("건너뜀" in message or "미실행" in message for message in messages))
        self.assertTrue(all(run_id.startswith("2026-09-29-") for run_id in json.loads(
            k8s.data["pvc_backup_sequence_delivered_ids"])))

    def test_sequence_deactivation_preserves_undelivered_completed_results(self):
        data = sequence_state(
            status="completed", current="none",
            results={"portal": "passed", "book": "failed_before_runner", "youtube": "skipped", "crawler": "passed"},
        )
        del data["active_from"]
        data["deactivated_at"] = "2026-09-28T16:00:00+00:00"
        k8s = FakeSequenceK8s(data)
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_sequence_delivered_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 28, 16, 5, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertTrue(any("Book Memo" in message and "실행 전 실패" in message
                            for _, message in telegram.sent_messages))
        self.assertTrue(any("YouTube Memo" in message and "건너뜀" in message
                            for _, message in telegram.sent_messages))

    def test_sequence_missing_activation_field_without_deactivation_keeps_missing_state_alert(self):
        k8s = FakeSequenceK8s(sequence_state())
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )
        now = datetime(2026, 9, 28, 15, 35, tzinfo=timezone.utc)

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                sequence_delivery_store=store, now_fn=lambda: now,
            )

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        del k8s.sequence_data["active_from"]
        now = datetime(2026, 9, 28, 16, 5, tzinfo=timezone.utc)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(k8s.data["pvc_backup_sequence_active_from"], "2026-09-29")
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("순차 백업 상태 확인 불가", telegram.sent_messages[0][1])

    def test_sequence_reactivation_uses_current_activation_date_over_recorded_date(self):
        k8s = FakeSequenceK8s(sequence_state(
            run_date="2026-09-28", active_from="2026-09-30",
        ))
        k8s.data["pvc_backup_sequence_active_from"] = "2026-09-29"
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_sequence_delivered_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 28, 16, 5, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])
        self.assertEqual(k8s.data["pvc_backup_sequence_active_from"], "2026-09-30")

    def test_sequence_deactivation_marker_without_run_state_clears_history(self):
        k8s = FakeSequenceK8s(sequence_state())
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_sequence_delivered_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 28, 16, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        k8s.sequence_data = {"deactivated_at": "2026-09-28T16:00:00+00:00"}
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertTrue(relay.is_healthy())
        self.assertNotIn("pvc_backup_sequence_active_from", k8s.data)
        self.assertEqual(telegram.sent_messages, [])

    def test_sequence_installed_empty_state_is_healthy_and_activation_only_can_detect_missed_run(self):
        k8s = FakeSequenceK8s({})
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=store,
            now_fn=lambda: datetime(2026, 9, 28, 18, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertTrue(relay.is_healthy())
        self.assertEqual(telegram.sent_messages, [])
        k8s.sequence_data["active_from"] = "2026-09-29"
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("정기 백업 시작이 확인되지", telegram.sent_messages[0][1])

    def test_sequence_stale_running_current_alerts_once_after_4h15m(self):
        k8s = FakeSequenceK8s(sequence_state(updated_at="2026-09-28T15:30:00Z"))
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )

        def relay(now):
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                sequence_delivery_store=store, now_fn=lambda: now,
            )

        before = datetime(2026, 9, 28, 19, 44, tzinfo=timezone.utc)
        due = datetime(2026, 9, 28, 19, 45, tzinfo=timezone.utc)
        run_polling(relay(before), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])
        run_polling(relay(due), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(due), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("Portal", telegram.sent_messages[0][1])
        self.assertIn("장기 정지", telegram.sent_messages[0][1])

    def test_sequence_running_placeholder_skips_do_not_alert_until_terminal(self):
        k8s = FakeSequenceK8s(sequence_state(
            current="portal", results={service: "skipped" for service in ("portal", "book", "youtube", "crawler")},
        ))
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=store,
            now_fn=lambda: datetime(2026, 9, 28, 16, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])
        k8s.sequence_data = sequence_state(
            current="book", results={"portal": "passed", "book": "skipped", "youtube": "skipped", "crawler": "skipped"},
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])
        k8s.sequence_data = sequence_state(
            status="completed", current="none",
            results={"portal": "passed", "book": "passed", "youtube": "skipped", "crawler": "skipped"},
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertTrue(all("건너뜀" in message for _, message in telegram.sent_messages))

    def test_sequence_blocked_placeholder_skips_only_alerts_blocked_current(self):
        k8s = FakeSequenceK8s(sequence_state(
            status="blocked", current="portal",
            results={service: "skipped" for service in ("portal", "book", "youtube", "crawler")},
        ))
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_sequence_delivered_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 28, 16, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("순차 백업 중단", telegram.sent_messages[0][1])
        self.assertNotIn("건너뜀", telegram.sent_messages[0][1])

    def test_sequence_reports_pre_runner_results_and_blocked_current_once(self):
        self.assertTrue(hasattr(RelayService, "deliver_pvc_backup_sequence_alerts"))
        k8s = FakeSequenceK8s(sequence_state(
            status="blocked", current="youtube",
            results={"portal": "passed", "book": "failed_before_runner", "youtube": "skipped", "crawler": "runner_failed"},
        ))
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_sequence_delivered_ids",
        )

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                sequence_delivery_store=store,
                now_fn=lambda: datetime(2026, 9, 28, 16, 5, tzinfo=timezone.utc),
            )

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 2)
        messages = [message for _, message in telegram.sent_messages]
        self.assertTrue(any("Book Memo" in message and "실행 전 실패" in message for message in messages))
        self.assertTrue(any("YouTube Memo" in message and "순차 백업 중단" in message for message in messages))
        self.assertFalse(any("건너뜀" in message for message in messages))
        self.assertFalse(any("News Hub" in message for message in messages))
        self.assertNotIn("runner_failed", "\n".join(messages))

    def test_sequence_refresh_result_keeps_polling_healthy(self):
        for refresh in ("passed", "failed"):
            with self.subTest(refresh=refresh):
                data = sequence_state(status="completed", current="none",
                                      results={service: "passed" for service in ("portal", "book", "youtube", "crawler")})
                data["portal_evidence_refresh"] = refresh
                k8s = FakeSequenceK8s(data)
                telegram = FakePollingTelegram([])
                relay = RelayService(
                    allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                    sequence_delivery_store=ConfigMapBackupDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                        storage_key="pvc_backup_sequence_delivered_ids"),
                    now_fn=lambda: datetime(2026, 9, 28, 16, 5, tzinfo=timezone.utc),
                )
                run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                self.assertTrue(relay.is_healthy())
                self.assertEqual(handle_http_request(relay, method="GET", path="/healthz"), (200, b"ok\n"))
                self.assertEqual(telegram.sent_messages, [])

    def test_sequence_refresh_result_rejects_invalid_and_unknown_fields(self):
        for extra in ({"portal_evidence_refresh": "running"}, {"portal_evidence_refresh": ""},
                      {"portal_evidence_refresh": True}, {"portal_evidence_refresh": None},
                      {"portal_evidence_refresh": "passed", "unexpected": "passed"}):
            with self.subTest(extra=extra):
                data = sequence_state()
                data.update(extra)
                with self.assertRaises(ValueError):
                    relay_main._read_pvc_backup_sequence_state(FakeSequenceK8s(data))

    def test_sequence_retention_failure_alert_preserves_backup_success_meaning(self):
        k8s = FakeSequenceK8s(sequence_state(
            status="completed", current="none", results={"book": "retention_failed"},
        ))
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_sequence_delivered_ids"),
            now_fn=lambda: datetime(2026, 9, 28, 16, 5, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("[백업 정리 실패]", telegram.sent_messages[0][1])
        self.assertIn("새 백업·복원 검증은 성공", telegram.sent_messages[0][1])
        self.assertNotIn("새 복구 지점을 확인할 수 없습니다", telegram.sent_messages[0][1])

    def test_portal_retention_stage_failure_uses_cleanup_message(self):
        for stage in ("retention", "retention-cleanup"):
            with self.subTest(stage=stage):
                k8s = FakeBackupStatusK8s({"run_id": "20260905T010203Z-retention", "status": "failed",
                                          "completed_at": "2026-09-05T01:02:03Z", "stage": stage})
                relay = RelayService(
                    allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                    backup_delivery_store=ConfigMapBackupDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP))
                messages = []
                self.assertTrue(relay.deliver_backup_report(lambda chat, message: messages.append(message) or True))
                self.assertEqual(len(messages), 1)
                self.assertIn("[백업 정리 실패]", messages[0])
                self.assertNotIn("[백업 실패]", messages[0])
                self.assertIn("새 백업·복원 검증은 성공", messages[0])
                self.assertNotIn("계획 정지 후 가용 상태 복귀 확인", messages[0])

    def test_sequence_reader_rejects_malformed_fixed_state(self):
        self.assertTrue(hasattr(relay_main, "_read_pvc_backup_sequence_state"))
        valid = sequence_state()
        malformed = [
            {**valid, "run_date": "2026-9-29"},
            {**valid, "status": "other"},
            {**valid, "current": "secret"},
            {**valid, "updated_at": "2026-09-28T15:30:00"},
            {**valid, "updated_at": "2026-09-28 15:30:00Z"},
            {**valid, "updated_at": "2026-09-28T15:30:00+09:00"},
            {**valid, "results": '{"portal":"unexpected"}'},
            {**valid, "results": '{"secret":"passed"}'},
            {**valid, "results": "[]"},
            {**valid, "active_from": "2026-9-29"},
            {**valid, "active_from": None},
            {**valid, "deactivated_at": "2026-09-28T16:00:00Z"},
            {**{key: value for key, value in valid.items() if key != "active_from"},
             "deactivated_at": "2026-09-28T16:00:00+09:00"},
            {**valid, "extra": "unexpected"},
        ]
        for data in malformed:
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    relay_main._read_pvc_backup_sequence_state(FakeSequenceK8s(data))
        class MissingMetadata(FakeSequenceK8s):
            def get_config_map(self, namespace, name):
                config_map = super().get_config_map(namespace, name)
                config_map.pop("metadata", None)
                return config_map

        with self.assertRaises(ValueError):
            relay_main._read_pvc_backup_sequence_state(MissingMetadata(valid))
        for data in ({"active_from": None}, {"deactivated_at": None},
                     {"active_from": "2026-09-29", "deactivated_at": "2026-09-28T16:00:00Z"}):
            with self.subTest(partial_data=data), self.assertRaises(ValueError):
                relay_main._read_pvc_backup_sequence_state(FakeSequenceK8s(data))

    def test_sequence_reader_accepts_kubernetes_omitted_empty_data(self):
        class OmittedEmptyData(FakeSequenceK8s):
            def get_config_map(self, namespace, name):
                config_map = super().get_config_map(namespace, name)
                config_map.pop("data", None)
                return config_map

        state = relay_main._read_pvc_backup_sequence_state(OmittedEmptyData({}))
        self.assertEqual(state, {"active_from": None, "run_date": None,
                                 "deactivated_at": None})

    def test_missed_daily_backups_alert_once_after_grace_across_restart(self):
        schedules = {
            "book-pvc-backup": "0 4 * * *",
            "youtube-pvc-backup": "30 8 * * *",
            "crawler-pvc-backup": "0 13 * * *",
        }
        k8s = FakePvcJobK8s({
            name: scheduled_backup_cronjob(
                name, f"00000000-0000-4000-8000-00000000000{index}", schedule,
                last_schedule="2026-09-28T04:00:00Z",
            )
            for index, (name, schedule) in enumerate(schedules.items(), start=1)
        }, [])
        k8s.data["pvc_backup_monitor_active_from"] = "2026-09-29"
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_missed_ids",
        )
        telegram = FakePollingTelegram([])
        now = datetime(2026, 9, 29, 4, 31, tzinfo=timezone.utc)

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                missed_schedule_delivery_store=store, now_fn=lambda: now,
            )

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 3)
        self.assertTrue(all("백업 미실행" in message for _, message in telegram.sent_messages))
        self.assertEqual(len(json.loads(k8s.data["pvc_backup_missed_ids"])), 3)

    def test_missed_backup_check_waits_for_grace_and_skips_suspended_or_scheduled(self):
        cronjobs = {
            "book-pvc-backup": scheduled_backup_cronjob(
                "book-pvc-backup", "00000000-0000-4000-8000-000000000001", "0 4 * * *",
                last_schedule="2026-09-28T19:00:00Z",
            ),
            "youtube-pvc-backup": scheduled_backup_cronjob(
                "youtube-pvc-backup", "00000000-0000-4000-8000-000000000002", "30 8 * * *",
                suspend=True,
            ),
            "crawler-pvc-backup": scheduled_backup_cronjob(
                "crawler-pvc-backup", "00000000-0000-4000-8000-000000000003", "0 13 * * *",
                last_schedule="2026-09-28T04:00:00Z",
            ),
        }
        k8s = FakePvcJobK8s(cronjobs, [])
        k8s.data["pvc_backup_monitor_active_from"] = "2026-09-29"
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            missed_schedule_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_missed_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 29, 4, 29, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(telegram.sent_messages, [])

    def test_missed_backup_check_runs_immediately_after_relay_start(self):
        k8s = FakePvcJobK8s({
            name: scheduled_backup_cronjob(name, f"00000000-0000-4000-8000-00000000000{index}", schedule,
                                           last_schedule="2026-09-28T04:00:00Z")
            for index, (name, schedule) in enumerate((
                ("book-pvc-backup", "0 4 * * *"),
                ("youtube-pvc-backup", "30 8 * * *"),
                ("crawler-pvc-backup", "0 13 * * *"),
            ), start=1)
        }, [])
        k8s.data["pvc_backup_monitor_active_from"] = "2026-09-29"
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            missed_schedule_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_missed_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 29, 4, 31, tzinfo=timezone.utc),
        )
        with patch("app.main.time.monotonic", return_value=0):
            run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 3)

    def test_missed_monitor_matches_approved_production_cronjob_state(self):
        target = json.loads((REPO_ROOT / "infra/k8s/backup-automation/production-cronjob-state.json").read_text())
        cronjobs = {}
        for index, entry in enumerate(target["cronJobs"], start=1):
            cronjob = scheduled_backup_cronjob(
                entry["name"], f"00000000-0000-4000-8000-00000000000{index}", entry["schedule"],
                suspend=entry["suspend"], last_schedule="2026-09-28T04:00:00Z",
            )
            cronjob["spec"]["timeZone"] = entry["timeZone"]
            cronjob["spec"]["startingDeadlineSeconds"] = entry["startingDeadlineSeconds"]
            cronjobs[entry["name"]] = cronjob
        k8s = FakePvcJobK8s(cronjobs, [])
        k8s.data["pvc_backup_monitor_active_from"] = "2026-09-29"
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            missed_schedule_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_missed_ids",
            ),
            now_fn=lambda: datetime(2026, 9, 29, 4, 31, tzinfo=timezone.utc),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertTrue(relay.is_healthy())
        self.assertEqual(len(telegram.sent_messages), sum(not entry["suspend"] for entry in target["cronJobs"]))

    def test_missed_backup_from_previous_day_is_detected_after_restart(self):
        cronjobs = {
            name: scheduled_backup_cronjob(name, f"00000000-0000-4000-8000-00000000000{index}", schedule,
                                           last_schedule="2026-09-26T19:00:00Z")
            for index, (name, schedule) in enumerate((
                ("book-pvc-backup", "0 4 * * *"),
                ("youtube-pvc-backup", "30 8 * * *"),
                ("crawler-pvc-backup", "0 13 * * *"),
            ), start=1)
        }
        k8s = FakePvcJobK8s(cronjobs, [])
        missed = _read_pvc_backup_missed_schedules(
            k8s, datetime(2026, 9, 29, 3, 59, tzinfo=timezone.utc), date(2026, 9, 28)
        )
        self.assertIn(("book", "2026-09-28"), missed)

    def test_first_monitor_start_does_not_retroactively_alert_suspended_history(self):
        cronjobs = {
            name: scheduled_backup_cronjob(name, f"00000000-0000-4000-8000-00000000000{index}", schedule)
            for index, (name, schedule) in enumerate((
                ("book-pvc-backup", "0 4 * * *"),
                ("youtube-pvc-backup", "30 8 * * *"),
                ("crawler-pvc-backup", "0 13 * * *"),
            ), start=1)
        }
        k8s = FakePvcJobK8s(cronjobs, [])
        telegram = FakePollingTelegram([])

        def relay(now):
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                missed_schedule_delivery_store=ConfigMapBackupDeliveryStore(
                    k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                    storage_key="pvc_backup_missed_ids",
                ), now_fn=lambda: now,
            )

        run_polling(relay(datetime(2026, 9, 28, 7, 0, tzinfo=timezone.utc)), telegram, "123",
                    max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(k8s.data["pvc_backup_monitor_active_from"], "2026-09-29")
        self.assertEqual(telegram.sent_messages, [])
        run_polling(relay(datetime(2026, 9, 29, 4, 31, tzinfo=timezone.utc)), telegram, "123",
                    max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 3)
        self.assertEqual(len(json.loads(k8s.data["pvc_backup_missed_ids"])), 3)

    def test_missing_cronjob_is_monitor_error_not_missed_delivery(self):
        k8s = FakePvcJobK8s({}, [])
        with self.assertRaises(ValueError):
            _read_pvc_backup_missed_schedules(
                k8s, datetime(2026, 9, 29, 4, 31, tzinfo=timezone.utc), date(2026, 9, 29)
            )

    def test_fixed_pvc_cronjob_terminal_failures_alert_once_across_relay_restart(self):
        cron_uids = {
            "book-pvc-backup": "00000000-0000-4000-8000-000000000001",
            "youtube-pvc-backup": "00000000-0000-4000-8000-000000000002",
            "crawler-pvc-backup": "00000000-0000-4000-8000-000000000003",
        }
        job_uids = (
            "10000000-0000-4000-8000-000000000001",
            "10000000-0000-4000-8000-000000000002",
            "10000000-0000-4000-8000-000000000003",
        )
        k8s = FakePvcJobK8s(
            {name: backup_cronjob(name, uid) for name, uid in cron_uids.items()},
            [backup_job(f"{name}-29840760", uid, name, cron_uids[name])
             for (name, uid) in zip(cron_uids, job_uids)],
        )
        telegram = FakePollingTelegram([])

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                job_failure_delivery_store=ConfigMapBackupDeliveryStore(
                    k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                    storage_key="pvc_backup_job_failed_ids",
                ),
            )

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 3)
        for target, (_, message) in zip(("Book Memo", "YouTube Memo", "News Hub 뉴스 수집기"), telegram.sent_messages):
            self.assertIn(target, message)
            self.assertIn("백업 작업 실패", message)
            self.assertIn("예약 시각: 2026-09-27 10:00 KST", message)
            self.assertNotIn("29840760", message)
            self.assertNotIn("10000000-", message)
        self.assertEqual(len(json.loads(k8s.data["pvc_backup_job_failed_ids"])), 3)
        self.assertNotIn("backup_delivered_run_ids", k8s.data)
        self.assertEqual(sorted(set(k8s.cronjob_reads)), [
            ("personal-server", "book-pvc-backup"),
            ("personal-server", "crawler-pvc-backup"),
            ("personal-server", "youtube-pvc-backup"),
        ])
        self.assertEqual(k8s.job_lists, ["personal-server", "personal-server"])

    def test_job_list_items_without_type_fields_still_report_failed_backup(self):
        cron_uid = "00000000-0000-4000-8000-000000000001"
        job = backup_job("crawler-pvc-backup-29840760", "10000000-0000-4000-8000-000000000001",
                         "crawler-pvc-backup", cron_uid)
        job.pop("apiVersion")
        job.pop("kind")
        forged = backup_job("crawler-pvc-backup-29840761", "10000000-0000-4000-8000-000000000002",
                            "crawler-pvc-backup", cron_uid)
        forged["kind"] = "Deployment"
        k8s = FakePvcJobK8s({"crawler-pvc-backup": backup_cronjob("crawler-pvc-backup", cron_uid)},
                            [job, forged])
        self.assertEqual(_read_pvc_backup_job_failures(k8s),
                         [("crawler", job["metadata"]["uid"], "2026-09-27 10:00")])

    def test_manual_job_created_from_cronjob_is_not_reported_as_scheduled_failure(self):
        cron_uid = "00000000-0000-4000-8000-000000000001"
        manual = backup_job(
            "book-pvc-backup-diagnose-20260927", "10000000-0000-4000-8000-000000000001",
            "book-pvc-backup", cron_uid,
            annotations={
                "cronjob.kubernetes.io/instantiate": "manual",
                "batch.kubernetes.io/cronjob-scheduled-timestamp": "2026-09-27T01:00:00Z",
            },
        )
        no_schedule = backup_job(
            "book-pvc-backup-29840759", "10000000-0000-4000-8000-000000000003",
            "book-pvc-backup", cron_uid, annotations={},
        )
        invalid_schedule = backup_job(
            "book-pvc-backup-29840758", "10000000-0000-4000-8000-000000000004",
            "book-pvc-backup", cron_uid,
            annotations={"batch.kubernetes.io/cronjob-scheduled-timestamp": "invalid"},
        )
        no_timezone = backup_job(
            "book-pvc-backup-29840757", "10000000-0000-4000-8000-000000000005",
            "book-pvc-backup", cron_uid,
            annotations={"batch.kubernetes.io/cronjob-scheduled-timestamp": "2026-09-27T01:00:00"},
        )
        scheduled = backup_job(
            "book-pvc-backup-29840760", "10000000-0000-4000-8000-000000000002",
            "book-pvc-backup", cron_uid,
        )
        k8s = FakePvcJobK8s(
            {"book-pvc-backup": backup_cronjob("book-pvc-backup", cron_uid)},
            [manual, no_schedule, invalid_schedule, no_timezone, scheduled],
        )

        self.assertEqual(_read_pvc_backup_job_failures(k8s),
                         [("book", scheduled["metadata"]["uid"], "2026-09-27 10:00")])

    def test_job_failure_reader_rejects_forged_owner_nonterminal_and_invalid_uid(self):
        cron_uid = "00000000-0000-4000-8000-000000000001"
        valid_uid = "10000000-0000-4000-8000-000000000001"
        valid = backup_job("book-pvc-backup-29840760", valid_uid, "book-pvc-backup", cron_uid)
        wrong_owner_uid = backup_job("book-pvc-backup-29840761", "10000000-0000-4000-8000-000000000002",
                                     "book-pvc-backup", "00000000-0000-4000-8000-000000000099")
        wrong_owner_kind = backup_job("book-pvc-backup-29840762", "10000000-0000-4000-8000-000000000003",
                                      "book-pvc-backup", cron_uid, owner_kind="Deployment")
        non_controller = backup_job("book-pvc-backup-29840763", "10000000-0000-4000-8000-000000000004",
                                    "book-pvc-backup", cron_uid, controller=False)
        manual_name = backup_job("manual-backup", "10000000-0000-4000-8000-000000000005",
                                 "book-pvc-backup", cron_uid)
        nonterminal = backup_job("book-pvc-backup-29840764", "10000000-0000-4000-8000-000000000006",
                                 "book-pvc-backup", cron_uid, conditions=[])
        completed = backup_job("book-pvc-backup-29840765", "10000000-0000-4000-8000-000000000007",
                               "book-pvc-backup", cron_uid, conditions=[
                                   {"type": "Failed", "status": "True"}, {"type": "Complete", "status": "True"},
                               ])
        invalid_uid = backup_job("book-pvc-backup-29840766", "../unsafe", "book-pvc-backup", cron_uid)
        k8s = FakePvcJobK8s(
            {"book-pvc-backup": backup_cronjob("book-pvc-backup", cron_uid)},
            [valid, wrong_owner_uid, wrong_owner_kind, non_controller, manual_name,
             nonterminal, completed, invalid_uid],
        )
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            job_failure_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_job_failed_ids",
            ),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertTrue(relay.is_healthy())
        self.assertEqual(len(json.loads(k8s.data["pvc_backup_job_failed_ids"])), 1)

    def test_job_failure_owner_uid_rotation_ignores_old_job_and_alerts_new_failure(self):
        first_cron_uid = "00000000-0000-4000-8000-000000000001"
        next_cron_uid = "00000000-0000-4000-8000-000000000002"
        old_job = backup_job("book-pvc-backup-29840760", "10000000-0000-4000-8000-000000000001",
                             "book-pvc-backup", first_cron_uid)
        new_job = backup_job("book-pvc-backup-29840761", "10000000-0000-4000-8000-000000000002",
                             "book-pvc-backup", next_cron_uid)
        k8s = FakePvcJobK8s({"book-pvc-backup": backup_cronjob("book-pvc-backup", first_cron_uid)}, [old_job])
        telegram = FakePollingTelegram([])
        store = ConfigMapBackupDeliveryStore(
            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
            storage_key="pvc_backup_job_failed_ids",
        )

        def relay():
            return RelayService(allowed_chat_id="123", k8s_client=k8s,
                                prometheus_client=FakePrometheus(), job_failure_delivery_store=store)

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        k8s.cronjobs["book-pvc-backup"] = backup_cronjob("book-pvc-backup", next_cron_uid)
        k8s.jobs.append(new_job)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertEqual(len(json.loads(k8s.data["pvc_backup_job_failed_ids"])), 2)

    def test_job_failure_rejected_delivery_and_state_save_failure_are_retryable(self):
        cron_uid = "00000000-0000-4000-8000-000000000001"
        job = backup_job("book-pvc-backup-29840760", "10000000-0000-4000-8000-000000000001",
                         "book-pvc-backup", cron_uid)
        k8s = FakePvcJobK8s({"book-pvc-backup": backup_cronjob("book-pvc-backup", cron_uid)}, [job])
        store = FailOnceBackupDeliveryStore()

        def relay():
            return RelayService(allowed_chat_id="123", k8s_client=k8s,
                                prometheus_client=FakePrometheus(), job_failure_delivery_store=store)

        rejected = FakePollingTelegram([], send_result=False)
        run_polling(relay(), rejected, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(rejected.sent_messages), 1)
        self.assertEqual(store.save_attempts, 0)

        accepted = FakePollingTelegram([])
        run_polling(relay(), accepted, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(accepted.sent_messages), 1)
        self.assertEqual(store.save_attempts, 1)
        run_polling(relay(), accepted, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(accepted.sent_messages), 2)
        self.assertEqual(store.save_attempts, 2)
        run_polling(relay(), accepted, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(accepted.sent_messages), 2)

    def test_malformed_fixed_backup_cronjob_marks_job_monitor_unhealthy(self):
        k8s = FakePvcJobK8s({
            "book-pvc-backup": backup_cronjob("book-pvc-backup", "invalid-uid"),
        }, [])
        telegram = FakePollingTelegram([])
        relay = RelayService(
            allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
            job_failure_delivery_store=ConfigMapBackupDeliveryStore(
                k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="pvc_backup_job_failed_ids",
            ),
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertFalse(relay.is_healthy())
        self.assertEqual(telegram.sent_messages, [])

    def test_book_backup_failure_then_completed_run_alerts_once_each_across_restart(self):
        data = {
            "lock_run_id": "", "evidence": "", "run_id": "20260927T010203Z-101",
            "status": "failed", "completed_at": "2026-09-27T01:02:03Z", "stage": "remote-restore",
        }
        k8s = FakeBookBackupStatusK8s(data)
        telegram = FakePollingTelegram([])

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                book_backup_delivery_store=ConfigMapBackupDeliveryStore(
                    k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                    storage_key=CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY,
                ),
            )

        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertIn("Book Memo", telegram.sent_messages[0][1])
        self.assertIn("백업 실패", telegram.sent_messages[0][1])
        self.assertNotIn("remote-restore", telegram.sent_messages[0][1])

        k8s.backup_data = {
            "lock_run_id": "", "evidence": "schema_version=1\nscope=book-memo\nbackup_status=success\nrestore_status=success\n",
            "run_id": "20260928T010203Z-102", "status": "completed",
            "completed_at": "2026-09-28T01:02:03Z", "stage": "completed",
        }
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertIn("Book Memo", telegram.sent_messages[1][1])
        self.assertIn("백업 완료", telegram.sent_messages[1][1])
        self.assertNotIn("schema_version", telegram.sent_messages[1][1])
        self.assertIn(CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY, k8s.data)
        self.assertNotIn("backup_delivered_run_ids", k8s.data)

    def test_backup_completed_with_retention_fields_remains_valid_report(self):
        data = {"lock_run_id": "", "evidence": "schema_version=1\nscope=book-memo\nbackup_status=success\nrestore_status=success\n",
                "run_id": "20260928T010203Z-102", "status": "completed",
                "completed_at": "2026-09-28T01:02:03Z", "stage": "completed",
                "retention_status": "failed", "retention_completed_at": "2026-09-28T01:03:03Z"}
        k8s = FakeBookBackupStatusK8s(data)
        self.assertEqual(relay_main._read_pvc_backup_report(k8s, "book"),
                         {"run_id": data["run_id"], "status": "completed"})
        k8s.backup_data = dict(data, unexpected="untrusted")
        self.assertIsNone(relay_main._read_pvc_backup_report(k8s, "book"))

    def test_book_backup_running_and_malformed_report_do_not_alert(self):
        base = {
            "lock_run_id": "20260927T010203Z-101", "evidence": "", "run_id": "20260927T010203Z-101",
            "status": "running", "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "stage": "preflight",
        }
        invalid = [
            base,
            {**base, "status": "failed", "evidence": "raw-secret"},
            {**base, "status": "completed", "lock_run_id": "", "evidence": ""},
            {**base, "status": "failed", "run_id": "../../unsafe"},
            {**base, "status": "failed", "extra": "private"},
        ]
        for report in invalid:
            with self.subTest(report=report):
                k8s = FakeBookBackupStatusK8s(report)
                telegram = FakePollingTelegram([])
                relay = RelayService(
                    allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                    book_backup_delivery_store=ConfigMapBackupDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                        storage_key=CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY,
                    ),
                )
                run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                self.assertEqual(telegram.sent_messages, [])
                self.assertEqual(k8s.data, {})

    def test_stale_running_book_backup_alerts_once_then_final_state_alerts(self):
        for final_status in ("failed", "completed"):
            with self.subTest(final_status=final_status):
                run_id = "20260927T010203Z-105"
                k8s = FakeBookBackupStatusK8s({
                    "lock_run_id": run_id, "evidence": "", "run_id": run_id,
                    "status": "running",
                    "completed_at": (datetime.now(timezone.utc) - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "stage": "remote-upload",
                })
                telegram = FakePollingTelegram([])

                def relay():
                    return RelayService(
                        allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                        book_backup_delivery_store=ConfigMapBackupDeliveryStore(
                            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                            storage_key=CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY,
                        ),
                    )

                run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                self.assertEqual(len(telegram.sent_messages), 1)
                self.assertIn("장기 실행", telegram.sent_messages[0][1])

                k8s.backup_data = {
                    "lock_run_id": "", "run_id": run_id, "status": final_status,
                    "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "stage": "completed" if final_status == "completed" else "remote-upload",
                    "evidence": (
                        "schema_version=1\nscope=book-memo\nbackup_status=success\nrestore_status=success\n"
                        if final_status == "completed" else ""
                    ),
                }
                run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                self.assertEqual(len(telegram.sent_messages), 2)
                self.assertIn("백업 완료" if final_status == "completed" else "백업 실패", telegram.sent_messages[1][1])

    def test_youtube_and_crawler_stale_failure_recovery_are_independently_deduplicated(self):
        services = (
            ("youtube", YOUTUBE_BACKUP_STATUS_CONFIGMAP, CONFIGMAP_YOUTUBE_BACKUP_DELIVERED_RUN_IDS_KEY, "YouTube Memo", "youtube-memo"),
            ("crawler", CRAWLER_BACKUP_STATUS_CONFIGMAP, CONFIGMAP_CRAWLER_BACKUP_DELIVERED_RUN_IDS_KEY, "News Hub 뉴스 수집기", "crawler-worker"),
        )
        for service, configmap, state_key, target, scope in services:
            with self.subTest(service=service):
                run_id = "20260927T010203Z-106"
                k8s = FakeBookBackupStatusK8s({
                    "lock_run_id": run_id, "evidence": "", "run_id": run_id, "status": "running",
                    "completed_at": (datetime.now(timezone.utc) - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "stage": "remote-upload",
                }, name=configmap)
                telegram = FakePollingTelegram([])

                def relay():
                    return RelayService(
                        allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                        **{f"{service}_backup_delivery_store": ConfigMapBackupDeliveryStore(
                            k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP, storage_key=state_key,
                        )},
                    )

                for _ in range(2):
                    run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                k8s.backup_data = {
                    "lock_run_id": "", "evidence": "", "run_id": run_id, "status": "failed",
                    "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "stage": "remote-upload",
                }
                for _ in range(2):
                    run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                k8s.backup_data = {
                    "lock_run_id": "", "run_id": "20260928T010203Z-107", "status": "completed",
                    "completed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "stage": "completed",
                    "evidence": f"schema_version=1\nscope={scope}\nbackup_status=success\nrestore_status=success\n",
                }
                for _ in range(2):
                    run_polling(relay(), telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
                self.assertEqual(len(telegram.sent_messages), 3)
                self.assertEqual(["장기 실행", "백업 실패", "백업 완료"], [
                    next(label for label in ("장기 실행", "백업 실패", "백업 완료") if label in message)
                    for _, message in telegram.sent_messages
                ])
                self.assertTrue(all(target in message for _, message in telegram.sent_messages))
                self.assertIn(state_key, k8s.data)
                self.assertNotIn(CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY, k8s.data)

    def test_book_backup_retries_rejected_delivery_without_marking_run_delivered(self):
        k8s = FakeBookBackupStatusK8s({
            "lock_run_id": "", "evidence": "", "run_id": "20260927T010203Z-103",
            "status": "failed", "completed_at": "2026-09-27T01:02:03Z", "stage": "writer-recovery",
        })

        def relay():
            return RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                book_backup_delivery_store=ConfigMapBackupDeliveryStore(
                    k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                    storage_key=CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY,
                ),
            )

        rejected = FakePollingTelegram([], send_result=False)
        run_polling(relay(), rejected, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(rejected.sent_messages), 1)
        self.assertNotIn(CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY, k8s.data)
        accepted = FakePollingTelegram([])
        run_polling(relay(), accepted, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(accepted.sent_messages), 1)
        self.assertIn(CONFIGMAP_BOOK_BACKUP_DELIVERED_RUN_IDS_KEY, k8s.data)

    def test_book_backup_state_write_failure_is_retried_and_keeps_portal_state(self):
        k8s = FakeBookBackupStatusK8s({
            "lock_run_id": "", "evidence": "", "run_id": "20260927T010203Z-104",
            "status": "failed", "completed_at": "2026-09-27T01:02:03Z", "stage": "remote-upload",
        })
        k8s.data["backup_delivered_run_ids"] = '["portal-run"]'
        store = FailOnceBackupDeliveryStore()
        telegram = FakePollingTelegram([])
        for _ in range(2):
            relay = RelayService(
                allowed_chat_id="123", k8s_client=k8s, prometheus_client=FakePrometheus(),
                book_backup_delivery_store=store,
            )
            run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertEqual(store.save_attempts, 2)
        self.assertEqual(k8s.data["backup_delivered_run_ids"], '["portal-run"]')

    def test_book_backup_delivery_store_rejects_unrelated_state_key(self):
        with self.assertRaises(ValueError):
            ConfigMapBackupDeliveryStore(
                FakeConfigMapK8s(), namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                storage_key="telegram_next_update_id",
            )

    def test_pvc_backup_reader_refuses_non_allowlisted_service_before_api_call(self):
        k8s = FakeConfigMapK8s()
        with patch.object(k8s, "get_config_map") as read:
            with self.assertRaises(ValueError):
                _read_pvc_backup_report(k8s, "arbitrary-service")
        read.assert_not_called()

    def test_unavailable_pvc_backup_state_warning_is_rate_limited_and_recovers(self):
        k8s = FakeBookBackupStatusK8s({
            "lock_run_id": "", "evidence": "", "run_id": "", "status": "",
            "completed_at": "", "stage": "",
        })
        missing = HTTPError("https://kubernetes.invalid", 404, "missing", {}, None)
        with patch("app.main._PVC_BACKUP_WARNING_AT", {}), patch("app.main.time.monotonic") as now, \
                patch("app.main.LOGGER.warning") as warning:
            with patch.object(k8s, "get_config_map", side_effect=missing):
                now.return_value = 100.0
                self.assertIsNone(_read_pvc_backup_report(k8s, "book"))
                now.return_value = 101.0
                self.assertIsNone(_read_pvc_backup_report(k8s, "book"))
                self.assertEqual(warning.call_count, 1)
                now.return_value = 3701.0
                self.assertIsNone(_read_pvc_backup_report(k8s, "book"))
                self.assertEqual(warning.call_count, 2)
            self.assertIsNone(_read_pvc_backup_report(k8s, "book"))
            with patch.object(k8s, "get_config_map", side_effect=missing):
                now.return_value = 3702.0
                self.assertIsNone(_read_pvc_backup_report(k8s, "book"))
                self.assertEqual(warning.call_count, 3)

    def test_backup_report_remains_eligible_when_delivery_state_write_fails(self):
        k8s = FakeBackupStatusK8s(
            {
                "run_id": "20260905T010203Z-retry",
                "status": "completed",
                "completed_at": "2026-09-05T01:02:03Z",
                "stage": "completed",
            }
        )
        store = FailOnceBackupDeliveryStore()
        telegram = FakePollingTelegram([])

        relay = RelayService(
            allowed_chat_id="123",
            k8s_client=k8s,
            prometheus_client=FakePrometheus(),
            backup_delivery_store=store,
        )
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)
        restarted_relay = RelayService(
            allowed_chat_id="123",
            k8s_client=k8s,
            prometheus_client=FakePrometheus(),
            backup_delivery_store=store,
        )
        run_polling(restarted_relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

        self.assertEqual(len(telegram.sent_messages), 2)
        self.assertEqual(store.save_attempts, 2)

    def test_malformed_backup_report_is_ignored_without_delivery_or_state_write(self):
        invalid_reports = (
            {"run_id": "20260905T010203Z-ok", "status": "completed", "completed_at": "2026-09-05 01:02:03Z", "stage": "restore-verify"},
            {"run_id": "../../unsafe", "status": "completed", "completed_at": "2026-09-05T01:02:03Z", "stage": "restore-verify"},
            {"run_id": "20260905T010203Z-ok", "status": "unexpected", "completed_at": "2026-09-05T01:02:03Z", "stage": "restore-verify"},
            {"run_id": "20260905T010203Z-ok", "status": "completed", "completed_at": "2026-09-05T01:02:03Z", "stage": "shell;unsafe"},
        )
        for backup_data in invalid_reports:
            with self.subTest(backup_data=backup_data):
                k8s = FakeBackupStatusK8s(backup_data)
                telegram = FakePollingTelegram([])
                relay = RelayService(
                    allowed_chat_id="123",
                    k8s_client=k8s,
                    prometheus_client=FakePrometheus(),
                    backup_delivery_store=ConfigMapBackupDeliveryStore(
                        k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP
                    ),
                )

                run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

                self.assertEqual(telegram.sent_messages, [])
                self.assertEqual(k8s.data, {})
    def test_default_prometheus_client_uses_verified_monitoring_service(self):
        with patch("app.main.urlopen") as opener:
            response = opener.return_value.__enter__.return_value
            response.read.return_value = b'{"status":"success","data":{"activeTargets":[]}}'

            PrometheusClient().active_targets()

        request = opener.call_args.args[0]
        self.assertEqual(
            request.full_url,
            "http://personal-server-monitoring-prometheus.monitoring.svc:9090/api/v1/targets",
        )
        self.assertEqual(
            PROMETHEUS_API_URL,
            "http://personal-server-monitoring-prometheus.monitoring.svc:9090",
        )

    def test_allowed_status_command_returns_redacted_summary(self):
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        reply = relay.handle_update({"message": {"chat": {"id": 123}, "text": "/상태"}})

        self.assertTrue(reply.startswith("[K3s 상태]"))
        self.assertIn("Node Ready: 1/1", reply)
        self.assertIn("Prometheus UP: 1/2", reply)
        self.assertNotIn("123", reply)

    def test_single_digit_chat_id_does_not_corrupt_status_counts(self):
        relay = RelayService(allowed_chat_id="1", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        reply = relay.handle_update({"message": {"chat": {"id": 1}, "text": "/상태"}})

        self.assertIn("Node Ready: 1/1", reply)
        self.assertIn("Prometheus UP: 1/2", reply)

    def test_long_numeric_chat_id_is_never_returned_in_status(self):
        chat_id = "12345678901234567890"
        relay = RelayService(allowed_chat_id=chat_id, k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        reply = relay.handle_update({"message": {"chat": {"id": int(chat_id)}, "text": "/상태"}})

        self.assertNotIn(chat_id, reply)
        self.assertIn("Node Ready: 1/1", reply)

    def test_other_chat_never_receives_status(self):
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        self.assertIsNone(relay.handle_update({"message": {"chat": {"id": 999}, "text": "/상태"}}))

    def test_alert_webhook_rejects_wrong_bearer_token(self):
        relay = RelayService(alertmanager_auth_token="expected", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        self.assertEqual(relay.handle_alert({"status": "firing", "alerts": []}, "Bearer wrong")[0], 401)

    def test_unsupported_command_does_not_return_status_and_is_consumed(self):
        offsets = MemoryOffsetStore()
        relay = RelayService(
            allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus(), offset_store=offsets
        )
        update = {"update_id": 8, "message": {"chat": {"id": 123}, "text": "/삭제"}}
        telegram = FakePollingTelegram([update])

        self.assertIsNone(relay.handle_update(update))
        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

        self.assertEqual(offsets.load(), 9)
        self.assertEqual(telegram.sent_messages, [])

    def test_status_summary_reports_read_failures_without_assuming_healthy(self):
        reply = build_status_summary(FailingK8s(), FailingPrometheus())

        self.assertIn("K3s API 조회 실패", reply)
        self.assertIn("Prometheus 조회 실패", reply)
        self.assertNotIn("Node Ready:", reply)
        self.assertNotIn("Prometheus UP:", reply)

    def test_firing_alert_is_formatted_without_bearer_token(self):
        relay = RelayService(
            alertmanager_auth_token="test-token-not-for-replies",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
        )

        status, reply = relay.handle_alert(
            {"status": "firing", "alerts": [{"labels": {"alertname": "DeploymentUnavailable"}}]},
            "Bearer test-token-not-for-replies",
        )

        self.assertEqual(status, 200)
        self.assertIn("[장애 감지]", reply)
        self.assertIn("문제: 서비스 실행 수 부족", reply)
        self.assertNotIn("test-token-not-for-replies", reply)

    def test_firing_portal_alert_explains_problem_impact_and_target_in_korean(self):
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
        )

        status, reply = relay.handle_alert(
            {
                "status": "firing",
                "alerts": [
                    {
                        "labels": {
                            "alertname": "PortalUnavailable",
                            "namespace": "personal-server",
                            "deployment": "portal-web",
                        },
                    }
                ],
            },
            "Bearer expected",
        )

        self.assertEqual(status, 200)
        self.assertIn("[장애 감지]", reply)
        self.assertIn("문제: Portal 접속 불가", reply)
        self.assertIn("영향: 웹사이트가 열리지 않을 수 있음", reply)
        self.assertIn("대상: Portal", reply)
        self.assertNotIn("personal-server", reply)
        self.assertNotIn("portal-web", reply)
        self.assertIn("상태: 상태를 확인 중입니다.", reply)
        self.assertNotIn("상태: 다음 수집 상태를 확인 중입니다.", reply)
        self.assertNotIn("PortalUnavailable", reply)
        self.assertNotIn("계획 정지", reply)

    def test_portal_http_alerts_use_portal_specific_presentations(self):
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
        )

        for alert_name, problem in (
            ("PortalHttp5xxErrorRateHigh", "Portal HTTP 5xx 오류율 높음"),
            ("PortalHttpP95LatencyHigh", "Portal HTTP p95 응답 지연"),
        ):
            with self.subTest(alert_name=alert_name):
                status, reply = relay.handle_alert(
                    {"status": "firing", "alerts": [{"labels": {"alertname": alert_name}}]},
                    "Bearer expected",
                )

                self.assertEqual(status, 200)
                self.assertIn(f"문제: {problem}", reply)
                self.assertIn("대상: Portal", reply)
                self.assertNotIn("문제: 운영 상태 경고", reply)
                self.assertIn("상태: 상태를 확인 중입니다.", reply)

    def test_search_and_archive_webhooks_have_specific_safe_delivery_and_deduplication(self):
        cases = (
            ("PortalSearchDegraded", "검색 결과 누락 또는 조회 실패 증가", "통합 검색 결과가 불완전할 수 있음", "Portal 검색"),
            ("PortalSearchInstrumentationMissing", "검색 상태 지표 누락", "검색 품질을 정확히 판단할 수 없음", "Portal 검색"),
            ("ObservationArchiveScrapeMissing", "관측 보존 검증기의 수집 연결 누락", "관측 원본의 보존 상태를 확인할 수 없음", "관측 보존 감시"),
            ("ObservationArchiveVerificationUnhealthy", "관측 원본 검증 실패 또는 지연", "보존 자료의 무결성을 확인할 수 없음", "관측 원본 보존"),
            ("ObservationArchiveCoveragePartial", "관측 원본 일부 결측", "해당 일자의 분석 범위가 불완전함", "관측 원본 보존"),
            ("ObservationArchiveDayMissing", "필수 일자의 관측 원본 누락", "신뢰성 분석에 필요한 기록이 빠질 수 있음", "관측 원본 보존"),
            ("ObservationArchiveQuotaNearFull", "관측 원본의 논리 용량 한도 임박", "다음 관측 원본의 보존이 실패할 수 있음", "관측 원본 보존"),
        )
        for name, problem, impact, target in cases:
            with self.subTest(alertname=name):
                sent = []
                relay = RelayService(
                    alertmanager_auth_token="presentation-contract-token",
                    k8s_client=FakeK8s(), prometheus_client=FakePrometheus(),
                    alert_callback=lambda message: sent.append(message) is None,
                )
                alert = {"fingerprint": "presentation-contract-" + name,
                         "labels": {"alertname": name, "deployment": "portal-web",
                                    "instance": "private-target", "extra": "opaque-label"},
                         "annotations": {"summary": "opaque-summary", "description": "opaque-description"}}
                for state, heading in (("firing", "[장애 감지]"), ("resolved", "[복구 확인]")):
                    status, reply = relay.handle_alert(
                        {"status": state, "alerts": [alert]}, "Bearer presentation-contract-token")
                    self.assertEqual(status, 200)
                    self.assertTrue(reply.startswith(heading))
                    self.assertIn("문제: " + problem, reply)
                    self.assertIn("영향: " + impact, reply)
                    self.assertIn("대상: " + target, reply)
                    self.assertNotIn("문제: 운영 상태 경고", reply)
                    for private in ("private-target", "opaque-label", "opaque-summary",
                                    "opaque-description", "presentation-contract-token"):
                        self.assertNotIn(private, reply)
                    previous_count = len(sent)
                    self.assertEqual(relay.handle_alert(
                        {"status": state, "alerts": [alert]}, "Bearer presentation-contract-token"),
                        (200, "duplicate suppressed"))
                    self.assertEqual(len(sent), previous_count)
                self.assertEqual(len(sent), 2)

    def test_new_monitoring_alert_names_are_bound_to_installed_rule_sources(self):
        import re
        paths = ("infra/k8s/sre-telegram/portal-search-rule.yaml",
                 "infra/k8s/slo-evidence/archive/health-monitor.yaml")
        names = set()
        for path in paths:
            names.update(re.findall(r"^\s*- alert:\s*(\w+)\s*$", (REPO_ROOT / path).read_text(), re.MULTILINE))
        self.assertEqual(len(names), 7)
        for name in names:
            self.assertIn(name, relay_main.ALERT_PRESENTATIONS)
            self.assertIn(name, relay_main.ALERT_TARGETS_BY_NAME)

    def test_resolved_alert_is_formatted(self):
        relay = RelayService(alertmanager_auth_token="expected", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        status, reply = relay.handle_alert(
            {"status": "resolved", "alerts": [{"labels": {"alertname": "PVCNotBound"}}]},
            "Bearer expected",
        )

        self.assertEqual(status, 200)
        self.assertIn("[복구 확인]", reply)
        self.assertIn("문제: 데이터 저장소 연결 실패", reply)
        self.assertIn("영향: 저장된 데이터에 접근하지 못할 수 있음", reply)
        self.assertIn("대상: 확인 대상 없음", reply)
        self.assertIn("상태: 정상으로 돌아왔습니다.", reply)

    def test_prometheus_target_alert_hides_internal_instance_and_uses_service_name(self):
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
        )

        status, reply = relay.handle_alert(
            {
                "status": "firing",
                "alerts": [
                    {
                        "labels": {
                            "alertname": "PrometheusTargetDown",
                            "job": "kubelet",
                            "instance": "172.19.121.162:10250",
                        },
                    }
                ],
            },
            "Bearer expected",
        )

        self.assertEqual(status, 200)
        self.assertIn("문제: 상태 수집 대상 응답 없음", reply)
        self.assertIn("대상: Kubernetes 상태 수집", reply)
        self.assertNotIn("kubelet", reply)
        self.assertNotIn("172.19.121.162", reply)

    def test_workload_alert_maps_pod_and_pvc_identifiers_to_user_facing_service_name(self):
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
        )

        status, reply = relay.handle_alert(
            {
                "status": "firing",
                "alerts": [
                    {
                        "labels": {
                            "alertname": "PVCNotBound",
                            "namespace": "personal-server",
                            "persistentvolumeclaim": "book-memo-data",
                            "pod": "book-memo-7d8f7b8d5c-x9lq2",
                        },
                    }
                ],
            },
            "Bearer expected",
        )

        self.assertEqual(status, 200)
        self.assertIn("대상: Book Memo", reply)
        self.assertNotIn("personal-server", reply)
        self.assertNotIn("book-memo-data", reply)
        self.assertNotIn("book-memo-7d8f7b8d5c-x9lq2", reply)

    def test_workload_alert_maps_news_and_youtube_identifiers_to_user_facing_service_names(self):
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
        )

        for workload, expected_target in (
            ("crawler-worker-7d8f7b8d5c-x9lq2", "News Hub"),
            ("youtube-memo-data", "YouTube Memo"),
        ):
            with self.subTest(workload=workload):
                status, reply = relay.handle_alert(
                    {
                        "status": "firing",
                        "alerts": [
                            {
                                "fingerprint": workload,
                                "labels": {
                                    "alertname": "PodRestartIncrease",
                                    "namespace": "personal-server",
                                    "pod": workload,
                                },
                            }
                        ],
                    },
                    "Bearer expected",
                )

                self.assertEqual(status, 200)
                self.assertIn(f"대상: {expected_target}", reply)
                self.assertNotIn("personal-server", reply)
                self.assertNotIn(workload, reply)

    def test_mixed_alerts_retry_only_unsent_batches(self):
        deliveries = []

        def send(message):
            deliveries.append(message)
            return len(deliveries) != 2

        relay = RelayService(alertmanager_auth_token="expected", k8s_client=FakeK8s(),
                             prometheus_client=FakePrometheus(), alert_state_store=MemoryAlertStateStore(),
                             alert_callback=send)
        alerts = [{"fingerprint": str(i)} for i in range(5)]
        payload = {"status": "firing", "alerts": [
            alerts[0], *alerts, {"fingerprint": "six", "status": "resolved"}]}
        self.assertEqual(relay.handle_alert(payload, "Bearer expected")[0], 503)
        self.assertEqual(relay.handle_alert(payload, "Bearer expected")[0], 200)
        self.assertEqual(relay.handle_alert(payload, "Bearer expected")[1], "duplicate suppressed")
        self.assertEqual([message.count("문제:") for message in deliveries], [4, 1, 1, 1])
        self.assertEqual(deliveries[1], deliveries[2])
        self.assertIn("[복구 확인]", deliveries[-1])
        self.assertEqual(relay.handle_alert(
            {"status": "firing", "alerts": [{"status": []}]}, "Bearer expected")[0], 400)

    def test_duplicate_firing_alert_with_same_fingerprint_is_suppressed(self):
        state = MemoryAlertStateStore()
        deliveries = []
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            alert_state_store=state,
            alert_callback=lambda message: deliveries.append(message) or True,
        )
        payload = {"status": "firing", "alerts": [{"fingerprint": "fp-1", "labels": {"alertname": "PodRestartIncrease"}}]}

        first_status, _ = relay.handle_alert(payload, "Bearer expected")
        second_status, second_reply = relay.handle_alert(payload, "Bearer expected")

        self.assertEqual(first_status, 200)
        self.assertEqual(second_status, 200)
        self.assertEqual(second_reply, "duplicate suppressed")
        self.assertEqual(len(deliveries), 1)

    def test_resolved_transition_after_firing_is_delivered_once(self):
        state = MemoryAlertStateStore()
        deliveries = []
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            alert_state_store=state,
            alert_callback=lambda message: deliveries.append(message) or True,
        )
        firing = {"status": "firing", "alerts": [{"fingerprint": "fp-2", "labels": {"alertname": "PVCNotBound"}}]}
        resolved = {"status": "resolved", "alerts": [{"fingerprint": "fp-2", "labels": {"alertname": "PVCNotBound"}}]}

        relay.handle_alert(firing, "Bearer expected")
        resolved_status, resolved_reply = relay.handle_alert(resolved, "Bearer expected")
        duplicate_status, duplicate_reply = relay.handle_alert(resolved, "Bearer expected")

        self.assertEqual(resolved_status, 200)
        self.assertIn("[복구 확인]", resolved_reply)
        self.assertEqual(duplicate_status, 200)
        self.assertEqual(duplicate_reply, "duplicate suppressed")
        self.assertEqual(len(deliveries), 2)

    def test_firing_alert_state_suppression_survives_relay_restart(self):
        state = MemoryAlertStateStore()
        payload = {"status": "firing", "alerts": [{"fingerprint": "fp-3", "labels": {"alertname": "DeploymentUnavailable"}}]}
        first_relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            alert_state_store=state,
        )
        restarted_relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            alert_state_store=state,
        )

        self.assertEqual(first_relay.handle_alert(payload, "Bearer expected")[0], 200)
        self.assertEqual(restarted_relay.handle_alert(payload, "Bearer expected"), (200, "duplicate suppressed"))

    def test_configmap_alert_state_store_persists_fingerprint_status_without_secret_values(self):
        k8s = FakeConfigMapK8s()
        store = ConfigMapAlertStateStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)

        store.save("fp-persisted", "firing", 4_000_000_000)

        restarted_store = ConfigMapAlertStateStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
        self.assertEqual(restarted_store.load("fp-persisted"), ("firing", 4_000_000_000))
        self.assertNotIn("secret", str(k8s.data).lower())

    def test_concurrent_duplicate_firing_alerts_only_deliver_once(self):
        state = MemoryAlertStateStore()
        deliveries = []
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            alert_state_store=state,
            alert_callback=lambda message: deliveries.append(message) or True,
        )
        payload = {"status": "firing", "alerts": [{"fingerprint": "fp-concurrent", "labels": {"alertname": "PodRestartIncrease"}}]}
        barrier = threading.Barrier(2)
        results = []

        def deliver():
            barrier.wait()
            results.append(relay.handle_alert(payload, "Bearer expected"))

        threads = [threading.Thread(target=deliver) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual([status for status, _ in results], [200, 200])
        self.assertEqual(len(deliveries), 1)

    def test_processed_update_is_not_replied_to_again_after_restart(self):
        offsets = MemoryOffsetStore()
        update = {"update_id": 41, "message": {"chat": {"id": 123}, "text": "/상태"}}
        first_relay = RelayService(
            allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus(), offset_store=offsets
        )

        self.assertIsNotNone(first_relay.handle_update(update))
        self.assertIsNone(offsets.load())
        first_relay.acknowledge_update(update)

        restarted_relay = RelayService(
            allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus(), offset_store=offsets
        )
        self.assertIsNone(restarted_relay.handle_update(update))

    def test_health_endpoint_returns_ok(self):
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        status, body = handle_http_request(relay, method="GET", path="/healthz")

        self.assertEqual(status, 200)
        self.assertEqual(body, b"ok\n")

    def test_configmap_offset_store_persists_the_next_update_id(self):
        k8s = FakeConfigMapK8s()
        store = ConfigMapOffsetStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)

        store.save(42)

        restarted_store = ConfigMapOffsetStore(k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP)
        self.assertEqual(restarted_store.load(), 42)

    def test_configmap_offset_store_rejects_non_relay_target(self):
        with self.assertRaises(ValueError):
            ConfigMapOffsetStore(FakeConfigMapK8s(), namespace="other", name=RELAY_STATE_CONFIGMAP)

    def test_successful_status_delivery_commits_update_offset(self):
        offsets = MemoryOffsetStore()
        relay = RelayService(
            allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus(), offset_store=offsets
        )
        telegram = FakePollingTelegram(
            [{"update_id": 41, "message": {"chat": {"id": 123}, "text": "/상태"}}]
        )

        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

        self.assertEqual(offsets.load(), 42)
        self.assertEqual(len(telegram.sent_messages), 1)

    def test_failed_status_delivery_keeps_update_offset_for_retry(self):
        offsets = MemoryOffsetStore()
        relay = RelayService(
            allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus(), offset_store=offsets
        )
        telegram = FakePollingTelegram(
            [{"update_id": 41, "message": {"chat": {"id": 123}, "text": "/상태"}}], send_result=False
        )

        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

        self.assertIsNone(offsets.load())
        self.assertFalse(relay.is_healthy())

    def test_configmap_failure_marks_relay_unhealthy_and_uses_backoff(self):
        relay = RelayService(
            allowed_chat_id="123",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            offset_store=FailingOffsetStore(),
        )

        delays = []
        run_polling(relay, FakePollingTelegram([]), "123", max_cycles=3, sleep_fn=delays.append)

        self.assertFalse(relay.is_healthy())
        self.assertEqual(delays, [1, 2])

    def test_configmap_write_failure_marks_relay_unhealthy_after_delivery(self):
        relay = RelayService(
            allowed_chat_id="123",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            offset_store=WriteFailingOffsetStore(),
        )
        telegram = FakePollingTelegram(
            [{"update_id": 41, "message": {"chat": {"id": 123}, "text": "/상태"}}]
        )

        run_polling(relay, telegram, "123", max_cycles=1, sleep_fn=lambda _: None)

        self.assertEqual(len(telegram.sent_messages), 1)
        self.assertFalse(relay.is_healthy())

    def test_alert_callback_failure_returns_retryable_secret_free_response(self):
        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            alert_callback=lambda _: False,
        )

        status, reply = relay.handle_alert({"status": "firing", "alerts": []}, "Bearer expected")

        self.assertEqual(status, 503)
        self.assertEqual(reply, "delivery failed")
        self.assertNotIn("expected", reply)

    def test_alert_callback_exception_returns_secret_free_http_5xx(self):
        def raise_callback(_):
            raise RuntimeError("delivery error")

        relay = RelayService(
            alertmanager_auth_token="expected",
            k8s_client=FakeK8s(),
            prometheus_client=FakePrometheus(),
            alert_callback=raise_callback,
        )
        status, body = handle_http_request(
            relay,
            method="POST",
            path="/alertmanager",
            authorization="Bearer expected",
            content_length="31",
            body=b'{"status":"firing","alerts":[]}',
        )

        self.assertEqual(status, 503)
        self.assertEqual(body, b"delivery failed\n")

    def test_unhealthy_relay_health_endpoint_returns_503(self):
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        relay.mark_unhealthy()

        status, body = handle_http_request(relay, method="GET", path="/healthz")

        self.assertEqual(status, 503)
        self.assertEqual(body, b"unavailable\n")

    def test_get_updates_transport_and_api_failures_are_not_empty_polls(self):
        self.assertEqual(ControlledTelegramClient({"ok": True, "result": []}).get_updates(None), [])
        for response in (None, {"ok": False}):
            with self.subTest(response=response):
                with self.assertRaises(TelegramPollingError):
                    ControlledTelegramClient(response).get_updates(None)

    def test_retry_read_only_and_keep_offset(self):
        from io import BytesIO
        client = relay_main.TelegramClient("test")
        with patch.object(relay_main.time, "sleep"), patch.object(relay_main, "urlopen") as call:
            call.side_effect = [TimeoutError(), BytesIO(b'{"ok":true,"result":[]}'), TimeoutError()]
            self.assertEqual(client.get_updates(22), [])
            self.assertEqual([json.loads(c.args[0].data)["offset"] for c in call.call_args_list], [22, 22])
            self.assertFalse(client.send_message("123", "test"))
            self.assertEqual(call.call_count, 3)

    def test_poll_throttling_uses_server_delay(self):
        from io import BytesIO
        error = HTTPError("test", 429, "", {}, BytesIO(b'{"parameters":{"retry_after":42}}'))
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        delays = []
        with patch.object(relay_main, "urlopen", side_effect=[error, BytesIO(b'{"ok":true,"result":[]}')]):
            run_polling(relay, relay_main.TelegramClient("test"), "123", max_cycles=2, sleep_fn=lambda t: delays.append((t, relay.is_healthy())))
        self.assertEqual(delays, [(42, True)])
        self.assertTrue(relay.is_healthy())

    def test_empty_successful_poll_keeps_relay_healthy(self):
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        run_polling(relay, FakePollingTelegram([]), "123", max_cycles=1, sleep_fn=lambda _: None)

        self.assertTrue(relay.is_healthy())

    def test_get_updates_failure_marks_unhealthy_and_uses_bounded_backoff(self):
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        telegram = FailingPollingTelegram()
        delays = []

        run_polling(relay, telegram, "123", max_cycles=7, sleep_fn=delays.append)

        self.assertEqual(telegram.calls, 7)
        self.assertFalse(relay.is_healthy())
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30])

    def test_polling_failure_logs_only_secret_free_error_metadata(self):
        relay = RelayService(allowed_chat_id="1", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        with self.assertLogs("app.main", level="WARNING") as logs:
            run_polling(relay, SecretLeakingPollingTelegram(), "1", max_cycles=1, sleep_fn=lambda _: None)

        output = "\n".join(logs.output)
        self.assertIn("telegram_polling_failed", output)
        self.assertIn("TelegramPollingError", output)
        self.assertNotIn("telegram_delivery_failed", output)
        self.assertNotIn("super-secret-token", output)

    def test_message_delivery_failure_logs_delivery_without_polling_failure(self):
        relay = RelayService(allowed_chat_id="123", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())
        update = {"update_id": 12, "message": {"chat": {"id": 123}, "text": "/상태"}}

        with self.assertLogs("app.main", level="WARNING") as logs:
            run_polling(
                relay,
                FakePollingTelegram([update], send_result=False),
                "123",
                max_cycles=1,
                sleep_fn=lambda _: None,
            )

        output = "\n".join(logs.output)
        self.assertIn("telegram_delivery_failed", output)
        self.assertNotIn("telegram_polling_failed", output)

    def test_telegram_transport_failure_logs_without_token_or_response_body(self):
        with patch("app.main.urlopen", side_effect=OSError("bot-token=super-secret")):
            with self.assertLogs("app.main", level="WARNING") as logs:
                self.assertIsNone(TelegramClient("bot-token")._post("getUpdates", {}))

        output = "\n".join(logs.output)
        self.assertIn("telegram_http_request_failed", output)
        self.assertIn("OSError", output)
        self.assertNotIn("super-secret", output)

    def test_http_boundary_rejects_unauthorized_alertmanager_request(self):
        relay = RelayService(alertmanager_auth_token="expected", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        status, body = handle_http_request(
            relay,
            method="POST",
            path="/alertmanager",
            authorization="Bearer wrong",
            content_length="31",
            body=b'{"status":"firing","alerts":[]}',
        )

        self.assertEqual(status, 401)
        self.assertEqual(body, b"unauthorized\n")
        self.assertNotIn(b"expected", body)

    def test_http_boundary_rejects_malformed_alertmanager_json(self):
        relay = RelayService(alertmanager_auth_token="expected", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        status, body = handle_http_request(
            relay,
            method="POST",
            path="/alertmanager",
            authorization="Bearer expected",
            content_length="8",
            body=b"not-json",
        )

        self.assertEqual(status, 400)
        self.assertEqual(body, b"invalid alert payload\n")

    def test_http_boundary_rejects_oversized_alertmanager_body(self):
        relay = RelayService(alertmanager_auth_token="expected", k8s_client=FakeK8s(), prometheus_client=FakePrometheus())

        status, body = handle_http_request(
            relay,
            method="POST",
            path="/alertmanager",
            authorization="Bearer expected",
            content_length="1048577",
            body=b"x",
        )

        self.assertEqual(status, 400)
        self.assertEqual(body, b"invalid request body\n")


class DailyBackupCheckTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 9, 29, tzinfo=timezone.utc)
        self.k8s = FakeSequenceK8s(sequence_state(
            status="completed", current="none",
            results=dict.fromkeys(relay_main.PVC_BACKUP_SEQUENCE_SERVICES, "passed"),
        ))
        self.tail = dict(day="2026-09-29", observed_at=self.now.isoformat(),
                         trade="verified", homeops="verified")
        self.k8s.data.update(backup_daily_from=self.tail["day"], backup_tail_v1=json.dumps(self.tail))
        self.sent = []
        self.car = dict(verified=True)
        self.enterContext(patch.object(relay_main, "car_backup_summary", return_value=self.car))

    def relay(self):
        return RelayService(allowed_chat_id="123", k8s_client=self.k8s, prometheus_client=FakePrometheus(),
                            sequence_delivery_store=ConfigMapBackupDeliveryStore(
                                self.k8s, namespace=RELAY_NAMESPACE, name=RELAY_STATE_CONFIGMAP,
                                storage_key="pvc_backup_sequence_delivered_ids"),
                            now_fn=lambda: self.now)

    def send(self, chat, message):
        self.assertEqual(chat, "123")
        self.sent.append(message)
        return True

    def check(self):
        self.assertTrue(self.relay().deliver_daily_backup_check(self.send))

    def test_boundary_activation_and_all_success_are_silent(self):
        self.check()
        self.k8s.data.pop("backup_tail_v1")
        self.now -= timedelta(seconds=1)
        self.check()
        self.now += timedelta(seconds=1)
        self.k8s.data["backup_daily_from"] = "2026-09-30"
        self.check()
        self.k8s.data.pop("backup_daily_from")
        self.check()
        self.assertFalse(self.sent)

    def test_all_seven_grouped_once_and_late_completion(self):
        self.k8s.sequence_data["run_date"] = "2026-09-28"
        self.car.update(verified=False, status_reason="backup_missed")
        self.k8s.data["backup_tail_v1"] = json.dumps(dict(self.tail, trade="missing", homeops="missing"))
        self.check()
        self.check()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("완료 기록 없음: Portal, 책 메모, 유튜브 메모, 뉴스, 차량, 거래, HomeOps", self.sent[0])
        self.k8s.sequence_data["run_date"] = self.tail["day"]
        self.car.update(verified=True)
        self.k8s.data["backup_tail_v1"] = json.dumps(self.tail)
        self.check()
        self.check()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("정상 확인", self.sent[-1])

    def test_partial_failure_and_invalid_tail_never_leak(self):
        self.k8s.sequence_data["results"] = json.dumps(dict(
            portal="retention_failed", book="skipped", youtube="runner_failed", crawler="failed_before_runner"))
        self.k8s.data["backup_tail_v1"] = "private-value"
        self.check()
        self.assertIn("완료 기록 없음: 책 메모, 유튜브 메모, 뉴스", self.sent[0])
        self.assertIn("확인 불가: 거래, HomeOps", self.sent[0])
        self.assertNotIn("private-value", self.sent[0])
        self.assertNotIn("Portal", self.sent[0])

    def test_old_future_or_malformed_observations_never_count(self):
        for field, value in (("observed_at", "2026-09-28T23:44:59Z"),
                             ("observed_at", "2026-09-29T00:00:01Z"),
                             ("day", "2026-09-28"), ("observed_at", None)):
            tail = json.dumps(dict(self.tail, **{field: value}))
            self.assertEqual(relay_main._tail_results(tail, self.now, self.tail["day"]),
                             dict(trade="unknown", homeops="unknown"))

    def test_unknown_independent_of_missing(self):
        self.k8s.sequence_data = None
        self.car.update(verified=False, status_reason="backup_unverified")
        self.k8s.data["backup_tail_v1"] = json.dumps(dict(self.tail, trade="missing"))
        self.check()
        self.assertIn("완료 기록 없음: 거래", self.sent[0])
        self.assertIn("확인 불가: Portal, 책 메모, 유튜브 메모, 뉴스, 차량", self.sent[0])

    def test_rejection_retry_and_next_day(self):
        self.k8s.data.pop("backup_tail_v1")
        self.assertFalse(self.relay().deliver_daily_backup_check(lambda *_: False))
        self.assertNotIn("backup_daily_sent", self.k8s.data)
        self.check()
        self.now += timedelta(days=1)
        self.check()
        self.assertEqual(len(self.sent), 2)
        self.assertIn("2026-09-30", self.sent[-1])

    def test_receipt_write_failure_retries_only_patch(self):
        self.k8s.data.pop("backup_tail_v1")
        relay = self.relay()
        with patch.object(self.k8s, "patch_config_map", side_effect=OSError):
            with self.assertRaises(OSError):
                relay.deliver_daily_backup_check(self.send)
        relay.deliver_daily_backup_check(self.send)
        self.assertNotIn("backup_daily_sent", self.k8s.data)
        relay._daily_check_after = 0
        relay.deliver_daily_backup_check(self.send)
        self.assertIn("backup_daily_sent", self.k8s.data)
        self.check()
        self.assertEqual(len(self.sent), 1)

    def test_receipt_outage_does_not_mask_later_completion(self):
        self.k8s.data.pop("backup_tail_v1")
        relay = self.relay()
        with patch.object(self.k8s, "patch_config_map", side_effect=OSError):
            for step in range(3):
                if step == 2:
                    self.k8s.data["backup_tail_v1"] = json.dumps(self.tail)
                relay._daily_check_after = 0
                with self.assertRaises(OSError):
                    relay.deliver_daily_backup_check(self.send)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("정상 확인", self.sent[-1])
        relay._daily_check_after = 0
        relay.deliver_daily_backup_check(self.send)
        self.check()
        self.assertEqual(len(self.sent), 2)

    def test_daily_check_failure_does_not_block_existing_poll(self):
        relay = self.relay()
        self.k8s.data["backup_daily_from"] = "invalid"
        run_polling(relay, FakePollingTelegram([]), "123", max_cycles=1, sleep_fn=lambda _: None)
        self.assertTrue(relay.is_healthy())


class WeeklyReportTests(unittest.TestCase):
    def setUp(self):
        from app import weekly_report as report
        self.report = report
        self.data = {}
        self.messages = []
        self.end = datetime(2026, 12, 28, 0, 10, tzinfo=timezone.utc)
        self.failed = False
        self.reject = False
        self.worker = self.new_worker()

    def new_worker(self):
        def send(message):
            self.messages.append(message)
            return not self.reject
        return self.report.WeeklyReport(self, threading.Lock(), send)

    def get_config_map(self, namespace, name):
        self.assertEqual((namespace, name), (RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP))
        return {"data": self.data.copy()}

    def patch_config_map(self, namespace, name, fields):
        self.assertEqual((namespace, name), (RELAY_NAMESPACE, RELAY_STATE_CONFIGMAP))
        if self.failed and "week_sent" in fields:
            raise OSError
        self.data.update(fields)

    def test_monday_kst_retry_and_restart(self):
        with patch.object(self.report, "read_metrics", return_value={"ready": 9976, "seen": 9976, "cpu": 16}):
            self.worker.tick(self.end - timedelta(minutes=1))
            self.assertFalse(self.messages)
            self.reject = True
            self.worker.tick(self.end)
            self.assertNotIn("week_sent", self.data)
            self.reject = False
            self.failed = True
            with self.assertRaises(OSError):
                self.worker.tick(self.end + timedelta(minutes=5))
            self.failed = False
            self.worker.tick(self.end + timedelta(minutes=10))
            self.new_worker().tick(self.end + timedelta(minutes=15))
            self.assertEqual(len(self.messages), 2)
            self.assertEqual(self.data["week_sent"], "2026-12-28")
            for text in ("104분", "판정 보류", "확인 불가 49", "부분 집계", "16.0%"):
                self.assertIn(text, self.messages[-1])
            self.worker.tick(self.end + timedelta(days=7))
            self.assertEqual(len(self.messages), 3)

    def test_seven_days_ignore_stale_and_invalid_receipts(self):
        results = dict.fromkeys(self.report.DAILY_TARGETS, "verified")
        for offset in range(7):
            self.worker.record(self.data, self.end.date() - timedelta(days=offset), results)
        self.assertEqual(self.report.backup_counts(self.data, self.end.date()), (49, 0, 0))
        results.update(portal="unknown", trade="missing")
        self.worker.record(self.data, self.end.date(), results)
        self.assertEqual(self.report.backup_counts(self.data, self.end.date()), (47, 1, 1))
        self.data["week_backup_0"] = '["2026-12-28",8,5]'
        self.assertEqual(self.report.backup_counts(self.data, self.end.date()), (42, 0, 7))
        self.assertEqual(self.report.backup_counts(self.data, self.end.date()+timedelta(days=7)), (0, 0, 49))

    def test_incomplete_inputs_never_leak_or_claim_success(self):
        self.data["incident_history"] = "internal-private-value"
        with patch.object(self.report, "read_metrics", side_effect=TimeoutError("internal-private-value")):
            self.worker.tick(self.end)
        self.assertIn("내부 경고 이력 · 확인 필요", self.messages[0])
        self.assertIn("가용률 · 확인 필요", self.messages[0])
        self.assertNotIn("internal-private-value", self.messages[0])
        with self.assertRaises(ValueError):
            self.worker.tick(self.end.replace(tzinfo=None))


class DawnCarReceiptTests(unittest.TestCase):
    def test_previous_success_does_not_cover_today_before_nine(self):
        from unittest.mock import Mock
        client = Mock()
        now = datetime(2026, 12, 28, 19, 20, tzinfo=timezone.utc)
        completed = "2026-12-27T17:40:00Z"
        proof = dict(backup_id="car-care-20261227T173000Z-" + "a"*16,
                     finished_at=completed, restore_verified_at=completed,
                     restore_verified=True, status="success", remote_upload_status="confirmed",
                     artifact_sha256="a"*64, content_sha256="b"*64, snapshot_sha256="c"*64)
        state = dict(schema_version=1, scope=relay_main.CAR_BACKUP_SCOPE, observed_at=now.isoformat(),
                     proof=proof, retention=None)
        for day, finished, expected in (("2026-12-28", completed, "missing"),
                                        ("2026-12-29", "2026-12-28T17:40:00Z", "verified")):
            state["last_attempt"] = dict(day=day, status="skipped_unchanged", finished_at=finished)
            client.get_config_map.return_value = dict(
                metadata=dict(name=relay_main.CAR_BACKUP_STATE, namespace=relay_main.BOOK_BACKUP_NAMESPACE),
                data=dict(status_json=json.dumps(state)))
            self.assertTrue(relay_main.car_backup_summary(client, now)["verified"])
            self.assertEqual(relay_main._daily_results(client, now, "2026-12-29", None)["car"], expected)


class IndependentDailyCheckTests(unittest.TestCase):
    def setUp(self):
        from app import daily_check as dc
        from unittest.mock import Mock
        self.dc = dc
        self.now = datetime(2026, 12, 29, 0, 20, tzinfo=timezone.utc)
        self.client = Mock()
        self.keys = [relay_main.CONFIGMAP_BACKUP_DELIVERED_RUN_IDS_KEY] + [
            spec.state_key for spec in relay_main.PVC_BACKUP_SERVICES.values()]
        self.data = {}
        self.results = dict.fromkeys(relay_main.DAILY_TARGETS, "verified")
        self.data.update(dc.backup_snapshot(self.now.date(), self.results))
        self.client.get_config_map.return_value = {"data": self.data}
        self.item = dict(status="completed", run_id="abc", completed_at="2026-12-28T17:40:00Z")
        for module, method, value in [
            (dc, "relay_ready", True), (dc, "archive_status", "minor"),
            (relay_main, "_read_backup_report", self.item), (relay_main, "_read_pvc_backup_report", self.item),
            (relay_main, "_daily_results", self.results),
        ]:
            mock = patch.object(module, method, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        silent = patch("builtins.print")
        silent.start()
        self.addCleanup(silent.stop)

    def test_dawn_checks_today_directly_and_yesterday_after_rollup(self):
        dawn = self.now - timedelta(hours=5)
        self.data.clear()
        self.data.update(self.dc.backup_snapshot(date(2026, 12, 28), self.results))
        with patch.object(self.dc, "notify") as send:
            self.assertEqual(self.dc.run(self.client, dawn, preview=False), 0)
            send.assert_not_called()
        self.results["trade"] = "missing"
        report = self.dc.inspect(self.client, dawn)
        self.assertEqual(report["issues"], ["backup"])
        self.assertEqual(report["incomplete"], ["trade"])
        self.data.clear()
        self.assertIn("snapshot", self.dc.inspect(self.client, dawn)["issues"])

    def test_dawn_compares_previous_failures_and_recovery_across_year(self):
        dawn = datetime(2027, 1, 1, 4, 20, tzinfo=self.dc.KST)
        self.item["completed_at"] = "2026-12-31T17:44:00Z"
        prior = date(2026, 12, 31)
        for status in ("missing", "verified"):
            previous = dict(self.results, trade=status)
            self.data.update(self.dc.backup_snapshot(prior, previous))
            self.data["backup_daily_sent"] = json.dumps({"day": prior.isoformat(), "results": previous})
            if status == "verified":
                self.assertIn("daily", self.dc.inspect(self.client, dawn)["issues"])
                self.data["backup_daily_recovery"] = prior.isoformat()
            self.assertEqual(self.dc.inspect(self.client, dawn)["issues"], [])
        self.assertIn("snapshot", self.dc.inspect(self.client, dawn.replace(hour=9))["issues"])

    def test_current_day_and_recovery_are_silent(self):
        with patch.object(self.dc, "notify") as send:
            self.assertEqual(self.dc.run(self.client, self.now, preview=False), 0)
            for key in self.keys:
                event = "abc" if key == self.keys[0] else "abc-completed"
                self.data[key] = json.dumps([event])
                self.data[key + "_recovery"] = event
            self.data["backup_daily_sent"] = json.dumps({"day": "2026-12-29", "results": self.results})
            self.data["backup_daily_recovery"] = "2026-12-29"
            report = self.dc.inspect(self.client, self.now)
            self.assertEqual(len(report["recoveries"]), 4)
            self.assertEqual(report["issues"], [])
            send.assert_not_called()
            self.client.patch_config_map.assert_not_called()

    def test_unexpected_receipts_and_rejected_send(self):
        self.data[self.keys[1]] = '["abc-completed"]'
        self.data["backup_daily_sent"] = json.dumps({"day": "2026-12-29", "results": self.results})
        with patch.object(self.dc, "notify", return_value=False) as send:
            self.assertEqual(self.dc.run(self.client, self.now, preview=True), 1)
            send.assert_not_called()
            self.assertEqual(self.dc.run(self.client, self.now, preview=False), 1)
            send.assert_called_once()
            self.assertIn("정상 일일", send.call_args.args[0])
            self.assertIn("책 메모", send.call_args.args[0])
            self.assertNotIn("abc", send.call_args.args[0])

    def test_missing_evidence_and_relay_outage(self):
        self.item["completed_at"] = "2026-12-27T17:40:00Z"
        self.dc.relay_ready.side_effect = OSError
        self.dc.archive_status.side_effect = TimeoutError
        self.results["trade"] = "missing"
        self.assertEqual(set(self.dc.inspect(self.client, self.now)["issues"]),
                         {"relay", "archive", "snapshot", "receipts", "backup"})
        self.data.update(self.dc.backup_snapshot(self.now.date(), self.results))
        self.data["backup_daily_sent"] = json.dumps({"day": "2026-12-29", "results": self.results})
        self.assertNotIn("backup", self.dc.inspect(self.client, self.now)["issues"])
        self.client.get_config_map.side_effect = OSError("sensitive")
        with patch.object(self.dc, "notify", return_value=True) as send:
            self.assertEqual(self.dc.run(self.client, self.now, preview=False), 0)
            self.assertNotIn("sensitive", send.call_args.args[0])

    def test_tail_freshness_is_evaluated_after_reading_the_snapshot(self):
        read_at = self.now + timedelta(seconds=6)
        self.dc.inspect(self.client, self.now, clock=lambda: read_at)
        self.assertEqual(relay_main._daily_results.call_args.args[1], read_at)

    def test_utc_archive_grace_deadline_and_verification(self):
        values = dict(zip(self.dc.FIELDS, (1, self.now.timestamp(), self.now.timestamp()-87600, 0, 1, 1)))
        self.assertEqual(self.dc.coverage(self.now, values), "minor")
        values["latest_minor_news_gap"] = 0
        self.assertEqual(self.dc.coverage(self.now, values), "partial")
        values["latest_planned_reboot_gap"] = 1
        self.assertEqual(self.dc.coverage(self.now, values), "planned_reboot")
        values["latest_planned_reboot_gap"] = 0
        self.assertEqual(self.dc.coverage(self.now, values), "partial")
        values.pop("latest_planned_reboot_gap")
        values["latest_partial"] = 0
        self.assertEqual(self.dc.coverage(self.now, values), "complete")
        values["latest_preserved_day_timestamp_seconds"] -= 86400
        self.assertEqual(self.dc.coverage(self.now, values), "pending")
        later = self.now + timedelta(minutes=25)
        values["last_verified_timestamp_seconds"] = later.timestamp()
        self.assertEqual(self.dc.coverage(later, values), "unknown")
        values["verification_success"] = 0
        self.assertEqual(self.dc.coverage(self.now, values), "unknown")


if __name__ == "__main__":
    unittest.main()
