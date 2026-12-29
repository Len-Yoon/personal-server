import unittest
from unittest.mock import patch
import importlib.util
from datetime import datetime, timezone
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def find_promtool():
    promtool = os.environ.get("PROMTOOL") or shutil.which("promtool")
    if promtool:
        return promtool
    if os.environ.get("REQUIRE_PROMTOOL") == "1":
        raise AssertionError("promtool is required in CI; PromQL checks must not be skipped")
    raise unittest.SkipTest("promtool is required to execute PromQL rule fixtures")


def load_values():
    values_path = ROOT / "infra/k8s/monitoring/values.n100.yaml"
    return yaml.safe_load(values_path.read_text())


def load_release():
    return yaml.safe_load((ROOT / "infra/k8s/monitoring/release.n100.yaml").read_text())


class MonitoringValuesContractTests(unittest.TestCase):
    def test_upgrade_overlay_only_changes_reviewed_values(self):
        release = load_release()
        self.assertEqual(set(release), {"grafana", "prometheus", "alertmanager", "prometheusOperator", "kube-state-metrics"})
        state_metrics = release["kube-state-metrics"]
        self.assertEqual(set(state_metrics), {"image", "resources"})
        self.assert_release_image(state_metrics["image"], "personal-server-kube-state-metrics", r"v\d+\.\d+\.\d+")
        operator = release["prometheusOperator"]
        self.assertEqual(set(operator), {"image", "prometheusConfigReloader", "admissionWebhooks", "resources"})
        self.assertEqual(operator["admissionWebhooks"], {"patch": {"secretType": ""}})
        self.assertEqual(set(operator["prometheusConfigReloader"]), {"image", "resources"})
        self.assertEqual(release["prometheus"]["serviceAccount"], {"createTokenSecret": False})
        self.assertEqual(release["prometheus"]["controlPlaneScrapeClass"], {"enabled": True})
        grafana = release["grafana"]
        self.assertEqual(set(grafana), {"image", "initChownData", "sidecar", "replicas", "autoscaling", "deploymentStrategy", "resources", "goMemLimit"})
        self.assertEqual(grafana["replicas"], 1)
        self.assertEqual(grafana["autoscaling"], {"enabled": False})
        self.assertEqual(grafana["deploymentStrategy"], {"type": "Recreate", "rollingUpdate": None})
        self.assertEqual(set(grafana["sidecar"]), {"image", "resources"})
        image = grafana["image"]
        self.assert_release_image(image, "personal-server-grafana", r"\d+\.\d+\.\d+")
        init = grafana["initChownData"]
        self.assertEqual(set(init), {"enabled", "image"})
        self.assertIs(init["enabled"], True)
        self.assert_release_image(init["image"], "personal-server-grafana-chown", r"\d+\.\d+\.\d+-r\d+")
        self.assertNotEqual(init["image"]["sha"], image["sha"])
        reloader = operator["prometheusConfigReloader"]["image"]
        self.assert_release_image(operator["image"], "personal-server-prometheus-operator", r"v\d+\.\d+\.\d+-go\d+")
        self.assert_release_image(reloader, "personal-server-prometheus-config-reloader", r"v\d+\.\d+\.\d+-go\d+")
        self.assertEqual(operator["image"]["tag"], reloader["tag"])
        self.assertNotIn("prometheusOperator", load_values())
        self.assertNotIn("image", load_values()["grafana"])
        sidecar = grafana["sidecar"]["image"]
        self.assertEqual(set(sidecar), {"registry", "repository", "tag", "sha"})
        self.assertEqual(sidecar["registry"], "docker.io")
        self.assertEqual(sidecar["repository"], "library/personal-server-k8s-sidecar")
        self.assertRegex(sidecar["tag"], r"^\d+\.\d+\.\d+-\d{8}-minimal$")
        self.assertRegex(sidecar["sha"], r"^[a-f0-9]{64}$")

        for component, suffix in (("prometheus", "-distroless"), ("alertmanager", "")):
            spec_key = f"{component}Spec"
            component_keys = {spec_key}
            if component == "prometheus":
                component_keys.update({"serviceAccount", "controlPlaneScrapeClass"})
            self.assertEqual(set(release[component]), component_keys)
            spec = release[component][spec_key]
            self.assertEqual(set(spec), {"version", "image", "resources"})
            self.assertRegex(spec["version"], r"^v\d+\.\d+\.\d+$")
            image = spec["image"]
            self.assertEqual(set(image), {"registry", "repository", "tag", "sha"})
            self.assertEqual(image["registry"], "docker.io")
            self.assertEqual(image["repository"], f"library/personal-server-{component}")
            self.assertEqual(image["tag"], spec["version"] + suffix)
            self.assertRegex(image["sha"], r"^[a-f0-9]{64}$")

    def assert_release_image(self, image, repository, tag_pattern):
        self.assertEqual(set(image), {"registry", "repository", "tag", "sha"})
        self.assertEqual(image["registry"], "docker.io")
        self.assertEqual(image["repository"], f"library/{repository}")
        self.assertRegex(image["tag"], rf"^{tag_pattern}$")
        self.assertRegex(image["sha"], r"^[a-f0-9]{64}$")

    def test_grafana_excludes_only_unused_bundled_data_sources(self):
        recipe = (ROOT / "infra/k8s/monitoring/security-candidates/grafana/Dockerfile").read_text()
        setting, = [line for line in recipe.splitlines() if line.startswith("ENV GF_PLUGINS_DISABLE_PLUGINS=")]
        ids = setting.split("=", 1)[1].strip('"').split(",")
        self.assertCountEqual(ids, [
            "grafana-postgresql-datasource", "grafana-pyroscope-datasource", "influxdb",
            "jaeger", "mssql", "mysql", "opentsdb", "stackdriver", "tempo", "zipkin",
        ])
        for values in (load_values(), load_release()):
            self.assertNotIn("GF_PLUGINS_DISABLE_PLUGINS", values["grafana"].get("env", {}))

    def test_values_keep_grafana_internal_and_persistent(self):
        values = load_values()

        self.assertEqual(values["grafana"]["service"]["type"], "ClusterIP")
        self.assertIs(values["grafana"]["ingress"]["enabled"], False)
        self.assertIs(values["grafana"]["persistence"]["enabled"], True)
        self.assertEqual(
            values["grafana"]["persistence"]["storageClassName"], "local-path"
        )
        self.assertEqual(values["grafana"]["persistence"]["size"], "1Gi")
        self.assertEqual(
            values["grafana"]["persistence"]["annotations"]["helm.sh/resource-policy"],
            "keep",
        )

    def test_release_resources_cover_n100_working_sets_and_bound_memory(self):
        release = load_release()
        grafana = release["grafana"]
        operator = release["prometheusOperator"]
        self.assertEqual(grafana["goMemLimit"], {"enabled": True, "factor": 0.8})
        # See docs/n100-resources.md for the 7-day baseline and replica counts.
        budgets = [
            (grafana, "100m", "416Mi", "512Mi"),
            (grafana["sidecar"], "50m", "96Mi", "192Mi"),
            (operator, "25m", "96Mi", "256Mi"),
            (operator["prometheusConfigReloader"], "5m", "32Mi", "128Mi"),
            (release["prometheus"]["prometheusSpec"], "100m", "768Mi", "1Gi"),
            (release["alertmanager"]["alertmanagerSpec"], "10m", "64Mi", "192Mi"),
            (release["kube-state-metrics"], "25m", "80Mi", "256Mi"),
        ]
        for component, cpu, memory, cap in budgets:
            with self.subTest(component=component["image"]["repository"]):
                resources = component["resources"]
                self.assertEqual(resources["requests"], {"cpu": cpu, "memory": memory})
                self.assertEqual(resources["limits"]["memory"], cap)

    def test_values_keep_prometheus_retention_and_local_storage(self):
        spec = load_values()["prometheus"]["prometheusSpec"]

        self.assertEqual(spec["retention"], "7d")
        self.assertEqual(spec["retentionSize"], "3GB")
        # Prometheus uses binary GB; leave 40% of the request for WAL/head/compaction.
        self.assertLessEqual(3 * 1024**3, 0.6 * 5 * 1024**3)
        self.assertEqual(
            spec["storageSpec"]["volumeClaimTemplate"]["spec"]["storageClassName"],
            "local-path",
        )
        self.assertEqual(
            spec["storageSpec"]["volumeClaimTemplate"]["spec"]["resources"][
                "requests"
            ]["storage"],
            "5Gi",
        )
        self.assertEqual(
            spec["storageSpec"]["volumeClaimTemplate"]["metadata"]["annotations"][
                "helm.sh/resource-policy"
            ],
            "keep",
        )

    def test_disk_rules_evaluate_threshold_duration_and_recovery_with_promtool(self):
        promtool = find_promtool()
        manifest = yaml.safe_load((ROOT / "infra/k8s/sre-telegram/prometheus-rule.yaml").read_text())
        rules = [rule for group in manifest["spec"]["groups"] for rule in group["rules"]
                 if rule["alert"] in {"NodeDiskPressure", "PVCSpaceLow"}]
        self.assertEqual(len(rules), 2)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "disk-alerts.rules.yaml").write_text(yaml.safe_dump({"groups": [{"name": "disk", "rules": rules}]}, allow_unicode=True))
            fixture = base / "disk-alerts.test.yaml"
            fixture.write_text((ROOT / "tests/fixtures/monitoring-disk-alerts.test.yaml").read_text())
            result = subprocess.run([promtool, "test", "rules", str(fixture)], cwd=base,
                                    capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_host_disk_rules_and_expiring_notification_evaluate_with_promtool(self):
        promtool = find_promtool()
        documents = yaml.safe_load_all(
            (ROOT / "infra/k8s/sre-telegram/host-disk-observability.yaml").read_text()
        )
        manifest = next(doc for doc in documents if doc["kind"] == "PrometheusRule")
        rules = [rule for group in manifest["spec"]["groups"] for rule in group["rules"]]
        self.assertEqual({rule["alert"] for rule in rules}, {"HostDiskSpaceLow", "HostDiskMetricsStale"})
        spec = importlib.util.spec_from_file_location(
            "host_disk_notification_fixture", ROOT / "infra/k8s/tools/host-disk-notification-plan.py"
        )
        helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helper)
        test_id = "012345abcdef"
        planned = helper.plan(now=datetime(1970, 1, 1, tzinfo=timezone.utc), duration=240, test_id=test_id)
        notification_rule = planned["spec"]["groups"][0]["rules"][0]
        expected_notification = {
            "exp_labels": {"severity": "warning", "sre_telegram": "true", "validation_id": test_id},
            "exp_annotations": notification_rule["annotations"],
        }
        dynamic_fixture = {
            "rule_files": ["notification-test.rules.yaml"],
            "evaluation_interval": "15s",
            "tests": [{
                "name": "notification-fires-immediately-and-expires-at-four-minutes",
                "interval": "15s", "input_series": [],
                "alert_rule_test": [
                    {"eval_time": at, "alertname": "HostDiskNotificationTest", "exp_alerts": alerts}
                    for at, alerts in [("0m", [expected_notification]),
                                       ("3m45s", [expected_notification]), ("4m", []), ("5m", [])]
                ],
            }],
        }
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "host-disk-alerts.rules.yaml").write_text(
                yaml.safe_dump({"groups": manifest["spec"]["groups"]}, allow_unicode=True)
            )
            fixture = base / "host-disk-alerts.test.yaml"
            fixture.write_text((ROOT / "tests/fixtures/host-disk-alerts.test.yaml").read_text())
            (base / "notification-test.rules.yaml").write_text(
                yaml.safe_dump({"groups": planned["spec"]["groups"]}, allow_unicode=True)
            )
            notification_fixture = base / "notification-test.test.yaml"
            notification_fixture.write_text(yaml.safe_dump(dynamic_fixture, allow_unicode=True))
            result = subprocess.run(
                [promtool, "test", "rules", str(fixture), str(notification_fixture)], cwd=base,
                capture_output=True, text=True, check=False,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_n100_pressure_rules_with_promtool(self):
        promtool = find_promtool()
        documents = yaml.safe_load_all((ROOT / "infra/k8s/monitoring/n100-pressure.yaml").read_text())
        manifest = next(doc for doc in documents if doc and doc["kind"] == "PrometheusRule")
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "n100-pressure.rules.yaml").write_text(
                yaml.safe_dump({"groups": manifest["spec"]["groups"]}, allow_unicode=True)
            )
            fixture = base / "n100-pressure.test.yaml"
            shutil.copyfile(ROOT / "tests/fixtures/n100-pressure.test.yaml", fixture)
            result = subprocess.run([promtool, "test", "rules", str(fixture)], cwd=base,
                                    capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_missing_promtool_fails_when_ci_requires_it(self):
        with patch.dict(os.environ, {"REQUIRE_PROMTOOL": "1"}, clear=True), patch.object(shutil, "which", return_value=None):
            for test in (self.test_n100_pressure_rules_with_promtool,
                         self.test_disk_rules_evaluate_threshold_duration_and_recovery_with_promtool,
                         self.test_host_disk_rules_and_expiring_notification_evaluate_with_promtool):
                with self.subTest(test=test.__name__), self.assertRaisesRegex(AssertionError, "must not be skipped"):
                    test()

    def test_local_missing_promtool_remains_an_explicit_skip(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(shutil, "which", return_value=None):
            with self.assertRaises(unittest.SkipTest):
                find_promtool()

    def test_values_set_kube_state_metrics_resources(self):
        resources = load_release()["kube-state-metrics"]["resources"]

        self.assertIn("requests", resources)
        self.assertIn("limits", resources)
        self.assertTrue(resources["requests"])
        self.assertTrue(resources["limits"])

    def test_values_keep_full_helm_exporter_disabled_for_mount_free_collector(self):
        values = load_values()
        self.assertIs(values["nodeExporter"]["enabled"], False)
        self.assertNotIn("prometheus-node-exporter", values)
        self.assertNotIn("node", values["defaultRules"]["rules"])
        self.assertIs(values["defaultRules"]["rules"]["nodeExporterAlerting"], False)
        self.assertIs(values["defaultRules"]["rules"]["nodeExporterRecording"], False)

    def test_node_exporter_manifest_has_only_git_owned_monitoring_resources(self):
        documents = list(yaml.safe_load_all(
            (ROOT / "infra/k8s/monitoring/node-exporter.n100.yaml").read_text()
        ))
        expected_api_versions = {
            "ServiceAccount": "v1", "Service": "v1", "DaemonSet": "apps/v1",
            "ServiceMonitor": "monitoring.coreos.com/v1",
        }
        self.assertEqual(len(documents), len(expected_api_versions))
        self.assertEqual({doc["kind"] for doc in documents}, set(expected_api_versions))
        resources = {doc["kind"]: doc for doc in documents}
        for doc in documents:
            with self.subTest(kind=doc["kind"]):
                self.assertEqual(doc["apiVersion"], expected_api_versions[doc["kind"]])
                metadata = doc["metadata"]
                self.assertEqual(metadata["namespace"], "monitoring")
                self.assertEqual(metadata["name"], "personal-server-monitoring-prometheus-node-exporter")
                self.assertEqual(metadata["labels"]["app.kubernetes.io/managed-by"], "personal-server")
                self.assertEqual(metadata["labels"]["app.kubernetes.io/version"], "v1.13.1")
                self.assertNotIn("helm.sh/chart", metadata["labels"])
                self.assertEqual(metadata["labels"]["release"], "personal-server-monitoring")
                self.assertFalse(any(key.startswith("meta.helm.sh/") for key in metadata.get("annotations", {})))
        self.assertIs(resources["ServiceAccount"]["automountServiceAccountToken"], False)
        pod = resources["DaemonSet"]["spec"]["template"]
        service = resources["Service"]["spec"]
        monitor = resources["ServiceMonitor"]["spec"]
        self.assertEqual(service["type"], "ClusterIP")
        for key, value in service["selector"].items():
            self.assertEqual(pod["metadata"]["labels"][key], value)
        for key, value in monitor["selector"]["matchLabels"].items():
            self.assertEqual(resources["Service"]["metadata"]["labels"][key], value)
        self.assertEqual(resources["Service"]["metadata"]["labels"][monitor["jobLabel"]], "node-exporter")
        self.assertEqual(monitor["endpoints"], [{"port": "http-metrics", "scheme": "http"}])
        self.assertEqual(service["ports"][0]["name"], monitor["endpoints"][0]["port"])

    def test_node_exporter_manifest_cannot_expand_host_access(self):
        documents = list(yaml.safe_load_all(
            (ROOT / "infra/k8s/monitoring/node-exporter.n100.yaml").read_text()
        ))
        daemonset = next(doc for doc in documents if doc["kind"] == "DaemonSet")
        pod = daemonset["spec"]["template"]["spec"]
        for flag in ("hostNetwork", "hostPID", "hostIPC", "automountServiceAccountToken"):
            self.assertIs(pod[flag], False)
        self.assertEqual(pod["serviceAccountName"], "personal-server-monitoring-prometheus-node-exporter")
        self.assertTrue(pod["securityContext"]["runAsNonRoot"])
        self.assertGreater(pod["securityContext"]["runAsUser"], 0)
        self.assertEqual(pod["securityContext"]["seccompProfile"], {"type": "RuntimeDefault"})
        self.assertNotIn("initContainers", pod)
        self.assertEqual(len(pod["containers"]), 1)
        container = pod["containers"][0]
        self.assertRegex(container["image"], r"^docker\.io/library/personal-server-node-exporter:[^@]+@sha256:[0-9a-f]{64}$")
        self.assertEqual(container["imagePullPolicy"], "Never")
        self.assertEqual(container["image"], "docker.io/library/personal-server-node-exporter:patch-782@sha256:7479fd37bb747358dcc7218d2816b0173b819b71db3c5fe4b904eedc793a810f")
        security = container["securityContext"]
        self.assertIs(security["readOnlyRootFilesystem"], True)
        self.assertIs(security["runAsNonRoot"], True)
        self.assertIs(security["allowPrivilegeEscalation"], False)
        self.assertFalse(security.get("privileged", False))
        self.assertEqual(security["capabilities"], {"drop": ["ALL"]})
        self.assertFalse(pod.get("volumes"))
        self.assertFalse(container.get("volumeMounts"))
        self.assertFalse(container.get("volumeDevices"))
        self.assertFalse(any("hostPort" in port for port in container["ports"]))
        collector_args = [arg for arg in container["args"] if arg.startswith("--collector.")]
        self.assertEqual(collector_args, ["--collector.disable-defaults", "--collector.cpu", "--collector.meminfo", "--collector.pressure"])
        self.assertIn("--path.procfs=/proc", container["args"])
        self.assertIn("--path.sysfs=/sys", container["args"])
        self.assertFalse(any(arg.startswith("--path.rootfs") for arg in container["args"]))
        self.assertEqual(container["resources"], {
            "requests": {"cpu": "25m", "memory": "32Mi"},
            "limits": {"cpu": "100m", "memory": "64Mi"},
        })

    def test_values_disable_only_unavailable_k3s_control_plane_alerts(self):
        values = load_values()
        disabled = values["defaultRules"]["disabled"]

        self.assertEqual(
            disabled,
            {
                "KubeControllerManagerDown": True,
                "KubeSchedulerDown": True,
                "KubeProxyDown": True,
            },
        )
        self.assertNotIn("kubeControllerManager", values)
        self.assertNotIn("kubeScheduler", values)
        self.assertNotIn("kubeProxy", values)


if __name__ == "__main__":
    unittest.main()
