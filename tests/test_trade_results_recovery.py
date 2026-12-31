import fcntl
import copy
import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


TOOL = Path(__file__).resolve().parents[1] / "infra/k8s/tools/trade-results-recovery.py"
BACKUP = TOOL.with_name("trade-results-pvc-backup.py")
HANDOFF = TOOL.with_name("trade-results-after-sequence.py")
ROW = {
    "ticket": "11", "symbol": "NAS100", "side": "BUY", "currency": "USD",
    "opened_at": "2026-10-31T13:00:00+00:00", "closed_at": "2026-10-31T16:00:00+00:00",
    "profit": "-30", "commission": "-3", "swap": "-0.53",
}


class TradeResultsHandoffTests(unittest.TestCase):
    def test_same_day_job_reconciliation_rejects_template_drift(self):
        spec = importlib.util.spec_from_file_location("trade_handoff", HANDOFF)
        handoff = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(handoff)
        cronjob = {"metadata": {"uid": "trade-template"}, "spec": {"jobTemplate": {
            "spec": {"backoffLimit": 0, "template": {
                "spec": {"containers": [{"image": handoff.IMAGE}]}
            }}
        }}}
        desired = handoff.make_job(cronjob, "2026-12-04")
        self.assertEqual(desired["metadata"]["name"], "trade-results-pvc-backup-20261204")
        actual = copy.deepcopy(desired)
        actual["spec"]["selector"] = {"matchLabels": {"job-name": desired["metadata"]["name"]}}
        self.assertTrue(handoff.matching_job(actual, desired))
        actual["spec"]["template"]["spec"]["containers"][0]["image"] = "wrong-image"
        self.assertFalse(handoff.matching_job(actual, desired))


class TradeResultsBackupTests(unittest.TestCase):
    def test_backup_image_upgrades_sqlite(self):
        recipe = TOOL.parents[1] / "backup-automation/trade-results/Dockerfile"
        self.assertIn("'sqlite-libs>=3.54.1-r1'", recipe.read_text(encoding="utf-8"))


    def setUp(self):
        spec = importlib.util.spec_from_file_location("trade_backup", BACKUP)
        self.backup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.backup)

    def test_round_trip_verifies_remote_ciphertext_before_scratch_restore(self):
        self.verify_round_trip(corrupt_download=False)

    def test_corrupted_remote_copy_stops_before_decryption(self):
        self.verify_round_trip(corrupt_download=True)

    def verify_round_trip(self, *, corrupt_download):
        phases = []
        original_umask = os.umask(0o077)
        self.addCleanup(os.umask, original_umask)

        def capture(path):
            path.write_bytes(b"private-plaintext")

        def execute(*args, **_kwargs):
            if args[0] == "age" and args[1] == "-R":
                Path(args[-2]).write_bytes(b"encrypted")
                phases.append("encrypt")
            elif args[0] == "rclone" and "--immutable" in args:
                self.assertEqual(Path(args[-2]).read_bytes(), b"encrypted")
                self.assertFalse(Path(args[-2]).with_name("snapshot.json").exists())
                self.assertTrue(args[-1].startswith(self.backup.REMOTE + "/"))
                phases.append("upload")
            elif args[0] == "rclone":
                self.assertTrue(args[-2].startswith(self.backup.REMOTE + "/"))
                self.assertFalse(Path(args[-1]).with_name("snapshot.age").exists())
                Path(args[-1]).write_bytes(b"damaged" if corrupt_download else b"encrypted")
                phases.append("download")
            elif args[0] == "age" and args[1] == "-d":
                self.assertEqual(Path(args[-1]).name, "download.age")
                Path(args[-2]).write_bytes(b"restored")
                phases.append("decrypt")
            else:
                self.assertEqual(args[-2], "verify")
                self.assertEqual(Path(args[-1]).read_bytes(), b"restored")
                phases.append("restore")
                return "trade_results_recovery=PASS trades=1 months=1 collection=1"
            return ""

        with patch.object(self.backup, "capture", side_effect=capture), \
                patch.object(self.backup, "run", side_effect=execute), patch("builtins.print"):
            self.assertEqual(self.backup.main(), int(corrupt_download))
        expected = ["encrypt", "upload", "download"]
        if not corrupt_download:
            expected.extend(("decrypt", "restore"))
        self.assertEqual(phases, expected)


class TradeResultsRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.ledger = self.source / "closed-trades.json"
        self.ledger.write_text(json.dumps({"11": ROW}), encoding="utf-8")
        self.lock = self.ledger.with_suffix(".lock")
        self.lock.touch()
        self.collection = self.ledger.with_suffix(".collection.json")
        self.collection.write_text(json.dumps({"last_success": "2026-01-01T00:00:00+00:00",
                                               "new_count": 1}), encoding="utf-8")
        self.snapshot = self.root / "snapshot.json"

    def run_tool(self, *args):
        env = {**os.environ, "TRADE_RESULTS_LEDGER_PATH": str(self.ledger)}
        return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True,
                              text=True, env=env, timeout=10)

    def test_snapshot_restores_reporting_and_writes_only_to_the_isolated_copy(self):
        original = self.ledger.read_bytes(), self.collection.read_bytes()
        created = self.run_tool("snapshot", self.source, self.snapshot)
        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertIn("trades=1 months=1 collection=1", created.stdout)
        self.assertEqual(stat.S_IMODE(self.snapshot.stat().st_mode), 0o600)
        verified = self.run_tool("verify", self.snapshot)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertEqual(verified.stdout, created.stdout)
        self.assertEqual((self.ledger.read_bytes(), self.collection.read_bytes()), original)
        self.assertNotEqual(self.run_tool("snapshot", self.source, self.snapshot).returncode, 0)

    def test_sidecar_can_be_absent(self):
        self.collection.unlink()
        result = self.run_tool("snapshot", self.source, self.snapshot)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("collection=0", result.stdout)

    def test_snapshot_preserves_the_display_cutoff_and_underlying_records(self):
        history = self.ledger.with_suffix(".history.json")
        value = '{"revision":"' + "a" * 32 + '","cutoff":"2026-11-01T00:00:00+00:00"}'
        history.write_text(value, encoding="utf-8")
        created = self.run_tool("snapshot", self.source, self.snapshot)
        self.assertEqual(created.returncode, 0, created.stderr)
        self.assertIn("trades=1 months=1 collection=1", created.stdout)
        document = json.loads(self.snapshot.read_text(encoding="utf-8"))
        stored = document["files"]["closed-trades.history.json"]
        self.assertEqual(stored["text"], value)
        self.assertEqual(self.run_tool("verify", self.snapshot).returncode, 0)
        self.assertEqual(history.read_text(encoding="utf-8"), value)

        invalid = value.replace("+00:00", "+09:00")
        stored.update(text=invalid, sha256=hashlib.sha256(invalid.encode()).hexdigest())
        self.snapshot.write_text(json.dumps(document), encoding="utf-8")
        self.assertNotEqual(self.run_tool("verify", self.snapshot).returncode, 0)

    def test_snapshot_round_trips_optional_private_review_and_rejects_invalid_tags(self):
        review = {"note": "계획대로 진행\n다음 거래에서 확인", "tags": ["as-planned"]}
        self.ledger.write_text(json.dumps({"11": {**ROW, "review": review}}, ensure_ascii=False), encoding="utf-8")
        original = self.ledger.read_bytes()
        captured = self.run_tool("snapshot", self.source, self.snapshot)
        self.assertEqual(captured.returncode, 0, captured.stderr)
        self.assertEqual(self.run_tool("verify", self.snapshot).returncode, 0)
        self.assertNotIn(review["note"], captured.stdout)
        self.assertEqual(self.ledger.read_bytes(), original)
        saved = json.loads(self.snapshot.read_text(encoding="utf-8"))["files"]["closed-trades.json"]
        self.assertEqual(json.loads(saved["text"])["11"]["review"], review)
        self.ledger.write_text(json.dumps({"11": {**ROW, "review": {"note": "", "tags": ["unknown"]}}}),
                               encoding="utf-8")
        result = self.run_tool("snapshot", self.source, self.root / "invalid.json")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "invalid.json").exists())

    def test_snapshot_preserves_review_revisions_including_deleted_reviews(self):
        for with_review in (False, True):
            with self.subTest(with_review=with_review):
                row = {**ROW, "review_revision": "a" * 32}
                if with_review:
                    row["review"] = {"note": "보관할 복기", "tags": ["as-planned"]}
                self.ledger.write_text(json.dumps({"11": row}, ensure_ascii=False), encoding="utf-8")
                snapshot = self.root / f"revision-{with_review}.json"
                result = self.run_tool("snapshot", self.source, snapshot)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.run_tool("verify", snapshot).returncode, 0)
                doc = json.loads(snapshot.read_text())
                stored = json.loads(doc["files"]["closed-trades.json"]["text"])["11"]
                self.assertEqual(stored, row)
        for marker in (None, "A" * 32, "a" * 64, "short"):
            with self.subTest(marker=marker):
                self.ledger.write_text(json.dumps({"11": {**ROW, "review_revision": marker}}), encoding="utf-8")
                invalid = self.root / "invalid-revision.json"
                self.assertNotEqual(self.run_tool("snapshot", self.source, invalid).returncode, 0)
                self.assertFalse(invalid.exists())

    def test_snapshot_rejects_busy_writer_and_source_destination(self):
        with self.lock.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertNotEqual(self.run_tool("snapshot", self.source, self.snapshot).returncode, 0)
        self.assertNotEqual(self.run_tool(
            "snapshot", self.source, self.source / "copy.json").returncode, 0)
        self.assertFalse(self.snapshot.exists())

    def test_corruption_invalid_schema_and_unexpected_file_are_rejected(self):
        self.assertEqual(self.run_tool("snapshot", self.source, self.snapshot).returncode, 0)
        original = self.snapshot.read_text(encoding="utf-8")
        for anomaly in ("checksum", "schema", "path"):
            with self.subTest(anomaly=anomaly):
                snapshot = json.loads(original)
                entry = snapshot["files"]["closed-trades.json"]
                entry["text"] = entry["text"].replace("NAS100", "inva lid")
                if anomaly != "checksum":
                    entry["sha256"] = hashlib.sha256(entry["text"].encode()).hexdigest()
                if anomaly == "path":
                    snapshot["files"]["../outside"] = entry
                self.snapshot.write_text(json.dumps(snapshot), encoding="utf-8")
                result = self.run_tool("verify", self.snapshot)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stderr, "trade_results_recovery=FAIL\n")
                self.assertFalse((self.root / "outside").exists())


class HomeOpsBackupReceiptTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("ledger_backup", TOOL.with_name("homeops-ledger-backup.py"))
        self.backup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.backup)

    def run_backup(self, mode, downloaded, *, valid=True):
        def command(*args, **kwargs):
            if "lsjson" in args:
                missing = mode == "uploaded" and not kwargs.get("check", True)
                info = json.dumps({"Size": len(downloaded), "IsDir": False})
                return subprocess.CompletedProcess(args, 3 if missing else 0, stdout=info)
            if args[0] == "age" and "-R" in args:
                Path(args[args.index("-o") + 1]).write_bytes(b"uploaded bytes")
            elif "copyto" in args and args[-2].startswith("gdrive:"):
                Path(args[-1]).write_bytes(downloaded)
            return subprocess.CompletedProcess(args, 0)

        def snapshot(source, target):
            target.touch()

        with patch.object(self.backup, "command", command), patch.object(self.backup, "snapshot", snapshot), \
                patch.object(self.backup, "verify", return_value={"inflight": 0, "completed": 3, "expired": 0},
                             side_effect=None if valid else ValueError("invalid ledger")):
            self.backup.run_remote_backup()

    def test_hashes_downloaded_ciphertext_in_both_modes(self):
        for mode, data in (("uploaded", b"uploaded bytes"), ("existing", b"existing bytes")):
            with self.subTest(mode=mode), patch("builtins.print") as emit:
                self.run_backup(mode, data)
                emit.assert_called_once()
                self.assertTrue(emit.call_args.args[0].endswith(
                    f" mode={mode} inflight=0 completed=3 expired=0 ciphertext_sha256={hashlib.sha256(data).hexdigest()}"))

    def test_no_success_receipt_on_digest_mismatch_or_failed_restore(self):
        for mode in ("uploaded", "existing"):
            with self.subTest(mode=mode), patch("builtins.print") as emit:
                with self.assertRaisesRegex(ValueError, "digest differs" if mode == "uploaded" else "invalid ledger"):
                    self.run_backup(mode, b"different bytes", valid=mode == "uploaded")
                emit.assert_not_called()


class BackupTailObserverTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location("backup_tail", TOOL.with_name("backup-tail-observer.py"))
        self.observer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.observer)
        self.now = self.observer.datetime.fromisoformat("2026-12-25T00:01:00+00:00")
        self.history = [{"__REALTIME_TIMESTAMP": str(int(self.now.timestamp() - 36000) * 1000000)}]

    def row(self, message):
        return {"__REALTIME_TIMESTAMP": str(int(self.now.timestamp() - 3600) * 1000000), "MESSAGE": message}

    def observe(self, history, trade, homeops):
        with patch.object(self.observer, "journal", side_effect=[history, trade, homeops]) as read:
            state = self.observer.observe(self.now)
        self.assertIn("_SYSTEMD_USER_UNIT=personal-server-trade-results-backup.service", read.call_args_list[1].args)
        self.assertIn("_SYSTEMD_USER_UNIT=personal-server-homeops-ledger-backup.service", read.call_args_list[2].args)
        return state

    def test_existing_and_uploaded_are_verified_only_with_exact_current_receipts(self):
        for mode in ("existing", "uploaded"):
            trade = self.row("trade_backup_handoff=PASS date=2026-12-25")
            ledger = self.row("homeops_ledger_backup=PASS date=2026-12-25 "
                              f"mode={mode} inflight=0 completed=3 expired=0")
            self.assertEqual(self.observe([], [trade], [ledger]), dict(
                day="2026-12-25", observed_at=self.now.isoformat(), trade="verified", homeops="verified"))

    def test_homeops_digest_must_be_complete_lowercase_hex_when_present(self):
        for mode in ("existing", "uploaded"):
            prefix = (f"homeops_ledger_backup=PASS date=2026-12-25 mode={mode} "
                      "inflight=0 completed=3 expired=0 ciphertext_sha256=")
            for value in ("a1" * 32, "", "0" * 63, "f" * 65, "G" * 64, "A" * 64, "0" * 64 + " extra"):
                with self.subTest(mode=mode, value=value):
                    result = self.observe(self.history, [], [self.row(prefix + value)])
                    self.assertEqual(result["homeops"], "verified" if value == "a1" * 32 else "missing")

    def test_old_or_partial_receipts_do_not_hide_missing_runs(self):
        rows = [self.row("trade_backup_handoff=PASS date=2026-12-24"),
                self.row("trade_backup_handoff=PASS date=2026-12-25 extra")]
        state = self.observe(self.history, rows, [])
        self.assertEqual((state["trade"], state["homeops"]), ("missing", "missing"))

    def test_incomplete_journal_is_unknown_and_does_not_block_other_receipts(self):
        good = [self.row("trade_backup_handoff=PASS date=2026-12-25")]
        for result in (OSError(), subprocess.TimeoutExpired("journalctl", 12),
                       [{}], [self.row("other")] * 100):
            state = self.observe(self.history, good, result)
            self.assertEqual((state["trade"], state["homeops"]), ("verified", "unknown"))
        self.assertEqual(self.observe([], [], [])["trade"], "unknown")
        self.assertEqual(self.observe(ValueError(), good, [])["homeops"], "unknown")

    def test_kst_day_and_only_one_key_published_with_explicit_flag(self):
        now = self.observer.datetime.fromisoformat("2026-12-24T15:01:00+00:00")
        with patch.object(self.observer, "journal", return_value=[]):
            state = self.observer.observe(now)
        self.assertEqual(state["day"], "2026-12-25")
        with patch.object(self.observer, "observe", return_value=state), \
                patch.object(subprocess, "run") as run, patch("builtins.print"):
            for args in ([], ["--check"]):
                with patch.object(sys, "argv", ["observer", *args]):
                    self.assertEqual(self.observer.main(), 0)
            run.assert_not_called()
            with patch.object(sys, "argv", ["observer", "--publish"]):
                self.assertEqual(self.observer.main(), 0)
                run.assert_called_once()
                args = run.call_args.args[0]
                self.assertEqual(args[-8:-1], ["-n", "monitoring", "patch", "configmap",
                                              "sre-telegram-relay-state", "--type=merge", "-p"])
                self.assertEqual(json.loads(args[-1]), {"data": {
                    "backup_tail_v1": json.dumps(state, separators=(",", ":"))}})
                run.side_effect = subprocess.CalledProcessError(1, "kubectl")
                self.assertEqual(self.observer.main(), 1)
