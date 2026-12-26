import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).parents[1]


def run_scope(
    *paths: str,
    test_result: str | None = None,
    executed_checks: tuple[str, ...] | None = None,
) -> tuple[int, dict]:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as handle:
        handle.write("\n".join(paths))
        input_path = Path(handle.name)
    try:
        command = [
            sys.executable,
            "scripts/verify_change_scope.py",
            "--input",
            str(input_path),
        ]
        if test_result is not None:
            command.extend(["--test-result", test_result])
        if executed_checks is not None:
            command.append("--executed-checks")
            command.extend(executed_checks)
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        evidence = json.loads(completed.stdout) if completed.stdout else {}
        return completed.returncode, evidence
    finally:
        input_path.unlink()


def run_git_name_status(
    contents: bytes,
    *,
    executed_checks: tuple[str, ...] | None = None,
) -> tuple[int, dict]:
    with tempfile.NamedTemporaryFile("wb", delete=False) as handle:
        handle.write(contents)
        input_path = Path(handle.name)
    try:
        command = [
            sys.executable,
            "scripts/verify_change_scope.py",
            "--input",
            str(input_path),
            "--input-format",
            "git-name-status-z",
        ]
        if executed_checks is not None:
            command.append("--executed-checks")
            command.extend(executed_checks)
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        evidence = json.loads(completed.stdout) if completed.stdout else {}
        return completed.returncode, evidence
    finally:
        input_path.unlink()


def run_command(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "scripts/verify_change_scope.py", *args],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


