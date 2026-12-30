import os
import importlib.util
import json
import shlex
from datetime import datetime, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "infra/k8s/tools"
SCRIPT = ROOT / "infra/k8s/tools/monitoring-preflight.sh"
DASHBOARD_MANIFEST = ROOT / "infra/k8s/monitoring/portal-http-dashboard.yaml"


class MonitoringDiskAuditTests(unittest.TestCase):
    def load_audit(self):
        spec = importlib.util.spec_from_file_location("monitoring_disk_audit", TOOLS / "monitoring-disk-audit.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def fixture(self, *, missing_pvc=False, low=False, pressure=False, drift=False,
                missing_label=False, missing_node=False, malformed=False, host=False,
                host_stale=False, host_duplicate=False, host_bad_capacity=False, target_down=False):
        module = self.load_audit()
        calls = []
        def fetch(arguments):
            calls.append(arguments)
            if arguments == ["get", "nodes", "-o", "json"]:
                return {"items": [{"metadata": {"name": "fixture-node"}}]}
            if arguments[:1] == ["-n"]:
                return {"items": [{"metadata": {"name": "fixture-claim"}, "status": {"phase": "Bound"}}]}
            self.assertEqual(arguments[:2], ["get", "--raw"])
            parsed = urlsplit(arguments[2])
            if parsed.path.endswith("/targets"):
                targets = [{"scrapePool": "serviceMonitor/monitoring/windows-host-disk/0",
                            "health": "down" if target_down else "up",
                            "labels": {"service": "compose-system-agent", "namespace": "personal-server"}}] if host else []
                return {"status": "success", "data": {"activeTargets": targets}}
            if parsed.path.endswith("/rules"):
                rules = [{"type": "alerting", "name": name, "query": expression,
                          "duration": seconds, "health": "ok",
                          "labels": {"sre_telegram": "true", "severity": "warning"}}
                         for name, expression, seconds in (("NodeDiskPressure", module.NODE_EXPRESSION, 300),
                                                           ("PVCSpaceLow", module.PVC_EXPRESSION, 600))]
                if host:
                    rules += [{"type": "alerting", "name": name, "query": expression,
                               "duration": duration, "health": "ok",
                               "labels": {"sre_telegram": "true", "severity": "warning"}}
                              for name, expression, duration in (
                                  ("HostDiskSpaceLow", module.HOST_LOW_EXPRESSION, 600),
                                  ("HostDiskMetricsStale", module.HOST_STALE_EXPRESSION, 300))]
                if drift:
                    rules[1]["query"] = "vector(0)"
                if missing_label:
                    rules[1]["labels"].pop("sre_telegram")
                return {"status": "success", "data": {"groups": [{"rules": rules}]}}
            expression = parse_qs(parsed.query)["query"][0]
            result = []
            if expression.startswith("kubelet_volume_stats_"):
                for namespace in module.NAMESPACES:
                    if missing_pvc and namespace == "personal-server":
                        continue
                    value = 100 if "capacity_bytes" in expression else (14 if low else 80)
                    result.append({"metric": {"namespace": namespace, "persistentvolumeclaim": "fixture-claim"},
                                   "value": [0, "NaN" if malformed else str(value)]})
            if host and expression.startswith(module.HOST_PREFIX):
                field = expression[len(module.HOST_PREFIX):].split('{')[0]
                values = {"collection_ok": 1, "sample_timestamp_seconds": datetime.now(timezone.utc).timestamp() - (2101 if host_stale else 0),
                          "capacity_bytes": 0 if host_bad_capacity else 100, "available_bytes": 80}
                sample = {"metric": {"host": "windows", "volume": "C:"}, "value": [0, str(values[field])]}
                result = [sample] * (2 if host_duplicate else 1)
            if expression.startswith("kube_node_status_condition") and not missing_node:
                result = [{"metric": {"node": "fixture-node"}, "value": [0, "1" if pressure else "0"]}]
            return {"status": "success", "data": {"resultType": "vector", "result": result}}
        with patch.object(module, "read_json", side_effect=fetch):
            report = module.audit()
        return report, calls

    def test_audit_distinguishes_observed_pvc_node_coverage_from_host_gap_and_delivery(self):
        report, calls = self.fixture()
        self.assertEqual(report["pvc"], {"bound": 2, "covered": 2, "low_space": 0, "metrics": "PASS", "rule": "PASS"})
        self.assertEqual(report["node"]["metrics"], "PASS")
        self.assertEqual(report["node"]["rule"], "PASS")
        self.assertEqual(report["host_filesystem"]["coverage"], "GAP")
        self.assertEqual(report["notification_delivery"], "NOT_TESTED")
        self.assertEqual(report["monitoring_disk_audit"], "GAP")
        self.assertTrue(all(arguments[:1] == ["get"] or arguments[2:3] == ["get"] for arguments in calls))

    def test_complete_host_coverage_requires_fresh_unique_valid_series_and_dedicated_scrape(self):
        report, _ = self.fixture(host=True)
        self.assertEqual(report["host_filesystem"]["coverage"], "PASS")
        self.assertEqual(report["monitoring_disk_audit"], "PASS")
        self.assertEqual(report["notification_delivery"], "NOT_TESTED")
        for options in ({"host_stale": True}, {"host_duplicate": True},
                        {"host_bad_capacity": True}, {"target_down": True}):
            with self.subTest(options=options):
                report, _ = self.fixture(host=True, **options)
                self.assertEqual(report["host_filesystem"]["coverage"], "GAP")
                self.assertEqual(report["monitoring_disk_audit"], "GAP")
        report, _ = self.fixture(host=True, low=True)
        self.assertEqual(report["monitoring_disk_audit"], "WARNING")

    def test_host_rules_match_manifest_and_bridge_filter_keeps_only_agent(self):
        import yaml
        module = self.load_audit()
        monitor, manifest = list(yaml.safe_load_all((ROOT / "infra/k8s/sre-telegram/host-disk-observability.yaml").read_text()))
        rules = {r["alert"]: r for r in manifest["spec"]["groups"][0]["rules"]}
        for name, expression in (("HostDiskSpaceLow", module.HOST_LOW_EXPRESSION), ("HostDiskMetricsStale", module.HOST_STALE_EXPRESSION)):
            self.assertEqual(''.join(rules[name]["expr"].split()), ''.join(expression.split()))
            self.assertEqual(rules[name]["labels"]["sre_telegram"], "true")
        self.assertEqual(monitor["spec"]["endpoints"][0]["relabelings"], [
            {"sourceLabels": ["__meta_kubernetes_service_name"], "regex": "compose-system-agent", "action": "keep"}])

    def test_missing_pvc_or_node_metrics_remain_gaps(self):
        report, _ = self.fixture(missing_pvc=True)
        self.assertEqual(report["pvc"]["covered"], 1)
        self.assertEqual(report["pvc"]["metrics"], "GAP")
        report, _ = self.fixture(missing_node=True)
        self.assertEqual(report["node"]["metrics"], "GAP")

    def test_loaded_rule_drift_or_missing_telegram_label_is_a_gap(self):
        for options in ({"drift": True}, {"missing_label": True}):
            report, _ = self.fixture(**options)
            self.assertEqual(report["pvc"]["rule"], "GAP")

    def test_audit_reports_observed_low_space_and_pressure_without_firing_alerts(self):
        report, _ = self.fixture(low=True, pressure=True)
        self.assertEqual(report["pvc"]["low_space"], 2)
        self.assertEqual(report["node"]["disk_pressure"], 1)

    def test_invalid_numeric_metric_evidence_is_rejected(self):
        with self.assertRaises(ValueError):
            self.fixture(malformed=True)

    def test_rule_expressions_match_manifest_and_existing_telegram_route(self):
        import yaml
        module = self.load_audit()
        manifest = yaml.safe_load((ROOT / "infra/k8s/sre-telegram/prometheus-rule.yaml").read_text())
        rules = {rule["alert"]: rule for group in manifest["spec"]["groups"] for rule in group["rules"]}
        for name, expression in (("NodeDiskPressure", module.NODE_EXPRESSION), ("PVCSpaceLow", module.PVC_EXPRESSION)):
            self.assertEqual("".join(rules[name]["expr"].split()), "".join(expression.split()))
            self.assertEqual(rules[name]["labels"]["sre_telegram"], "true")

    def test_cli_failure_and_gaps_are_nonzero_without_private_output(self):
        module = self.load_audit()
        from contextlib import redirect_stdout
        import io
        for error in (ValueError("private-address"), AttributeError("private-evidence"),
                      IndexError("private-sample"), subprocess.CalledProcessError(1, ["private-path"])):
            output = io.StringIO()
            with patch.object(module, "audit", side_effect=error), patch.object(module.sys, "argv", ["audit"]), redirect_stdout(output):
                self.assertEqual(module.main(), 2)
            self.assertNotIn("private", output.getvalue())
            self.assertEqual(json.loads(output.getvalue())["monitoring_disk_audit"], "FAIL")
        output = io.StringIO()
        with patch.object(module, "audit", return_value={"monitoring_disk_audit": "GAP"}), patch.object(module.sys, "argv", ["audit"]), redirect_stdout(output):
            self.assertEqual(module.main(), 1)


