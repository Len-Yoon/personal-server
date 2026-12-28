import importlib.util
import io
import json
import subprocess
import unittest
from contextlib import nullcontext, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch


SPEC = importlib.util.spec_from_file_location(
    "boot_check", Path(__file__).resolve().parents[1] / "infra/k8s/tools/n100-boot-check.py")
boot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(boot)


class BootCheckTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 12, tzinfo=boot.sequence.KST)
        self.seq = dict(run_date="2026-12-28", current="none", status="completed",
                        results=json.dumps(dict.fromkeys(boot.sequence.ORDER, "passed")))
        self.resources = {
            "configmap/" + boot.sequence.STATE_NAME: {"data": self.seq},
            "jobs": {"items": []}, "pods": {"items": []},
            "deployments": {"items": [
                dict(metadata=dict(name=name, generation=2), spec=dict(replicas=1),
                     status=dict(observedGeneration=2, availableReplicas=1, readyReplicas=1,
                                 updatedReplicas=1)) for name in boot.APPS]},
            "pvc": {"items": [dict(metadata=dict(name=name), status=dict(phase="Bound"))
                              for name in boot.CLAIMS]},
        }
        for stage in boot.sequence.STAGES.values():
            self.resources["configmap/" + stage.status_name] = {"data": dict(status="completed", lock_run_id="")}
        del self.resources["configmap/sre-telegram-backup-status"]["data"]["lock_run_id"]
        self.active = set()
        self.disabled = set()
        self.container = "running healthy"

    def run_cmd(self, command, **kwargs):
        self.assertGreater(kwargs["timeout"], 0)
        self.assertLessEqual(kwargs["timeout"], 14)
        if command[0] == "docker":
            self.assertEqual(command[1], "inspect")
            return "running none\n" * 4 + self.container
        if command[0] == "systemctl":
            rows = []
            for unit in command:
                if unit.endswith((".service", ".timer")):
                    timer = unit.endswith(".timer")
                    active = "active" if timer or unit in self.active else "inactive"
                    state = "disabled" if unit in self.disabled else "enabled"
                    rows.append(f"Id={unit}\nLoadState=loaded\nActiveState={active}\nUnitFileState={state}")
            return "\n\n".join(rows)
        self.assertEqual(command[:4], ["sudo", "-n", "k3s", "kubectl"])
        key = command[command.index("get") + 1]
        return json.dumps(self.resources[key])

    def check(self, mode, passed):
        with patch.object(boot.sequence, "local_lock", return_value=nullcontext()), \
                patch.object(subprocess, "check_output", side_effect=self.run_cmd):
            result = boot.check(mode, self.now)
        self.assertEqual(result == "PASS", passed, result)

    def test_normal(self):
        self.check("--pre", True)
        self.check("--post", True)

    def test_protected_hours_and_stale_sequence(self):
        self.now = self.now.replace(hour=2, minute=5)
        self.check("--pre", False)
        self.now = self.now.replace(hour=7)
        self.seq["run_date"] = "2026-12-27"
        self.check("--pre", False)

    def test_late_backup_and_container_failures(self):
        self.now = self.now.replace(hour=3, minute=59)
        self.check("--pre", False)
        self.now = self.now.replace(hour=4, minute=0)
        self.check("--pre", True)
        self.active.add("personal-server-homeops-ledger-backup.service")
        self.check("--pre", False)
        for self.container in ("running unhealthy", "exited none", ""):
            self.check("--post", False)

    def test_sequence_and_lock(self):
        for state in ("running", "blocked", "unknown"):
            self.seq["status"] = state
            self.check("--pre", False)
        self.seq["status"] = "completed"
        receipt = self.resources["configmap/book-pvc-backup-state"]["data"]
        receipt["lock_run_id"] = "busy"
        self.check("--pre", False)
        receipt.pop("lock_run_id")
        self.check("--pre", False)

    def test_running_tails_and_incomplete_jobs(self):
        for tail in ("car-care", "trade-results", "homeops-ledger"):
            self.active = {f"personal-server-{tail}-backup.service"}
            self.check("--pre", False)
        self.active.clear()
        self.resources["jobs"]["items"] = [{"metadata": {"name": "book-pvc-backup-pending"}}]
        self.check("--pre", False)
        self.resources["jobs"]["items"].clear()
        self.resources["pods"]["items"] = [{"metadata": {"name": "car-care-backup-pending"}}]
        self.check("--pre", False)

    def test_post_readiness(self):
        self.disabled.add("personal-server-backup-tail-observer.timer")
        self.check("--post", False)
        self.disabled.clear()
        self.resources["deployments"]["items"][0]["status"]["observedGeneration"] = 1
        self.check("--post", False)
        self.resources["deployments"]["items"][0]["status"]["observedGeneration"] = 2
        self.resources["pvc"]["items"][0]["status"]["phase"] = "Pending"
        self.check("--post", False)
        self.resources["pvc"]["items"].clear()
        self.check("--post", False)

    def test_errors_are_sanitized(self):
        for error in (OSError("private"), subprocess.TimeoutExpired("private", 2), ValueError("private")):
            stream = io.StringIO()
            with patch.object(boot, "check", side_effect=error), redirect_stdout(stream):
                self.assertEqual(boot.main(["--pre"]), 1)
            self.assertNotIn("private", stream.getvalue())

    def test_after_midnight_previous_day_and_backup_account(self):
        self.now = self.now.replace(day=29, hour=1, minute=59)
        self.check("--pre", True)
        job = {"metadata": {"name": "manual-run"},
               "spec": {"template": {"spec": {"serviceAccountName": "youtube-pvc-backup"}}}}
        self.resources["jobs"]["items"].append(job)
        self.check("--pre", False)
        job["status"] = {"conditions": [{"type": "Complete", "status": "True"}]}
        self.check("--pre", True)

    def test_missing_unit_or_failed_flock_blocks_reboot(self):
        with patch.object(boot.sequence, "local_lock", side_effect=BlockingIOError), \
                patch.object(boot, "datetime") as clock, redirect_stdout(io.StringIO()):
            clock.now.return_value = self.now
            self.assertEqual(boot.main(["--pre"]), 1)
        output = "Id=personal-server-pvc-backup-sequence.service\nLoadState=loaded\nActiveState=inactive"
        self.assertFalse(boot.units_ready(lambda cmd: output, boot.SERVICES, "service"))

    def test_unready_or_missing_deployment(self):
        apps = self.resources["deployments"]["items"]
        apps[0]["status"]["readyReplicas"] = 0
        self.check("--post", False)
        apps.pop(0)
        self.check("--post", False)
