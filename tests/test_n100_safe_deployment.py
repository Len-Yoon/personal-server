import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from tests.n100_fixture import copy_runtime_scripts


MODULE_PATH = Path(__file__).parents[1] / "scripts" / "classify-n100-safe-deployment.py"
ROOT = Path(__file__).parents[1]
SAFE_DEPLOY_SCRIPT = ROOT / "scripts" / "deploy-n100-safe.sh"
SAFE_HEALTH_SCRIPT = ROOT / "scripts" / "verify-n100-safe-deployment-health.sh"
SPEC = importlib.util.spec_from_file_location("classify_n100_safe_deployment", MODULE_PATH)
classifier = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = classifier
SPEC.loader.exec_module(classifier)


class N100SafeDeploymentClassifierTests(unittest.TestCase):
    def test_allowlisted_service_change_deploys_only_that_service(self):
        decision = classifier.classify_changed_paths(["crawler-worker/app/main.py"])
        self.assertEqual(decision.action, "deploy")
        self.assertEqual(decision.services, ("crawler-worker",))

    def test_known_service_code_and_build_paths_deploy(self):
        decision = classifier.classify_changed_paths(
            ["crawler-worker/app/templates/index.html", "crawler-worker/app/static/site.css", "crawler-worker/Dockerfile"]
        )
        self.assertEqual(decision.action, "deploy")

    def test_unknown_service_local_operational_paths_are_blocked(self):
        for path in (
            "crawler-worker/state/checkpoint.json",
            "crawler-worker/.state/checkpoint.json",
            "crawler-worker/storage/items.json",
            "crawler-worker/cache/index.json",
            "crawler-worker/var/run.pid",
            "crawler-worker/config/auth.yaml",
        ):
            with self.subTest(path=path):
                self.assertEqual(classifier.classify_changed_paths([path]).action, "blocked")

    def test_app_operational_and_database_sidecar_paths_are_blocked(self):
        for path in (
            "crawler-worker/app/state/checkpoint.py",
            "crawler-worker/app/.state/checkpoint.py",
            "crawler-worker/app/storage/items.py",
            "crawler-worker/app/cache/index.py",
            "crawler-worker/app/var/runtime.py",
            "crawler-worker/app/config/settings.py",
            "crawler-worker/app/state/checkpoint.json",
            "crawler-worker/app/.state/checkpoint.json",
            "crawler-worker/app/storage/items.json",
            "crawler-worker/app/cache/index.json",
            "crawler-worker/app/var/run.pid",
            "crawler-worker/app/data/runtime.sqlite",
            "crawler-worker/app/data/runtime.sqlite-wal",
            "crawler-worker/app/data/runtime.sqlite-shm",
            "crawler-worker/app/data/runtime.db-wal",
            "crawler-worker/app/data/runtime.db-shm",
            "crawler-worker/app/config/auth.yaml",
        ):
            with self.subTest(path=path):
                self.assertEqual(classifier.classify_changed_paths([path]).action, "blocked")

    def test_empty_log_mountpoint_markers_are_the_only_allowed_app_data_paths(self):
        allowed = [
            "crawler-worker/app/data/logs/.gitkeep",
            "youtube-memo/app/data/logs/.gitkeep",
            "book-memo/app/data/logs/.gitkeep",
        ]
        decision = classifier.classify_changed_paths(allowed)
        self.assertEqual(decision.action, "deploy")
        self.assertEqual(
            decision.services,
            ("book-memo", "crawler-worker", "youtube-memo"),
        )

        for path in (
            "crawler-worker/app/data/logs/config.json",
            "crawler-worker/app/data/logs/.keep",
            "crawler-worker/app/data/runtime.sqlite3",
            "car-care-worker/app/data/logs/.gitkeep",
        ):
            with self.subTest(path=path):
                self.assertEqual(classifier.classify_changed_paths([path]).action, "blocked")

    def test_explicit_source_template_and_static_paths_deploy(self):
        decision = classifier.classify_changed_paths(
            [
                "crawler-worker/app/main.py",
                "crawler-worker/app/templates/index.html",
                "crawler-worker/app/static/site.css",
            ]
        )
        self.assertEqual(decision.action, "deploy")

    def test_multiple_allowlisted_services_are_sorted_and_deployed(self):
        decision = classifier.classify_changed_paths(
            ["youtube-memo/app/main.py", "book-memo/app/main.py"]
        )
        self.assertEqual(decision.action, "deploy")
        self.assertEqual(decision.services, ("book-memo", "youtube-memo"))

    def test_shared_compose_changes_are_blocked(self):
        for path in ("docker-compose.yml", "docker-compose.n100.yml"):
            with self.subTest(path=path):
                self.assertEqual(classifier.classify_changed_paths([path]).action, "blocked")

    def test_allowlisted_and_unknown_runtime_change_is_blocked(self):
        decision = classifier.classify_changed_paths(
            ["crawler-worker/app/main.py", "scripts/deploy-n100.sh"]
        )
        self.assertEqual(decision.action, "blocked")

    def test_unlisted_scripts_remain_blocked(self):
        for path in ("scripts/maintenance.py", "scripts/other-tool.py"):
            with self.subTest(path=path):
                decision = classifier.classify_changed_paths([path])
                self.assertEqual(decision.action, "blocked")
                self.assertEqual(decision.reason, classifier.REASON_UNKNOWN_RUNTIME)

    def test_portal_or_k3s_change_is_blocked_before_deployment(self):
        for path in ("portal-web/app/main.py", "infra/k8s/deployment.yaml"):
            with self.subTest(path=path):
                decision = classifier.classify_changed_paths([path])
                self.assertEqual(decision.action, "blocked")
                self.assertEqual(decision.services, ())

    def test_documentation_and_tests_only_changes_are_skipped(self):
        decision = classifier.classify_changed_paths(
            ["README.md", "tests/test_example.py", "scripts/record_token_measurement.py"]
        )
        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.services, ())
        self.assertEqual(decision.reason, classifier.REASON_DOCUMENTATION)

    def test_operations_documentation_diff_with_policy_tools_is_skipped(self):
        decision = classifier.classify_changed_paths(
            [
                "docs/agent-loop-evidence.md",
                "docs/operations-roadmap.md",
                "scripts/record_token_measurement.py",
                "scripts/verify_change_scope.py",
                "tests/test_token_measurements.py",
                "tests/test_verify_change_scope.py",
            ]
        )

        self.assertEqual(decision.action, "skip")
        self.assertEqual(decision.services, ())
        self.assertEqual(decision.reason, classifier.REASON_DOCUMENTATION)

    def test_exact_non_runtime_policy_tools_are_each_skipped(self):
        for path in (
            "scripts/classify-n100-safe-deployment.py",
            "scripts/record_token_measurement.py",
            "scripts/setup-local-test-venvs.py",
            "scripts/verify_change_scope.py",
        ):
            with self.subTest(path=path):
                decision = classifier.classify_changed_paths([path])
                self.assertEqual(decision.action, "skip")
                self.assertEqual(decision.services, ())
                self.assertEqual(decision.reason, classifier.REASON_DOCUMENTATION)

    def test_cli_writes_github_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            result = classifier.main(
                [
                    "--base",
                    "base",
                    "--head",
                    "head",
                    "--github-output",
                    str(output),
                ],
                changed_paths=["crawler-worker/app/main.py"],
            )
            self.assertEqual(result, 0)
            values = dict(
                line.split("=", 1) for line in output.read_text().splitlines() if "=" in line
            )
            self.assertEqual(values["deploy_action"], "deploy")
            self.assertEqual(values["deploy_services"], "crawler-worker")

    def test_sensitive_service_local_runtime_paths_are_blocked(self):
        for path in ("crawler-worker/.env", "crawler-worker/data/runtime.sqlite"):
            with self.subTest(path=path):
                self.assertEqual(classifier.classify_changed_paths([path]).action, "blocked")

    def test_traversal_segments_are_blocked(self):
        for path in ("crawler-worker/../portal-web/app.py", "crawler-worker/./app.py"):
            with self.subTest(path=path):
                self.assertEqual(classifier.classify_changed_paths([path]).action, "blocked")

    def test_rename_input_includes_old_and_new_paths(self):
        decision = classifier.classify_changed_paths(
            ["crawler-worker/app/old.py", "portal-web/app/new.py"]
        )
        self.assertEqual(decision.action, "blocked")

    def test_cli_git_discovery_is_nul_safe_and_expands_rename_paths(self):
        completed = mock.Mock(stdout=b"R100\0crawler-worker/.env\0crawler-worker/app/new.py\0")
        with mock.patch.object(classifier.subprocess, "run", return_value=completed) as run:
            paths = classifier._changed_paths("base", "head")
        self.assertEqual(paths, ["crawler-worker/.env", "crawler-worker/app/new.py"])
        self.assertEqual(run.call_args.args[0][1:5], ["diff", "--name-status", "-z", "--find-renames"])

    def test_superseding_commits_only_remove_changed_target_services(self):
        requested = ('car-care-worker', 'book-memo')
        self.assertEqual(classifier.remaining_services(requested, ['README.md']), requested)
        self.assertEqual(classifier.remaining_services(requested, ['youtube-memo/app/main.py']), requested)
        self.assertEqual(classifier.remaining_services(requested, ['car-care-worker/app/main.py']), ('book-memo',))
        self.assertEqual(classifier.remaining_services(requested, ['car-care-worker/app/main.py', 'book-memo/Dockerfile']), ())
        for path in ['portal-web/app/main.py', 'scripts/untrusted.sh', 'car-care-worker/app/data/secrets.py']:
            with self.subTest(path=path), self.assertRaises(ValueError):
                classifier.remaining_services(requested, [path])

    def test_sensitive_components_inside_allowlisted_service_are_blocked(self):
        paths = (
            "crawler-worker/credentials/config.yaml",
            "crawler-worker/.secrets/config.yaml",
            "crawler-worker/.env.d/prod",
            "crawler-worker/config/credential.yaml",
            "crawler-worker/config/keys/service.yaml",
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(classifier.classify_changed_paths([path]).action, "blocked")

    def test_control_characters_are_rejected_without_output_injection(self):
        path = "crawler-worker/app.py\n" + "deploy_action=deploy_services=portal-web"
        decision = classifier.classify_changed_paths([path])
        self.assertEqual(decision.action, "blocked")
        self.assertNotIn("crawler-worker", decision.reason)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "github-output"
            classifier.main(
                ["--base", "base", "--head", "head", "--github-output", str(output)],
                changed_paths=[path],
            )
            lines = output.read_text().splitlines()
            self.assertEqual(lines, ["deploy_action=blocked", "deploy_services=", "deploy_reason=blocked_control_character"])


class N100SafeDeploymentScriptTests(unittest.TestCase):
    NEW_SHA = "a" * 40
    OLD_SHA = "b" * 40

    def _write_executable(self, path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)

    def run_safe_deploy(
        self,
        *,
        wsl: bool = False,
        expected_sha: str = NEW_SHA,
        services: tuple[str, ...] = ("crawler-worker",),
        services_csv: str | None = None,
        previous_sha: str | None = None,
        health_results: tuple[int, ...] = (0,),
        compose_results: tuple[int, ...] = (0,),
        docker_run_results: tuple[int, ...] = (0,),
        root_ownership_results: tuple[int, ...] = (0,),
        app_ownership_results: tuple[int, ...] = (1,),
        car_care_oauth_ownership_approved: bool = False,
        oauth_volume_name: str = "personal-server_car-care-oauth",
        container_compose_project: str = "personal-server",
        volume_compose_project: str | None = None,
        volume_compose_name: str = "car-care-oauth",
        oauth_mount_type: str = "volume",
        oauth_mount_destination: str = "/data/oauth",
        car_image_id: str = "sha256:" + "c" * 64,
        car_image_available: bool = True,
        car_container_changed: bool = False,
        car_missing_after_up_failure: bool = False,
        car_list_fails: bool = False,
        car_stop_fails: bool = False,
        car_foreign_after_up: bool = False,
        rejected_sha: str | None = None,
        origin_main_sha: str | None = None,
        downstream_changes: bytes = b"M\0scripts/untrusted.sh\0",
        capture_release_permissions: bool = False,
        runtime_state: str | None = None,
        runtime_states: tuple[str, ...] | None = None,
        runtime_state_missing: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], str, str | None]:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "project"
            root.mkdir()
            (root / ".git").mkdir()
            runtime_scripts = copy_runtime_scripts(root, wsl=wsl)
            for compose_file in ("docker-compose.yml", "docker-compose.n100.yml", ".env"):
                (root / compose_file).write_text("services: {}\n", encoding="utf-8")
            (root / "data").mkdir()
            for service in ("crawler-worker", "youtube-memo", "book-memo", "car-care"):
                (root / "data" / service).mkdir()
            source = Path(directory) / "source"
            for service in ("crawler-worker", "youtube-memo", "book-memo", "car-care-worker"):
                service_root = source / service
                (service_root / "app").mkdir(parents=True)
                (service_root / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
                (service_root / "requirements.txt").write_text("\n", encoding="utf-8")
                (service_root / "app" / "main.py").write_text("\n", encoding="utf-8")
                (service_root / "app" / "routers").mkdir()
                (service_root / "app" / "routers" / "endpoints.py").write_text("\n", encoding="utf-8")
            state_dir = Path(directory) / "state"
            state_dir.mkdir()
            if previous_sha is not None:
                (state_dir / "last-healthy-revision").write_text(
                    f"{previous_sha}\n", encoding="ascii"
                )

            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            calls = Path(directory) / "calls"
            downstream_diff = Path(directory) / "downstream-diff"
            downstream_diff.write_bytes(downstream_changes)
            health_counter = Path(directory) / "health-counter"
            compose_counter = Path(directory) / "compose-counter"
            docker_run_counter = Path(directory) / "docker-run-counter"
            root_ownership_counter = Path(directory) / "root-ownership-counter"
            app_ownership_counter = Path(directory) / "app-ownership-counter"
            compose_override_copy = Path(directory) / "compose-override"
            car_stopped = Path(directory) / "car-stopped"
            car_inspections = Path(directory) / "car-inspections"
            car_image = Path(directory) / "car-image"
            car_missing = Path(directory) / "car-missing"
            runtime_state_directory = Path(directory) / "runtime-states"
            runtime_state_directory.mkdir()
            configured_runtime_states = runtime_states or (
                (
                    "crawler-worker=compose\nyoutube-memo=compose\nbook-memo=compose\n"
                    if runtime_state is None
                    else runtime_state
                ),
            )
            for index, configured_runtime_state in enumerate(configured_runtime_states, start=1):
                (runtime_state_directory / str(index)).write_text(
                    configured_runtime_state, encoding="utf-8"
                )
            self._write_executable(
                fake_bin / "git",
                "#!/bin/sh\n"
                f"printf 'git %s\\n' \"$*\" >> '{calls}'\n"
                "if [ \"$1\" = merge-base ]; then\n"                "  if [ \"$3\" = \"${FAKE_EXPECTED_SHA}\" ] && [ \"$4\" = \"${FAKE_PREVIOUS_SHA}\" ] && [ \"$4\" != \"${FAKE_ORIGIN_MAIN_SHA}\" ]; then exit 1; fi\n"
                "  if [ -n \"${FAKE_REJECT_SHA:-}\" ] && [ \"$3\" = \"$FAKE_REJECT_SHA\" ]; then exit 1; fi\n"
                "fi\n"
                "if [ \"$1\" = rev-parse ] && [ \"$2\" = origin/main ]; then\n"
                "  printf '%s\\n' \"${FAKE_ORIGIN_MAIN_SHA}\"\n"
                "fi\n"
                "if [ \"$1\" = show ]; then\n"
                "  case \"$2\" in\n"
                "    *classify-n100-safe-deployment.py) cat \"${FAKE_CLASSIFIER}\" ;;\n"
                "    *verify-n100-safe-deployment-health.sh) cat \"${FAKE_HEALTH_SCRIPT}\" ;;\n"
                "    *runtime-service-state.sh) cat \"${FAKE_RUNTIME_STATE_HELPER}\" ;;\n"
                "    *runtime-service-state-reader.py) cat \"${FAKE_RUNTIME_STATE_READER}\" ;;\n"
                "    *) exit 1 ;;\n"
                "  esac\n"
                "  exit 0\n"
                "fi\n"
                "if [ \"$1\" = diff ]; then cat \"${FAKE_DOWNSTREAM_DIFF}\"; exit 0; fi\n"
                "if [ \"$1\" = archive ]; then\n"
                "  exec /usr/bin/tar -C \"${FAKE_RELEASE_SOURCE}\" -cf - crawler-worker youtube-memo book-memo car-care-worker\n"
                "fi\n"
                "exit 0\n",
            )
            self._write_executable(
                fake_bin / "docker",
                "#!/bin/sh\n"
                f"printf 'docker %s\\n' \"$*\" >> '{calls}'\n"
                "if [ \"$1\" = compose ]; then\n"
                "  previous=\n"
                "  for argument in \"$@\"; do\n"
                "    [ \"$previous\" = -f ] && compose_file=\"$argument\"\n"
                "    previous=\"$argument\"\n"
                "  done\n"
                "  case \"$*\" in *'config --images car-care-worker'*) printf 'personal-server-car-care-worker:latest\\n'; exit 0 ;; esac\n"
                "  case \"$*\" in *'config --quiet'*) cp \"$compose_file\" \"${FAKE_COMPOSE_OVERRIDE_COPY}\" ;; esac\n"
                f"  count=0; [ -f '{compose_counter}' ] && count=$(cat '{compose_counter}')\n"
                "  count=$((count + 1)); printf '%s' \"$count\" > '"
                f"{compose_counter}'\n"
                "  result=$(printf '%s' \"${FAKE_COMPOSE_RESULTS:-0}\" | cut -d, -f \"$count\")\n"
                "  [ -n \"$result\" ] || result=0\n"
                f"  if [ \"$result\" != 0 ]; then case \"$*\" in *'up -d --no-build --no-deps car-care-worker'*) [ \"${{FAKE_CAR_MISSING_AFTER_UP_FAILURE}}\" != 1 ] || touch '{car_missing}' ;; esac; exit \"$result\"; fi\n"
                f"  case \"$*\" in *'up -d --no-build --no-deps car-care-worker'*) rm -f '{car_stopped}' '{car_missing}'; awk '/    image: / {{print $2}}' \"$compose_file\" > '{car_image}' ;; esac\n"
                f"  case \"$*\" in *'up -d --no-build --no-deps car-care-worker'*) if [ \"${{FAKE_CAR_FOREIGN_AFTER_UP}}\" = 1 ]; then printf 'sha256:%064d\\n' 9 > '{car_image}'; fi ;; esac\n"
                "fi\n"
                "if [ \"$1\" = run ]; then\n"
                "  case \"$*\" in\n"
                "    *'! -user 0'*)\n"
                f"      count=0; [ -f '{root_ownership_counter}' ] && count=$(cat '{root_ownership_counter}')\n"
                "      count=$((count + 1)); printf '%s' \"$count\" > '"
                f"{root_ownership_counter}'\n"
                "      result=$(printf '%s' \"${FAKE_ROOT_OWNERSHIP_RESULTS:-0}\" | cut -d, -f \"$count\") ;;\n"
                "    *'! -user 10001'*)\n"
                f"      count=0; [ -f '{app_ownership_counter}' ] && count=$(cat '{app_ownership_counter}')\n"
                "      count=$((count + 1)); printf '%s' \"$count\" > '"
                f"{app_ownership_counter}'\n"
                "      result=$(printf '%s' \"${FAKE_APP_OWNERSHIP_RESULTS:-1}\" | cut -d, -f \"$count\") ;;\n"
                "    *)\n"
                f"      count=0; [ -f '{docker_run_counter}' ] && count=$(cat '{docker_run_counter}')\n"
                "      count=$((count + 1)); printf '%s' \"$count\" > '"
                f"{docker_run_counter}'\n"
                "      result=$(printf '%s' \"${FAKE_DOCKER_RUN_RESULTS:-0}\" | cut -d, -f \"$count\") ;;\n"
                "  esac\n"
                "  [ -n \"$result\" ] || result=0\n"
                "  [ \"$result\" = 0 ] || exit \"$result\"\n"
                "  case \"$*\" in *'output = sys.stdout.buffer'*) printf snapshot ;; esac\n"
                "fi\n"
                "if [ \"$1\" = inspect ]; then\n"
                "  case \"$*\" in\n"
                f"    *'.State.Running'*) if [ \"${{4:-}}\" = car-care-worker ] && [ -f '{car_stopped}' ]; then printf 'false\\n'; else printf 'true\\n'; fi ;;\n"
                f"    *'{{{{.Image}}}}'*) if [ -s '{car_image}' ]; then cat '{car_image}'; else printf '%s\\n' \"${{FAKE_CAR_IMAGE_ID}}\"; fi ;;\n"
                f"    *'{{{{.Id}}}}'*) if [ -f '{car_inspections}' ] && [ \"${{FAKE_CAR_CONTAINER_CHANGED}}\" = 1 ]; then printf '%064d\\n' 2; else printf '%064d\\n' 1; fi; touch '{car_inspections}' ;;\n"
                "    *'.State.Health.Status'*) printf '%s\\n' \"${FAKE_INSPECT_STATUS:-healthy}\" ;;\n"
                "    *'.Mounts'*) printf '%s\\t%s\\t%s\\n' \"${FAKE_OAUTH_MOUNT_TYPE}\" \"${FAKE_OAUTH_VOLUME_NAME}\" \"${FAKE_OAUTH_MOUNT_DESTINATION}\" ;;\n"
                "    *'com.docker.compose.project'*) printf '%s\\n' \"${FAKE_CONTAINER_COMPOSE_PROJECT}\" ;;\n"
                "    *) exit 1 ;;\n"
                "  esac\n"
                "fi\n"
                "if [ \"$1\" = image ] && [ \"$2\" = inspect ]; then\n"
                "  [ \"${FAKE_CAR_IMAGE_AVAILABLE}\" = 1 ] || exit 1\n"
                "  if [ \"${5:-}\" = personal-server-car-care-worker:latest ]; then printf 'sha256:%064d\\n' 3; else printf '%s\\n' \"${FAKE_CAR_IMAGE_ID}\"; fi\n"
                "fi\n"
                f"if [ \"$1\" = stop ] && [ \"${{2:-}}\" = car-care-worker ]; then if [ \"${{FAKE_CAR_STOP_FAILS}}\" = 1 ] && [ -s '{car_image}' ]; then exit 1; fi; touch '{car_stopped}'; fi\n"
                f"if [ \"$1\" = start ] && [ \"${{2:-}}\" = car-care-worker ]; then rm -f '{car_stopped}'; fi\n"
                "if [ \"$1\" = ps ]; then\n"
                "  [ \"${FAKE_CAR_LIST_FAILS}\" != 1 ] || exit 1\n"
                f"  [ -f '{car_missing}' ] || printf '%064d\\n' 1\n"
                "fi\n"
                "if [ \"$1\" = volume ] && [ \"$2\" = inspect ]; then\n"
                "  case \"$*\" in\n"
                "    *'com.docker.compose.project'*) printf '%s\\n' \"${FAKE_VOLUME_COMPOSE_PROJECT}\" ;;\n"
                "    *'com.docker.compose.volume'*) printf '%s\\n' \"${FAKE_VOLUME_COMPOSE_NAME}\" ;;\n"
                "    *) : ;;\n"
                "  esac\n"
                "fi\n"
                "exit 0\n",
            )
            self._write_executable(
                fake_bin / "curl",
                "#!/bin/sh\n"
                f"printf 'curl %s\\n' \"$*\" >> '{calls}'\n"
                f"count=0; [ -f '{health_counter}' ] && count=$(cat '{health_counter}')\n"
                "count=$((count + 1)); printf '%s' \"$count\" > '"
                f"{health_counter}'\n"
                "result=$(printf '%s' \"${FAKE_HEALTH_RESULTS:-0}\" | cut -d, -f \"$count\")\n"
                "[ -n \"$result\" ] || result=0\n"
                "exit \"$result\"\n",
            )
            self._write_executable(
                fake_bin / "python3",
                "#!/bin/sh\n"
                "case \"${1:-}\" in\n"
                f"  *classify-n100-safe-deployment.py) exec '{sys.executable}' \"$@\" ;;\n"
                "  *runtime-service-state-reader.py)\n"
                "    if [ \"${3:-}\" = --require-explicit ] && [ \"${FAKE_RUNTIME_STATE_MISSING:-0}\" = 1 ]; then exit 1; fi\n"
                "    count=0; [ -f \"${FAKE_RUNTIME_STATE_COUNTER}\" ] && count=$(cat \"${FAKE_RUNTIME_STATE_COUNTER}\")\n"
                "    count=$((count + 1)); printf '%s' \"$count\" > \"${FAKE_RUNTIME_STATE_COUNTER}\"\n"
                "    state_file=\"${FAKE_RUNTIME_STATE_DIRECTORY}/$count\"\n"
                "    [ -f \"$state_file\" ] || state_file=\"${FAKE_RUNTIME_STATE_DIRECTORY}/${FAKE_RUNTIME_STATE_COUNT}\"\n"
                "    cat \"$state_file\" ;;\n"
                "  *) exit 1 ;;\n"
                "esac\n",
            )
            environment = {
                **os.environ,
                "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                "N100_SAFE_DEPLOY_PROJECT_ROOT": str(root),
                "N100_SAFE_DEPLOY_STATE_DIR": str(state_dir),
                "FAKE_EXPECTED_SHA": expected_sha,
                "FAKE_PREVIOUS_SHA": previous_sha or "",
                "FAKE_DOWNSTREAM_DIFF": str(downstream_diff),
                "FAKE_CLASSIFIER": str(MODULE_PATH),
                "FAKE_HEALTH_RESULTS": ",".join(map(str, health_results)),
                "FAKE_COMPOSE_RESULTS": ",".join(map(str, compose_results)),
                "FAKE_DOCKER_RUN_RESULTS": ",".join(map(str, docker_run_results)),
                "FAKE_ROOT_OWNERSHIP_RESULTS": ",".join(map(str, root_ownership_results)),
                "FAKE_APP_OWNERSHIP_RESULTS": ",".join(map(str, app_ownership_results)),
                "N100_SAFE_DEPLOY_CAR_CARE_OAUTH_OWNERSHIP_APPROVED": (
                    "1" if car_care_oauth_ownership_approved else "0"
                ),
                "FAKE_OAUTH_VOLUME_NAME": oauth_volume_name,
                "FAKE_CONTAINER_COMPOSE_PROJECT": container_compose_project,
                "FAKE_VOLUME_COMPOSE_PROJECT": volume_compose_project or container_compose_project,
                "FAKE_VOLUME_COMPOSE_NAME": volume_compose_name,
                "FAKE_OAUTH_MOUNT_TYPE": oauth_mount_type,
                "FAKE_OAUTH_MOUNT_DESTINATION": oauth_mount_destination,
                "FAKE_CAR_IMAGE_ID": car_image_id,
                "FAKE_CAR_IMAGE_AVAILABLE": "1" if car_image_available else "0",
                "FAKE_CAR_CONTAINER_CHANGED": "1" if car_container_changed else "0",
                "FAKE_CAR_MISSING_AFTER_UP_FAILURE": "1" if car_missing_after_up_failure else "0",
                "FAKE_CAR_LIST_FAILS": "1" if car_list_fails else "0",
                "FAKE_CAR_STOP_FAILS": "1" if car_stop_fails else "0",
                "FAKE_CAR_FOREIGN_AFTER_UP": "1" if car_foreign_after_up else "0",
                "FAKE_ORIGIN_MAIN_SHA": origin_main_sha or expected_sha,
                "FAKE_RELEASE_SOURCE": str(source),
                "FAKE_HEALTH_SCRIPT": str(SAFE_HEALTH_SCRIPT),
                "FAKE_RUNTIME_STATE_HELPER": str(runtime_scripts / "runtime-service-state.sh"),
                "FAKE_RUNTIME_STATE_READER": str(ROOT / "scripts" / "runtime-service-state-reader.py"),
                "FAKE_COMPOSE_OVERRIDE_COPY": str(compose_override_copy),
                "FAKE_RUNTIME_STATE_DIRECTORY": str(runtime_state_directory),
                "FAKE_RUNTIME_STATE_COUNTER": str(Path(directory) / "runtime-state-counter"),
                "FAKE_RUNTIME_STATE_COUNT": str(len(configured_runtime_states)),
                "FAKE_RUNTIME_STATE_MISSING": "1" if runtime_state_missing else "0",
                "N100_SAFE_DEPLOY_HEALTH_MAX_ATTEMPTS": "1",
                "N100_SAFE_DEPLOY_HEALTH_INTERVAL_SECONDS": "0",
            }
            if rejected_sha is not None:
                environment["FAKE_REJECT_SHA"] = rejected_sha
            result = subprocess.run(
                [
                    "bash",
                    str(runtime_scripts / SAFE_DEPLOY_SCRIPT.name),
                    expected_sha,
                    services_csv if services_csv is not None else ",".join(services),
                ],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )
            release_permissions: dict[str, tuple[int, int, int, int, int, int, int]] = {}
            if capture_release_permissions:
                for release in (state_dir / "releases").iterdir():
                    service_source = release / "crawler-worker"
                    app_directory = release / "crawler-worker" / "app"
                    main_module = app_directory / "main.py"
                    nested_directory = app_directory / "routers"
                    nested_module = nested_directory / "endpoints.py"
                    log_mountpoint = app_directory / "data" / "logs"
                    release_permissions[release.name] = (
                        release.stat().st_mode & 0o777,
                        service_source.stat().st_mode & 0o777,
                        app_directory.stat().st_mode & 0o777,
                        main_module.stat().st_mode & 0o777,
                        nested_directory.stat().st_mode & 0o777,
                        nested_module.stat().st_mode & 0o777,
                        log_mountpoint.stat().st_mode & 0o777 if log_mountpoint.exists() else 0,
                    )
            result.release_permissions = release_permissions
            result.compose_override = (
                compose_override_copy.read_text(encoding="utf-8")
                if compose_override_copy.exists()
                else ""
            )
            recorded_calls = calls.read_text(encoding="utf-8") if calls.exists() else ""
            saved_state = state_dir / "last-healthy-revision"
            saved_content = (
                saved_state.read_text(encoding="ascii") if saved_state.exists() else None
            )
            return result, recorded_calls, saved_content

    def test_wsl_safe_deploy_rejects_unexpected_root_before_docker(self):
        result, calls, saved = self.run_safe_deploy(wsl=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("n100_legacy_deploy_admission_closed", result.stderr)
        self.assertNotIn("docker ", calls)
        self.assertIsNone(saved)

    def test_deploy_refuses_revision_that_is_not_an_origin_main_ancestor(self):
        result, calls, _ = self.run_safe_deploy(expected_sha="f" * 40, rejected_sha="f" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("docker compose", calls)
        self.assertIn("safe_cd_stage=preflight", result.stderr)

    def test_successful_deployment_records_exact_revision_only_after_health(self):
        result, calls, saved_state = self.run_safe_deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(saved_state, f"{self.NEW_SHA}\n")
        self.assertNotIn("git checkout", calls)
        self.assertIn(f"git archive --format=tar {self.NEW_SHA} -- crawler-worker/Dockerfile crawler-worker/requirements.txt crawler-worker/app", calls)
        self.assertIn("/project/docker-compose.yml -f", calls)
        self.assertIn("/project/docker-compose.n100.yml -f", calls)
        self.assertIn("build crawler-worker", calls)
        self.assertIn("--network none --read-only --cap-drop ALL --cap-add CHOWN --cap-add FOWNER --cap-add DAC_OVERRIDE --user 0:0", calls)
        self.assertIn("up -d --no-build --no-deps crawler-worker", calls)
        self.assertIn("safe_cd_stage=deploy", result.stderr)
        self.assertIn("safe_cd_stage=health", result.stderr)

    def test_csv_service_argument_deploys_each_validated_service(self):
        result, calls, _ = self.run_safe_deploy(
            services_csv="crawler-worker,book-memo"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("build crawler-worker book-memo", calls)
        self.assertIn("up -d --no-build --no-deps crawler-worker book-memo", calls)

    def test_k3s_owned_book_memo_is_skipped_without_docker_deploy_or_rollback(self):
        result, calls, saved_state = self.run_safe_deploy(
            services=("book-memo",),
            previous_sha=self.OLD_SHA,
            health_results=(1,),
            runtime_state="crawler-worker=compose\nyoutube-memo=compose\nbook-memo=k3s\n",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("safe_cd_stage=skip reason=k3s_runtime_service", result.stderr)
        self.assertNotIn("git archive", calls)
        self.assertNotIn("docker compose", calls)
        self.assertNotIn("docker stop book-memo", calls)
        self.assertNotIn("docker start book-memo", calls)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_k3s_owned_youtube_memo_is_skipped_without_docker_deploy_or_rollback(self):
        result, calls, saved_state = self.run_safe_deploy(
            services=("youtube-memo",),
            previous_sha=self.OLD_SHA,
            health_results=(1,),
            runtime_state="crawler-worker=compose\nyoutube-memo=k3s\nbook-memo=compose\n",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("safe_cd_stage=skip reason=k3s_runtime_service", result.stderr)
        self.assertNotIn("git archive", calls)
        self.assertNotIn("docker compose", calls)
        self.assertNotIn("docker stop youtube-memo", calls)
        self.assertNotIn("docker start youtube-memo", calls)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_mixed_services_skip_k3s_book_memo_in_deploy_health_and_rollback(self):
        result, calls, saved_state = self.run_safe_deploy(
            services=("crawler-worker", "book-memo"),
            previous_sha=self.OLD_SHA,
            health_results=(1, 0),
            runtime_state="crawler-worker=compose\nyoutube-memo=compose\nbook-memo=k3s\n",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count("build crawler-worker"), 2)
        self.assertNotIn("build crawler-worker book-memo", calls)
        self.assertNotIn("build book-memo", calls)
        self.assertEqual(calls.count("up -d --no-build --no-deps crawler-worker"), 2)
        self.assertNotIn("up -d --no-build --no-deps crawler-worker book-memo", calls)
        self.assertNotIn("docker inspect --format {{.State.Health.Status}} book-memo", calls)
        self.assertNotIn("docker stop book-memo", calls)
        self.assertNotIn("docker start book-memo", calls)
        self.assertEqual(result.stderr.count("safe_cd_stage=rollback"), 1)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_runtime_state_recheck_excludes_book_memo_before_docker_build(self):
        result, calls, _ = self.run_safe_deploy(
            services=("crawler-worker", "book-memo"),
            runtime_states=(
                "crawler-worker=compose\nyoutube-memo=compose\nbook-memo=compose\n",
                "crawler-worker=compose\nyoutube-memo=compose\nbook-memo=k3s\n",
            ),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("build crawler-worker", calls)
        self.assertNotIn("build crawler-worker book-memo", calls)
        self.assertNotIn("build book-memo", calls)
        self.assertNotIn("up -d --no-build --no-deps crawler-worker book-memo", calls)
        self.assertNotIn("docker inspect --format {{.State.Health.Status}} book-memo", calls)

    def test_runtime_state_recheck_excludes_book_memo_from_rollback(self):
        compose_state = "crawler-worker=compose\nyoutube-memo=compose\nbook-memo=compose\n"
        k3s_state = "crawler-worker=compose\nyoutube-memo=compose\nbook-memo=k3s\n"
        result, calls, saved_state = self.run_safe_deploy(
            services=("crawler-worker", "book-memo"),
            previous_sha=self.OLD_SHA,
            health_results=(0, 1, 0),
            runtime_states=(compose_state,) * 6 + (k3s_state,),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count("build crawler-worker book-memo"), 1)
        self.assertEqual(calls.count("up -d --no-build --no-deps crawler-worker book-memo"), 1)
        self.assertEqual(calls.count("build crawler-worker\n"), 1)
        self.assertEqual(calls.count("up -d --no-build --no-deps crawler-worker\n"), 1)
        self.assertEqual(result.stderr.count("safe_cd_stage=rollback"), 1)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_incomplete_runtime_state_refuses_before_docker_deploy(self):
        result, calls, saved_state = self.run_safe_deploy(
            runtime_state="crawler-worker=compose\n"
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("docker compose", calls)
        self.assertNotIn("git archive", calls)
        self.assertIsNone(saved_state)

    def test_missing_runtime_state_refuses_before_docker_deploy(self):
        result, calls, saved_state = self.run_safe_deploy(runtime_state_missing=True)

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("docker compose", calls)
        self.assertNotIn("git archive", calls)
        self.assertNotIn("docker stop", calls)
        self.assertNotIn("docker start", calls)
        self.assertIsNone(saved_state)

    def test_car_care_deploy_aligns_host_data_and_approved_oauth_volume(self):
        result, calls, _ = self.run_safe_deploy(
            services=("car-care-worker",),
            car_care_oauth_ownership_approved=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("build car-care-worker", calls)
        self.assertIn("data/car-care,dst=/data", calls)
        self.assertIn("type=volume,src=personal-server_car-care-oauth,dst=/data", calls)
        self.assertIn("chown --recursive --no-dereference 10001:10001 /data", calls)
        self.assertNotIn("HYUNDAI_CLIENT_SECRET", calls)

    def test_car_care_deploy_refuses_unowned_oauth_without_explicit_approval(self):
        result, calls, saved_state = self.run_safe_deploy(services=("car-care-worker",))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("type=volume,src=personal-server_car-care-oauth,dst=/data", calls)
        self.assertNotIn("docker stop car-care-worker", calls)
        self.assertNotIn("chown --recursive --no-dereference 10001:10001 /data", calls)
        self.assertIsNone(saved_state)

    def test_car_care_ownership_failure_restores_snapshot_and_resumes_writer(self):
        result, calls, saved_state = self.run_safe_deploy(
            services=("car-care-worker",),
            previous_sha=self.OLD_SHA,
            docker_run_results=(0, 1, 0),
            health_results=(0,),
            car_care_oauth_ownership_approved=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("data/car-care,dst=/data", calls)
        self.assertIn("docker start car-care-worker", calls)
        self.assertEqual(result.stderr.count("safe_cd_stage=data_ownership_restore"), 1)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_car_care_oauth_ownership_failure_restores_volume_snapshot(self):
        result, calls, saved_state = self.run_safe_deploy(
            services=("car-care-worker",),
            previous_sha=self.OLD_SHA,
            app_ownership_results=(1, 0, 1),
            docker_run_results=(0, 1, 0),
            health_results=(0,),
            car_care_oauth_ownership_approved=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(
            calls.count("type=volume,src=personal-server_car-care-oauth,dst=/data"),
            5,
        )
        self.assertIn("docker start car-care-worker", calls)
        self.assertEqual(result.stderr.count("safe_cd_stage=data_ownership_restore"), 1)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_car_care_discovers_the_compose_scoped_oauth_volume_from_mount_and_labels(self):
        result, calls, _ = self.run_safe_deploy(
            services=("car-care-worker",),
            car_care_oauth_ownership_approved=True,
            oauth_volume_name="ops_car-care-oauth",
            container_compose_project="ops",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("type=volume,src=ops_car-care-oauth,dst=/data", calls)
        self.assertIn("docker inspect --format", calls)
        self.assertIn("docker volume inspect --format", calls)
        self.assertIn("com.docker.compose.project", calls)
        self.assertIn("com.docker.compose.volume", calls)
        self.assertIn("/data/oauth", calls)

    def test_car_care_refuses_oauth_volume_when_compose_labels_do_not_match_mount(self):
        result, calls, saved_state = self.run_safe_deploy(
            services=("car-care-worker",),
            car_care_oauth_ownership_approved=True,
            oauth_volume_name="ops_car-care-oauth",
            container_compose_project="ops",
            volume_compose_project="other-project",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("docker stop car-care-worker", calls)
        self.assertNotIn("chown --recursive --no-dereference 10001:10001 /data", calls)
        self.assertIn("com.docker.compose.project", calls)
        self.assertIn("com.docker.compose.volume", calls)
        self.assertIsNone(saved_state)

    def test_car_care_refuses_oauth_mount_with_wrong_type_or_destination(self):
        for mount_type, destination in (("bind", "/data/oauth"), ("volume", "/data/other")):
            with self.subTest(mount_type=mount_type, destination=destination):
                result, calls, saved_state = self.run_safe_deploy(
                    services=("car-care-worker",),
                    car_care_oauth_ownership_approved=True,
                    oauth_mount_type=mount_type,
                    oauth_mount_destination=destination,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("docker stop car-care-worker", calls)
                self.assertNotIn("chown --recursive --no-dereference 10001:10001 /data", calls)
                self.assertIsNone(saved_state)

    def test_malformed_or_repeated_csv_service_arguments_fail_before_compose(self):
        malformed_values = (
            "",
            "crawler-worker,",
            ",crawler-worker",
            "crawler-worker,crawler-worker",
            "crawler-worker;touch should-not-run",
            "crawler-worker book-memo",
            "crawler-worker\nbook-memo",
            'crawler-worker,"book-memo"',
        )
        for services_csv in malformed_values:
            with self.subTest(services_csv=services_csv):
                result, calls, _ = self.run_safe_deploy(services_csv=services_csv)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("docker compose", calls)

    def test_malformed_csv_cannot_execute_an_extra_shell_command(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "unexpected-command"
            payload = f"crawler-worker;touch {marker}"
            result, calls, _ = self.run_safe_deploy(services_csv=payload)
            marker_created = marker.exists()

        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("docker compose", calls)
        self.assertFalse(marker_created)

    def test_first_deploy_health_failure_does_not_create_healthy_state(self):
        result, calls, saved_state = self.run_safe_deploy(health_results=(1,))
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(saved_state)
        self.assertEqual(calls.count("git archive"), 1)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)

    def test_health_failure_rolls_back_once_to_saved_healthy_revision(self):
        result, calls, saved_state = self.run_safe_deploy(
            previous_sha=self.OLD_SHA, health_results=(1, 0)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count("git archive"), 2)
        self.assertIn(f"git archive --format=tar {self.OLD_SHA}", calls)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")
        self.assertEqual(result.stderr.count("safe_cd_stage=rollback"), 1)

    def test_car_only_failure_restores_actual_image_instead_of_global_checkpoint(self):
        result, calls, state = self.run_safe_deploy(
            services=("car-care-worker",), previous_sha=self.OLD_SHA,
            health_results=(1, 0), app_ownership_results=(0,),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(state, self.OLD_SHA + "\n")
        self.assertEqual(calls.count("git archive"), 1)
        self.assertNotIn(f"git archive --format=tar {self.OLD_SHA}", calls)
        self.assertEqual(calls.count("build car-care-worker"), 1)
        self.assertEqual(calls.count("up -d --no-build --no-deps car-care-worker"), 2)
        self.assertIn("image: sha256:" + "c" * 64, result.compose_override)
        self.assertIn("pull_policy: never", result.compose_override)
        self.assertNotIn("volumes:", result.compose_override)
        self.assertIn("safe_cd_rollback=restored_previous_image target_deployment=failed", result.stderr)

    def test_car_only_rollback_does_not_require_a_global_checkpoint(self):
        result, calls, state = self.run_safe_deploy(
            services=("car-care-worker",), health_results=(1, 0), app_ownership_results=(0,),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(state)
        self.assertEqual(calls.count("git archive"), 1)
        self.assertIn("safe_cd_rollback=restored_previous_image", result.stderr)

    def test_car_only_invalid_or_missing_previous_image_refuses_before_build(self):
        for options in ({"car_image_id": "latest"}, {"car_image_available": False}):
            with self.subTest(options=options):
                result, calls, _ = self.run_safe_deploy(services=("car-care-worker",), **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("docker compose", calls)
                self.assertNotIn("docker stop", calls)

    def test_car_replaced_during_build_is_not_stopped_or_changed(self):
        result, calls, _ = self.run_safe_deploy(
            services=("car-care-worker",), car_container_changed=True, app_ownership_results=(0,),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("build car-care-worker"), 1)
        self.assertNotIn("docker stop", calls)
        self.assertNotIn("chown --recursive", calls)
        self.assertNotIn("up -d", calls)

    def test_car_only_rollback_health_failure_returns_failure_without_rebuilding(self):
        result, calls, state = self.run_safe_deploy(
            services=("car-care-worker",), previous_sha=self.OLD_SHA,
            health_results=(1, 1), app_ownership_results=(0,),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("git archive"), 1)
        self.assertEqual(result.stderr.count("safe_cd_stage=rollback"), 1)
        self.assertEqual(state, self.OLD_SHA + "\n")
        self.assertIn("safe_cd_rollback=failed target_deployment=failed", result.stderr)

    def test_car_only_compose_failure_restores_actual_image_without_rebuilding(self):
        result, calls, _ = self.run_safe_deploy(
            services=("car-care-worker",), previous_sha=self.OLD_SHA,
            compose_results=(0, 0, 1, 0, 0), app_ownership_results=(0,),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("build car-care-worker"), 1)
        self.assertIn("safe_cd_rollback=restored_previous_image", result.stderr)

    def test_car_removed_by_failed_up_is_restored_from_actual_image(self):
        result, calls, _ = self.run_safe_deploy(
            services=("car-care-worker",), compose_results=(0, 0, 1, 0, 0),
            app_ownership_results=(0,), car_missing_after_up_failure=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("safe_cd_rollback=restored_previous_image", result.stderr)
        self.assertEqual(calls.count("up -d --no-build --no-deps car-care-worker"), 2)

    def test_car_rollback_refuses_uncertain_api_or_failed_writer_stop(self):
        for options in ({"car_list_fails": True}, {"car_stop_fails": True}):
            with self.subTest(options=options):
                result, calls, _ = self.run_safe_deploy(
                    services=("car-care-worker",), health_results=(1,),
                    app_ownership_results=(0,), **options,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("safe_cd_rollback=restored_previous_image", result.stderr)
                self.assertEqual(calls.count("up -d --no-build --no-deps car-care-worker"), 1)

    def test_car_foreign_image_after_up_is_neither_accepted_nor_stopped(self):
        result, calls, state = self.run_safe_deploy(
            services=("car-care-worker",), previous_sha=self.OLD_SHA,
            car_foreign_after_up=True, app_ownership_results=(0,),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(state, self.OLD_SHA + "\n")
        self.assertEqual(calls.count("docker stop car-care-worker"), 1)
        self.assertEqual(calls.count("up -d --no-build --no-deps car-care-worker"), 1)
        self.assertNotIn("safe_cd_rollback=restored_previous_image", result.stderr)

    def test_mixed_car_request_keeps_existing_revision_rollback_policy(self):
        result, calls, state = self.run_safe_deploy(
            services=("car-care-worker", "crawler-worker"), previous_sha=self.OLD_SHA,
            health_results=(1, 0), app_ownership_results=(0,),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(state, self.OLD_SHA + "\n")
        self.assertIn(f"git archive --format=tar {self.OLD_SHA}", calls)
        self.assertEqual(calls.count("git archive"), 2)
        self.assertNotIn("docker image inspect", calls)

    def test_release_build_context_is_used_without_runtime_source_mount_for_deploy_and_rollback(self):
        result, calls, _ = self.run_safe_deploy(
            previous_sha=self.OLD_SHA,
            health_results=(1, 0),
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("/crawler-worker'", result.compose_override)
        self.assertNotIn("volumes:", result.compose_override)
        self.assertNotIn("/app:ro", result.compose_override)
        self.assertEqual(calls.count("git archive"), 2)
        self.assertEqual(calls.count("build crawler-worker"), 2)
        self.assertEqual(calls.count("up -d --no-build --no-deps crawler-worker"), 2)

    def test_compose_deploy_failure_rolls_back_once_to_saved_healthy_revision(self):
        result, calls, saved_state = self.run_safe_deploy(
            previous_sha=self.OLD_SHA, compose_results=(0, 0, 1, 0, 0, 0), health_results=(0,)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count("git archive"), 2)
        self.assertIn(f"git archive --format=tar {self.OLD_SHA}", calls)
        self.assertEqual(result.stderr.count("safe_cd_stage=rollback"), 1)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_data_ownership_failure_restores_data_and_resumes_existing_services(self):
        result, calls, saved_state = self.run_safe_deploy(
            previous_sha=self.OLD_SHA, docker_run_results=(0, 1, 0), health_results=(0,)
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("docker run"), 4)
        self.assertEqual(calls.count("git archive"), 1)
        self.assertIn("docker start crawler-worker", calls)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)
        self.assertEqual(result.stderr.count("safe_cd_stage=data_ownership_restore"), 1)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_non_app_owned_data_is_snapshotted_before_migration(self):
        result, calls, saved_state = self.run_safe_deploy(
            previous_sha=self.OLD_SHA,
            app_ownership_results=(1,),
            health_results=(0,),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count("docker run"), 3)
        self.assertEqual(result.stderr.count("safe_cd_stage=data_ownership_restore"), 0)
        self.assertEqual(result.stderr.count("safe_cd_stage=rollback"), 0)
        self.assertEqual(saved_state, f"{self.NEW_SHA}\n")

    def test_first_deploy_partial_ownership_change_is_restored_and_previous_service_resumes(self):
        result, calls, saved_state = self.run_safe_deploy(docker_run_results=(0, 1, 0))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("docker run"), 4)
        self.assertEqual(result.stderr.count("safe_cd_stage=data_ownership_restore"), 1)
        self.assertIn("docker start crawler-worker", calls)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)
        self.assertIsNone(saved_state)

    def test_app_owned_data_is_reused_without_a_second_ownership_change(self):
        result, calls, _ = self.run_safe_deploy(
            app_ownership_results=(0,)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls.count("docker run"), 1)
        self.assertNotIn("chown --recursive --no-dereference 10001:10001", calls)

    def test_rollback_health_failure_returns_failure_without_repeating_rollback(self):
        result, calls, saved_state = self.run_safe_deploy(
            previous_sha=self.OLD_SHA, health_results=(1, 1)
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("git archive"), 2)
        self.assertEqual(result.stderr.count("safe_cd_stage=rollback"), 1)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_invalid_saved_revision_never_attempts_rollback(self):
        result, calls, _ = self.run_safe_deploy(
            previous_sha="not-a-revision", health_results=(1,)
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("git archive"), 0)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)

    def test_saved_revision_that_is_not_an_origin_main_ancestor_never_rolls_back(self):
        result, calls, saved_state = self.run_safe_deploy(
            previous_sha=self.OLD_SHA, health_results=(1,), rejected_sha=self.OLD_SHA
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("git archive"), 0)
        self.assertNotIn("safe_cd_stage=rollback", result.stderr)
        self.assertEqual(saved_state, f"{self.OLD_SHA}\n")

    def test_rejects_invalid_sha_and_non_allowlisted_service_before_compose(self):
        invalid_sha, invalid_sha_calls, _ = self.run_safe_deploy(expected_sha="too-short")
        invalid_service, invalid_service_calls, _ = self.run_safe_deploy(
            services=("portal-web",)
        )
        self.assertNotEqual(invalid_sha.returncode, 0)
        self.assertNotEqual(invalid_service.returncode, 0)
        self.assertNotIn("docker compose", invalid_sha_calls)
        self.assertNotIn("docker compose", invalid_service_calls)

    def test_older_equivalent_release_does_not_regress_healthy_checkpoint(self):
        result, calls, state = self.run_safe_deploy(origin_main_sha=self.OLD_SHA, previous_sha=self.OLD_SHA, downstream_changes=b'M\0README.md\0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('build crawler-worker', calls)
        self.assertEqual(state, f'{self.OLD_SHA}\n')

    def test_documentation_push_does_not_cancel_verified_service_release(self):
        result, calls, state = self.run_safe_deploy(origin_main_sha=self.OLD_SHA, downstream_changes=b'M\0README.md\0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('git archive', calls)
        self.assertEqual(state, f"{self.NEW_SHA}\n")

    def test_disjoint_followup_service_does_not_cancel_original_release(self):
        result, calls, state = self.run_safe_deploy(origin_main_sha=self.OLD_SHA, downstream_changes=b'M\0book-memo/app/main.py\0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('build crawler-worker', calls)
        self.assertNotIn('build book-memo', calls)

    def test_followup_service_code_supersedes_only_overlapping_targets(self):
        result, calls, state = self.run_safe_deploy(services=('crawler-worker', 'book-memo'), origin_main_sha=self.OLD_SHA, downstream_changes=b'M\0book-memo/app/main.py\0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('build crawler-worker', calls)
        self.assertNotIn('build book-memo', calls)

    def test_fully_superseded_release_does_not_build_or_change_healthy_revision(self):
        result, calls, state = self.run_safe_deploy(origin_main_sha=self.OLD_SHA, downstream_changes=b'M\0crawler-worker/app/main.py\0', previous_sha=self.OLD_SHA)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('reason=superseded', result.stderr)
        self.assertNotIn('docker ', calls)
        self.assertEqual(state, f"{self.OLD_SHA}\n")

    def test_rename_from_protected_downstream_path_refuses_release(self):
        result, calls, state = self.run_safe_deploy(origin_main_sha=self.OLD_SHA, downstream_changes=b'R100\0portal-web/app/main.py\0book-memo/app/main.py\0')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('git archive', calls)
        self.assertNotIn('docker ', calls)

    def test_stale_expected_sha_refuses_before_archive_or_docker(self):
        result, calls, _ = self.run_safe_deploy(origin_main_sha=self.OLD_SHA)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("git rev-parse origin/main", calls)
        self.assertNotIn("git archive", calls)
        self.assertNotIn("docker compose", calls)

    def test_health_checks_requested_allowlisted_containers_at_loopback_only(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            calls = Path(directory) / "calls"

            self._write_executable(
                fake_bin / "docker",
                "#!/bin/sh\n"
                f"printf 'docker %s\\n' \"$*\" >> '{calls}'\n"
                "printf 'healthy\\n'\n",
            )
            self._write_executable(
                fake_bin / "curl",
                "#!/bin/sh\n"
                f"printf 'curl %s\\n' \"$*\" >> '{calls}'\n",
            )
            result = subprocess.run(
                ["bash", str(SAFE_HEALTH_SCRIPT), "crawler-worker", "book-memo"],
                env={**os.environ, "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"]},
                capture_output=True,
                text=True,
                check=False,
            )
            recorded_calls = calls.read_text(encoding="utf-8") if calls.exists() else ""
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("inspect --format {{.State.Health.Status}} crawler-worker", recorded_calls)
        self.assertIn("inspect --format {{.State.Health.Status}} book-memo", recorded_calls)
        self.assertNotIn("portal-web", recorded_calls)
        self.assertIn("http://127.0.0.1:8001/health", recorded_calls)
        self.assertIn("http://127.0.0.1:8003/health", recorded_calls)
        self.assertNotIn("host.docker.internal", recorded_calls)

    def test_health_refuses_k3s_book_memo_without_docker_inspection(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            calls = Path(directory) / "calls"

            self._write_executable(
                fake_bin / "docker",
                "#!/bin/sh\n"
                f"printf 'docker %s\\n' \"$*\" >> '{calls}'\n"
                "printf 'healthy\\n'\n",
            )
            self._write_executable(
                fake_bin / "curl",
                "#!/bin/sh\n"
                f"printf 'curl %s\\n' \"$*\" >> '{calls}'\n",
            )
            self._write_executable(
                fake_bin / "python3",
                "#!/bin/sh\n"
                "printf '%s' \"${FAKE_RUNTIME_STATE}\"\n",
            )
            result = subprocess.run(
                ["bash", str(SAFE_HEALTH_SCRIPT), "book-memo"],
                env={
                    **os.environ,
                    "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                    "FAKE_RUNTIME_STATE": "crawler-worker=compose\nyoutube-memo=compose\nbook-memo=k3s\n",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            recorded_calls = calls.read_text(encoding="utf-8") if calls.exists() else ""
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("safe_cd_health=FAIL reason=k3s_runtime_service", result.stderr)
        self.assertNotIn("docker inspect", recorded_calls)
        self.assertNotIn("curl ", recorded_calls)

    def test_health_refuses_k3s_youtube_memo_without_docker_inspection(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            calls = Path(directory) / "calls"

            self._write_executable(
                fake_bin / "docker",
                "#!/bin/sh\n"
                f"printf 'docker %s\\n' \"$*\" >> '{calls}'\n"
                "printf 'healthy\\n'\n",
            )
            self._write_executable(
                fake_bin / "curl",
                "#!/bin/sh\n"
                f"printf 'curl %s\\n' \"$*\" >> '{calls}'\n",
            )
            self._write_executable(
                fake_bin / "python3",
                "#!/bin/sh\n"
                "printf '%s' \"${FAKE_RUNTIME_STATE}\"\n",
            )
            result = subprocess.run(
                ["bash", str(SAFE_HEALTH_SCRIPT), "youtube-memo"],
                env={
                    **os.environ,
                    "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                    "FAKE_RUNTIME_STATE": "crawler-worker=compose\nyoutube-memo=k3s\nbook-memo=compose\n",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            recorded_calls = calls.read_text(encoding="utf-8") if calls.exists() else ""
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("safe_cd_health=FAIL reason=k3s_runtime_service", result.stderr)
        self.assertNotIn("docker inspect", recorded_calls)
        self.assertNotIn("curl ", recorded_calls)

    def test_health_waits_for_starting_container_to_become_healthy(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            calls = Path(directory) / "calls"

            counter = Path(directory) / "inspect-counter"
            self._write_executable(
                fake_bin / "docker",
                "#!/bin/sh\n"
                f"printf 'docker %s\\n' \"$*\" >> '{calls}'\n"
                f"count=0; [ -f '{counter}' ] && count=$(cat '{counter}')\n"
                "count=$((count + 1)); printf '%s' \"$count\" > '"
                f"{counter}'\n"
                "[ \"$count\" -eq 1 ] && printf 'starting\\n' || printf 'healthy\\n'\n",
            )
            self._write_executable(
                fake_bin / "curl",
                "#!/bin/sh\n"
                f"printf 'curl %s\\n' \"$*\" >> '{calls}'\n",
            )
            result = subprocess.run(
                ["bash", str(SAFE_HEALTH_SCRIPT), "crawler-worker"],
                env={
                    **os.environ,
                    "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                    "N100_SAFE_DEPLOY_HEALTH_MAX_ATTEMPTS": "2",
                    "N100_SAFE_DEPLOY_HEALTH_INTERVAL_SECONDS": "0",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            recorded_calls = calls.read_text(encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(recorded_calls.count("docker inspect"), 2)
        self.assertEqual(recorded_calls.count("curl "), 1)

    def test_health_times_out_when_container_never_becomes_healthy(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            calls = Path(directory) / "calls"

            self._write_executable(
                fake_bin / "docker",
                "#!/bin/sh\n"
                f"printf 'docker %s\\n' \"$*\" >> '{calls}'\n"
                "printf 'starting\\n'\n",
            )
            self._write_executable(
                fake_bin / "curl",
                "#!/bin/sh\n"
                f"printf 'curl %s\\n' \"$*\" >> '{calls}'\n",
            )
            result = subprocess.run(
                ["bash", str(SAFE_HEALTH_SCRIPT), "crawler-worker"],
                env={
                    **os.environ,
                    "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                    "N100_SAFE_DEPLOY_HEALTH_MAX_ATTEMPTS": "2",
                    "N100_SAFE_DEPLOY_HEALTH_INTERVAL_SECONDS": "0",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            recorded_calls = calls.read_text(encoding="utf-8")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(recorded_calls.count("docker inspect"), 3)
        self.assertNotIn("docker logs", recorded_calls)
        self.assertNotIn("curl ", recorded_calls)

    def test_health_timeout_reports_fixed_container_diagnostics_without_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            fake_bin = Path(directory) / "bin"
            fake_bin.mkdir()
            self._write_executable(
                fake_bin / "docker",
                "#!/bin/sh\n"
                "if [ \"$1\" = inspect ]; then printf 'unhealthy\\n'; exit 0; fi\n"
                "if [ \"$1\" = logs ]; then\n"
                "  printf 'startup failed token=123456789:abcdefghijklmnopqrstuvwxyz\\n'\n"
                "fi\n",
            )
            self._write_executable(fake_bin / "curl", "#!/bin/sh\nexit 1\n")
            result = subprocess.run(
                ["bash", str(SAFE_HEALTH_SCRIPT), "crawler-worker"],
                env={
                    **os.environ,
                    "PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                    "N100_SAFE_DEPLOY_HEALTH_MAX_ATTEMPTS": "1",
                    "N100_SAFE_DEPLOY_HEALTH_INTERVAL_SECONDS": "0",
                },
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("safe_cd_health_diagnostic service=crawler-worker", result.stderr)
        self.assertIn("unhealthy", result.stderr)
        self.assertNotIn("123456789:abcdefghijklmnopqrstuvwxyz", result.stderr)
        self.assertNotIn("startup failed", result.stderr)

    def test_deploy_script_uses_release_archive_and_never_checks_out_shared_project(self):
        script = SAFE_DEPLOY_SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("git checkout", script)
        self.assertIn("git archive --format=tar", script)
        self.assertIn('git show "$revision:scripts/verify-n100-safe-deployment-health.sh"', script)
        self.assertIn('mktemp -d "$STATE_DIR/verify-health.XXXXXX"', script)
        self.assertIn('chmod 700 "$HEALTH_SCRIPT"', script)
        self.assertIn('runtime-service-state.sh', script)
        self.assertIn('runtime-service-state-reader.py', script)
        self.assertNotIn('readonly HEALTH_SCRIPT=', script)
        self.assertIn("mktemp -d", script)
        self.assertIn("      context: %s", script)
        self.assertNotIn("service_source:/app:ro", script)
        self.assertNotIn("    volumes:", script[script.index("create_compose_override() {") : script.index("data_directory_for_service() {")])
        self.assertIn("docker-compose.yml", script)
        self.assertIn("docker-compose.n100.yml", script)

    def test_car_egress_hold_excludes_car_from_deploy_and_rollback_selections(self):
        source = SAFE_DEPLOY_SCRIPT.read_text(encoding="utf-8")
        start = source.index("exclude_k3s_owned_services() {")
        functions = source[start:source.index("yaml_quote() {", start)]
        fixture = """
runtime_service_mode() { [[ "$1" == crawler-worker ]] && printf k3s || printf compose; }
load_runtime_service_modes() { :; }
CAR_CARE_EGRESS_HELD=$1
shift
refresh_deploy_services "$@"
printf '%s' "${DEPLOY_SERVICES[*]:-}"
"""
        for held, requested, expected in (
            ("0", ("car-care-worker", "book-memo", "crawler-worker"), "car-care-worker book-memo"),
            ("1", ("car-care-worker", "book-memo", "crawler-worker"), "book-memo"),
            ("1", ("car-care-worker",), ""),
        ):
            with self.subTest(held=held, requested=requested):
                result = subprocess.run(
                    ["bash", "-c", "set -eu\n" + functions + fixture, "safe-deploy-test", held, *requested],
                    capture_output=True, text=True, timeout=5, check=True,
                )
                self.assertEqual(result.stdout, expected)
                self.assertEqual("safe_cd_skip_car_egress_hold=car-care-worker" in result.stderr, held == "1")
        main = source[source.index("main() {"):]
        self.assertIn('git show "$expected_sha:scripts/runtime-service-state-reader.py"', main)
        self.assertLess(main.index("require_n100_legacy_deploy_admission"), main.index("--car-egress-hold"))
        self.assertLess(main.index("--car-egress-hold"), main.index("refresh_deploy_services"))
        self.assertLess(main.index("refresh_deploy_services"), main.index("capture_current_car_image"))

    def test_manual_deploy_car_egress_hold_skips_recreate_in_all_runtime_modes(self):
        source = (ROOT / "scripts/deploy-n100.sh").read_text(encoding="utf-8")
        self.assertLess(source.index('require_n100_legacy_deploy_admission "$PROJECT_ROOT"'), source.index("--car-egress-hold"))
        self.assertLess(source.index("--car-egress-hold"), source.index("deploy_runtime_services() {"))
        start = source.index("deploy_runtime_services() {")
        function = source[start:source.index("\n}\n", start) + 3]
        fixture = """
require_portal_state_ready() { :; }
validate_docker_bridge_gateway() { :; }
all_crawler_services_compose() { [[ "$FIXTURE_ALL_COMPOSE" -eq 1 ]]; }
runtime_service_mode() { [[ "$FIXTURE_ALL_COMPOSE" -eq 1 ]] && printf compose || printf k3s; }
set_compose_homeops_lists() { :; }
set_cutover_homeops_lists() { :; }
resolve_crawler_worker_caddy_upstream() { :; }
resolve_book_memo_caddy_upstream() { :; }
resolve_youtube_memo_caddy_upstream() { :; }
docker() { printf '%s\n' "$*"; }
python3() { while [[ "$1" != -- ]]; do shift; done; shift; "$@"; }
PORTAL_BRIDGE_COMPOSE_FILE=bridge.yml
SCRIPT_DIR=.
deploy_runtime_services
"""
        for mode, all_compose in (("compose", "1"), ("compose", "0"), ("cutover", "0"), ("k3s", "0")):
            for held in ("0", "1"):
                with self.subTest(mode=mode, all_compose=all_compose, held=held):
                    result = subprocess.run(
                        ["bash", "-c", "set -eu\n" + function + fixture],
                        env={**os.environ, "CAR_CARE_EGRESS_HELD": held,
                             "FIXTURE_ALL_COMPOSE": all_compose, "PORTAL_RUNTIME_MODE": mode},
                        capture_output=True, text=True, timeout=5, check=True,
                    )
                    self.assertIn("homeops-executor system-agent", result.stdout)
                    self.assertIn("caddy", result.stdout)
                    self.assertEqual("car-care-worker" in result.stdout, held == "0")
                    self.assertEqual("manual_deploy_skip_car_egress_hold" in result.stderr, held == "1")

    def test_deploy_script_repairs_only_allowlisted_service_data_with_restricted_helper(self):
        script = SAFE_DEPLOY_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("safe_cd_stage=data_ownership", script)
        self.assertIn("data_directory_for_service", script)
        self.assertIn("crawler-worker) printf '%s/data/crawler-worker", script)
        self.assertIn("youtube-memo) printf '%s/data/youtube-memo", script)
        self.assertIn("book-memo) printf '%s/data/book-memo", script)
        self.assertIn("--network none", script)
        self.assertIn("--read-only", script)
        self.assertIn("--cap-drop ALL", script)
        self.assertIn("--cap-add CHOWN", script)
        self.assertIn("--cap-add FOWNER", script)
        self.assertIn("--cap-add DAC_OVERRIDE", script)
        self.assertIn("--user 0:0", script)
        self.assertIn("run_data_ownership_inspector", script)
        self.assertIn("chown --recursive --no-dereference 10001:10001 /data", script)
        self.assertIn("data_is_owned_by", script)
        self.assertIn("find /data -xdev", script)
        self.assertIn("OWNERSHIP_MUTATED_SERVICES", script)
        self.assertIn("OWNERSHIP_SNAPSHOTS", script)
        self.assertIn("OWNERSHIP_SNAPSHOTS_VERIFIED", script)
        self.assertIn("capture_data_ownership", script)
        self.assertIn("restore_data_ownership_snapshot", script)
        self.assertIn("onerror=raise_walk_error", script)
        self.assertIn("except FileNotFoundError", script)
        self.assertIn("safe_cd_stage=data_ownership_restore", script)
        self.assertIn("safe_cd_stage=writer_pause", script)
        self.assertIn("safe_cd_stage=writer_resume", script)
        self.assertIn("safe_cd_stage=writer_stop", script)
        self.assertIn('[[ -d "$PROJECT_ROOT/data" && ! -L "$PROJECT_ROOT/data" ]]', script)
        self.assertIn('PROJECT_ROOT="$(cd -- "$PROJECT_ROOT" && pwd -P)"', script)
        self.assertIn('if [[ "$align_data_ownership" == true ]]; then', script)

    def test_deploy_script_trap_tracks_temporary_resources_for_rollback_cleanup(self):
        script = SAFE_DEPLOY_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("COMPOSE_OVERRIDES=()", script)
        self.assertIn("HEALTH_SCRIPTS=()", script)
        self.assertIn('COMPOSE_OVERRIDES+=("$COMPOSE_OVERRIDE")', script)
        self.assertIn('HEALTH_SCRIPTS+=("$HEALTH_SCRIPT")', script)
        self.assertIn("trap cleanup_generated_resources EXIT INT TERM HUP", script)

    def test_workflow_uses_full_ci_run_range_not_bare_head_parent(self):
        workflow = (ROOT / ".github/workflows/deploy-n100.yml").read_text(encoding="utf-8")
        self.assertIn("actions/github-script@f28e40c7f34bde8b3046d885e986cb6290c5673b # v7", workflow)
        self.assertIn("listWorkflowRuns", workflow)
        self.assertIn("context.payload.before", workflow)
        self.assertIn("workflow_id: 'ci.yml'", workflow)
        self.assertNotIn("--base HEAD^", workflow)
        self.assertIn("github.sha", workflow)



if __name__ == "__main__":
    unittest.main()