class MonitoringPreflightBehaviorTest(unittest.TestCase):
    def run_preflight(
        self,
        *,
        kubectl_nodes="n100 Ready",
        storageclass=True,
        helm3=True,
        helm_available=True,
        disk_available=9 * 1024 * 1024,
    ):
        with tempfile.TemporaryDirectory() as directory:
            directory_path = Path(directory)
            calls = directory_path / "calls"
            sudo = directory_path / "sudo"
            helm = directory_path / "helm"
            df = directory_path / "df"
            sudo.write_text(
                "#!/bin/sh\n"
                "printf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  'k3s kubectl get nodes --no-headers')\n"
                f"    printf '%s\\n' '{kubectl_nodes}'\n"
                "    exit 0 ;;\n"
                "  'k3s kubectl get storageclass local-path')\n"
                + ("    printf 'local-path\\n'; exit 0 ;;\n" if storageclass else "    exit 1 ;;\n")
                + "  *) exit 1 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            if helm_available:
                helm.write_text(
                    "#!/bin/sh\n"
                    "printf 'helm %s\\n' \"$*\" >> \"$CALLS\"\n"
                    "case \"$1\" in\n"
                    "  version) "
                    + ("printf 'v3.16.4+g\\n'; exit 0 ;;\n" if helm3 else "printf 'v2.17.0\\n'; exit 0 ;;\n")
                    + "  show) printf 'version: 94.5.0\\n'; exit 0 ;;\n"
                    "  *) exit 1 ;;\n"
                    "esac\n",
                    encoding="utf-8",
                )
            df.write_text(
                "#!/bin/sh\n"
                "printf 'df %s\\n' \"$*\" >> \"$CALLS\"\n"
                "printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n'\n"
                f"printf '/dev/sda 100000 1000 {disk_available} 2%% /var/lib/rancher/k3s/storage\\n'\n",
                encoding="utf-8",
            )
            tools = [sudo, df]
            if helm_available:
                tools.append(helm)
            for tool in tools:
                tool.chmod(0o755)
            path = f"{directory}:{os.environ['PATH']}" if helm_available else f"{directory}:/usr/bin:/bin"
            result = subprocess.run(
                ["bash", str(SCRIPT)],
                env={**os.environ, "PATH": path, "CALLS": str(calls)},
                capture_output=True,
                text=True,
                check=False,
            )
            recorded = calls.read_text(encoding="utf-8") if calls.exists() else ""
            return result, recorded

    def test_fails_closed_when_k3s_node_is_not_ready(self):
        result, _ = self.run_preflight(kubectl_nodes="n100 NotReady")
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=FAIL"))

    def test_passes_when_a_node_is_cordoned_but_ready(self):
        result, _ = self.run_preflight(kubectl_nodes="n100 Ready,SchedulingDisabled")
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=PASS"))

    def test_fails_closed_when_any_node_is_not_ready(self):
        result, _ = self.run_preflight(kubectl_nodes="n100 Ready\nn101 NotReady")
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=FAIL"))

    def test_fails_closed_when_local_path_storageclass_is_missing(self):
        result, _ = self.run_preflight(storageclass=False)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=FAIL"))

    def test_fails_closed_when_helm_is_not_version_three(self):
        result, _ = self.run_preflight(helm3=False)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=FAIL"))

    def test_reports_helm_missing_without_hiding_the_failure_reason(self):
        result, _ = self.run_preflight(helm_available=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("check=helm status=FAIL reason=missing", result.stdout)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=FAIL"))

    def test_fails_closed_when_storage_has_less_than_eight_gib_available(self):
        result, _ = self.run_preflight(disk_available=(8 * 1024 * 1024) - 1)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=FAIL"))

    def test_fails_closed_when_storage_has_no_space_available(self):
        result, _ = self.run_preflight(disk_available=0)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=FAIL"))

    def test_passes_and_reports_chart_version_when_all_checks_succeed(self):
        result, calls = self.run_preflight()
        self.assertEqual(result.returncode, 0)
        self.assertIn("chart_version=94.5.0", result.stdout)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_preflight=PASS"))
        self.assertIn("k3s kubectl get nodes --no-headers", calls)
        self.assertIn("k3s kubectl get storageclass local-path", calls)
        self.assertIn("helm show chart prometheus-community/kube-prometheus-stack --version 94.5.0", calls)
        self.assertIn("df -Pk /var/lib/rancher/k3s/storage", calls)

    def test_only_read_only_commands_are_invoked(self):
        result, calls = self.run_preflight()
        self.assertEqual(result.returncode, 0)
        for forbidden in (" repo ", " install", " upgrade", " uninstall", " create", " apply", " delete", "secret"):
            self.assertNotIn(forbidden, calls)
        self.assertNotIn("http://", calls)


class MonitoringToolsTest(unittest.TestCase):
    DASHBOARD_MANIFEST = str(ROOT / "infra/k8s/monitoring/portal-http-dashboard.yaml")

    def test_post_renderer_executes_after_windows_autocrlf_checkout(self):
        relative = Path("infra/k8s/tools/monitoring-dashboard-post-renderer.py")
        attributes = relative.with_name(".gitattributes")
        module = relative.with_name("monitoring-dashboard-data-states.py")
        policy = Path("infra/k8s/monitoring/dashboard-data-states.json")
        with tempfile.TemporaryDirectory() as directory:
            checkout = Path(directory)
            for path in (attributes, relative, module, policy):
                target = checkout / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((ROOT / path).read_bytes())

            def git(*args):
                return subprocess.run(
                    ["git", "-c", "core.autocrlf=true", *args], cwd=checkout,
                    capture_output=True, check=True,
                    env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull,
                         "GIT_CONFIG_SYSTEM": os.devnull},
                )

            git("init", "--quiet")
            git("add", str(attributes), str(relative), str(module), str(policy))
            git("-c", "user.name=checkout-test", "-c", "user.email=checkout@example.invalid",
                "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "fixture")
            executable = checkout / relative
            executable.unlink()
            git("checkout", "HEAD", "--", str(relative))
            executable.chmod(0o755)
            self.assertEqual(executable.read_bytes().split(b"\n", 1)[0], b"#!/usr/bin/env python3")
            result = subprocess.run([str(executable)], input=b"", capture_output=True, check=False)
            # Missing manifest is rejected by Python, rather than failing to launch its interpreter.
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"monitoring_dashboard_post_renderer=FAIL", result.stderr)

    def run_tool(self, name, *args, stubs=None, env_overrides=None):
        with tempfile.TemporaryDirectory() as directory:
            directory_path = Path(directory)
            calls = directory_path / "calls"
            for command, body in (stubs or {}).items():
                path = directory_path / command
                path.write_text(body, encoding="utf-8")
                path.chmod(0o755)
            env = {**os.environ, "PATH": f"{directory}:{os.environ['PATH']}", "CALLS": str(calls)}
            env.update(env_overrides or {})
            result = subprocess.run(
                ["bash", str(TOOLS / name), *args],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            recorded = calls.read_text(encoding="utf-8") if calls.exists() else ""
            return result, recorded

    def test_install_requires_explicit_apply_or_render(self):
        result, _ = self.run_tool("monitoring-install.sh")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--apply", result.stderr)

    def test_uninstall_requires_explicit_uninstall(self):
        result, _ = self.run_tool("monitoring-uninstall.sh")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--uninstall", result.stderr)

    def test_dashboard_apply_requires_explicit_mode(self):
        result, calls = self.run_tool("monitoring-dashboard-apply.sh")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--check", result.stderr)
        self.assertEqual(calls, "")

    def test_dashboard_apply_applies_only_dashboard_manifest(self):
        result, calls = self.run_tool(
            "monitoring-dashboard-apply.sh",
            "--apply",
            stubs={
                "sudo": "#!/bin/sh\n"
                "printf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get deployment personal-server-monitoring-grafana'*) exit 0;;\n"
                f"  *'apply --dry-run=server -f {self.DASHBOARD_MANIFEST}'*) exit 0;;\n"
                f"  *'apply -f {self.DASHBOARD_MANIFEST}'*) exit 0;;\n"
                "  *) exit 1;;\n"
                "esac\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn(f"apply -f {self.DASHBOARD_MANIFEST}", calls)
        self.assertNotIn("secret", calls.lower())
        self.assertNotIn("helm", calls.lower())
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=PASS"))

    def test_dashboard_apply_runs_server_dry_run_before_apply(self):
        result, calls = self.run_tool(
            "monitoring-dashboard-apply.sh",
            "--apply",
            stubs={
                "sudo": "#!/bin/sh\n"
                "printf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get deployment personal-server-monitoring-grafana'*) exit 0;;\n"
                f"  *'apply --dry-run=server -f {self.DASHBOARD_MANIFEST}'*) exit 0;;\n"
                f"  *'apply -f {self.DASHBOARD_MANIFEST}'*) exit 0;;\n"
                "  *) exit 1;;\n"
                "esac\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        dry_run = calls.index("apply --dry-run=server")
        apply = calls.index("apply -f")
        self.assertLess(dry_run, apply)

    def test_dashboard_apply_fails_when_grafana_deployment_is_missing(self):
        result, calls = self.run_tool(
            "monitoring-dashboard-apply.sh", "--apply",
            stubs={"sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\nexit 1\n"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=FAIL"))
        self.assertNotIn("dry-run", calls)
        self.assertNotIn(" apply ", calls)

    def test_dashboard_apply_fails_when_manifest_contract_is_invalid(self):
        original = DASHBOARD_MANIFEST.read_text(encoding="utf-8")
        DASHBOARD_MANIFEST.write_text(original.replace('grafana_dashboard: "1"', 'grafana_dashboard: "0"'), encoding="utf-8")
        try:
            result, calls = self.run_tool(
                "monitoring-dashboard-apply.sh", "--apply",
                stubs={"sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n"},
            )
        finally:
            DASHBOARD_MANIFEST.write_text(original, encoding="utf-8")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=FAIL"))
        self.assertEqual(calls, "")

    def test_dashboard_apply_rejects_a_multi_document_manifest(self):
        original = DASHBOARD_MANIFEST.read_text(encoding="utf-8")
        DASHBOARD_MANIFEST.write_text(
            original
            + "\n--- # second document\napiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: forbidden\n  namespace: personal-server\n",
            encoding="utf-8",
        )
        try:
            result, calls = self.run_tool(
                "monitoring-dashboard-apply.sh",
                "--check",
                stubs={
                    "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                    "case \"$*\" in\n"
                    "  *'get deployment personal-server-monitoring-grafana'*) exit 0;;\n"
                    "  *) exit 1;;\n"
                    "esac\n",
                },
            )
        finally:
            DASHBOARD_MANIFEST.write_text(original, encoding="utf-8")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=FAIL"))
        self.assertEqual(calls, "")

    def test_dashboard_check_accepts_a_crlf_manifest(self):
        original = DASHBOARD_MANIFEST.read_text(encoding="utf-8")
        DASHBOARD_MANIFEST.write_bytes(original.replace("\n", "\r\n").encode("utf-8"))
        try:
            result, _ = self.run_tool(
                "monitoring-dashboard-apply.sh",
                "--check",
                stubs={
                    "sudo": "#!/bin/sh\ncase \"$*\" in\n"
                    "  *'get deployment personal-server-monitoring-grafana'*) exit 0;;\n"
                    "  *) exit 1;;\n"
                    "esac\n",
                },
            )
        finally:
            DASHBOARD_MANIFEST.write_text(original, encoding="utf-8")
        self.assertEqual(result.returncode, 0)

    def test_dashboard_apply_fails_when_server_dry_run_fails(self):
        result, calls = self.run_tool(
            "monitoring-dashboard-apply.sh", "--apply",
            stubs={
                "sudo": "#!/bin/sh\n"
                "printf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get deployment personal-server-monitoring-grafana'*) exit 0;;\n"
                "  *'--dry-run=server'*) exit 1;;\n"
                "  *) exit 0;;\n"
                "esac\n",
            },
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=FAIL"))
        self.assertNotIn(" apply -f ", calls)

    def test_dashboard_apply_fails_when_apply_fails(self):
        result, calls = self.run_tool(
            "monitoring-dashboard-apply.sh", "--apply",
            stubs={
                "sudo": "#!/bin/sh\n"
                "printf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get deployment personal-server-monitoring-grafana'*) exit 0;;\n"
                "  *'--dry-run=server'*) exit 0;;\n"
                "  *' apply -f '* ) exit 1;;\n"
                "  *) exit 0;;\n"
                "esac\n",
            },
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=FAIL"))

    def test_dashboard_rollback_reports_delete_failure(self):
        result, calls = self.run_tool(
            "monitoring-dashboard-apply.sh", "--rollback",
            stubs={"sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\nexit 1\n"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("delete configmap portal-http-observability", calls)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=FAIL"))

    def test_dashboard_apply_default_check_is_read_only(self):
        result, calls = self.run_tool(
            "monitoring-dashboard-apply.sh",
            "--check",
            stubs={
                "sudo": "#!/bin/sh\n"
                "printf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get deployment personal-server-monitoring-grafana'*) exit 0;;\n"
                "  *) exit 1;;\n"
                "esac\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("get deployment personal-server-monitoring-grafana", calls)
        self.assertNotIn(" apply ", calls)
        self.assertNotIn(" delete ", calls)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=PASS"))

    def test_dashboard_rollback_deletes_only_dashboard_configmap(self):
        result, calls = self.run_tool(
            "monitoring-dashboard-apply.sh",
            "--rollback",
            stubs={
                "sudo": "#!/bin/sh\n"
                "printf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'delete configmap portal-http-observability --ignore-not-found'*) exit 0;;\n"
                "  *) exit 1;;\n"
                "esac\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("delete configmap portal-http-observability --ignore-not-found", calls)
        self.assertNotIn("secret", calls.lower())
        self.assertNotIn("pvc", calls.lower())
        self.assertNotIn("deployment", calls.lower())
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_dashboard=PASS"))

    def test_apply_uses_pinned_helm_release_arguments(self):
        result, calls = self.run_tool(
            "monitoring-install.sh",
            "--apply",
            stubs={
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
                "preflight": "#!/bin/sh\nprintf 'preflight\\n' >> \"$CALLS\"\nprintf 'monitoring_preflight=PASS\\n'\nexit 0\n",
                "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get namespace monitoring'*) printf 'Error from server (NotFound): namespaces \"monitoring\" not found\\n' >&2; exit 1;;\n"
                "  *'create namespace monitoring'*) exit 0;;\n"
                "  *) exit 1;;\n"
                "esac\n",
            },
            env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn(
            "helm upgrade --install personal-server-monitoring prometheus-community/kube-prometheus-stack "
            "--namespace monitoring --version 94.5.0 "
            "--values infra/k8s/monitoring/values.n100.yaml "
            "--values infra/k8s/monitoring/release.n100.yaml --wait --timeout 10m",
            calls,
        )
        self.assertEqual(result.stdout.rstrip().splitlines()[-1], "monitoring_install=PASS")

    def test_apply_refuses_to_upgrade_when_preflight_fails(self):
        result, calls = self.run_tool(
            "monitoring-install.sh",
            "--apply",
            stubs={
                "preflight": "#!/bin/sh\nprintf 'monitoring_preflight=FAIL\\n'\nexit 1\n",
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
            },
            env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("upgrade --install", calls)

    def test_apply_refuses_preexisting_monitoring_namespace(self):
        result, calls = self.run_tool(
            "monitoring-install.sh",
            "--apply",
            stubs={
                "preflight": "#!/bin/sh\nprintf 'monitoring_preflight=PASS\\n'\nexit 0\n",
                "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
            },
            env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("get namespace monitoring", calls)
        self.assertNotIn("upgrade --install", calls)

    def test_failed_apply_rolls_back_release_and_new_namespace(self):
        result, calls = self.run_tool(
            "monitoring-install.sh",
            "--apply",
            stubs={
                "preflight": "#!/bin/sh\nprintf 'monitoring_preflight=PASS\\n'\nexit 0\n",
                "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get namespace monitoring'*) printf 'Error from server (NotFound): namespaces \"monitoring\" not found\\n' >&2; exit 1;;\n"
                "  *'create namespace monitoring'*) exit 0;;\n"
                "  *'delete namespace monitoring'*) exit 0;;\n"
                "  *) exit 1;;\n"
                "esac\n",
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\ncase \"$1\" in upgrade) exit 9;; uninstall) exit 0;; esac\nexit 0\n",
            },
            env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("helm upgrade --install", calls)
        self.assertIn("helm uninstall personal-server-monitoring --namespace monitoring --wait --timeout 5m", calls)
        self.assertIn("delete namespace monitoring", calls)

    def test_apply_fails_closed_when_namespace_lookup_is_not_not_found(self):
        result, calls = self.run_tool(
            "monitoring-install.sh",
            "--apply",
            stubs={
                "preflight": "#!/bin/sh\nprintf 'monitoring_preflight=PASS\\n'\nexit 0\n",
                "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\nprintf 'forbidden\\n' >&2\nexit 1\n",
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
            },
            env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("upgrade --install", calls)
        self.assertNotIn("delete namespace", calls)

    def test_apply_fails_closed_on_namespace_create_race_without_deletion(self):
        result, calls = self.run_tool(
            "monitoring-install.sh",
            "--apply",
            stubs={
                "preflight": "#!/bin/sh\nprintf 'monitoring_preflight=PASS\\n'\nexit 0\n",
                "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get namespace monitoring'*) printf 'Error from server (NotFound): namespaces \"monitoring\" not found\\n' >&2; exit 1;;\n"
                "  *'create namespace monitoring'*) printf 'AlreadyExists\\n' >&2; exit 1;;\n"
                "  *) exit 1;;\n"
                "esac\n",
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
            },
            env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("upgrade --install", calls)
        self.assertNotIn("delete namespace", calls)

    def test_render_only_calls_helm_template(self):
        result, calls = self.run_tool(
            "monitoring-install.sh",
            "--render",
            stubs={
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn(
            "helm template personal-server-monitoring prometheus-community/kube-prometheus-stack "
            "--namespace monitoring --version 94.5.0 --values infra/k8s/monitoring/values.n100.yaml "
            "--values infra/k8s/monitoring/release.n100.yaml",
            calls,
        )
        self.assertNotIn("upgrade", calls)
        self.assertIn("--post-renderer " + str(TOOLS / "monitoring-dashboard-post-renderer.py"), calls)
        self.assertEqual(result.stdout, "")
        self.assertIn("monitoring_install=PASS", result.stderr)

    def upgrade_stubs(self, *, status=None, listing=None, upgrade_exit=0, dry_run_exit=0,
                      checksum_exit=0, crd_conflict=""):
        status = status if status is not None else {"name": "personal-server-monitoring", "namespace": "monitoring", "info": {"status": "deployed"}}
        listing = listing if listing is not None else [{"name": "personal-server-monitoring", "namespace": "monitoring", "status": "deployed", "chart": "kube-prometheus-stack-88.6.1"}]
        return {
            "preflight": "#!/bin/sh\nprintf 'monitoring_preflight=PASS\\n'\n",
            "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\ncase \"$1\" in\n"
            + "status) printf '%s\\n' '" + json.dumps(status) + "';;\n"
            + "list) printf '%s\\n' '" + json.dumps(listing) + "';;\n"
            + "pull) touch \"$6/kube-prometheus-stack-94.5.0.tgz\";;\n"
            + "show) for i in $(seq 10); do printf 'kind: CustomResourceDefinition\\n'; done;;\n"
            + "upgrade) case \"$*\" in *--dry-run=server*) "
            + "printf 'dry-run-private-manifest\\n'; printf 'dry-run-private-error\\n' >&2; "
            + f"exit {dry_run_exit};; esac; exit {upgrade_exit};;\n*) exit 1;;\nesac\n",
            "sha256sum": f"#!/bin/sh\ncat >/dev/null\nexit {checksum_exit}\n",
            "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
            + "case \"$*\" in *--force-conflicts*) exit 0;; *--dry-run=server*) "
            + ("printf '%s\\n' " + shlex.quote(crd_conflict) + "; exit 1;;" if crd_conflict else "exit 0;;")
            + " esac\n",
        }

    def test_existing_release_upgrade_always_uses_renderer_and_retains_values(self):
        result, calls = self.run_tool("monitoring-install.sh", "--upgrade", stubs=self.upgrade_stubs(),
                                      env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"})
        self.assertEqual(result.returncode, 0)
        self.assertIn("helm status personal-server-monitoring --namespace monitoring --output json", calls)
        self.assertIn("helm pull prometheus-community/kube-prometheus-stack --version 94.5.0", calls)
        self.assertIn("kube-prometheus-stack-94.5.0.tgz --namespace monitoring --reset-then-reuse-values", calls)
        self.assertIn("--dry-run=server", calls)
        self.assertNotIn("--hide-secret", calls)
        self.assertNotIn("dry-run-private", result.stdout + result.stderr)
        crd_calls = [line for line in calls.splitlines() if " kubectl apply " in line]
        self.assertEqual(len(crd_calls), 2)
        self.assertIn("--dry-run=server", crd_calls[0])
        self.assertNotIn("--dry-run=server", crd_calls[1])
        self.assertIn("--post-renderer " + str(TOOLS / "monitoring-dashboard-post-renderer.py"), calls)
        upgrade = next(line for line in calls.splitlines() if line.startswith("helm upgrade "))
        # Preserve live values and apply only the reviewed release overrides.
        self.assertEqual(upgrade.count("--values "), 1)
        self.assertIn("--values infra/k8s/monitoring/release.n100.yaml", upgrade)
        self.assertNotIn("infra/k8s/monitoring/values.n100.yaml", upgrade)
        self.assertNotIn("--set", upgrade)
        for forbidden in ("--atomic", "--install", "uninstall", "UNEXPECTED_MUTATION"):
            self.assertNotIn(forbidden, calls)

    def test_helm_upgrade_dry_run_discards_both_outputs_on_failure(self):
        result, calls = self.run_tool(
            "monitoring-install.sh", "--upgrade", stubs=self.upgrade_stubs(dry_run_exit=1),
            env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("monitoring_helm_dry_run=FAIL", result.stderr)
        self.assertNotIn("dry-run-private", result.stdout + result.stderr)
        self.assertNotIn("kubectl", calls)

    def test_crd_upgrade_transfers_only_reviewed_helm_conflicts(self):
        conflict = (
            'Apply failed with 2 conflicts: conflicts with "helm" using apiextensions.k8s.io/v1:\n'
            "- .metadata.annotations.operator.prometheus.io/version\n- .spec.versions\n"
            "Please review the fields above--they currently have other managers. Here\n"
            "are the ways you can resolve this warning:"
        )
        for detail, expected in [(conflict, 0), (conflict + "\n- .spec.conversion", 1)]:
            with self.subTest(conflicts=detail):
                result, calls = self.run_tool(
                    "monitoring-install.sh", "--upgrade", stubs=self.upgrade_stubs(crd_conflict=detail),
                    env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
                )
                self.assertEqual(result.returncode, expected)
                forced = [line for line in calls.splitlines() if "--force-conflicts" in line]
                if expected == 0:
                    self.assertEqual(len(forced), 2)
                    self.assertIn("--dry-run=server", forced[0])
                    self.assertNotIn("--dry-run=server", forced[1])
                else:
                    self.assertEqual(forced, [])

    def test_chart_checksum_mismatch_precedes_kubernetes_commands(self):
        result, calls = self.run_tool(
            "monitoring-install.sh", "--upgrade", stubs=self.upgrade_stubs(checksum_exit=1),
            env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"},
        )
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("kubectl", calls)
        self.assertNotIn("helm upgrade", calls)

    def test_upgrade_release_identity_status_and_chart_are_fail_closed(self):
        bad_statuses = [{}, {"name": "other", "namespace": "monitoring", "info": {"status": "deployed"}},
                        {"name": "personal-server-monitoring", "namespace": "other", "info": {"status": "deployed"}},
                        {"name": "personal-server-monitoring", "namespace": "monitoring", "info": {"status": "pending-upgrade"}}]
        bad_lists = [[], [{"name": "other"}], [{"name": "personal-server-monitoring", "namespace": "monitoring", "status": "deployed", "chart": "kube-prometheus-stack-99.0.0"}]]
        for status, listing in [(s, None) for s in bad_statuses] + [(None, s) for s in bad_lists]:
            with self.subTest(status=status, listing=listing):
                result, calls = self.run_tool("monitoring-install.sh", "--upgrade", stubs=self.upgrade_stubs(status=status, listing=listing),
                                              env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"})
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("helm upgrade ", calls)
                self.assertNotIn("UNEXPECTED_MUTATION", calls)

    def test_failed_upgrade_never_deletes_or_reverts_existing_release(self):
        result, calls = self.run_tool("monitoring-install.sh", "--upgrade", stubs=self.upgrade_stubs(upgrade_exit=1),
                                      env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("monitoring_install=FAIL", result.stderr)
        self.assertIn("helm upgrade ", calls)
        for forbidden in ("uninstall", "rollback", "delete", "UNEXPECTED_MUTATION"):
            self.assertNotIn(forbidden, calls)

    def test_upgrade_render_uses_upgrade_semantics_without_cluster_commands(self):
        result, calls = self.run_tool("monitoring-install.sh", "--render-upgrade", stubs={
            "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n"})
        self.assertEqual(result.returncode, 0)
        self.assertIn("--is-upgrade", calls)
        self.assertIn("--post-renderer ", calls)
        self.assertNotIn("helm upgrade ", calls)
        self.assertNotIn("sudo", calls)

    def test_renderer_dependency_failure_precedes_all_helm_or_cluster_calls(self):
        for mode in ("--render", "--render-upgrade", "--apply", "--upgrade"):
            with self.subTest(mode=mode):
                stubs = self.upgrade_stubs()
                stubs["python3"] = "#!/bin/sh\nexit 1\n"
                result, calls = self.run_tool("monitoring-install.sh", mode, stubs=stubs,
                                              env_overrides={"MONITORING_PREFLIGHT_SCRIPT": "preflight"})
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, "")

    def test_verify_separates_optional_archive_and_job_history_from_service_readiness(self):
        grafana = "personal-server-monitoring-grafana Bound"
        prometheus = "prometheus-personal-server-monitoring-prometheus-db-prometheus-personal-server-monitoring-prometheus-0 Bound"
        archive = "slo-observation-archive Bound"
        for claims, wait, success in (
            ([grafana, prometheus, archive], 0, True),
            ([grafana, prometheus, archive], 1, False),
            ([grafana, archive], 0, False),
            ([prometheus, archive], 0, False),
            ([grafana, prometheus, "slo-observation-archive Pending"], 0, False),
            ([grafana, prometheus, "unknown Bound"], 0, False),
        ):
            with self.subTest(claims=claims, wait=wait):
                result, _ = self.run_tool("monitoring-verify.sh", stubs={"sudo": (
                    "#!/bin/sh\ncase \"$*\" in\n"
                    "  *'get pvc'*) echo '" + "\n".join(claims) + "';;\n"
                    "  *'wait --for=condition=Ready pod -l !batch.kubernetes.io/job-name,!job-name'*) "
                    f"exit {wait};;\n"
                    "  *'get service personal-server-monitoring-grafana'*) echo ClusterIP;;\n"
                    "  *'get configmap'*) echo configmap/grafana-dashboard;;\n"
                    "  *) exit 1;;\nesac\n"
                )})
                self.assertEqual(result.returncode == 0, success, result.stderr)

    def test_verify_fails_when_grafana_service_is_not_cluster_ip(self):
        result, _ = self.run_tool(
            "monitoring-verify.sh",
            stubs={
                "sudo": "#!/bin/sh\ncase \"$*\" in\n"
                "  *'get pvc'*) printf 'prometheus-personal-server-monitoring-prometheus-db-prometheus-personal-server-monitoring-prometheus-0 Bound\\npersonal-server-monitoring-grafana Bound\\n'; exit 0;;\n"
                "  *'get pods'*) exit 0;;\n"
                "  *'wait --for=condition=Ready pod -l !batch.kubernetes.io/job-name,!job-name'*) exit 0;;\n"
                "  *'get service personal-server-monitoring-grafana'*) printf 'NodePort\\n'; exit 0;;\n"
                "  *'get configmap'*) printf 'configmap/grafana-dashboard\\n'; exit 0;;\n"
                "  *) exit 1;;\n"
                "esac\n",
            },
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.rstrip().endswith("monitoring_verify=FAIL"))

    def test_verify_accepts_bound_pvcs_with_real_kubectl_columns(self):
        result, _ = self.run_tool(
            "monitoring-verify.sh",
            stubs={
                "sudo": "#!/bin/sh\ncase \"$*\" in\n"
                "  *'get pvc'*) printf '%s\\n' 'personal-server-monitoring-grafana Bound pvc-grafana 1Gi RWO local-path <unset> 11h' 'prometheus-personal-server-monitoring-prometheus-db-prometheus-personal-server-monitoring-prometheus-0 Bound pvc-prometheus 5Gi RWO local-path <unset> 11h'; exit 0;;\n"
                "  *'get pods'*) exit 0;;\n"
                "  *'wait --for=condition=Ready pod -l !batch.kubernetes.io/job-name,!job-name'*) exit 0;;\n"
                "  *'get service personal-server-monitoring-grafana'*) printf 'ClusterIP\\n'; exit 0;;\n"
                "  *'get configmap'*) printf 'configmap/grafana-dashboard\\n'; exit 0;;\n"
                "  *) exit 1;;\n"
                "esac\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.stdout.rstrip().endswith("monitoring_verify=PASS"))

    def test_uninstall_preserves_data_without_delete_data(self):
        result, calls = self.run_tool(
            "monitoring-uninstall.sh",
            "--uninstall",
            stubs={
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("helm uninstall personal-server-monitoring --namespace monitoring --wait --timeout 5m", calls)
        self.assertNotIn("delete pvc", calls)
        self.assertNotIn("delete namespace", calls)

    def test_delete_data_requires_explicit_flag_and_deletes_pvc_and_namespace(self):
        result, calls = self.run_tool(
            "monitoring-uninstall.sh",
            "--uninstall",
            "--delete-data",
            stubs={
                "helm": "#!/bin/sh\nprintf 'helm %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
                "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\nexit 0\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("delete pvc --all", calls)
        self.assertIn("delete namespace monitoring", calls)

    def test_verify_port_forward_binds_localhost_and_does_not_read_secrets(self):
        result, calls = self.run_tool(
            "monitoring-verify.sh",
            "--port-forward-check",
            stubs={
                "sudo": "#!/bin/sh\nprintf 'sudo %s\\n' \"$*\" >> \"$CALLS\"\n"
                "case \"$*\" in\n"
                "  *'get pvc'*) printf 'prometheus-personal-server-monitoring-prometheus-db-prometheus-personal-server-monitoring-prometheus-0 Bound\\npersonal-server-monitoring-grafana Bound\\n'; exit 0;; *'get pods'*) exit 0;;\n"
                "  *'wait --for=condition=Ready pod -l !batch.kubernetes.io/job-name,!job-name'*) exit 0;;\n"
                "  *'get service personal-server-monitoring-grafana'*) printf 'ClusterIP\\n'; exit 0;;\n"
                "  *'get configmap'*) printf 'configmap/grafana-dashboard\\n'; exit 0;;\n"
                "  *'port-forward'*) sleep 30;;\n  *) exit 1;;\n"
                "esac\n",
                "curl": "#!/bin/sh\nprintf 'curl %s\\n' \"$*\" >> \"$CALLS\"\nprintf '{\"status\":\"success\",\"data\":{\"active\":[{\"health\":\"up\"}]}}\\n'\nexit 0\n",
            },
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("port-forward --address 127.0.0.1 service/personal-server-monitoring-grafana 3000:80", calls)
        self.assertIn("port-forward --address 127.0.0.1 service/personal-server-monitoring-prometheus 9090:9090", calls)
        self.assertIn("http://127.0.0.1:3000/login", calls)
        self.assertNotIn("get secret", calls)
        self.assertNotIn("jsonpath='{.data", calls)

    def test_verify_fails_when_port_forward_login_check_fails(self):
        result, _ = self.run_tool(
            "monitoring-verify.sh",
            "--port-forward-check",
            stubs={
                "sudo": "#!/bin/sh\n"
                "case \"$*\" in\n"
                "  *'get pvc'*) printf 'prometheus-personal-server-monitoring-prometheus-db-prometheus-personal-server-monitoring-prometheus-0 Bound\\npersonal-server-monitoring-grafana Bound\\n'; exit 0;; *'get pods'*) exit 0;;\n"
                "  *'wait --for=condition=Ready pod -l !batch.kubernetes.io/job-name,!job-name'*) exit 0;;\n"
                "  *'get service personal-server-monitoring-grafana'*) printf 'ClusterIP\\n'; exit 0;;\n"
                "  *'get configmap'*) printf 'configmap/grafana-dashboard\\n'; exit 0;;\n"
                "  *'port-forward'*) sleep 30;;\n  *) exit 1;;\n"
                "esac\n",
                "curl": "#!/bin/sh\nexit 22\n",
            },
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.rstrip().endswith("monitoring_verify=FAIL"))

    def test_verify_fails_when_port_forward_exits_before_login_check(self):
        result, _ = self.run_tool(
            "monitoring-verify.sh",
            "--port-forward-check",
            stubs={
                "sudo": "#!/bin/sh\ncase \"$*\" in\n"
                "  *'get pvc'*) printf 'prometheus-personal-server-monitoring-prometheus-db-prometheus-personal-server-monitoring-prometheus-0 Bound\\npersonal-server-monitoring-grafana Bound\\n'; exit 0;; *'get pods'*) exit 0;;\n"
                "  *'wait --for=condition=Ready pod -l !batch.kubernetes.io/job-name,!job-name'*) exit 0;;\n"
                "  *'get service personal-server-monitoring-grafana'*) printf 'ClusterIP\\n'; exit 0;;\n"
                "  *'get configmap'*) printf 'configmap/grafana-dashboard\\n'; exit 0;;\n"
                "  *'port-forward'*) exit 1;; *) exit 1;;\n"
                "esac\n",
                "curl": "#!/bin/sh\nexit 0\n",
            },
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.rstrip().endswith("monitoring_verify=FAIL"))


if __name__ == "__main__":
    unittest.main()


class HostDiskNotificationPlanTests(unittest.TestCase):
    def load_plan(self):
        spec = importlib.util.spec_from_file_location('host_disk_notification_plan', TOOLS / 'host-disk-notification-plan.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_plan_is_bounded_fixed_scope_and_does_not_contact_production(self):
        module = self.load_plan()
        now = datetime(2026, 10, 19, tzinfo=timezone.utc)
        plan = module.plan(now, test_id='012345abcdef')
        self.assertEqual(plan['metadata']['namespace'], 'monitoring')
        self.assertEqual(plan['metadata']['name'], 'host-disk-notification-test-012345abcdef')
        rule = plan['spec']['groups'][0]['rules'][0]
        self.assertEqual(rule['alert'], 'HostDiskNotificationTest')
        self.assertEqual(rule['for'], '0s')
        self.assertIn(str(int(now.timestamp()) + 240), rule['expr'])
        self.assertEqual(rule['labels']['sre_telegram'], 'true')
        # Preparation is pure and cannot invoke kubectl, Telegram, or subprocesses.
        source = (TOOLS / 'host-disk-notification-plan.py').read_text()
        self.assertNotIn('import subprocess', source)
        self.assertNotIn('import urllib', source)
        self.assertNotIn('--go', source)

    def test_invalid_windows_and_untrusted_ids_are_rejected(self):
        module = self.load_plan()
        now = datetime(2026, 10, 19, tzinfo=timezone.utc)
        for duration in (0, 119, 301, True, float('inf')):
            with self.assertRaises(ValueError):
                module.plan(now, duration=duration)
        for test_id in ('private-address', '../anything', '012345ABCDEF', '0' * 13):
            with self.assertRaises(ValueError):
                module.plan(now, test_id=test_id)
        with self.assertRaises(ValueError):
            module.plan(now.replace(tzinfo=None))


class CarRetentionTest(unittest.TestCase):
    def test_retention(self):
        import runpy
        from unittest.mock import Mock
        prune = runpy.run_path(str(TOOLS / "car-pod-retention.py"))["prune"]
        api = Mock()
        term = dict(exitCode=0, finishedAt="2026-10-01T00:00:00Z")
        pod = dict(metadata=dict(name="car-care-backup-20261001", uid="a", namespace="personal-server",
                   labels={"personal-server/backup-date": "2026-10-01", "personal-server/backup-stage": "car-care"}),
                   spec=dict(restartPolicy="Never", containers=[dict(name="backup",
                       image="docker.io/library/personal-server-portal-pvc-backup@sha256:" + "a"*64,
                       command=["python3", "-I", "-B", "/repo/car-care-worker/tools/automation/pod_runner.py"])]),
                   status=dict(phase="Succeeded", containerStatuses=[dict(name="backup", state=dict(terminated=term))]))
        api.call.return_value = dict(items=[pod])
        now = datetime(2026, 10, 15, tzinfo=timezone.utc)
        self.assertEqual(prune(api, now, False), (1, 0))
        self.assertEqual(prune(api, now.replace(day=14), True), (0, 0))
        api.get.return_value = dict(pod, metadata=dict(pod["metadata"], uid="b"))
        self.assertEqual(prune(api, now, True), (1, 0))
        api.get.return_value = pod
        for phase in ("Failed", "Running"):
            pod["status"]["phase"] = phase
            self.assertEqual(prune(api, now, True), (0, 0))
        api.delete_pod.assert_not_called()
        pod["status"]["phase"] = "Succeeded"
        self.assertEqual(prune(api, now, True), (1, 1))
        api.delete_pod.assert_called_once_with("car-care-backup-20261001", "a")
        api.call.return_value = dict(items=[pod] * 6)
        self.assertEqual(prune(api, now, True), (6, 5))
        pod["spec"]["containers"][0]["command"][0] = "other"
        self.assertEqual(prune(api, now, True), (0, 0))


class OpsDigestTest(unittest.TestCase):
    def test_relay_classification_separates_poll_delivery_and_probe(self):
        import runpy
        summarize = runpy.run_path(str(TOOLS / "ops_digest.py"))["summarize"]
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        def digest(*messages):
            raw = b"".join(b"2026-01-01T00:01:00Z " + m + b"\n" for m in messages)
            return summarize(raw, start, start.replace(minute=10), service="sre-telegram-relay")
        self.assertEqual(digest(b"public_watch fallback=True failed_count=0")["errors"], 0)
        self.assertEqual(digest(b"other failed_count=0 ERROR")["errors"], 1)
        row = digest(b"public_watch github_gap=False failed_count=2",
                     b"telegram_http_request_failed method=getUpdates error_type=URLError",
                     b"telegram_polling_failed error_type=TelegramPollingError consecutive_failures=1",
                     b"telegram_http_request_failed method=sendMessage error_type=TimeoutError",
                     b"telegram_delivery_failed reason=send_message_rejected",
                     b"public_watch_failed error_type=RuntimeError")
        self.assertEqual((row["errors"], row["warnings"]), (4, 2))
        self.assertEqual((row["poll_request_failures"], row["poll_cycle_failures"]), (1, 1))
        self.assertEqual((row["send_request_failures"], row["delivery_failures"]), (1, 1))
        self.assertEqual(row["failed_probes"], 2)
        self.assertNotIn("TimeoutError", json.dumps(row))


    def test_no_raw_lines_and_rotation(self):
        import runpy
        ops = runpy.run_path(str(TOOLS / "ops_digest.py"))
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        end = start.replace(minute=10)
        data = b"2026-01-01T00:01:00Z ERROR private\n2026-01-01T00:10:00Z warning\n"
        row = ops["summarize"](data, start, end)
        self.assertEqual(row, dict(lines=1, errors=1, warnings=0, partial=False))
        self.assertTrue(ops["summarize"](data * 250, start, end)["partial"])
        with tempfile.TemporaryDirectory() as folder, patch.object(subprocess, "run", side_effect=OSError):
            path = Path(folder) / "history"
            path.write_text('{"2025-01-01T00:00:00+00:00":{}}')
            self.assertEqual(ops["record"](end, path), len(ops["SERVICES"]))
            self.assertEqual(list(json.loads(path.read_text())), [start.isoformat()])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class OpsImagesTest(unittest.TestCase):
    def test_isolated_scan_and_unavailable_result(self):
        import runpy
        from unittest.mock import Mock
        ops = runpy.run_path(str(TOOLS / "ops_images.py"))
        report = dict(SchemaVersion=2, Results=[dict(Vulnerabilities=[dict(Severity="HIGH")])])
        execute = Mock(side_effect=["", json.dumps(report)])
        with tempfile.TemporaryDirectory() as folder, patch.dict(ops["scan"].__globals__,
                STATE=Path(folder), execute=execute, defer_reason=lambda _: None), patch("shutil.disk_usage") as usage:
            usage.return_value.free = 10 * 1024**3
            self.assertEqual(ops["scan"]("docker/image", "test"), {"HIGH": 1, "CRITICAL": 0})
            cmd = execute.call_args.args[0]
            self.assertIn("--network=none", cmd)
            self.assertIn("--memory-swap=896m", cmd)
            self.assertIn("GOMEMLIMIT=560MiB", cmd)
            self.assertIn("--offline-scan", cmd)
            self.assertNotIn("docker.sock", " ".join(cmd))
            self.assertEqual(list(Path(folder).iterdir()), [])
        with self.assertRaises(ValueError):
            ops["summarize"]({"SchemaVersion": 2})

    def test_failed_inventory_never_reports_clean(self):
        import runpy
        from unittest.mock import Mock
        ops = runpy.run_path(str(TOOLS / "ops_images.py"))
        with tempfile.TemporaryDirectory() as folder, patch.dict(ops["main"].__globals__,
                STATE=Path(folder), inventory=Mock(side_effect=OSError)):
            self.assertEqual(ops["main"](), 2)
            self.assertEqual(json.loads((Path(folder) / "images.json").read_text())["missing"], 1)

    def test_replicas_cannot_substitute_missing_workloads(self):
        import runpy
        ops = runpy.run_path(str(TOOLS / "ops_images.py"))
        pod = dict(metadata=dict(ownerReferences=[dict(kind="ReplicaSet", controller=True, name="portal-web-abcdef")]))
        self.assertEqual(ops["workloads"]([pod, pod]), {"portal-web"})

    def test_inventory_preserves_digest_and_resolves_tag_from_matching_status(self):
        import runpy
        resolve = runpy.run_path(str(TOOLS / "ops_images.py"))["resolve_ref"]
        ref = "registry:5000/org/app@sha256:" + "1" * 64
        tagged = ref.replace("@", ":v1@")
        self.assertEqual(resolve(tagged, "", {ref}), ref)
        self.assertEqual(resolve(tagged, "", {tagged}), tagged)
        self.assertIsNone(resolve(tagged, ref, set()))
        self.assertEqual(resolve("registry:5000/org/app:v1", ref, {ref}), ref)
        self.assertIsNone(resolve("registry:5000/org/other:v1", ref, {ref}))
        self.assertIsNone(resolve("registry:5000/org/app:v1", "", {ref}))

    def test_no_package_results_are_explicitly_unassessed(self):
        import runpy
        summarize = runpy.run_path(str(TOOLS / "ops_images.py"))["summarize"]
        self.assertEqual(summarize(dict(SchemaVersion=2, ArtifactType="container_image", Results=None)),
                         {"unassessed": True})

    def test_host_pressure_and_large_images_defer_before_export(self):
        import runpy
        check = runpy.run_path(str(TOOLS / "ops_images.py"))["defer_reason"]
        for app in ("grafana", "prometheus"):
            self.assertEqual(check("docker.io/library/personal-server-" + app + ":tag@sha256:test"), "large_image")
        with patch.object(Path, "read_text", return_value="MemAvailable: 2500000 kB\nfull avg10=5.00 avg60=0"):
            self.assertEqual(check("other"), "pressure")
        with patch.object(Path, "read_text", return_value="MemAvailable: 2500000 kB\nfull avg10=0.00 avg60=0"):
            self.assertIsNone(check("personal-server-prometheus-operator"))

    def test_large_digest_alias_and_pressure_stop(self):
        import runpy
        from unittest.mock import Mock
        ops = runpy.run_path(str(TOOLS / "ops_images.py"))
        scope = ops["main"].__globals__
        with patch.dict(scope, execute=Mock(return_value="ref type hash 2.1 GiB linux/amd64")):
            self.assertGreater(ops["image_size"]("k3s/id", "ref"), 200 * 1024**2)
        scan = Mock(side_effect=ops["HostBusy"])
        with tempfile.TemporaryDirectory() as folder, patch("time.sleep"), patch.dict(
                scope, STATE=Path(folder), inventory=lambda: (dict(a="one", b="two", c="three"), 0),
                execute=Mock(), defer_reason=lambda _: None, image_size=Mock(side_effect=[300*1024**2, 100]),
                scan=scan):
            self.assertEqual(ops["main"](), 2)
            scan.assert_called_once_with("b", "two")
            result = json.loads((Path(folder) / "images.json").read_text())
            self.assertEqual(result["unassessed"], 3)
            self.assertEqual(result["images"]["a"]["reason"], "large_image")
            self.assertEqual(result["images"]["c"]["reason"], "pressure")


class OpsPluginReleaseTest(unittest.TestCase):
    def setUp(self):
        import runpy
        from unittest.mock import Mock
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "release.json"
        module = runpy.run_path(str(TOOLS / "ops_plugin_release.py"))
        self.latest = module["latest"]
        self.check = module["check"]
        self.send = Mock(return_value=True)

    @staticmethod
    def release(version, **overrides):
        return dict({"pluginSlug": "prometheus", "status": "active", "version": version,
                     "packages": {"linux-amd64": {"sha256": "a" * 64}}}, **overrides)

    def test_latest_requires_active_stable_prometheus_linux_amd64(self):
        rejected = [
            self.release("14.0.0-rc.1"),
            self.release("14.0"),
            self.release("14.0.1", pluginSlug="loki"),
            self.release("14.0.2", status="inactive"),
            self.release("14.0.3", packages={"linux-arm64": {"sha256": "a" * 64}}),
            self.release("14.0.4", packages={"linux-amd64": {"sha256": "x" * 64}}),
        ]
        with self.assertRaises(ValueError):
            self.latest(rejected)
        valid = [self.release("13.9.9"), self.release("13.10.1"), self.release("13.10.0")]
        self.assertEqual(self.latest(rejected + valid), "13.10.1")

    def test_no_send_for_current_older_or_dry_run(self):
        self.assertEqual(self.check(self.path, "13.10.0", "13.10.1", False, self.send), "available")
        self.assertFalse(self.path.exists())
        for version in ("13.10.0", "13.9.9"):
            self.assertEqual(self.check(self.path, "13.10.0", version, True, self.send), "current")
        self.send.assert_not_called()

    def test_retry_unconfirmed_then_suppress_only_notified_releases(self):
        self.send.side_effect = [False, True, True]
        for result in ("unconfirmed", "sent", "already_sent"):
            self.assertEqual(self.check(self.path, "13.3.2", "13.3.3", True, self.send), result)
        self.assertEqual(self.send.call_count, 2)
        message, = self.send.call_args.args
        self.assertIn("13.3.2", message)
        self.assertIn("13.3.3", message)
        self.assertEqual(self.check(self.path, "13.3.2", "13.4.0", True, self.send), "sent")
        self.assertEqual(self.send.call_count, 3)

    def test_weekly_check_is_bounded_and_failure_does_not_block_audit(self):
        service = (TOOLS.parent / "ops/ps-images.service").read_text()
        self.assertIn("ExecStartPre=-/usr/bin/timeout --kill-after=3s 65s /usr/bin/python3 -I -B "
                      "infra/k8s/tools/ops_plugin_release.py --notify", service)
        self.assertIn("ExecStart=/usr/bin/python3 -I -B infra/k8s/tools/ops_image_audit.py", service)

    def test_real_entry_point_with_mock_catalog_and_relay(self):
        import sys
        from unittest.mock import Mock
        mod = self.check.__globals__
        installed = {"id": "prometheus", "info": {"version": "13.3.2"}}
        catalog = {"items": [self.release("13.4.0")]}
        with patch.dict(mod["OPS"], STATE=self.path.parent), patch.object(sys, "argv", ["check", "--notify"]), \
                patch("subprocess.run") as run, patch("builtins.print"):
            run.side_effect = [Mock(stdout=json.dumps(installed)), Mock(stdout=json.dumps(catalog)),
                               Mock(stdout=b"slo_followup_delivery=PASS\n")]
            self.assertEqual(mod["main"](), 0)
            self.assertEqual(run.call_args_list[1].args[0][-1], "https://grafana.com/api/plugins/prometheus/versions")
            self.assertIn("deployment/sre-telegram-relay", run.call_args.args[0])
            self.assertIn("13.4.0", json.loads(run.call_args.kwargs["input"])["text"])
            run.side_effect = subprocess.TimeoutExpired("check", 15)
            self.assertEqual(mod["main"](), 2)
            self.assertEqual(run.call_count, 4)

    def test_invalid_versions_never_sent(self):
        for installed, candidate in (("unknown", "13.3.3"), ("13.3.2", "13.4.0 extra")):
            with self.assertRaises(ValueError):
                self.check(self.path, installed, candidate, True, self.send)
        self.send.assert_not_called()


class ImageAuditTest(unittest.TestCase):
    def setUp(self):
        import runpy
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a = runpy.run_path(str(TOOLS / "ops_image_audit.py"))["main"].__globals__
        self.a.update(STATE=self.root, CACHE=self.root / "sbom")
        self.a["CACHE"].mkdir()
        self.ops = self.a["OPS"].copy()
        self.a["OPS"] = self.ops
        self.ops["image_size"] = lambda *_: 256 * 1024**2
        self.key = "k3s/sha256:" + "a" * 64
        self.ref = "repo@" + self.key.split("/")[1]

    def test_throttle_limits_and_fail_closed(self):
        import io
        from unittest.mock import Mock
        sleep = Mock()
        with patch("time.sleep", sleep):
            dst = io.BytesIO()
            self.a["paced_copy"](io.BytesIO(b"abc"), dst, 3)
            sleep.assert_called_once_with(3 / (8 * 1024 ** 2))
            for length in (2, 4):
                with self.assertRaises(ValueError):
                    self.a["paced_copy"](io.BytesIO(b"abc"), io.BytesIO(), length)
            self.a["guard"] = Mock(side_effect=self.a["Busy"])
            with self.assertRaises(self.a["Busy"]):
                self.a["wait_for_quiet"]()
        self.assertIn("--cpus=0.5", self.a["RUN"])
        self.assertIn("--memory=768m", self.a["RUN"])

    def test_checked_inventory_and_cache_rebuild(self):
        from unittest.mock import Mock
        bom = {"bomFormat": "CycloneDX", "components": [{"purl": "pkg:pypi/p@1", "version": "1"}]}
        sample = self.root / "sample"
        sample.write_text(json.dumps(bom))
        run = self.a["run"] = Mock(return_value=sample)
        with self.assertRaises(ValueError):
            self.a["packages"](self.key, "repo:tag")
        run.assert_not_called()
        target = self.a["packages"](self.key, self.ref)
        self.assertIn("--network=none", run.call_args.args[0])
        self.assertNotIn("docker.sock", str(run.call_args))
        self.ops["image_size"] = lambda *_: 257 * 1024**2
        self.assertEqual(target, self.a["packages"](self.key, self.ref))
        self.assertEqual(run.call_count, 2)
        target.write_text("{}")
        with self.assertRaises(self.a["LargeImage"]):
            self.a["packages"](self.key, self.ref)
        self.assertEqual(run.call_count, 2)
        self.ops["image_size"] = lambda *_: 1
        self.a["packages"](self.key, self.ref)
        target.with_suffix(".sha256").unlink()
        self.a["packages"](self.key, self.ref)
        self.assertEqual(run.call_count, 6)
        self.assertEqual(target.stat().st_mode & 0o077, 0)
        self.assertNotEqual(target, self.a["cache_path"](self.key.replace("k3s/", "docker/")))

    def test_cache_scan_incomplete_and_counts(self):
        from unittest.mock import Mock
        sample = self.root / "sample"
        run = self.a["run"] = Mock(return_value=sample)
        self.assertTrue(self.a["assess"](None)["unassessed"])
        sample.write_text('{"Results":[]}')
        self.assertTrue(self.a["assess"](sample)["unassessed"])
        sample.write_text(json.dumps(dict(SchemaVersion=2, Results=[
            dict(Packages=[{}], Vulnerabilities=[dict(Severity="HIGH", VulnerabilityID="CVE-example", PkgName="test-package")])])))
        row = self.a["assess"](sample)
        self.assertEqual((row["HIGH"], row["CRITICAL"]), (1, 0))
        self.assertEqual(len(row["fingerprints"][0]), 64)
        self.assertNotIn("test-package", json.dumps(row))
        self.assertIn("--network=none", run.call_args.args[0])

    def test_compare_only_complete_reports_by_image_and_finding(self):
        a, b = self.key, self.key.replace("k3s", "docker")
        def report(key, *ids):
            return {"at": "2026-01-01", "missing": 0, "unassessed": 0, "images": {
                key: {"HIGH": len(ids), "CRITICAL": 0, "fingerprints": sorted(ids)}}}
        first, second, third = ("1"*64, "2"*64, "3"*64)
        prior = report(a, first, second)
        self.assertEqual(self.a["comparison"](prior, None)["baseline"], 2)
        delta = self.a["comparison"](report(a, second, third), prior)
        self.assertEqual((delta["new"], delta["existing"], delta["absent"]), (1, 1, 1))
        changed = self.a["comparison"](report(b, third), prior)
        self.assertEqual((changed["baseline"], changed["absent"]), (1, 0))
        for key in ("deferred", "incomplete", "inventory_changed", "missing", "unassessed"):
            self.assertIsNone(self.a["comparison"](dict(prior, **{key: 1}), prior))
        self.assertIsNone(self.a["comparison"](report(a, "bad"), prior))
        self.assertIsNone(self.a["comparison"](report(a, first), dict(prior, images={})))
        self.assertEqual(self.a["comparison"](report(a, first), report(a, first))["existing"], 1)

    def test_audit_baseline_survives_failed_scan(self):
        from unittest.mock import Mock
        pair = ({self.key: self.ref}, 0)
        self.ops["inventory"] = Mock(return_value=pair)
        self.a.update(packages=Mock(), refresh=lambda: "stamp", wait_for_quiet=Mock(),
                      assess=lambda _: {"HIGH": 1, "CRITICAL": 0, "fingerprints": ["1"*64]})
        with patch("time.sleep"):
            self.assertEqual(self.a["audit"](), 1)
            good = (self.root / "images-complete.json").read_bytes()
            self.a["wait_for_quiet"].side_effect = self.a["Busy"]
            self.assertEqual(self.a["audit"](), 2)
            self.assertEqual((self.root / "images-complete.json").read_bytes(), good)
            self.a["wait_for_quiet"].side_effect = None
            self.assertEqual(self.a["audit"](), 1)
            self.assertEqual(json.loads((self.root / "images.json").read_text())["comparison"]["existing"], 1)

            baseline = self.root / "images-complete.json"
            baseline.write_text("null")
            self.assertEqual(self.a["audit"](), 2)
            self.assertEqual(baseline.read_text(), "null")

    def test_database_rollover_and_incomplete_input(self):
        import hashlib
        import io
        import tarfile
        from unittest.mock import Mock
        db = self.root / "db/db"
        db.mkdir(parents=True)
        (db / "trivy.db").write_bytes(b"old")
        stamp = datetime.now(timezone.utc).isoformat()
        for unsafe in (True, False):
            buf = io.BytesIO()
            with tarfile.open(mode="w:gz", fileobj=buf) as arc:
                for name, data in [("metadata.json", json.dumps({"UpdatedAt": stamp}).encode()),
                                   ("../bad" if unsafe else "trivy.db", b"new")]:
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    arc.addfile(member, io.BytesIO(data))
            raw = buf.getvalue()
            manifest = {"layers": [{"digest": "sha256:" + hashlib.sha256(raw).hexdigest(),
                                    "mediaType": "application/vnd.aquasec.trivy.db.layer.v1.tar+gzip",
                                    "size": len(raw)}]}
            self.a.update(urlopen=Mock(side_effect=[io.BytesIO(json.dumps(manifest).encode()), io.BytesIO(raw)]),
                          wait_for_quiet=Mock())
            if unsafe:
                with self.assertRaises(ValueError):
                    self.a["refresh"]()
                self.assertEqual((db / "trivy.db").read_bytes(), b"old")
            else:
                self.assertEqual(self.a["refresh"](), stamp)
                self.assertEqual(self.a["refresh"](), stamp)
                self.assertEqual((db / "trivy.db").read_bytes(), b"new")

                with patch.dict(self.a, download_database=Mock(side_effect=OSError)):
                    with self.assertRaises(OSError):
                        self.a["refresh"](force=True)
                    self.assertEqual(self.a["refresh"](), stamp)

    def test_defer_and_inventory_change_never_pass(self):
        from unittest.mock import Mock
        start = ({self.key: self.ref}, 0)
        self.ops["inventory"] = Mock(side_effect=[start, start, ({}, 0)])
        self.a.update(packages=Mock(), refresh=lambda: "stamp", assess=lambda _: {"HIGH": 0, "CRITICAL": 0},
                      wait_for_quiet=Mock(side_effect=[self.a["Busy"], None]))
        with patch("time.sleep"):
            self.assertEqual(self.a["audit"](), 2)
            self.a["packages"].assert_not_called()
            self.assertTrue(json.loads((self.root / "images.json").read_text())["deferred"])
            self.assertEqual(self.a["audit"](), 2)
            self.assertTrue(json.loads((self.root / "images.json").read_text())["inventory_changed"])

    def test_pause_race_requires_process_exit_and_never_resumes_on_pressure(self):
        from unittest.mock import Mock
        proc = Mock()
        proc.poll.return_value = None
        pause = self.a["pause_until_quiet"]
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "pause")):
            pause(proc, "owned")
            proc.wait.assert_called_once_with(timeout=2)
            proc.wait.side_effect = subprocess.TimeoutExpired("docker", 2)
            with self.assertRaises(subprocess.TimeoutExpired):
                pause(proc, "owned")
        with patch("subprocess.run") as run:
            self.a["wait_for_quiet"] = Mock(side_effect=self.a["Busy"])
            with self.assertRaises(self.a["Busy"]):
                pause(proc, "owned")
            self.assertEqual([c.args[0] for c in run.call_args_list], [["docker", "pause", "owned"]])

    def test_archive_preparation_is_paced_and_checks_pressure(self):
        from unittest.mock import Mock
        f = self.root / "archive"
        self.a.update(MIB=1, RATE=8, wait_for_quiet=Mock())
        with patch("time.sleep") as sleep:
            f.write_bytes(b"x" * 127)
            self.a["prepare_archive"](f)
            sleep.assert_not_called()
            f.write_bytes(b"x" * 129)
            self.a["prepare_archive"](f)
            self.assertEqual(sleep.call_count, 129)
            self.assertEqual(self.a["wait_for_quiet"].call_count, 17)
            self.a["wait_for_quiet"].side_effect = self.a["Busy"]
            with self.assertRaises(self.a["Busy"]):
                self.a["prepare_archive"](f)
