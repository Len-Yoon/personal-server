import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

WORKFLOW_PATH = Path(__file__).parents[1] / ".github" / "workflows" / "trivy-security.yml"
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")


class SupplyChainSecurityWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow_text = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.trivy_steps = re.findall(
            r"(?ms)^      - name: Scan .*?(?=^      - name:|\Z)", cls.workflow_text
        )

    def test_reports_filesystem_and_configuration_scans_on_push_and_pull_request(self):
        self.assertRegex(self.workflow_text, r"(?m)^  pull_request:\s*$")
        self.assertRegex(self.workflow_text, r"(?m)^  push:\n    branches:\n      - main\s*$")
        self.assertIn("security-scan:", self.workflow_text)
        self.assertEqual(len(self.trivy_steps), 2)
        scan_types = {re.search(r"(?m)^          scan-type: (\w+)$", step).group(1) for step in self.trivy_steps}
        self.assertEqual(scan_types, {"fs", "config"})

    def test_can_refresh_vulnerability_results_weekly_and_on_demand(self):
        self.assertRegex(self.workflow_text, r"(?m)^  workflow_dispatch:\s*$")
        self.assertRegex(self.workflow_text, r"(?m)^  schedule:\n    - cron: ['\"]17 2 \* \* 1['\"]$")

    def test_uses_are_full_sha_pinned_with_version_comments(self):
        action_lines = [line.strip() for line in self.workflow_text.splitlines() if "uses:" in line]
        self.assertGreaterEqual(len(action_lines), 2)
        for line in action_lines:
            reference, comment = line.split("#", 1)
            sha = reference.rsplit("@", 1)[1].strip()
            self.assertRegex(sha, SHA_PATTERN)
            self.assertTrue(comment.strip().startswith("v"))
        trivy_lines = [line for line in action_lines if "aquasecurity/trivy-action@" in line]
        self.assertEqual(len(trivy_lines), 2)
        for line in trivy_lines:
            self.assertRegex(line.split("#", 1)[1].strip(), r"^v\d+\.\d+\.\d+$")

    def test_high_and_critical_findings_block_with_read_only_contents_permission(self):
        self.assertRegex(self.workflow_text, r"(?ms)^permissions:\n  contents: read\s*$")
        self.assertTrue(all(re.search(r'(?m)^          severity: CRITICAL,HIGH$', step) for step in self.trivy_steps))
        self.assertTrue(all(re.search(r'(?m)^          exit-code: "1"$', step) for step in self.trivy_steps))
        self.assertTrue(all(re.search(r"(?m)^          format: table$", step) for step in self.trivy_steps))

    def test_python_security_is_pinned_isolated_and_blocking(self):
        job = yaml.safe_load(self.workflow_text)["jobs"]["python-security"]
        checkout, setup, install, check = job["steps"]
        self.assertTrue(setup["uses"].startswith("actions/setup-python@"))
        self.assertEqual(setup["with"]["python-version"], "3.12")
        self.assertFalse(checkout["with"]["persist-credentials"])
        self.assertRegex(install["run"], r"ruff==[0-9.]+ --hash=sha256:[a-f0-9]{64}'")
        self.assertIn("--require-hashes", install["run"])
        for flag in ("--isolated", "--ignore-noqa", "--statistics", "--select S2,S3,S5,S6,S7"):
            self.assertIn(flag, check["run"])
        self.assertNotIn("--exit-zero", check["run"])
        self.assertNotIn("continue-on-error", job)
        self.assertNotIn("continue-on-error", check)


class ReliabilityBackupWorkflowTest(unittest.TestCase):
    def test_book_restore_skips_only_known_unrelated_changes(self):
        workflow = yaml.safe_load(WORKFLOW_PATH.with_name("reliability-validation.yml").read_text())
        steps = workflow["jobs"]["isolated-release-validation"]["steps"]
        restore = next(step for step in steps if step["name"].startswith("Restore synthetic Book data"))
        self.assertEqual(restore["env"]["BOOK_RESTORE_BASE"], "${{ github.event.pull_request.base.sha || github.event.before }}")
        script = "python3() { printf 'restore invoked: %s\\n' \"$2\"; }\n" + restore["run"]
        cases = (
            (("portal-web/app/main.py",), None, False),
            (("infra/k8s/tools/slo-observation-archive.py",), None, False),
            (("book-memo/requirements.txt", "portal-web/app/main.py"), None, True),
            (("book-memo/tools/independent_restore_lab.py",), None, True),
            ((".github/workflows/reliability-validation.yml",), None, True),
            (("infra/k8s/tools/pvc_backup_retention.py",), None, True),
            (("portal-web/app/main.py",), "", True),
            (("portal-web/app/main.py",), "0" * 40, True),
            (("portal-web/app/main.py",), "remove-book-source", True),
        )
        for changed_paths, base_override, should_restore in cases:
            with self.subTest(changed_paths=changed_paths, base=base_override), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "reliability").mkdir()

                def git(*args):
                    return subprocess.check_output(
                        ["git", "-c", "user.email=fixture@example.invalid", "-c", "user.name=Fixture",
                         "-c", "commit.gpgsign=false", *args], cwd=root, text=True
                    ).strip()

                git("init", "--quiet")
                book_source = root / "book-memo/app/main.py"
                book_source.parent.mkdir(parents=True)
                book_source.write_text("seed")
                git("add", ".")
                git("commit", "--quiet", "-m", "base")
                base = git("rev-parse", "HEAD")
                for relative in changed_paths:
                    target = root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("change")
                if base_override == "remove-book-source":
                    book_source.unlink()
                elif base_override is not None:
                    base = base_override
                git("add", "-A")
                git("commit", "--quiet", "-m", "change")
                result = subprocess.run(
                    ["bash", "-c", script], cwd=root, text=True, capture_output=True, check=True,
                    env={**os.environ, "BOOK_RESTORE_BASE": base, "SOURCE_SHA": git("rev-parse", "HEAD"), "RUNNER_TEMP": temp},
                )
                if should_restore:
                    self.assertIn("restore invoked: book-memo/tools/independent_restore_lab.py", (root / "reliability/restore.log").read_text())
                else:
                    self.assertIn("Book restore lab skipped", result.stdout)
                    self.assertFalse((root / "reliability/restore.log").exists())


if __name__ == "__main__":
    unittest.main()
