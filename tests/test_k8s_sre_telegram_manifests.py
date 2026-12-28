import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
MANIFEST_ROOT = ROOT / "infra" / "k8s" / "sre-telegram"


def load_yaml_documents(filename: str) -> list[dict]:
    path = MANIFEST_ROOT / filename
    if not path.is_file():
        raise AssertionError(f"required manifest is missing: {path.relative_to(ROOT)}")
    with path.open(encoding="utf-8") as manifest:
        return [document for document in yaml.safe_load_all(manifest) if document]


def find_document(documents: list[dict], kind: str, name: str) -> dict:
    return next(
        document
        for document in documents
        if document["kind"] == kind and document["metadata"]["name"] == name
    )


class SreTelegramManifestContractTests(unittest.TestCase):
    def test_daily_check_only_runs_once_without_serving_relay_traffic(self):
        job, = load_yaml_documents("daily-check.yaml")
        self.assertEqual(job["kind"], "CronJob")
        self.assertEqual(job["metadata"]["namespace"], "monitoring")
        spec = job["spec"]
        self.assertEqual((spec["schedule"], spec["timeZone"]), ("20 4 * * *", "Asia/Seoul"))
        self.assertEqual(spec["concurrencyPolicy"], "Forbid")
        template = spec["jobTemplate"]["spec"]
        self.assertEqual(template["backoffLimit"], 0)
        pod = template["template"]["spec"]
        self.assertEqual(pod["restartPolicy"], "Never")
        self.assertTrue(pod["securityContext"]["runAsNonRoot"])
        base = load_yaml_documents("base.yaml")
        relay = find_document(base, "Deployment", "sre-telegram-relay")["spec"]["template"]
        self.assertNotEqual(template["template"]["metadata"]["labels"], relay["metadata"]["labels"])
        self.assertEqual(pod["serviceAccountName"], relay["spec"]["serviceAccountName"])
        check, = pod["containers"]
        self.assertEqual(check["command"], ["python", "-B", "-m", "app.daily_check", "--scheduled"])
        self.assertEqual(check["image"], "docker.io/library/personal-server-sre-telegram-relay@sha256:d0c295b57204a900a4a61af8ad72007e91456d7d26469789720902a2a91c0148")
        self.assertEqual(check["image"].split("@")[0], relay["spec"]["containers"][0]["image"].split("@")[0])
        self.assertRegex(check["image"], r"@sha256:[a-f0-9]{64}$")
        self.assertTrue(check["securityContext"]["readOnlyRootFilesystem"])
        secret, = pod["volumes"]
        self.assertEqual({x["key"] for x in secret["secret"]["items"]}, {"telegram_bot_token", "allowed_chat_id"})

    def test_pvc_job_failure_reader_has_fixed_sequence_state_and_cronjob_get(self):
        documents = load_yaml_documents("pvc-backup-job-reader.yaml")
        self.assertEqual({document["kind"] for document in documents}, {"Role", "RoleBinding"})
        self.assertEqual(len(documents), 2)
        role = find_document(documents, "Role", "sre-telegram-pvc-backup-job-reader")
        binding = find_document(documents, "RoleBinding", "sre-telegram-pvc-backup-job-reader")
        self.assertEqual(role["metadata"]["namespace"], "personal-server")
        self.assertEqual(role["rules"], [
            {"apiGroups": [""], "resources": ["configmaps"],
             "resourceNames": ["pvc-backup-sequence-state"], "verbs": ["get"]},
            {"apiGroups": ["batch"], "resources": ["cronjobs"],
             "resourceNames": ["book-pvc-backup", "youtube-pvc-backup", "crawler-pvc-backup"],
             "verbs": ["get"]},
            {"apiGroups": ["batch"], "resources": ["jobs"], "verbs": ["list"]},
        ])
        self.assertEqual(binding["metadata"]["namespace"], "personal-server")
        self.assertEqual(binding["roleRef"], {
            "apiGroup": "rbac.authorization.k8s.io", "kind": "Role",
            "name": "sre-telegram-pvc-backup-job-reader",
        })
        self.assertEqual(binding["subjects"], [{
            "kind": "ServiceAccount", "name": "sre-telegram-relay", "namespace": "monitoring",
        }])

    def test_pvc_backup_reader_is_separate_get_only_rbac_without_state_resources(self):
        documents = load_yaml_documents("pvc-backup-reader.yaml")
        self.assertEqual({document["kind"] for document in documents}, {"Role", "RoleBinding"})
        self.assertEqual(len(documents), 2)
        role = find_document(documents, "Role", "sre-telegram-pvc-backup-reader")
        binding = find_document(documents, "RoleBinding", "sre-telegram-pvc-backup-reader")
        self.assertEqual(role["metadata"]["namespace"], "personal-server")
        self.assertEqual(role["rules"], [{
            "apiGroups": [""], "resources": ["configmaps"],
            "resourceNames": ["book-pvc-backup-state", "youtube-pvc-backup-state", "crawler-pvc-backup-state", "car-care-backup-state"],
            "verbs": ["get"],
        }])
        self.assertEqual(binding["metadata"]["namespace"], "personal-server")
        self.assertEqual(binding["roleRef"], {
            "apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "sre-telegram-pvc-backup-reader",
        })
        self.assertEqual(binding["subjects"], [{
            "kind": "ServiceAccount", "name": "sre-telegram-relay", "namespace": "monitoring",
        }])

    def test_portal_http_observability_uses_internal_service_and_named_secret_key(self):
        monitor = find_document(
            load_yaml_documents("portal-http-observability.yaml"),
            "ServiceMonitor",
            "portal-http-observability",
        )

        self.assertEqual(monitor["spec"]["namespaceSelector"], {"matchNames": ["personal-server"]})
        self.assertEqual(
            monitor["spec"]["selector"],
            {"matchLabels": {"app.kubernetes.io/name": "portal-web"}},
        )
        endpoint = monitor["spec"]["endpoints"][0]
        self.assertEqual(endpoint["port"], "http")
        self.assertEqual(endpoint["path"], "/internal/metrics")
        self.assertEqual(endpoint["bearerTokenSecret"], {"name": "portal-http-metrics", "key": "bearer_token"})
        self.assertNotIn("stringData", monitor)

    def test_news_observability_manifest_selects_native_k3s_service(self):
        monitor = find_document(
            load_yaml_documents("crawler-news-observability.yaml"),
            "ServiceMonitor",
            "crawler-news-observability",
        )
        self.assertEqual(monitor["spec"].get("serviceDiscoveryRole"), "EndpointSlice")
        self.assertEqual(monitor["spec"]["namespaceSelector"], {"matchNames": ["personal-server"]})
        self.assertEqual(
            monitor["spec"]["selector"],
            {"matchLabels": {"app.kubernetes.io/name": "crawler-worker"}},
        )
        endpoint = monitor["spec"]["endpoints"][0]
        self.assertEqual(endpoint["port"], "http")
        self.assertEqual(endpoint["path"], "/internal/metrics")
        self.assertEqual(endpoint["interval"], "30s")
        self.assertEqual(endpoint["bearerTokenSecret"], {"name": "crawler-news-metrics", "key": "bearer_token"})
        self.assertNotIn("relabelings", endpoint)
        self.assertNotIn("stringData", monitor)

    def test_news_observability_apply_contract_is_documented_without_secret_value(self):
        operations = (ROOT / "docs" / "operations-reference.md").read_text(encoding="utf-8")
        self.assertIn("kubectl -n monitoring apply -f infra/k8s/sre-telegram/crawler-news-observability.yaml", operations)
        self.assertIn("kubectl -n monitoring apply -f infra/k8s/sre-telegram/prometheus-rule.yaml", operations)
        self.assertIn("crawler-news-metrics", operations)
        self.assertIn("bearer_token", operations)

    def test_relay_uses_numeric_non_root_user_contract(self):
        dockerfile = (ROOT / "sre-telegram-relay" / "Dockerfile").read_text(encoding="utf-8")
        deployment = find_document(load_yaml_documents("base.yaml"), "Deployment", "sre-telegram-relay")
        pod_security = deployment["spec"]["template"]["spec"]["securityContext"]

        self.assertIn("addgroup -S -g 10001 relay", dockerfile)
        self.assertIn("adduser -S -u 10001 -G relay -H -h /nonexistent relay", dockerfile)
        self.assertIn("COPY --chown=10001:10001 app ./app", dockerfile)
        self.assertIn("USER 10001:10001", dockerfile)
        self.assertEqual(pod_security["runAsUser"], 10001)
        self.assertEqual(pod_security["runAsGroup"], 10001)
        self.assertEqual(pod_security["fsGroup"], 10001)

    def test_relay_service_is_cluster_ip_without_published_node_port(self):
        service = find_document(load_yaml_documents("base.yaml"), "Service", "sre-telegram-relay")

        self.assertEqual(service["metadata"]["namespace"], "monitoring")
        self.assertEqual(service["spec"]["type"], "ClusterIP")
        self.assertEqual(service["spec"]["ports"], [{"name": "http", "port": 8080, "targetPort": "http"}])
        self.assertNotIn("nodePort", service["spec"])
        self.assertNotIn("loadBalancerIP", service["spec"])

    def test_relay_runs_hardened_single_replica_with_mounted_secret_keys(self):
        deployment = find_document(load_yaml_documents("base.yaml"), "Deployment", "sre-telegram-relay")
        pod_spec = deployment["spec"]["template"]["spec"]
        container = pod_spec["containers"][0]

        self.assertEqual(deployment["spec"]["replicas"], 1)
        self.assertEqual(pod_spec["serviceAccountName"], "sre-telegram-relay")
        self.assertTrue(pod_spec["securityContext"]["runAsNonRoot"])
        self.assertEqual(pod_spec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
        self.assertTrue(container["securityContext"]["readOnlyRootFilesystem"])
        self.assertFalse(container["securityContext"]["allowPrivilegeEscalation"])
        self.assertEqual(container["securityContext"]["capabilities"]["drop"], ["ALL"])
        self.assertEqual(container["imagePullPolicy"], "Never")
        self.assertEqual(container["readinessProbe"]["httpGet"], {"path": "/healthz", "port": "http"})
        self.assertEqual(container["livenessProbe"]["tcpSocket"], {"port": "http"})
        self.assertNotIn("httpGet", container["livenessProbe"])

        runtime_volume = next(volume for volume in pod_spec["volumes"] if volume["name"] == "relay-runtime")
        self.assertEqual(runtime_volume["secret"]["secretName"], "sre-telegram-relay-runtime")
        self.assertEqual(
            {item["key"] for item in runtime_volume["secret"]["items"]},
            {"telegram_bot_token", "allowed_chat_id", "alertmanager_auth_token"},
        )
        self.assertEqual(
            {item["name"]: item["value"] for item in container["env"]},
            {
                "TELEGRAM_BOT_TOKEN_FILE": "/var/run/sre-telegram-relay/telegram_bot_token",
                "ALLOWED_CHAT_ID_FILE": "/var/run/sre-telegram-relay/allowed_chat_id",
                "ALERTMANAGER_AUTH_TOKEN_FILE": "/var/run/sre-telegram-relay/alertmanager_auth_token",
            },
        )

    def test_relay_deployment_recreates_to_prevent_overlapping_singletons(self):
        deployment = find_document(load_yaml_documents("base.yaml"), "Deployment", "sre-telegram-relay")

        self.assertEqual(deployment["spec"]["strategy"], {"type": "Recreate"})

    def test_rbac_is_read_only_except_named_relay_state_configmap(self):
        documents = load_yaml_documents("base.yaml")
        state_role = find_document(documents, "Role", "sre-telegram-relay-state")
        backup_status_role = find_document(documents, "Role", "sre-telegram-backup-status-reader")
        node_role = find_document(documents, "ClusterRole", "sre-telegram-relay-node-reader")
        workload_role = find_document(documents, "ClusterRole", "sre-telegram-relay-workload-reader")

        self.assertEqual(
            state_role["rules"],
            [{
                "apiGroups": [""],
                "resources": ["configmaps"],
                "resourceNames": ["sre-telegram-relay-state"],
                "verbs": ["get", "update", "patch"],
            }],
        )
        self.assertEqual(
            backup_status_role["rules"],
            [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["sre-telegram-backup-status"],
                    "verbs": ["get"],
                },
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["sre-telegram-quarterly-audit-status"],
                    "verbs": ["get"],
                },
            ],
        )
        self.assertEqual(
            node_role["rules"],
            [{"apiGroups": [""], "resources": ["nodes"], "verbs": ["get", "list", "watch"]}],
        )
        self.assertEqual(
            workload_role["rules"],
            [
                {
                    "apiGroups": [""],
                    "resources": ["pods", "persistentvolumeclaims"],
                    "verbs": ["get", "list", "watch"],
                },
                {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get", "list", "watch"]},
            ],
        )
        bindings = [document for document in documents if document["kind"].endswith("Binding")]
        self.assertEqual({binding["metadata"]["namespace"] for binding in bindings if binding["kind"] == "RoleBinding"}, {"monitoring", "personal-server"})
        for binding in bindings:
            self.assertEqual(binding["subjects"], [{"kind": "ServiceAccount", "name": "sre-telegram-relay", "namespace": "monitoring"}])

    def test_manifest_whitelists_every_rbac_role_and_binding(self):
        documents = load_yaml_documents("base.yaml")
        rbac_roles = [document for document in documents if document["kind"] in {"Role", "ClusterRole"}]
        rbac_bindings = [document for document in documents if document["kind"] in {"RoleBinding", "ClusterRoleBinding"}]
        expected_roles = {
            ("ClusterRole", "sre-telegram-relay-node-reader"): [
                {"apiGroups": [""], "resources": ["nodes"], "verbs": ["get", "list", "watch"]}
            ],
            ("ClusterRole", "sre-telegram-relay-workload-reader"): [
                {
                    "apiGroups": [""],
                    "resources": ["pods", "persistentvolumeclaims"],
                    "verbs": ["get", "list", "watch"],
                },
                {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get", "list", "watch"]},
            ],
            ("Role", "sre-telegram-relay-state"): [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["sre-telegram-relay-state"],
                    "verbs": ["get", "update", "patch"],
                }
            ],
            ("Role", "sre-telegram-backup-status-reader"): [
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["sre-telegram-backup-status"],
                    "verbs": ["get"],
                },
                {
                    "apiGroups": [""],
                    "resources": ["configmaps"],
                    "resourceNames": ["sre-telegram-quarterly-audit-status"],
                    "verbs": ["get"],
                },
            ],
        }
        expected_bindings = {
            ("ClusterRoleBinding", "sre-telegram-relay-node-reader", None): {
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "sre-telegram-relay-node-reader"},
                "subjects": [{"kind": "ServiceAccount", "name": "sre-telegram-relay", "namespace": "monitoring"}],
            },
            ("RoleBinding", "sre-telegram-relay-workload-reader", "monitoring"): {
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "sre-telegram-relay-workload-reader"},
                "subjects": [{"kind": "ServiceAccount", "name": "sre-telegram-relay", "namespace": "monitoring"}],
            },
            ("RoleBinding", "sre-telegram-relay-workload-reader", "personal-server"): {
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "sre-telegram-relay-workload-reader"},
                "subjects": [{"kind": "ServiceAccount", "name": "sre-telegram-relay", "namespace": "monitoring"}],
            },
            ("RoleBinding", "sre-telegram-relay-state", "monitoring"): {
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "sre-telegram-relay-state"},
                "subjects": [{"kind": "ServiceAccount", "name": "sre-telegram-relay", "namespace": "monitoring"}],
            },
            ("RoleBinding", "sre-telegram-backup-status-reader", "monitoring"): {
                "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role", "name": "sre-telegram-backup-status-reader"},
                "subjects": [{"kind": "ServiceAccount", "name": "sre-telegram-relay", "namespace": "monitoring"}],
            },
        }

        self.assertEqual(len(rbac_roles), len(expected_roles))
        self.assertEqual(
            {(document["kind"], document["metadata"]["name"]): document["rules"] for document in rbac_roles},
            expected_roles,
        )
        self.assertEqual(len(rbac_bindings), len(expected_bindings))
        self.assertEqual(
            {
                (document["kind"], document["metadata"]["name"], document["metadata"].get("namespace")): {
                    "roleRef": document["roleRef"],
                    "subjects": document["subjects"],
                }
                for document in rbac_bindings
            },
            expected_bindings,
        )
        for document in rbac_roles:
            for rule in document["rules"]:
                self.assertTrue({"secrets", "pods/exec"}.isdisjoint(rule["resources"]))
                self.assertNotIn("delete", rule["verbs"])
                if "deployments" in rule["resources"]:
                    self.assertNotIn("patch", rule["verbs"])

    def test_rules_cover_restart_deployment_pvc_and_target_failures(self):
        rule = find_document(load_yaml_documents("prometheus-rule.yaml"), "PrometheusRule", "sre-telegram-k3s-alerts")
        rules = [item for group in rule["spec"]["groups"] for item in group["rules"]]
        expected_rules = [
            {
                "alert": "PodRestartIncrease",
                "expr": 'increase(kube_pod_container_status_restarts_total{namespace=~"monitoring|personal-server"}[15m]) > 3',
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
            {
                "alert": "PortalUnavailable",
                "expr": '(kube_deployment_spec_replicas{namespace="personal-server",deployment="portal-web"} > 0) and on(namespace,deployment) (kube_deployment_status_replicas_available{namespace="personal-server",deployment="portal-web"} == 0)',
                "for": "2m",
                "labels": {"severity": "critical", "sre_telegram": "true"},
            },
            {
                "alert": "DeploymentUnavailable",
                "expr": 'kube_deployment_spec_replicas{namespace=~"monitoring|personal-server",deployment!="portal-web"} > kube_deployment_status_replicas_available{namespace=~"monitoring|personal-server",deployment!="portal-web"}',
                "for": "10m",
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
            {
                "alert": "PVCNotBound",
                "expr": 'kube_persistentvolumeclaim_status_phase{namespace=~"monitoring|personal-server",phase="Bound"} == 0',
                "for": "10m",
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
            {
                "alert": "PrometheusTargetDown",
                "expr": "up == 0",
                "for": "5m",
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
            {
                "alert": "PortalHttp5xxErrorRateHigh",
                "expr": '(sum(rate(portal_http_requests_total{status_code=~"5.."}[5m])) / clamp_min(sum(rate(portal_http_requests_total[5m])), 1)) > 0.01 and sum(rate(portal_http_requests_total[5m])) > 0.1',
                "for": "5m",
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
            {
                "alert": "PortalHttpP95LatencyHigh",
                "expr": "histogram_quantile(0.95, sum by (le) (rate(portal_http_request_duration_seconds_bucket[5m]))) > 1",
                "for": "5m",
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
            {
                "alert": "NewsCollectionStale",
                "expr": "crawler_news_collection_initialized == 1 and (\n  crawler_news_collection_consecutive_failures >= 3\n  or (\n    time() - crawler_news_collection_first_attempt_timestamp_seconds > 1800\n    and (\n      (crawler_news_collection_last_success_timestamp_seconds > 0\n       and time() - crawler_news_collection_last_success_timestamp_seconds > 1800)\n      or\n      (crawler_news_collection_last_success_timestamp_seconds == 0\n       and time() - crawler_news_collection_last_attempt_timestamp_seconds > 1800)\n    )\n  )\n)",
                "for": "0m",
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
        ]

        expected_rules.extend([
            {
                "alert": "NodeDiskPressure",
                "expr": 'kube_node_status_condition{condition="DiskPressure",status="true"} == 1',
                "for": "5m",
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
            {
                "alert": "PVCSpaceLow",
                "expr": '(min by (namespace, persistentvolumeclaim) (kubelet_volume_stats_available_bytes{namespace=~"monitoring|personal-server"}) / max by (namespace, persistentvolumeclaim) (kubelet_volume_stats_capacity_bytes{namespace=~"monitoring|personal-server"}) < 0.15) and on (namespace, persistentvolumeclaim) (max by (namespace, persistentvolumeclaim) (kubelet_volume_stats_capacity_bytes{namespace=~"monitoring|personal-server"}) > 0)',
                "for": "10m",
                "labels": {"severity": "warning", "sre_telegram": "true"},
            },
        ])
        self.assertEqual(len(rules), 10)
        self.assertEqual(
            [{key: item[key] for key in ("alert", "expr", "labels")} for item in rules[:1]],
            [expected_rules[0]],
        )
        self.assertEqual(
            [{key: item[key] for key in ("alert", "expr", "for", "labels")} for item in rules[1:]],
            expected_rules[1:],
        )

    def test_restart_alert_uses_rolling_window_without_extra_for_delay(self):
        documents = load_yaml_documents("prometheus-rule.yaml")
        rules = find_document(documents, "PrometheusRule", "sre-telegram-k3s-alerts")["spec"]["groups"][0]["rules"]

        restart_rule = next(rule for rule in rules if rule["alert"] == "PodRestartIncrease")

        self.assertEqual(
            restart_rule["expr"],
            'increase(kube_pod_container_status_restarts_total{namespace=~"monitoring|personal-server"}[15m]) > 3',
        )
        self.assertNotIn("for", restart_rule)

    def test_alertmanager_contract_covers_route_group_repeat_resolved_and_bearer_linkage(self):
        contract_path = MANIFEST_ROOT / "alertmanager-config.contract.yaml"
        self.assertTrue(contract_path.is_file(), f"required contract is missing: {contract_path.relative_to(ROOT)}")
        contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))

        route = contract["route"]
        receiver = next(item for item in contract["receivers"] if item["name"] == "sre-telegram-relay")
        webhook = receiver["webhook_configs"][0]
        matcher_route = next(item for item in route["routes"] if item["receiver"] == "sre-telegram-relay")

        self.assertEqual(route["receiver"], "sre-telegram-noop")
        self.assertIn("alertname", route["group_by"])
        self.assertEqual(route["repeat_interval"], "4h")
        self.assertEqual(matcher_route["matchers"], ['sre_telegram="true"'])
        self.assertEqual(webhook["url"], "http://sre-telegram-relay.monitoring.svc:8080/alertmanager")
        self.assertTrue(webhook["send_resolved"])
        self.assertEqual(
            webhook["http_config"]["authorization"],
            {
                "type": "Bearer",
                "credentials_file": "/etc/alertmanager/secrets/sre-telegram-relay-runtime/alertmanager_auth_token",
            },
        )

    def test_alertmanager_mounts_runtime_secret_for_bearer_credential_file(self):
        values = yaml.safe_load((MANIFEST_ROOT / "alertmanager-values.yaml").read_text(encoding="utf-8"))

        self.assertIn("sre-telegram-relay-runtime", values["alertmanager"]["alertmanagerSpec"]["secrets"])

    def test_alertmanager_contract_contains_no_secret_values(self):
        contract_text = (MANIFEST_ROOT / "alertmanager-config.contract.yaml").read_text(encoding="utf-8")

        self.assertNotIn("telegram_bot_token", contract_text)
        self.assertNotIn("allowed_chat_id", contract_text)
        self.assertNotRegex(contract_text, r"credentials:\s*[^$\n]+")

    def test_alertmanager_values_reference_existing_secret_not_inline_token(self):
        values_path = MANIFEST_ROOT / "alertmanager-values.yaml"
        self.assertTrue(values_path.is_file(), f"required manifest is missing: {values_path.relative_to(ROOT)}")
        values_text = values_path.read_text(encoding="utf-8")
        values = yaml.safe_load(values_text)

        self.assertTrue(values["alertmanager"]["enabled"])
        self.assertEqual(
            values["alertmanager"]["alertmanagerSpec"]["configSecret"],
            "sre-telegram-alertmanager-config",
        )
        self.assertNotIn("config", values["alertmanager"])
        self.assertNotIn("alertmanagerConfig", values)
        self.assertNotIn("token", values_text.lower())
        self.assertNotIn("Secret", {document["kind"] for document in load_yaml_documents("base.yaml")})
        # The non-secret contract owns route and receiver semantics; the external Secret owns only values.


if __name__ == "__main__":
    unittest.main()
