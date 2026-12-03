import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TOOL = Path(__file__).resolve().parents[1] / "infra/k8s/tools/trade-results-recovery.py"
ROW = {
    "ticket": "11", "symbol": "NAS100", "side": "BUY", "currency": "USD",
    "opened_at": "2026-10-31T13:00:00+00:00", "closed_at": "2026-10-31T16:00:00+00:00",
    "profit": "-30", "commission": "-3", "swap": "-0.53",
}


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