class VerifyChangeScopeTests(unittest.TestCase):
    def test_service_changes_require_matching_checks(self):
        expected = {
            "portal-web/app/main.py": "portal",
            "system-agent/app/main.py": "system-agent",
            "crawler-worker/app/main.py": "crawler-worker",
            "homeops-executor/app/main.py": "homeops-executor",
            "youtube-memo/app/main.py": "youtube-memo",
            "book-memo/app/main.py": "book-memo",
            "car-care-worker/app/main.py": "car-care-worker",
        }
        for path, service in expected.items():
            with self.subTest(path=path):
                code, evidence = run_scope(path)
                self.assertEqual(code, 0)
                self.assertEqual(evidence["services"], [service])
                self.assertEqual(evidence["required_checks"], [service])

    def test_documentation_change_needs_no_service_test(self):
        code, evidence = run_scope(
            "README.md",
            "AGENTS.md",
            "CLAUDE.md",
            "docs/codex-work-loop.md",
            "docs/agent-loop-evidence.md",
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            evidence["documentation_files"],
            [
                "README.md",
                "AGENTS.md",
                "CLAUDE.md",
                "docs/codex-work-loop.md",
                "docs/agent-loop-evidence.md",
            ],
        )
        self.assertEqual(evidence["required_checks"], [])

    def test_sdd_report_is_documentation(self):
        path = ".superpowers/sdd/kst-display-unification/verification-report.md"

        code, evidence = run_scope(path)

        self.assertEqual(code, 0)
        self.assertEqual(evidence["documentation_files"], [path])
        self.assertEqual(evidence["unclassified_files"], [])
        self.assertEqual(evidence["required_checks"], [])

    def test_non_report_sdd_file_blocks_review(self):
        path = ".superpowers/sdd/kst-display-unification/verification-notes.md"

        code, evidence = run_scope(path)

        self.assertEqual(code, 2)
        self.assertEqual(evidence["documentation_files"], [])
        self.assertEqual(evidence["unclassified_files"], [path])

    def test_missing_input_is_an_input_error(self):
        completed = run_command()
        self.assertEqual(completed.returncode, 1)

    def test_unreadable_input_is_an_input_error(self):
        completed = run_command("--input", "/path/that/does/not/exist")
        self.assertEqual(completed.returncode, 1)

    def test_automation_changes_require_maintenance_check(self):
        paths = (
            ".github/workflows/ci.yml",
            "tests/test_verify_change_scope.py",
        )
        code, evidence = run_scope(*paths)
        self.assertEqual(code, 0)
        self.assertEqual(evidence["automation_files"], list(paths))
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["unclassified_files"], [])

    def test_mt4_watchdog_requires_maintenance(self):
        code, evidence = run_scope("scripts/windows-mt4-watchdog.ps1", executed_checks=())
        self.assertEqual(code, 2)
        self.assertEqual(evidence["missing_checks"], ["maintenance"])

    def test_windows_bootstrap_powershell_requires_maintenance_check(self):
        code, evidence = run_scope("scripts/windows-bootstrap.ps1", executed_checks=())

        self.assertEqual(code, 2)
        self.assertEqual(evidence["automation_files"], ["scripts/windows-bootstrap.ps1"])
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["missing_checks"], ["maintenance"])
        self.assertEqual(evidence["unclassified_files"], [])

    def test_k8s_documentation_and_tool_paths_require_maintenance_check(self):
        paths = (
            "infra/k8s/README.md",
            "infra/k8s/tools/sre-health-audit.sh",
        )

        code, evidence = run_scope(*paths)

        self.assertEqual(code, 0)
        self.assertEqual(evidence["infrastructure_files"], list(paths))
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["unclassified_files"], [])

    def test_generic_k8s_app_tool_requires_maintenance_check(self):
        path = "infra/k8s/tools/k3s-app-image-build.sh"

        code, evidence = run_scope(path, executed_checks=("maintenance",))

        self.assertEqual(code, 0)
        self.assertEqual(evidence["infrastructure_files"], [path])
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["unclassified_files"], [])

    def test_observability_lab_requires_maintenance_check(self):
        path = "infra/k8s/observability-lab/loki-values.yaml"

        code, evidence = run_scope(path, executed_checks=("maintenance",))
        self.assertEqual(code, 0)
        self.assertEqual(evidence["infrastructure_files"], [path])
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["unclassified_files"], [])

    def test_ansible_lab_paths_require_maintenance_check(self):
        paths = ("infra/ansible-lab/ansible.cfg", "infra/ansible-lab/playbooks/site.yml")
        code, evidence = run_scope(*paths, executed_checks=("maintenance",))
        self.assertEqual(code, 0)
        self.assertEqual(evidence["infrastructure_files"], list(paths))
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["unclassified_files"], [])

    def test_ansible_lab_does_not_allow_traversal_or_sibling_paths(self):
        paths = ("infra/ansible-lab/../scripts/deploy-n100.sh", "infra/ansible-lab-foreign/site.yml")
        code, evidence = run_scope(*paths, executed_checks=("maintenance",))
        self.assertEqual(code, 2)
        self.assertEqual(evidence["unclassified_files"], list(paths))

    def test_crawler_k3s_cutover_scope_requires_crawler_and_maintenance_checks(self):
        path = "infra/k8s/tools/crawler-worker-cutover.sh"

        code, evidence = run_scope(
            path,
            executed_checks=("maintenance", "crawler-worker"),
        )

        self.assertEqual(code, 0)
        self.assertEqual(
            evidence["required_checks"], ["maintenance", "crawler-worker"]
        )
        self.assertEqual(evidence["missing_checks"], [])

    def test_crawler_k3s_dedicated_infrastructure_requires_crawler_and_maintenance_checks(
        self,
    ):
        paths = (
            "infra/k8s/apps/crawler-worker.yaml",
            "infra/k8s/tools/crawler-worker-prepare.sh",
            "infra/k8s/tools/crawler-worker-cutover.sh",
            "infra/k8s/sre-telegram/crawler-news-observability.yaml",
        )

        code, evidence = run_scope(
            *paths,
            executed_checks=("maintenance", "crawler-worker"),
        )

        self.assertEqual(code, 0)
        self.assertEqual(evidence["infrastructure_files"], list(paths))
        self.assertEqual(
            evidence["required_checks"], ["maintenance", "crawler-worker"]
        )
        self.assertEqual(evidence["missing_checks"], [])

    def test_sre_telegram_relay_paths_require_only_maintenance_check(self):
        paths = (
            "sre-telegram-relay/app/main.py",
            "sre-telegram-relay/Dockerfile",
        )

        code, evidence = run_scope(*paths, executed_checks=("maintenance",))

        self.assertEqual(code, 0)
        self.assertEqual(evidence["services"], [])
        self.assertEqual(evidence["infrastructure_files"], list(paths))
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["unclassified_files"], [])

    def test_sre_telegram_relay_scope_rejects_traversal_and_near_miss_paths(self):
        paths = (
            "sre-telegram-relay/../scripts/maintenance.py",
            "sre-telegram-relay-extra/app/main.py",
        )

        code, evidence = run_scope(*paths, executed_checks=("maintenance",))

        self.assertEqual(code, 2)
        self.assertEqual(evidence["infrastructure_files"], [])
        self.assertEqual(evidence["blocked_files"], [])
        self.assertEqual(evidence["unclassified_files"], list(paths))

    def test_blocked_paths_remain_blocked_alongside_gitops_drafts(self):
        paths = (
            "infra/k8s/README.md",
            "scripts/other-tool.py",
        )

        code, evidence = run_scope(*paths, executed_checks=("maintenance",))

        self.assertEqual(code, 2)
        self.assertEqual(evidence["infrastructure_files"], [paths[0]])
        self.assertEqual(evidence["blocked_files"], [paths[1]])
        self.assertEqual(evidence["unclassified_files"], [])

    def test_path_traversal_cannot_enter_gitops_infrastructure_scope(self):
        path = "infra/k8s/../scripts/maintenance.py"

        code, evidence = run_scope(path, executed_checks=("maintenance",))

        self.assertEqual(code, 2)
        self.assertEqual(evidence["infrastructure_files"], [])
        self.assertEqual(evidence["blocked_files"], [])
        self.assertEqual(evidence["unclassified_files"], [path])

    def test_agent_loop_policy_files_are_maintainable_with_maintenance_check(self):
        paths = (
            "scripts/verify_change_scope.py",
            "tests/test_verify_change_scope.py",
        )

        code, evidence = run_scope(*paths, executed_checks=("maintenance",))

        self.assertEqual(code, 0)
        self.assertEqual(evidence["automation_files"], list(paths))
        self.assertEqual(evidence["blocked_files"], [])
        self.assertEqual(evidence["required_checks"], ["maintenance"])

    def test_change_harness_is_maintenance_policy_file(self):
        code, evidence = run_scope(
            "scripts/run_change_harness.py", executed_checks=("maintenance",)
        )

        self.assertEqual(code, 0)
        self.assertEqual(evidence["automation_files"], ["scripts/run_change_harness.py"])
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["blocked_files"], [])

    def test_token_measurement_recorder_is_maintenance_policy_file(self):
        code, evidence = run_scope(
            "scripts/record_token_measurement.py", executed_checks=("maintenance",)
        )

        self.assertEqual(code, 0)
        self.assertEqual(
            evidence["automation_files"], ["scripts/record_token_measurement.py"]
        )
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["blocked_files"], [])

    def test_local_test_venv_setup_is_a_maintenance_policy_file(self):
        code, evidence = run_scope(
            "scripts/setup-local-test-venvs.py", executed_checks=("maintenance",)
        )

        self.assertEqual(code, 0)
        self.assertEqual(evidence["automation_files"], ["scripts/setup-local-test-venvs.py"])
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["blocked_files"], [])

    def test_n100_classifier_is_maintenance_policy_file(self):
        code, evidence = run_scope(
            "scripts/classify-n100-safe-deployment.py", executed_checks=("maintenance",)
        )
        self.assertEqual(code, 0)
        self.assertEqual(evidence["automation_files"], ["scripts/classify-n100-safe-deployment.py"])
        self.assertEqual(evidence["blocked_files"], [])

    def test_safe_n100_deployment_scripts_are_narrow_maintenance_policy_files(self):
        paths = (
            "scripts/deploy-n100-safe.sh",
            "scripts/verify-n100-safe-deployment-health.sh",
        )
        code, evidence = run_scope(*paths, executed_checks=("maintenance",))
        self.assertEqual(code, 0)
        self.assertEqual(evidence["automation_files"], list(paths))
        self.assertEqual(evidence["blocked_files"], [])

    def test_remote_development_launchers_are_maintenance_policy_files(self):
        paths = (
            "scripts/n100-remote-dev.sh",
            "scripts/n100-remote-dev-remote.sh",
        )

        code, evidence = run_scope(*paths, executed_checks=("maintenance",))

        self.assertEqual(code, 0)
        self.assertEqual(evidence["automation_files"], list(paths))
        self.assertEqual(evidence["required_checks"], ["maintenance"])
        self.assertEqual(evidence["blocked_files"], [])

    def test_runtime_service_state_parser_is_maintenance_policy_file(self):
        code, evidence = run_scope(
            "scripts/runtime-service-state.sh", executed_checks=("maintenance",)
        )
        self.assertEqual(code, 2)
        self.assertEqual(evidence["automation_files"], ["scripts/runtime-service-state.sh"])
        self.assertEqual(
            evidence["required_checks"],
            ["maintenance", "crawler-worker", "youtube-memo", "book-memo"],
        )
        self.assertEqual(
            evidence["missing_checks"], ["crawler-worker", "youtube-memo", "book-memo"]
        )
        self.assertEqual(evidence["blocked_files"], [])

    def test_runtime_service_state_parser_accepts_all_required_service_checks(self):
        code, evidence = run_scope(
            "scripts/runtime-service-state.sh",
            executed_checks=("maintenance", "crawler-worker", "youtube-memo", "book-memo"),
        )
        self.assertEqual(code, 0)
        self.assertEqual(evidence["missing_checks"], [])

    def test_runtime_service_state_reader_requires_all_runtime_checks(self):
        code, evidence = run_scope(
            "scripts/runtime-service-state-reader.py",
            executed_checks=("maintenance", "crawler-worker", "youtube-memo", "book-memo"),
        )
        self.assertEqual(code, 0)
        self.assertEqual(evidence["missing_checks"], [])

    def test_approved_caddy_runtime_files_require_full_validation(self):
        paths = ("docker-compose.n100.yml", "caddy/Caddyfile", "caddy/Dockerfile")
        code, evidence = run_scope(*paths, executed_checks=("maintenance",))
        self.assertEqual(code, 2)
        self.assertEqual(evidence["blocked_files"], [])
        self.assertEqual(evidence["automation_files"], list(paths))
        self.assertEqual(evidence["missing_checks"], [
            "portal", "system-agent", "crawler-worker", "homeops-executor",
            "youtube-memo", "book-memo", "car-care-worker",
        ])

    def test_approved_portal_cutover_runtime_files_require_full_validation(self):
        paths = (
            "docker-compose.yml",
            "docker-compose.portal-bridge.yml",
            "scripts/deploy-n100.sh",
            "scripts/windows-bootstrap.sh",
            "scripts/verify-n100-deployment-health.sh",
        )
        code, evidence = run_scope(*paths, executed_checks=("maintenance",))

        self.assertEqual(code, 2)
        self.assertEqual(evidence["blocked_files"], [])
        self.assertEqual(evidence["automation_files"], list(paths))
        self.assertEqual(evidence["missing_checks"], [
            "portal",
            "system-agent",
            "crawler-worker",
            "homeops-executor",
            "youtube-memo",
            "book-memo",
            "car-care-worker",
        ])

    def test_host_maintenance_requires_all_service_checks(self):
        path = "scripts/maintenance.py"
        code, evidence = run_scope(path, executed_checks=("maintenance",))
        self.assertEqual(code, 2)
        self.assertEqual(evidence["blocked_files"], [])
        self.assertEqual(evidence["automation_files"], [path])
        self.assertEqual(evidence["required_checks"], [
            "maintenance", "portal", "system-agent", "crawler-worker",
            "homeops-executor", "youtube-memo", "book-memo", "car-care-worker",
        ])
        self.assertEqual(evidence["missing_checks"], [
            "portal", "system-agent", "crawler-worker", "homeops-executor",
            "youtube-memo", "book-memo", "car-care-worker",
        ])

    def test_blocked_changes_stop_review(self):
        for path in (
            "scripts/other-tool.py",
            "crawler-worker/app/services/news_scheduler.py",
        ):
            with self.subTest(path=path):
                code, evidence = run_scope(path)
                self.assertEqual(code, 2)
                self.assertEqual(evidence["blocked_files"], [path])

    def test_deployment_workflow_requires_maintenance_and_all_service_checks(self):
        path = ".github/workflows/deploy-n100.yml"

        incomplete_checks = ("maintenance",)
        code, evidence = run_scope(path, executed_checks=incomplete_checks)

        self.assertEqual(code, 2)
        self.assertEqual(evidence["blocked_files"], [])
        self.assertEqual(evidence["automation_files"], [path])
        self.assertEqual(
            evidence["required_checks"],
            [
                "maintenance",
                "portal",
                "system-agent",
                "crawler-worker",
                "homeops-executor",
                "youtube-memo",
                "book-memo",
                "car-care-worker",
            ],
        )
        self.assertEqual(
            evidence["missing_checks"],
            [
                "portal",
                "system-agent",
                "crawler-worker",
                "homeops-executor",
                "youtube-memo",
                "book-memo",
                "car-care-worker",
            ],
        )

        code, evidence = run_scope(
            path,
            executed_checks=(
                "maintenance",
                "portal",
                "system-agent",
                "crawler-worker",
                "homeops-executor",
                "youtube-memo",
                "book-memo",
                "car-care-worker",
            ),
        )

        self.assertEqual(code, 0)
        self.assertEqual(evidence["missing_checks"], [])

    def test_auth_supplier_requires_all_checks_without_allowing_neighbor_scripts(self):
        path = "scripts/homeops-auth-run.py"
        required = ("maintenance", "portal", "system-agent", "crawler-worker", "homeops-executor",
                    "youtube-memo", "book-memo", "car-care-worker")
        code, evidence = run_scope(path, executed_checks=("maintenance",))
        self.assertNotEqual(code, 0)
        self.assertEqual(evidence["required_checks"], list(required))
        code, evidence = run_scope(path, executed_checks=required)
        self.assertEqual(code, 0)
        code, evidence = run_scope("scripts/homeops-auth-run-extra.py", executed_checks=required)
        self.assertNotEqual(code, 0)
        self.assertEqual(evidence["blocked_files"], ["scripts/homeops-auth-run-extra.py"])

    def test_unknown_change_blocks_review(self):
        code, evidence = run_scope("unknown-area/config.toml")
        self.assertEqual(code, 2)
        self.assertEqual(evidence["unclassified_files"], ["unknown-area/config.toml"])

    def test_duplicate_paths_preserve_first_input_order(self):
        code, evidence = run_scope(
            "README.md", "portal-web/app/main.py", "README.md", "portal-web/app/main.py"
        )
        self.assertEqual(code, 0)
        self.assertEqual(evidence["changed_files"], ["README.md", "portal-web/app/main.py"])
        self.assertEqual(evidence["documentation_files"], ["README.md"])
        self.assertEqual(evidence["services"], ["portal"])

    def test_test_result_is_included(self):
        code, evidence = run_scope("README.md", test_result="success")
        self.assertEqual(code, 0)
        self.assertEqual(evidence["test_result"], "success")

    def test_missing_required_checks_fail_policy_validation(self):
        code, evidence = run_scope(
            "portal-web/app/main.py",
            ".github/workflows/ci.yml",
            executed_checks=("portal",),
        )
        self.assertEqual(code, 2)
        self.assertEqual(evidence["executed_checks"], ["portal"])
        self.assertEqual(evidence["missing_checks"], ["maintenance"])

    def test_executed_checks_satisfy_policy_validation(self):
        code, evidence = run_scope(
            "portal-web/app/main.py",
            ".github/workflows/ci.yml",
            executed_checks=("portal", "maintenance"),
        )
        self.assertEqual(code, 0)
        self.assertEqual(evidence["missing_checks"], [])

    def test_nul_separated_git_rename_includes_old_and_new_paths_verbatim(self):
        old_path = "docs/old name.md"
        new_path = "tests/new\t이름.py"
        contents = f"R100\0{old_path}\0{new_path}\0".encode()

        code, evidence = run_git_name_status(
            contents,
            executed_checks=("maintenance",),
        )

        self.assertEqual(code, 0)
        self.assertEqual(evidence["changed_files"], [old_path, new_path])
        self.assertEqual(evidence["documentation_files"], [old_path])
        self.assertEqual(evidence["automation_files"], [new_path])

    def test_legacy_n100_operations_runner_can_only_be_classified_for_deletion(self):
        path = "scripts/run-n100-operations.sh"

        deleted_code, deleted_evidence = run_git_name_status(
            f"D\0{path}\0".encode(),
            executed_checks=("maintenance",),
        )
        added_code, added_evidence = run_git_name_status(
            f"A\0{path}\0".encode(),
            executed_checks=("maintenance",),
        )

        self.assertEqual(deleted_code, 0)
        self.assertEqual(deleted_evidence["automation_files"], [path])
        self.assertEqual(deleted_evidence["blocked_files"], [])
        self.assertEqual(added_code, 2)
        self.assertEqual(added_evidence["blocked_files"], [path])

    def test_malformed_nul_separated_git_input_is_an_input_error(self):
        completed = run_command(
            "--input",
            __file__,
            "--input-format",
            "git-name-status-z",
        )
        self.assertEqual(completed.returncode, 1)


if __name__ == "__main__":
    unittest.main()
