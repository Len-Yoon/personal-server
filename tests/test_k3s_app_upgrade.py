"""Contracts for the image-only K3s application upgrade operator."""

import copy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "infra" / "k8s" / "tools" / "k3s-app-upgrade.sh"
OLD = "docker.io/library/personal-server-crawler-worker@sha256:" + "a" * 64
TARGET = "docker.io/library/personal-server-crawler-worker@sha256:" + "b" * 64
PORTAL_OLD = "docker.io/library/personal-server-portal-web@sha256:" + "c" * 64
PORTAL_TARGET = "docker.io/library/personal-server-portal-web@sha256:" + "d" * 64
BOOK_OLD = "docker.io/library/personal-server-book-memo@sha256:" + "e" * 64
BOOK_TARGET = "docker.io/library/personal-server-book-memo@sha256:" + "f" * 64
NEW_APP_PORTS = {"youtube-memo": 8002, "trade-results": 8004}
NEW_APP_PUBLIC = {"youtube-memo": "https://memo.len.pe.kr/health", "trade-results": "https://trades.len.pe.kr/health"}


class K3sAppUpgradeTests(unittest.TestCase):
    """Run the operator against isolated command doubles and persisted fake state."""

    def run_operator(self, *arguments, app="crawler-worker", image=TARGET,
                     expected=OLD, scenario="ok"):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        base = Path(temporary_directory.name)
        command_directory = base / "bin"
        command_directory.mkdir()
        call_log = base / "calls.jsonl"
        deployment_path = base / "deployment.json"
        fixture_path = base / "fixture.json"

        current = {"portal-web": PORTAL_OLD, "book-memo": BOOK_OLD}.get(app, OLD)
        target = {"portal-web": PORTAL_TARGET, "book-memo": BOOK_TARGET}.get(app, image) if image == TARGET else image
        if app in NEW_APP_PORTS:
            prefix = f"docker.io/library/personal-server-{app}@sha256:"
            current = prefix + "1" * 64
            if image == TARGET:
                target = prefix + "2" * 64
        if expected == OLD:
            expected = current
        if scenario == "mutable_current":
            current = f"personal-server-{app}:old"
        deployment = self.deployment_for(app, current)
        if scenario == "book_wrong_mount":
            deployment["spec"]["template"]["spec"]["containers"][0]["volumeMounts"][0]["mountPath"] = "/tmp/book-memo"
        if scenario == "rolling_writer":
            deployment["spec"]["strategy"] = {"type": "RollingUpdate"}
        if scenario == "wrong_trade_probe":
            deployment["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]["path"] = "/health"
        deployment_path.write_text(json.dumps(deployment), encoding="utf-8")
        fixture_path.write_text(json.dumps({
            "app": app,
            "scenario": scenario,
            "target": target,
            "old": current,
            "external_calls": 0,
            "patch_count": 0,
        }), encoding="utf-8")
        self.write_command_doubles(command_directory)

        result = subprocess.run(
            ["bash", str(SCRIPT), *arguments, "--app", app, "--image", target,
             *(["--expected-current-image", expected] if "--go" in arguments else [])],
            capture_output=True,
            text=True,
            check=False,
            env={
                **os.environ,
                "CALL_LOG": str(call_log),
                "UPGRADE_DEPLOYMENT": str(deployment_path),
                "UPGRADE_FIXTURE": str(fixture_path),
                "PATH": f"{command_directory}:{os.environ['PATH']}",
            },
        )
        calls = [json.loads(line) for line in call_log.read_text(encoding="utf-8").splitlines()] if call_log.exists() else []
        final_deployment = json.loads(deployment_path.read_text(encoding="utf-8"))
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
        return result, calls, deployment, final_deployment, fixture

    @staticmethod
    def deployment_for(app, image):
        port = {"portal-web": 8000, "book-memo": 8003, **NEW_APP_PORTS}.get(app, 8001)
        pvc = "portal-web-state-dynamic" if app == "portal-web" else f"{app}-data"
        mount_path = f"/data/{app}" if app == "book-memo" or app in NEW_APP_PORTS else "/data"
        return {
            "metadata": {"name": app, "namespace": "personal-server", "uid": "fixture-deployment"},
            "spec": {
                "replicas": 1,
                "strategy": {"type": "Recreate"},
                "template": {"spec": {
                    "containers": [{
                        "name": app,
                        "image": image,
                        "imagePullPolicy": "Never",
                        "readinessProbe": {"httpGet": {"path": "/ready", "port": "http"}},
                        "ports": [{"name": "http", "containerPort": port}],
                        "envFrom": [{"secretRef": {"name": app + "-runtime"}}],
                        "volumeMounts": [{"name": "data", "mountPath": mount_path}],
                    }],
                    "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": pvc}}],
                }},
            },
            "status": {"readyReplicas": 1, "availableReplicas": 1},
        }

    @staticmethod
    def write_command_doubles(directory):
        scripts = {
            "sudo": r'''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
with pathlib.Path(os.environ['CALL_LOG']).open('a') as output: output.write(json.dumps(['sudo', *sys.argv[1:]]) + '\n')
args = sys.argv[1:]
if args and args[0] == '-n': args = args[1:]
sys.exit(subprocess.run(args).returncode)
''',
            "k3s": r'''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
with pathlib.Path(os.environ['CALL_LOG']).open('a') as output: output.write(json.dumps(['k3s', *sys.argv[1:]]) + '\n')
sys.exit(subprocess.run(sys.argv[1:]).returncode)
''',
            "ctr": r'''#!/usr/bin/env python3
import json, os, pathlib, sys
with pathlib.Path(os.environ['CALL_LOG']).open('a') as output: output.write(json.dumps(['ctr', *sys.argv[1:]]) + '\n')
fixture = json.loads(pathlib.Path(os.environ['UPGRADE_FIXTURE']).read_text())
if sys.argv[1:] != ['images', 'list']: sys.exit(64)
if fixture['scenario'] == 'missing_ctr': sys.exit(0)
platform = 'linux/arm64' if fixture['scenario'] == 'wrong_platform' else 'linux/amd64'
digest = fixture.get('ctr_digest', 'sha256:' + fixture['target'].split(':')[-1])
if fixture['scenario'] == 'ctr_digest_mismatch':
    digest = 'sha256:' + 'f' * 64
print(f"{fixture['target']} application/vnd.oci.image.manifest.v1+json {digest} 10MiB {platform} -")
if fixture['app'] in ('youtube-memo', 'trade-results') and fixture['scenario'] != 'missing_rollback':
    print(f"{fixture['old']} application/vnd.oci.image.manifest.v1+json {fixture['old'].split('@')[-1]} 10MiB linux/amd64 -")
''',
            "kubectl": r'''#!/usr/bin/env python3
import json, os, pathlib, sys
base = pathlib.Path(os.environ['UPGRADE_DEPLOYMENT'])
fixture_path = pathlib.Path(os.environ['UPGRADE_FIXTURE'])
fixture = json.loads(fixture_path.read_text())
args = sys.argv[1:]
with pathlib.Path(os.environ['CALL_LOG']).open('a') as output: output.write(json.dumps(['kubectl', *args]) + '\n')
if args[:2] == ['-n', 'personal-server']: args = args[2:]
if args and args[0].startswith('--request-timeout='): args = args[1:]
deployment = json.loads(base.read_text())
app = fixture['app']
port = {'portal-web': 8000, 'youtube-memo': 8002, 'book-memo': 8003, 'trade-results': 8004}.get(app, 8001)
if args[:2] == ['get', 'deployment']:
    print(json.dumps(deployment)); sys.exit(0)
if args[:2] == ['get', 'service']:
    service_type = {'nodeport_service': 'NodePort', 'loadbalancer_service': 'LoadBalancer'}.get(fixture['scenario'], 'ClusterIP')
    print(json.dumps({'metadata': {'name': app}, 'spec': {'type': service_type, 'clusterIP': '10.43.0.17', 'ports': [{'name': 'http', 'port': port, 'targetPort': 'http'}]}})); sys.exit(0)
if args[:2] == ['get', 'endpoints']:
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    suffix = 'target' if image == fixture['target'] else 'old'
    if fixture['scenario'] == 'target_stale_endpoint' and image == fixture['target']: suffix = 'old'
    print(json.dumps({'subsets': [{'addresses': [{'ip': '10.42.0.21', 'targetRef': {'kind': 'Pod', 'name': app + '-' + suffix}}], 'ports': [{'port': port}]}]})); sys.exit(0)
if args[:2] == ['get', 'pvc']:
    assert args[2] == app + '-data'
    phase = 'Pending' if fixture['scenario'] == 'pending_pvc' else 'Bound'
    print(json.dumps({'spec': {'accessModes': ['ReadWriteOnce'], 'volumeName': 'fixture-volume'}, 'status': {'phase': phase}})); sys.exit(0)
if args[:2] == ['get', 'pods']:
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    suffix = 'target' if image == fixture['target'] else 'old'
    pod_image = image
    if fixture['scenario'] == 'target_stale_pod' and image == fixture['target']:
        suffix, pod_image = 'old', fixture['old']
    status = {'name': app, 'ready': True, 'image': pod_image}
    if fixture['scenario'] == 'status_image_id_only':
        status['image'] = app + ':runtime-tag'
        status['imageID'] = image
    pod = {'metadata': {'name': app + '-' + suffix}, 'spec': deployment['spec']['template']['spec'], 'status': {'phase': 'Running', 'containerStatuses': [status]}}
    if fixture['scenario'] == 'terminating_writer':
        pod['metadata']['deletionTimestamp'] = '2026-12-08T01:00:00Z'
    pods = [pod]
    if '-l' not in args and fixture['scenario'] in ('extra_writer', 'readonly_consumer'):
        pods.append({'metadata': {'name': 'other-consumer'}, 'spec': {
            'volumes': [{'name': 'other', 'persistentVolumeClaim': {'claimName': app + '-data'}}],
            'containers': [{'volumeMounts': [{'name': 'other', 'readOnly': fixture['scenario'] == 'readonly_consumer'}]}],
        }, 'status': {'phase': 'Running'}})
    print(json.dumps({'items': pods})); sys.exit(0)
if args[:2] == ['rollout', 'status']:
    if args.count('--timeout=120s') != 1: sys.exit(67)
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    if fixture['scenario'] == 'target_rollout_fail' and image == fixture['target']: sys.exit(1)
    if fixture['scenario'] == 'rollback_rollout_fail' and image == fixture['old']: sys.exit(1)
    sys.exit(0)
if args[:2] == ['patch', 'deployment']:
    if '--type=json' not in args: sys.exit(64)
    fixture['patch_count'] += 1
    fixture_path.write_text(json.dumps(fixture))
    image_path = '/spec/template/spec/containers/0/image'
    if app in ('youtube-memo', 'trade-results'):
        if args[-2:] != ['--patch-file', '/dev/stdin']: sys.exit(64)
        payload = json.load(sys.stdin)
        with pathlib.Path(os.environ['CALL_LOG']).open('a') as output:
            output.write(json.dumps(['patch-payload', payload]) + '\n')
        if len(payload) != 3 or [op['path'] for op in payload[:2]] != ['/metadata/uid', '/spec']: sys.exit(65)
        if payload[0] != {'op': 'test', 'path': '/metadata/uid', 'value': deployment['metadata']['uid']}: sys.exit(66)
        if payload[1] != {'op': 'test', 'path': '/spec', 'value': deployment['spec']}: sys.exit(66)
    else:
        if '--patch' not in args: sys.exit(64)
        payload = json.loads(args[args.index('--patch') + 1])
        current = deployment['spec']['template']['spec']['containers'][0]['image']
        if len(payload) != 2 or payload[0] != {'op': 'test', 'path': image_path, 'value': current}: sys.exit(65)
    if payload[-1].get('op') != 'replace' or payload[-1].get('path') != image_path: sys.exit(65)
    deployment['spec']['template']['spec']['containers'][0]['image'] = payload[-1]['value']
    base.write_text(json.dumps(deployment))
    sys.exit(0)
if args[:1] == ['exec'] and len(args) > 1 and args[1].startswith('pod/' + app + '-'):
    sys.exit(0)
sys.exit(64)
''',
            "curl": r'''#!/usr/bin/env python3
import json, os, pathlib, sys
fixture_path = pathlib.Path(os.environ['UPGRADE_FIXTURE'])
fixture = json.loads(fixture_path.read_text())
with pathlib.Path(os.environ['CALL_LOG']).open('a') as output: output.write(json.dumps(['curl', *sys.argv[1:]]) + '\n')
url = sys.argv[-1]
if url in ('https://len.pe.kr/health', 'https://books.len.pe.kr/health', 'https://memo.len.pe.kr/health', 'https://trades.len.pe.kr/health'):
    fixture['external_calls'] += 1
    fixture_path.write_text(json.dumps(fixture))
    deployment = json.loads(pathlib.Path(os.environ['UPGRADE_DEPLOYMENT']).read_text())
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    if fixture['scenario'] == 'portal_non_200' and image == fixture['target'] and fixture['external_calls'] == 2:
        print('503'); sys.exit(0)
    if fixture['scenario'] == 'book_non_200' and image == fixture['target'] and fixture['external_calls'] == 2:
        print('503'); sys.exit(0)
    if fixture['scenario'] == 'target_health_fail' and image == fixture['target']:
        sys.exit(22)
    print('200'); sys.exit(0)
if url == 'http://10.42.0.21:8004/ready':
    assert sys.argv[sys.argv.index('--write-out') + 1] == r'\n%{http_code}'
    assert sys.argv[sys.argv.index('--noproxy') + 1] == '*' and '--show-error' not in sys.argv
    path = pathlib.Path(os.environ['UPGRADE_DEPLOYMENT'])
    deployment = json.loads(path.read_text())
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    scenario = fixture['scenario']
    if scenario == 'old_unready' or (fixture['patch_count'] and scenario == 'rollback_unready'):
        sys.stdout.write('{"service":"trade-results","status":"not_ready"}\n503'); sys.exit(0)
    if scenario == 'redirected_ready':
        sys.stdout.write('{"service":"trade-results","status":"ready"}\n302'); sys.exit(0)
    if scenario == 'concurrent_spec_before_patch' and fixture['patch_count'] == 0:
        deployment['spec']['replicas'] = 2
        path.write_text(json.dumps(deployment))
    if image == fixture['target'] and scenario in ('target_unready', 'concurrent_spec_during_rollout'):
        if scenario == 'concurrent_spec_during_rollout':
            deployment['spec']['replicas'] = 2
            path.write_text(json.dumps(deployment))
        sys.stdout.write('{"service":"trade-results","status":"not_ready"}\n503'); sys.exit(0)
    sys.stdout.write('{"service":"trade-results","status":"ready"}\n200'); sys.exit(0)
if fixture['scenario'] in ('target_health_fail', 'rollback_rollout_fail'):
    deployment = json.loads(pathlib.Path(os.environ['UPGRADE_DEPLOYMENT']).read_text())
    if deployment['spec']['template']['spec']['containers'][0]['image'] == fixture['target']: sys.exit(22)
if fixture['scenario'] == 'target_curl_blackhole':
    deployment = json.loads(pathlib.Path(os.environ['UPGRADE_DEPLOYMENT']).read_text())
    if deployment['spec']['template']['spec']['containers'][0]['image'] == fixture['target']:
        if '--connect-timeout' not in sys.argv or '--max-time' not in sys.argv: sys.exit(64)
        sys.exit(28)
if fixture['scenario'] == 'check_health_fail': sys.exit(22)
sys.exit(0)
''',
            "sleep": r'''#!/usr/bin/env python3
import json, os, pathlib, sys
with pathlib.Path(os.environ['CALL_LOG']).open('a') as output: output.write(json.dumps(['sleep', *sys.argv[1:]]) + '\n')
''',
        }
        for name, content in scripts.items():
            path = directory / name
            path.write_text(content, encoding="utf-8")
            path.chmod(0o755)

    @staticmethod
    def kubectl_calls(calls, verb=None):
        selected = [entry[1:] for entry in calls if entry[0] == "kubectl"]
        return [entry for entry in selected if verb is None or verb in entry]

    def test_check_is_read_only_after_full_preflight(self):
        """Removing the check-mode guard must produce a patch or rollout and fail this test."""
        result, calls, before, after, _ = self.run_operator("--check")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("k3s_app_upgrade=PASS", result.stdout)
        self.assertEqual(after, before)
        self.assertFalse(any("patch" in call or "rollout" in call for call in self.kubectl_calls(calls)))
        self.assertTrue(any(entry[0] == "ctr" for entry in calls))

    def test_check_accepts_a_nodeport_service_with_a_ready_http_endpoint(self):
        """Restricting a healthy application Service to ClusterIP rejects the live Portal topology."""
        result, calls, before, after, _ = self.run_operator("--check", app="portal-web", scenario="nodeport_service")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("k3s_app_upgrade=PASS", result.stdout)
        self.assertEqual(after, before)
        self.assertFalse(any("patch" in call or "rollout" in call for call in self.kubectl_calls(calls)))

    def test_book_check_and_go_use_immutable_image_without_touching_pvc(self):
        """Book upgrades must preserve its PVC and roll back on failed health."""
        checked, check_calls, before, after_check, _ = self.run_operator("--check", app="book-memo")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertEqual(after_check, before)
        self.assertFalse(any("patch" in call for call in self.kubectl_calls(check_calls)))

        failed, calls, before, after, _ = self.run_operator(
            "--go", app="book-memo", scenario="target_health_fail"
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("rollback=PASS", failed.stderr)
        self.assertEqual(after, before)
        patches = [call for call in self.kubectl_calls(calls) if "patch" in call]
        self.assertEqual(len(patches), 2)
        self.assertTrue(all("/spec/template/spec/containers/0/image" in str(call) for call in patches))

    def test_book_public_health_non_200_rolls_back(self):
        """A healthy Pod cannot hide a broken public Book route."""
        result, calls, before, after, fixture = self.run_operator(
            "--go", app="book-memo", scenario="book_non_200"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rollback=PASS", result.stderr)
        self.assertEqual(after, before)
        self.assertGreaterEqual(fixture["external_calls"], 2)
        self.assertEqual(len([c for c in self.kubectl_calls(calls) if "patch" in c]), 2)

    def test_book_rejects_pvc_mount_drift_before_patch(self):
        """An existing PVC volume is insufficient when the writer mount moved."""
        result, calls, before, after, _ = self.run_operator(
            "--go", app="book-memo", scenario="book_wrong_mount"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(after, before)
        self.assertFalse(any("patch" in call for call in self.kubectl_calls(calls)))

    def test_check_rejects_a_loadbalancer_service(self):
        """Allowing every Service type would weaken the explicit internal routing contract."""
        result, calls, before, after, _ = self.run_operator("--check", scenario="loadbalancer_service")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(after, before)
        self.assertFalse(any("patch" in call or "rollout" in call for call in self.kubectl_calls(calls)))

    def test_check_health_failure_is_read_only(self):
        """Skipping check-mode health would report a failing active Crawler as safe."""
        result, calls, before, after, _ = self.run_operator("--check", scenario="check_health_fail")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(after, before)
        self.assertTrue(any(call[0] == "curl" for call in calls))
        self.assertFalse(any("patch" in call or "rollout" in call for call in self.kubectl_calls(calls)))

    def test_rejects_mutable_and_foreign_images_without_cluster_access(self):
        """Removing canonical digest validation would allow an unsafe target before preflight."""
        for image in ("personal-server-crawler-worker:latest", "docker.io/library/personal-server-portal-web@sha256:" + "b" * 64):
            with self.subTest(image=image):
                result, calls, _, _, _ = self.run_operator("--check", image=image)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("k3s_app_upgrade=FAIL", result.stderr)
                self.assertEqual(calls, [])

    def test_rejects_option_without_a_value_instead_of_looping(self):
        result = subprocess.run(["bash", str(SCRIPT), "--go", "--image"], capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--image requires a value", result.stderr)

    def test_expected_current_image_mismatch_stops_before_patch(self):
        """Dropping compare-and-stop could overwrite a concurrent Deployment image change."""
        wrong = "docker.io/library/personal-server-crawler-worker@sha256:" + "e" * 64
        result, calls, before, after, _ = self.run_operator("--go", expected=wrong)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("expected current image mismatch", result.stderr)
        self.assertEqual(after, before)
        self.assertFalse(any("patch" in call for call in self.kubectl_calls(calls)))

    def test_rejects_ctr_manifest_digest_mismatch_before_kubernetes_access(self):
        """Ignoring ctr's manifest digest could patch a target different from --image."""
        result, calls, before, after, _ = self.run_operator("--go", scenario="ctr_digest_mismatch")

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(after, before)
        self.assertTrue(any(call[0] == "ctr" for call in calls))
        self.assertFalse(any(call[0] == "kubectl" for call in calls))

    def test_curl_blackhole_rolls_back_once_with_bounded_requests(self):
        """Removing request limits could leave a target rollout blocked forever without rollback."""
        result, calls, before, after, _ = self.run_operator("--go", scenario="target_curl_blackhole")
        patches = [call for call in self.kubectl_calls(calls) if "patch" in call]
        curl_calls = [call for call in calls if call[0] == "curl"]
        kubectl_calls = self.kubectl_calls(calls)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rollback=PASS", result.stderr)
        self.assertEqual(after, before)
        self.assertEqual(len(patches), 2)
        self.assertTrue(curl_calls)
        self.assertTrue(all("--connect-timeout" in call and "--max-time" in call for call in curl_calls))
        self.assertTrue(kubectl_calls)
        self.assertTrue(all(any(arg.startswith("--request-timeout=") for arg in call) for call in kubectl_calls))

    def test_rollout_status_requires_one_bounded_timeout(self):
        """Removing or duplicating rollout's timeout could keep a target image active indefinitely."""
        result, calls, _, _, _ = self.run_operator("--go")
        rollouts = [call for call in self.kubectl_calls(calls) if "rollout" in call and "status" in call]

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(rollouts), 1)
        self.assertEqual(rollouts[0].count("--timeout=120s"), 1)

    def test_target_failure_rolls_back_only_once_with_test_replace_image_patch(self):
        """Removing rollback or retrying it would leave a failed target or add a third patch."""
        result, calls, before, after, _ = self.run_operator("--go", scenario="target_health_fail")
        patches = [call for call in self.kubectl_calls(calls) if "patch" in call]

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rollback=PASS", result.stderr)
        self.assertEqual(after, before)
        self.assertEqual(len(patches), 2)
        payloads = [json.loads(call[call.index("--patch") + 1]) for call in patches]
        self.assertEqual(payloads[0][0]["value"], OLD)
        self.assertEqual(payloads[0][1]["value"], TARGET)
        self.assertEqual(payloads[1][0]["value"], TARGET)
        self.assertEqual(payloads[1][1]["value"], OLD)
        for payload in payloads:
            self.assertEqual([item["op"] for item in payload], ["test", "replace"])
            self.assertEqual({item["path"] for item in payload}, {"/spec/template/spec/containers/0/image"})

    def test_target_health_rejects_stale_ready_pod_or_endpoint(self):
        """Trusting an old ready Pod or Endpoint can falsely pass an image rollout."""
        for scenario in ("target_stale_pod", "target_stale_endpoint"):
            with self.subTest(scenario=scenario):
                result, calls, before, after, _ = self.run_operator("--go", scenario=scenario)
                patches = [call for call in self.kubectl_calls(calls) if "patch" in call]

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("rollback=PASS", result.stderr)
                self.assertEqual(after, before)
                self.assertEqual(len(patches), 2)

    def test_rollback_failure_does_not_retry(self):
        """A rollback retry after a failed rollback rollout could amplify an outage."""
        result, calls, _, _, _ = self.run_operator("--go", scenario="rollback_rollout_fail")
        patches = [call for call in self.kubectl_calls(calls) if "patch" in call]

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rollback=FAIL", result.stderr)
        self.assertEqual(len(patches), 2)

    def test_portal_requires_three_successful_external_health_probes(self):
        """Accepting fewer probes would miss an intermittent Portal external health failure."""
        result, calls, _, _, fixture = self.run_operator("--go", app="portal-web", scenario="ok")
        external = [call for call in calls if call[0] == "curl" and call[-1] == "https://len.pe.kr/health"]

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(fixture["external_calls"], 3)
        self.assertEqual(len(external), 3)
        self.assertEqual([call for call in calls if call[0] == "sleep"], [["sleep", "10"], ["sleep", "10"]])

    def test_portal_check_uses_the_ready_endpoint_without_requiring_a_pod_curl_binary(self):
        """Requiring curl inside the Portal image rejects a healthy runtime that exposes its ready Endpoint."""
        result, calls, before, after, _ = self.run_operator("--check", app="portal-web")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(after, before)
        self.assertFalse(any("exec" in call for call in self.kubectl_calls(calls)))
        endpoint_calls = [call for call in calls if call[0] == "curl" and call[-1] == "http://10.42.0.21:8000/health"]
        self.assertEqual(len(endpoint_calls), 1)

    def test_check_accepts_the_expected_digest_from_container_image_id(self):
        """Kubernetes may expose a runtime tag in image while imageID carries the immutable digest."""
        result, calls, before, after, _ = self.run_operator("--check", scenario="status_image_id_only")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(after, before)
        self.assertFalse(any("patch" in call or "rollout" in call for call in self.kubectl_calls(calls)))

    def test_portal_non_200_probe_is_not_a_successful_upgrade(self):
        """Ignoring a non-200 Portal probe would accept an externally unhealthy target."""
        result, calls, _, _, _ = self.run_operator("--go", app="portal-web", scenario="portal_non_200")
        patches = [call for call in self.kubectl_calls(calls) if "patch" in call]

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("rollback=PASS", result.stderr)
        self.assertEqual(len(patches), 2)

    def test_crawler_patch_preserves_non_image_deployment_spec(self):
        """Replacing a Deployment rather than its image field would alter PVC or Secret references."""
        result, calls, before, after, _ = self.run_operator("--go")

        self.assertEqual(result.returncode, 0, result.stderr)
        expected = copy.deepcopy(before)
        expected["spec"]["template"]["spec"]["containers"][0]["image"] = TARGET
        self.assertEqual(after, expected)
        patch = next(call for call in self.kubectl_calls(calls) if "patch" in call)
        self.assertIn("--type=json", patch)

    def test_youtube_and_trade_use_read_only_checks_and_change_only_the_image(self):
        for app, public in NEW_APP_PUBLIC.items():
            with self.subTest(app=app):
                checked, check_calls, before, after_check, _ = self.run_operator("--check", app=app)
                self.assertEqual(checked.returncode, 0, checked.stderr)
                self.assertEqual(after_check, before)
                self.assertFalse(self.kubectl_calls(check_calls, "patch"))

                result, calls, before, after, fixture = self.run_operator("--go", app=app, scenario="readonly_consumer")
                self.assertEqual(result.returncode, 0, result.stderr)
                expected = copy.deepcopy(before)
                expected["spec"]["template"]["spec"]["containers"][0]["image"] = fixture["target"]
                self.assertEqual(after, expected)
                self.assertEqual([call[-1] for call in calls if call[0] == "curl" and call[-1].startswith("https:")], [public] * 3)
                patch = next(call[1] for call in calls if call[0] == "patch-payload")
                self.assertEqual(patch[-1], {"op": "replace", "path": "/spec/template/spec/containers/0/image", "value": fixture["target"]})
                if app == "trade-results":
                    self.assertEqual(sum(call[0] == "curl" and call[-1] == "http://10.42.0.21:8004/ready" for call in calls), 2)

    def test_new_apps_reject_invalid_writer_layout_and_rollback_assets(self):
        for app in NEW_APP_PORTS:
            for scenario in ("rolling_writer", "pending_pvc", "extra_writer", "terminating_writer", "missing_rollback", "mutable_current"):
                with self.subTest(app=app, scenario=scenario):
                    result, calls, before, after, _ = self.run_operator("--go", app=app, scenario=scenario)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(after, before)
                    self.assertFalse(self.kubectl_calls(calls, "patch"))

    def test_trade_rejects_legacy_and_unhealthy_current_readiness_before_patch(self):
        for scenario in ("wrong_trade_probe", "old_unready", "redirected_ready"):
            with self.subTest(scenario=scenario):
                result, calls, before, after, _ = self.run_operator("--go", app="trade-results", scenario=scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(before, after)
                self.assertFalse(self.kubectl_calls(calls, "patch"))

    def test_trade_readiness_failure_rolls_back_once_and_rechecks_the_ledger(self):
        for scenario, verdict in (("target_unready", "PASS"), ("rollback_unready", "FAIL")):
            with self.subTest(scenario=scenario):
                result, calls, before, after, _ = self.run_operator("--go", app="trade-results", scenario=scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"rollback={verdict}", result.stderr)
                self.assertEqual(after, before)
                self.assertEqual(len(self.kubectl_calls(calls, "patch")), 2)
                self.assertEqual(sum(call[0] == "curl" and call[-1] == "http://10.42.0.21:8004/ready" for call in calls), 3)

    def test_trade_aborts_patch_or_rollback_if_the_deployment_spec_drifted(self):
        for scenario, attempts, image_key in (
            ("concurrent_spec_before_patch", 1, "old"),
            ("concurrent_spec_during_rollout", 2, "target"),
        ):
            with self.subTest(scenario=scenario):
                result, calls, _, after, fixture = self.run_operator("--go", app="trade-results", scenario=scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("rollback=FAIL" if attempts == 2 else "rollback was not attempted", result.stderr)
                self.assertEqual(len(self.kubectl_calls(calls, "patch")), attempts)
                self.assertEqual(after["spec"]["replicas"], 2)
                self.assertEqual(after["spec"]["template"]["spec"]["containers"][0]["image"], fixture[image_key])


if __name__ == "__main__":
    unittest.main()
