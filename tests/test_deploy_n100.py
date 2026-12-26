from tests.private_fixture import write_fixture
import os
import json
import subprocess
import tempfile
import unittest
import shutil
from pathlib import Path
from tests.n100_fixture import copy_runtime_scripts
from tests.test_homeops_auth_bootstrap import secret_reader_fixture


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github" / "workflows" / "deploy-n100.yml").read_text(encoding="utf-8")
CI_WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
CI_TEST_MATRIX = json.loads((ROOT / "tests" / "ci_test_matrix.json").read_text(encoding="utf-8"))
SCRIPT = (ROOT / "scripts" / "deploy-n100.sh").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
HANDOFF = (ROOT / "docs" / "agent-handoff.md").read_text(encoding="utf-8")
GUIDE = (ROOT / "docs" / "n100-github-auto-deploy.md").read_text(encoding="utf-8") if (ROOT / "docs" / "n100-github-auto-deploy.md").exists() else ""
HOMEOPS_REQUIREMENTS = (ROOT / "homeops-executor" / "requirements.txt").read_text(encoding="utf-8")
CRAWLER_REQUIREMENTS = (ROOT / "crawler-worker" / "requirements.txt").read_text(encoding="utf-8")


class DeployN100Tests(unittest.TestCase):
    REVISION = "a" * 40

    def prepare_deploy(self, root, fake_bin):
        copy_runtime_scripts(root)
        contract = root / "infra" / "k8s" / "tools"
        contract.mkdir(parents=True)
        shutil.copy2(ROOT / "infra" / "k8s" / "tools" / "homeops-auth-contract.py", contract)
        (fake_bin / "git").write_text(
            "#!/bin/sh\ncase \"$*\" in\n"
            f"'rev-parse --show-toplevel') printf '%s\\n' '{root}' ;;\n"
            "'symbolic-ref --quiet --short HEAD') printf 'main\\n' ;;\n"
            f"'rev-parse HEAD'|'rev-parse refs/remotes/origin/main') printf '{self.REVISION}\\n' ;;\n"
            "'status --porcelain --untracked-files=normal') exit 0 ;;\n"
            "*) exit 1 ;;\nesac\n", encoding="utf-8",
        )

    def test_manual_deploy_guards_preserve_real_git_and_files_before_docker(self):
        for scenario in ("missing", "malformed", "wrong_revision", "branch", "detached",
                         "remote", "staged", "unstaged", "untracked", "mixed_checkout",
                         "missing_env", "missing_data", "wrong_wsl_root", "ready"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                root = Path(directory).resolve()
                copy_runtime_scripts(root, wsl=scenario == "wrong_wsl_root")
                (root / ".gitignore").write_text(".env\ndata/\nbin/\ncalls\n")
                (root / ".env").write_text("fixture=true\n")
                (root / "data").mkdir()
                (root / "sentinel").write_text("original\n")
                fake_bin = root / "bin"
                fake_bin.mkdir()
                calls = root / "calls"
                (fake_bin / "docker").write_text(
                    "#!/bin/sh\nprintf '%s\\n' \"$*\" >> \"$CALLS\"\nexit 42\n")
                (fake_bin / "docker").chmod(0o755)

                def git(*args):
                    return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.DEVNULL, text=True).strip()

                git("init", "-b", "main")
                git("add", ".")
                git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "-c", "core.hooksPath=/dev/null", "commit", "-m", "fixture")
                revision = git("rev-parse", "HEAD")
                git("update-ref", "refs/remotes/origin/main", revision)
                args = [str(root), revision]
                script = root / "scripts" / "deploy-n100.sh"
                if scenario == "missing": args.pop()
                elif scenario == "malformed": args[-1] = "main"
                elif scenario == "wrong_revision": args[-1] = "0" * 40
                elif scenario == "branch": git("checkout", "-b", "feature")
                elif scenario == "detached": git("checkout", "--detach")
                elif scenario == "remote": git("update-ref", "-d", "refs/remotes/origin/main")
                elif scenario in ("staged", "unstaged"):
                    (root / "sentinel").write_text("preserve this change\n")
                    if scenario == "staged": git("add", "sentinel")
                elif scenario == "untracked": (root / "untracked").write_text("preserve this file\n")
                elif scenario == "mixed_checkout": script = ROOT / "scripts" / "deploy-n100.sh"
                elif scenario == "missing_env": (root / ".env").unlink()
                elif scenario == "missing_data": (root / "data").rmdir()
                before = (git("rev-parse", "HEAD"), git("status", "--porcelain"), (root / "sentinel").read_bytes())
                result = subprocess.run(["bash", str(script), *args], capture_output=True, text=True,
                    env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                         "CALLS": str(calls), "DOCKER_WAIT_ATTEMPTS": "1", "DOCKER_WAIT_SECONDS": "0"})
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls.exists(), scenario == "ready", result.stderr)
                if scenario == "wrong_wsl_root":
                    self.assertIn("n100_legacy_deploy_admission_closed", result.stderr)
                if scenario == "ready": self.assertEqual(calls.read_text(), "info\n")
                self.assertEqual(before, (git("rev-parse", "HEAD"), git("status", "--porcelain"), (root / "sentinel").read_bytes()))
                if scenario == "untracked": self.assertEqual((root / "untracked").read_text(), "preserve this file\n")

    def test_deploy_workflow_classifies_the_exact_push_range_before_runner_allocation(self):
        changes_job = WORKFLOW.split("\n  deploy:", maxsplit=1)[0]

        self.assertIn("name: Classify safe N100 deployment", WORKFLOW)
        self.assertIn("runs-on: ubuntu-latest", changes_job)
        self.assertIn("context.payload.before", changes_job)
        self.assertIn("github.sha", changes_job)
        self.assertIn("classify-n100-safe-deployment.py", changes_job)
        self.assertIn("actions/github-script@3a2844b7e9c422d3c10d287c895573f7108da1b3 # v9", changes_job)
        self.assertIn("listWorkflowRuns", changes_job)
        self.assertIn("workflow_id: 'ci.yml'", changes_job)
        self.assertIn("core.setOutput('ci_sha'", changes_job)
        self.assertIn("--base \"${{ steps.wait-ci.outputs.base_sha }}\"", changes_job)
        self.assertIn("--head \"${{ github.sha }}\"", changes_job)
        self.assertNotIn("--base HEAD^", changes_job)
        self.assertIn("deploy_action", changes_job)
        self.assertIn("deploy_services", changes_job)
        self.assertIn("deploy_reason", changes_job)
        self.assertIn("action=blocked", changes_job)
        self.assertIn("exit 1", changes_job)
        self.assertNotIn("git diff --quiet HEAD^ HEAD --", changes_job)

    def test_workflow_waits_for_successful_main_ci_for_the_exact_push_before_using_n100_runner(self):
        self.assertIn("push:", WORKFLOW)
        self.assertIn("branches: [main]", WORKFLOW)
        self.assertIn("candidate.head_sha === context.sha", WORKFLOW)
        self.assertIn("run.conclusion !== 'success'", WORKFLOW)
        self.assertIn("await new Promise", WORKFLOW)
        self.assertIn("actions: read", WORKFLOW)
        self.assertIn("runs-on: [self-hosted, Windows, X64]", WORKFLOW)
        self.assertIn("C:\\personal-server", WORKFLOW)
        self.assertIn("wsl.exe -d Ubuntu-24.04 -- bash -lc", WORKFLOW)
        self.assertIn("shell: cmd", WORKFLOW)
        self.assertNotIn("shell: powershell", WORKFLOW)
        self.assertNotIn("shell: pwsh", WORKFLOW)
        self.assertIn('git show \\"$N100_SAFE_DEPLOY_SHA:scripts/deploy-n100-safe.sh\\"', WORKFLOW)
        self.assertIn(r'deploy_script=\$(mktemp)', WORKFLOW)
        self.assertIn("chmod 700", WORKFLOW)
        self.assertNotIn("bash ./scripts/deploy-n100.sh", WORKFLOW)
        self.assertNotIn("N100_SSH_KEY", WORKFLOW)

    def test_deploy_queue_preserves_pending_disjoint_service_releases(self):
        deploy_job = WORKFLOW.split("\n  deploy:", maxsplit=1)[1]
        self.assertIn("cancel-in-progress: false", deploy_job)
        self.assertIn("queue: max", deploy_job)

    def test_workflow_passes_verified_push_sha_and_selected_services_to_safe_script(self):
        deploy_job = WORKFLOW.split("\n  deploy:", maxsplit=1)[1]

        self.assertIn("needs.changes.outputs.action == 'deploy'", deploy_job)
        self.assertIn("github.sha", deploy_job)
        self.assertIn("N100_SAFE_DEPLOY_SERVICES", deploy_job)
        self.assertIn("N100_SAFE_DEPLOY_SHA", deploy_job)
        self.assertIn('set "WSLENV=N100_SAFE_DEPLOY_SHA:N100_SAFE_DEPLOY_SERVICES"', deploy_job)
        self.assertIn('\\"$N100_SAFE_DEPLOY_SERVICES\\"', deploy_job)
        self.assertIn('\\"$N100_SAFE_DEPLOY_SHA\\"', deploy_job)
        self.assertIn('git show \\"$N100_SAFE_DEPLOY_SHA:scripts/deploy-n100-safe.sh\\"', deploy_job)
        self.assertIn(r'bash \"\$deploy_script\"', deploy_job)
        self.assertNotIn("services=${services//,/ }", deploy_job)
        self.assertNotIn("services='${{ needs.changes.outputs.services }}'", deploy_job)

    def test_workflow_limits_both_jobs_to_the_main_push_event(self):
        changes_job, deploy_job = WORKFLOW.split("\n  deploy:", maxsplit=1)
        for job in (changes_job, deploy_job):
            with self.subTest(job=job):
                self.assertNotIn("github.event.workflow_run", job)
        self.assertIn("branches: [main]", WORKFLOW)

    def test_workflow_never_allocates_n100_runner_for_blocked_paths(self):
        changes_job, deploy_job = WORKFLOW.split("\n  deploy:", maxsplit=1)

        self.assertIn("action=blocked", changes_job)
        self.assertIn("exit 1", changes_job)
        self.assertIn("runs-on: ubuntu-latest", changes_job)
        self.assertIn("needs.changes.outputs.action == 'deploy'", deploy_job)
        self.assertNotIn("workflow_dispatch", WORKFLOW)

    def test_workflow_marks_blocked_paths_as_successful_no_deploy_outcomes(self):
        changes_job = WORKFLOW.split("\n  deploy:", maxsplit=1)[0]
        blocked_case = changes_job[
            changes_job.index("blocked)") : changes_job.index("*)", changes_job.index("blocked)"))
        ]

        self.assertIn("action=blocked; automatic N100 deployment is skipped", blocked_case)
        self.assertNotIn("exit 1", blocked_case)

    def test_workflow_keeps_invalid_classification_as_a_failure(self):
        changes_job = WORKFLOW.split("\n  deploy:", maxsplit=1)[0]
        invalid_case = changes_job[changes_job.index("*)") : changes_job.index("esac")]

        self.assertIn("action=invalid; automatic N100 deployment is refused", invalid_case)
        self.assertIn("exit 1", invalid_case)

    def test_safe_cd_guide_marks_blocked_paths_as_successful_no_deploy(self):
        self.assertIn("성공적으로 배포 생략", GUIDE)

    def test_ci_covers_homeops_news_routes_and_deploy_script(self):
        commands = "\n".join(entry["test_command"] for entry in CI_TEST_MATRIX)

        self.assertIn("tests/run_service_tests.py --github-matrix", CI_WORKFLOW)
        self.assertIn("tests.test_homeops", commands.split())
        self.assertIn("tests.test_homeops_notifier", commands.split())
        self.assertIn("tests.homeops_executor.test_docker_ops", commands)
        self.assertIn("tests.crawler_worker.test_news_routes", commands)
        self.assertIn("tests.test_deploy_n100", commands)

    def test_homeops_executor_test_client_dependency_is_pinned(self):
        self.assertNotIn("httpx", HOMEOPS_REQUIREMENTS)
        self.assertIn("httpx==0.28.1", next(item for item in CI_TEST_MATRIX if item["name"] == "homeops-executor")["extra_packages"])

    def test_crawler_worker_test_client_dependency_is_pinned(self):
        self.assertNotIn("httpx", CRAWLER_REQUIREMENTS)
        self.assertIn("httpx==0.28.1", next(item for item in CI_TEST_MATRIX if item["name"] == "crawler-worker")["extra_packages"])

    def test_deploy_workflow_delegates_health_and_rollback_to_safe_entrypoint(self):
        deploy_job = WORKFLOW.split("\n  deploy:", maxsplit=1)[1]
        self.assertIn("Run safe deployment", deploy_job)
        self.assertIn('git show \\"$N100_SAFE_DEPLOY_SHA:scripts/deploy-n100-safe.sh\\"', deploy_job)
        self.assertIn(r'bash \"\$deploy_script\"', deploy_job)
        self.assertNotIn("verify-n100-deployment-health.sh", deploy_job)
        self.assertNotIn("deploy-n100.sh", deploy_job)

    def test_deploy_health_check_is_portal_runtime_marker_aware(self):
        """K3s/cutover must not be judged as a missing Compose Portal writer."""
        health_check = (ROOT / "scripts" / "verify-n100-deployment-health.sh").read_text(
            encoding="utf-8"
        )

        self.assertIn("portal_runtime_marker=data/portal-runtime.mode", health_check)
        self.assertIn('case "$portal_runtime_mode" in', health_check)
        self.assertIn("compose)", health_check)
        self.assertIn("k3s)", health_check)
        self.assertIn("cutover)", health_check)
        self.assertIn("Invalid portal runtime marker", health_check)
        self.assertIn("http://127.0.0.1:8000/health", health_check)
        self.assertIn("http://127.0.0.1:30080/health", health_check)

        compose_case = health_check[health_check.index("compose)") : health_check.index("k3s)")]
        k3s_case = health_check[health_check.index("k3s)") : health_check.index("cutover)")]
        cutover_case = health_check[health_check.index("cutover)") : health_check.index("*)")]
        self.assertIn("grep -Fx -- portal-web", compose_case)
        self.assertIn("grep -Fx -- portal-web", k3s_case)
        self.assertIn("grep -Fx -- portal-web", cutover_case)
        self.assertNotIn("http://127.0.0.1:8000/health", k3s_case)
        self.assertNotIn("http://127.0.0.1:8000/health", cutover_case)
        self.assertIn("for service in", health_check)
        self.assertIn("for url in", health_check)
        self.assertIn("seq 1 18", health_check)
        self.assertIn("sleep 5", health_check)
        self.assertNotIn(".env", health_check)

    def test_deploy_refuses_to_mount_blank_portal_state(self):
        """Deploy must stop before Compose can create a blank Portal state mount."""
        self.assertIn("require_portal_state_ready", SCRIPT)
        self.assertIn("Portal state migration is required before Compose Portal can start", SCRIPT)
        self.assertIn("PRAGMA quick_check", SCRIPT)
        self.assertLess(
            SCRIPT.index("require_portal_state_ready"),
            SCRIPT.index("up -d --build portal-web"),
        )

    def test_deploy_parses_the_runtime_marker_before_selecting_compose_portal(self):
        """An invalid mode must not silently restart the former Compose writer."""
        self.assertIn("PORTAL_RUNTIME_MARKER", SCRIPT)
        self.assertIn("load_portal_runtime_mode", SCRIPT)
        self.assertIn("Invalid portal runtime marker", SCRIPT)
        self.assertIn("case \"$PORTAL_RUNTIME_MODE\" in", SCRIPT)
        self.assertLess(
            SCRIPT.index("load_portal_runtime_mode"),
            SCRIPT.index("up -d --build portal-web"),
        )

    def test_deploy_keeps_compose_portal_stopped_for_cutover_and_k3s(self):
        """Only explicit compose mode may include portal-web in the deploy command."""
        self.assertIn("cutover|k3s)", SCRIPT)
        self.assertIn("--no-deps caddy", SCRIPT)
        self.assertIn("HOMEOPS_DOCKER_MANAGED_SERVICES=\"system-agent,crawler-worker,youtube-memo,book-memo,caddy,homeops-executor\"", SCRIPT)
        deploy_runtime = SCRIPT[SCRIPT.index("deploy_runtime_services() {") :]
        mode_body = deploy_runtime[deploy_runtime.index("cutover|k3s)") :]
        mode_body = mode_body[: mode_body.index(";;")]
        self.assertNotIn("portal-web", mode_body)

    def test_k3s_marker_restarts_only_bridge_dependencies_and_caddy(self):
        """The deploy entrypoint must honor K3s marker state at runtime, not just in text."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".git").mkdir()
            (root / ".env").write_text("unused=true\n", encoding="utf-8")
            (root / "data").mkdir()
            (root / "data" / "portal-runtime.mode").write_text("k3s\n", encoding="utf-8")
            bridge = root / "docker-compose.portal-bridge.yml"
            bridge.write_text("services: {}\n", encoding="utf-8")
            calls = root / "calls"
            fake_bin = root / "bin"
            fake_bin.mkdir()
            self.prepare_deploy(root, fake_bin)
            (fake_bin / "docker").write_text(
                "#!/bin/sh\n"
                f"printf '%s|%s\\n' \"${{DOCKER_BRIDGE_GATEWAY:-unset}}\" \"$*\" >> '{calls}'\n"
                "if [ \"$1\" = network ] && [ \"$2\" = inspect ]; then echo 172.17.0.1; fi\n",
                encoding="utf-8",
            )
            write_fixture(fake_bin / "sudo", secret_reader_fixture(), executable=True)
            for tool in fake_bin.iterdir():
                tool.chmod(0o700)

            result = subprocess.run(
                ["bash", str(root / "scripts" / "deploy-n100.sh"), str(root), self.REVISION],
                env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            recorded = calls.read_text(encoding="utf-8")
            self.assertIn(f"-f {bridge}", recorded)
            self.assertIn("172.17.0.1|compose", recorded)
            self.assertIn("up -d --build --no-deps caddy", recorded)
            self.assertNotIn("up -d --build portal-web", recorded)

    def test_k3s_book_memo_marker_excludes_docker_writer_and_injects_caddy_upstream(self):
        """A final K3s Books cutover must not revive the Docker rollback writer."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".git").mkdir()
            (root / ".env").write_text("unused=true\n", encoding="utf-8")
            data = root / "data"
            data.mkdir()
            (data / "portal-web-state").mkdir()
            (data / "portal-web-state" / "homeops.sqlite3").write_text("fixture\n", encoding="utf-8")
            calls = root / "calls"
            fake_bin = root / "bin"
            fake_bin.mkdir()
            self.prepare_deploy(root, fake_bin)
            (fake_bin / "python3").write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' crawler-worker=compose youtube-memo=compose book-memo=k3s\n",
                encoding="utf-8",
            )
            (fake_bin / "docker").write_text(
                "#!/bin/sh\n"
                f"printf 'docker upstream=%s args=%s\\n' \"${{BOOK_MEMO_UPSTREAM:-unset}}\" \"$*\" >> '{calls}'\n",
                encoding="utf-8",
            )
            (fake_bin / "sudo").write_text(
                "#!/bin/sh\n"
                "case \"$*\" in\n"
                "  *'deployment/book-memo'*'.spec.replicas'*) printf '1\\n' ;;\n"
                "  *'deployment/book-memo'*'.status.readyReplicas'*) printf '1\\n' ;;\n"
                "  *'deployment/book-memo'*'.status.availableReplicas'*) printf '1\\n' ;;\n"
                "  *'rollout status deployment/book-memo'*) exit 0 ;;\n"
                "  *'service/book-memo'*'.spec.selector.app\\.kubernetes\\.io/name'*) printf 'book-memo\\n' ;;\n"
                "  *'service/book-memo'*'.spec.clusterIP'*) printf '192.0.2.10\\n' ;;\n"
                "  *'service/book-memo'*'.spec.ports[0].port'*) printf '8003\\n' ;;\n"
                "  *'service/book-memo'*'.spec.ports[0].targetPort'*) printf 'http\\n' ;;\n"
                "  *'endpoints/book-memo'*'.addresses[*].ip'*) printf '198.51.100.10\\n' ;;\n"
                "  *'endpoints/book-memo'*'.ports[*].port'*) printf '8003\\n' ;;\n"
                "  *'pvc/book-memo-data'*) printf 'Bound\\n' ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            for tool in fake_bin.iterdir():
                tool.chmod(0o755)

            result = subprocess.run(
                ["bash", str(root / "scripts" / "deploy-n100.sh"), str(root), self.REVISION],
                env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            recorded = calls.read_text(encoding="utf-8")
            docker_up = [line for line in recorded.splitlines() if " up " in line]
            self.assertEqual(len(docker_up), 2)
            self.assertNotIn("book-memo", docker_up[0])
            self.assertIn("args=compose -f docker-compose.yml -f docker-compose.n100.yml up -d --build --no-deps caddy", docker_up[1])
            self.assertIn("upstream=192.0.2.10:8003", docker_up[1])

    def test_k3s_rollout_output_does_not_pollute_book_or_youtube_caddy_upstreams(self):
        """Only validated ClusterIP endpoints may reach the Caddy environment."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".git").mkdir()
            (root / ".env").write_text("unused=true\n", encoding="utf-8")
            data = root / "data"
            data.mkdir()
            (data / "portal-web-state").mkdir()
            (data / "portal-web-state" / "homeops.sqlite3").write_text("fixture\n", encoding="utf-8")
            calls = root / "calls"
            fake_bin = root / "bin"
            fake_bin.mkdir()
            self.prepare_deploy(root, fake_bin)
            (fake_bin / "python3").write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' crawler-worker=compose youtube-memo=k3s book-memo=k3s\n",
                encoding="utf-8",
            )
            (fake_bin / "docker").write_text(
                "#!/bin/sh\n"
                f"printf 'docker book=%s youtube=%s args=%s\\n' \"${{BOOK_MEMO_UPSTREAM:-unset}}\" \"${{YOUTUBE_MEMO_UPSTREAM:-unset}}\" \"$*\" >> '{calls}'\n",
                encoding="utf-8",
            )
            (fake_bin / "sudo").write_text(
                "#!/bin/sh\n"
                "case \"$*\" in\n"
                "  *'.spec.replicas'*|*'.status.readyReplicas'*|*'.status.availableReplicas'*) printf '1\\n' ;;\n"
                "  *'rollout status deployment/book-memo'*) printf 'deployment \\\"book-memo\\\" successfully rolled out\\n' ;;\n"
                "  *'rollout status deployment/youtube-memo'*) printf 'deployment \\\"youtube-memo\\\" successfully rolled out\\n' ;;\n"
                "  *'service/book-memo'*'.spec.selector.app\\.kubernetes\\.io/name'*) printf 'book-memo\\n' ;;\n"
                "  *'service/youtube-memo'*'.spec.selector.app\\.kubernetes\\.io/name'*) printf 'youtube-memo\\n' ;;\n"
                "  *'service/book-memo'*'.spec.clusterIP'*) printf '192.0.2.10\\n' ;;\n"
                "  *'service/youtube-memo'*'.spec.clusterIP'*) printf '192.0.2.20\\n' ;;\n"
                "  *'service/book-memo'*'.spec.ports[0].port'*) printf '8003\\n' ;;\n"
                "  *'service/youtube-memo'*'.spec.ports[0].port'*) printf '8002\\n' ;;\n"
                "  *'.spec.ports[0].targetPort'*) printf 'http\\n' ;;\n"
                "  *'endpoints/book-memo'*'.addresses[*].ip'*) printf '198.51.100.10\\n' ;;\n"
                "  *'endpoints/youtube-memo'*'.addresses[*].ip'*) printf '198.51.100.20\\n' ;;\n"
                "  *'endpoints/book-memo'*'.ports[*].port'*) printf '8003\\n' ;;\n"
                "  *'endpoints/youtube-memo'*'.ports[*].port'*) printf '8002\\n' ;;\n"
                "  *'pvc/book-memo-data'*) printf 'Bound\\n' ;;\n"
                "  *'pvc/youtube-memo-data'*) printf 'Bound\\n' ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            for tool in fake_bin.iterdir():
                tool.chmod(0o755)

            result = subprocess.run(
                ["bash", str(root / "scripts" / "deploy-n100.sh"), str(root), self.REVISION],
                env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            caddy = [line for line in calls.read_text(encoding="utf-8").splitlines() if " caddy" in line]
            self.assertEqual(
                caddy,
                [
                    "docker book=192.0.2.10:8003 youtube=192.0.2.20:8002 "
                    "args=compose -f docker-compose.yml -f docker-compose.n100.yml up -d --build --no-deps caddy"
                ],
            )

    def test_unready_k3s_youtube_memo_refuses_before_caddy_recreation(self):
        """A K3s YouTube endpoint failure must leave the running Caddy untouched."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".git").mkdir()
            (root / ".env").write_text("unused=true\n", encoding="utf-8")
            data = root / "data"
            data.mkdir()
            (data / "portal-web-state").mkdir()
            (data / "portal-web-state" / "homeops.sqlite3").write_text("fixture\n", encoding="utf-8")
            calls = root / "calls"
            fake_bin = root / "bin"
            fake_bin.mkdir()
            self.prepare_deploy(root, fake_bin)
            (fake_bin / "python3").write_text(
                "#!/bin/sh\n"
                "printf '%s\\n' crawler-worker=compose youtube-memo=k3s book-memo=compose\n",
                encoding="utf-8",
            )
            (fake_bin / "docker").write_text(
                "#!/bin/sh\n"
                f"printf 'docker upstream=%s args=%s\\n' \"${{YOUTUBE_MEMO_UPSTREAM:-unset}}\" \"$*\" >> '{calls}'\n",
                encoding="utf-8",
            )
            (fake_bin / "sudo").write_text(
                "#!/bin/sh\n"
                "case \"$*\" in\n"
                "  *'deployment/youtube-memo'*'.spec.replicas'*) printf '0\\n' ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            for tool in fake_bin.iterdir():
                tool.chmod(0o755)

            result = subprocess.run(
                ["bash", str(root / "scripts" / "deploy-n100.sh"), str(root), self.REVISION],
                env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("K3s YouTube Memo Deployment is not ready", result.stderr)
            self.assertNotIn("up -d --no-deps caddy", calls.read_text(encoding="utf-8"))

    def test_deploy_resolves_both_memo_upstreams_before_caddy_recreation(self):
        deployment = SCRIPT[SCRIPT.index("deploy_runtime_services() {") :]

        self.assertIn("resolve_book_memo_caddy_upstream", deployment)
        self.assertIn("resolve_youtube_memo_caddy_upstream", deployment)
        self.assertLess(
            deployment.index("resolve_book_memo_caddy_upstream"),
            deployment.index("up -d --build --no-deps caddy"),
        )
        self.assertLess(
            deployment.index("resolve_youtube_memo_caddy_upstream"),
            deployment.index("up -d --build --no-deps caddy"),
        )

    def test_invalid_runtime_marker_refuses_before_any_compose_start(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".git").mkdir()
            (root / ".env").write_text("unused=true\n", encoding="utf-8")
            (root / "data").mkdir()
            (root / "data" / "portal-runtime.mode").write_text("unknown\n", encoding="utf-8")
            calls = root / "calls"
            fake_bin = root / "bin"
            fake_bin.mkdir()
            self.prepare_deploy(root, fake_bin)
            (fake_bin / "docker").write_text(
                "#!/bin/sh\n"
                f"printf '%s\\n' \"$*\" >> '{calls}'\n",
                encoding="utf-8",
            )
            for tool in fake_bin.iterdir():
                tool.chmod(0o755)

            result = subprocess.run(
                ["bash", str(root / "scripts" / "deploy-n100.sh"), str(root), self.REVISION],
                env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Invalid portal runtime marker", result.stderr)
            self.assertNotIn(" up ", calls.read_text(encoding="utf-8"))

    def test_workflows_limit_token_permissions_and_serialize_deployments(self):
        ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

        self.assertIn("permissions:\n  contents: read", ci)
        self.assertIn("concurrency:", WORKFLOW)
        self.assertIn("group: deploy-n100-${{ github.ref }}", WORKFLOW)
        self.assertIn("cancel-in-progress: false", WORKFLOW)

    def test_deploy_workflow_validates_local_n100_directory(self):
        self.assertIn("Verify N100 deployment directory", WORKFLOW)
        self.assertIn("if not exist", WORKFLOW)

    def test_deploy_script_preserves_source_and_restarts_explicit_compose_services(self):
        self.assertNotIn(b"\r\n", (ROOT / "scripts" / "deploy-n100.sh").read_bytes())
        self.assertIn("git rev-parse --show-toplevel", SCRIPT)
        self.assertIn('test -f "$PROJECT_ROOT/.env"', SCRIPT)
        self.assertIn('test -d "$PROJECT_ROOT/data"', SCRIPT)
        self.assertIn("docker compose -f docker-compose.yml -f docker-compose.n100.yml config", SCRIPT)
        self.assertNotIn("git fetch", SCRIPT)
        self.assertNotIn("git reset", SCRIPT)
        self.assertIn("wait_for_docker", SCRIPT)
        self.assertIn("docker info", SCRIPT)
        self.assertIn("DOCKER_WAIT_ATTEMPTS", SCRIPT)
        self.assertIn(
            "docker compose -f docker-compose.yml -f docker-compose.n100.yml up -d --build portal-web homeops-executor system-agent crawler-worker youtube-memo book-memo $car_service caddy",
            SCRIPT,
        )
        self.assertNotIn(
            "docker compose -f docker-compose.yml -f docker-compose.n100.yml up -d --build\n",
            SCRIPT,
        )
        self.assertIn("docker compose -f docker-compose.yml -f docker-compose.n100.yml ps", SCRIPT)

    def test_documentation_mentions_auto_deploy_flow(self):
        self.assertIn("docs/n100-github-auto-deploy.md", README)
        self.assertIn("main", README)
        self.assertIn("self-hosted", GUIDE)
        self.assertIn("runs-on: [self-hosted, Windows, X64]", GUIDE)
        self.assertIn("github.sha", GUIDE)
        self.assertIn("revision 고정", GUIDE)
        self.assertIn("직전 정상 revision", GUIDE)
        self.assertIn("자동 배포 제외", GUIDE)
        self.assertIn("crawler-worker", GUIDE)
        self.assertIn("youtube-memo", GUIDE)
        self.assertIn("book-memo", GUIDE)
        self.assertIn("car-care-worker", GUIDE)
        self.assertIn("Portal", GUIDE)
        self.assertIn("Caddy", GUIDE)
        self.assertIn("K3s", GUIDE)
        self.assertIn("Telegram 알림도 1차 CD 범위에서 제외", GUIDE)
        self.assertIn("GitHub Actions 단계와 로그가 운영 신호", GUIDE)
        self.assertIn("마스킹", GUIDE)
        self.assertNotIn("N100_SSH_HOST", GUIDE)
        self.assertIn("CI가 성공", HANDOFF)
        self.assertIn("CI가 성공", GUIDE)
        self.assertIn("main", GUIDE)
        self.assertIn("health", GUIDE)
        self.assertNotIn("main push에만 반응", GUIDE)
        self.assertIn("직접 push", GUIDE)
        self.assertIn("기능 브랜치 PR", GUIDE)
        self.assertNotIn("PR은 선택", GUIDE)

    def test_safe_cd_guide_matches_the_push_range_release_contract(self):
        for required in ("before", "github.sha", "git archive", "origin/main"):
            self.assertIn(required, GUIDE)
        self.assertNotIn("workflow_run.head_sha", GUIDE)
        self.assertNotIn("detached checkout", GUIDE)


if __name__ == "__main__":
    unittest.main()
