#!/usr/bin/env python3
"""Explicitly approved, image-only Book deployment pilot. No automatic workflow.

Default --plan mode is read-only. A reviewed plan and a fresh Portal release
gate are necessary but do not substitute for separate operating approval.
"""
import argparse
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

APP = 'book-memo'
NS = 'personal-server'
CLAIM = 'book-memo-data'
CONTINUE_TOKEN_ENV = {'name': 'PORTAL_CONTINUE_TOKEN', 'valueFrom': {
    'secretKeyRef': {'name': 'portal-continue-auth', 'key': 'PORTAL_CONTINUE_TOKEN'}}}
LABEL = {'app.kubernetes.io/name': APP}
IMAGE = re.compile(r'docker\.io/library/personal-server-book-memo@sha256:[0-9a-f]{64}\Z')
UID = re.compile(r'[A-Za-z0-9-]{1,128}\Z')
SHA = re.compile(r'[0-9a-f]{64}\Z')
COMMIT = re.compile(r'[0-9a-f]{40}\Z')
CONTEXT = re.compile(r'[A-Za-z0-9_.:-]{1,128}\Z')
NAME = re.compile(r'[a-z0-9][a-z0-9.-]{0,252}\Z')
ROOT = Path(__file__).resolve().parents[3]
KST = timezone(timedelta(hours=9))
IMAGE_PATH = '/spec/template/spec/containers/0/image'
PROTECTED = ('cluster_uid', 'namespace_uid', 'node_uid', 'deployment_uid', 'pvc_uid',
             'pv_uid', 'service_uid', 'pvc_spec_sha256', 'pv_spec_sha256', 'service_spec_sha256')


class Blocked(Exception):
    """Only fixed reason codes are safe to return."""


def require(condition, reason):
    if not condition:
        raise Blocked(reason)


def hash_object(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False).encode()).hexdigest()


def metadata(obj, kind, name, namespace=None):
    meta = obj.get('metadata', {})
    require(obj.get('kind') == kind and meta.get('name') == name
            and (namespace is None or meta.get('namespace') == namespace)
            and isinstance(meta.get('uid'), str) and UID.fullmatch(meta['uid'])
            and not meta.get('deletionTimestamp'), 'resource_identity')
    return meta


def current_image(spec):
    return spec['template']['spec']['containers'][0]['image']


def changed_spec(spec, image):
    value = deepcopy(spec)
    value['template']['spec']['containers'][0]['image'] = image
    return value


def deployment_contract(dep):
    meta = metadata(dep, 'Deployment', APP, NS)
    require(type(meta.get('generation')) is int and meta['generation'] > 0
            and isinstance(meta.get('resourceVersion'), str) and bool(meta['resourceVersion']),
            'deployment_version')
    spec = dep['spec']
    require(type(spec.get('replicas')) is int and spec['replicas'] == 1
            and spec.get('strategy') == {'type': 'Recreate'} and not spec.get('paused')
            and spec.get('selector') == {'matchLabels': LABEL}
            and spec['template']['metadata'].get('labels') == LABEL, 'single_writer_contract')
    pod = spec['template']['spec']
    require(pod.get('automountServiceAccountToken') is False and not pod.get('initContainers')
            and not pod.get('ephemeralContainers') and not pod.get('hostNetwork')
            and not pod.get('hostPID') and not pod.get('hostIPC')
            and pod.get('securityContext', {}).get('runAsNonRoot') is True
            and all(pod.get('securityContext', {}).get(k) == 10001 for k in ('runAsUser', 'runAsGroup', 'fsGroup'))
            and pod.get('securityContext', {}).get('seccompProfile') == {'type': 'RuntimeDefault'}
            and len(pod.get('containers', [])) == 1, 'pod_contract')
    c = pod['containers'][0]
    require(c.get('name') == APP and IMAGE.fullmatch(c.get('image', ''))
            and c.get('imagePullPolicy') == 'Never'
            and c.get('envFrom') == [{'secretRef': {'name': 'book-memo-runtime'}}]
            and c.get('env', []) in ([], [CONTINUE_TOKEN_ENV]) and not c.get('lifecycle')
            and c.get('securityContext') == {'allowPrivilegeEscalation': False,
                'readOnlyRootFilesystem': True, 'capabilities': {'drop': ['ALL']}}
            and c.get('readinessProbe', {}).get('httpGet') in (
                {'path': '/ready', 'port': 'http'}, {'path': '/ready', 'port': 'http', 'scheme': 'HTTP'})
            and c.get('livenessProbe', {}).get('httpGet') in (
                {'path': '/health', 'port': 'http'}, {'path': '/health', 'port': 'http', 'scheme': 'HTTP'})
            and c.get('volumeMounts') == [{'name': CLAIM, 'mountPath': '/data/book-memo'},
                                          {'name': 'tmp', 'mountPath': '/tmp'}]
            and pod.get('volumes') == [{'name': CLAIM, 'persistentVolumeClaim': {'claimName': CLAIM}},
                                       {'name': 'tmp', 'emptyDir': {'medium': 'Memory', 'sizeLimit': '64Mi'}}],
            'container_contract')
    return meta, spec


def active_pods(pods, replica_sets, dep_uid, allowed_images, node_name):
    active = []
    for pod in pods:
        if pod.get('status', {}).get('phase') in ('Succeeded', 'Failed'):
            continue
        meta = pod.get('metadata', {})
        claims = [v.get('persistentVolumeClaim', {}).get('claimName') for v in pod.get('spec', {}).get('volumes', [])]
        selected = all(meta.get('labels', {}).get(k) == v for k, v in LABEL.items())
        if CLAIM not in claims and not selected:
            continue
        require(meta.get('namespace') == NS and NAME.fullmatch(meta.get('name', ''))
                and isinstance(meta.get('uid'), str) and UID.fullmatch(meta['uid'])
                and selected and claims.count(CLAIM) == 1, 'unowned_claim_consumer')
        refs = [r for r in meta.get('ownerReferences', []) if r.get('controller') is True]
        require(len(refs) == 1 and refs[0].get('kind') == 'ReplicaSet', 'pod_owner')
        owners = [r for r in replica_sets if r.get('metadata', {}).get('uid') == refs[0].get('uid')]
        require(len(owners) == 1 and owners[0]['metadata'].get('name') == refs[0].get('name')
                and owners[0]['metadata'].get('namespace') == NS, 'replicaset_owner')
        parent = [r for r in owners[0]['metadata'].get('ownerReferences', []) if r.get('controller') is True]
        require(len(parent) == 1 and (parent[0].get('kind'), parent[0].get('name'), parent[0].get('uid'))
                == ('Deployment', APP, dep_uid), 'deployment_owner')
        containers = pod.get('spec', {}).get('containers', [])
        rs_containers = owners[0].get('spec', {}).get('template', {}).get('spec', {}).get('containers', [])
        require(len(containers) == 1 and containers[0].get('name') == APP
                and containers[0].get('image') in allowed_images
                and len(rs_containers) == 1 and rs_containers[0].get('name') == APP
                and rs_containers[0].get('image') == containers[0].get('image')
                and pod['spec'].get('nodeName') in (None, node_name), 'writer_image_or_node')
        active.append(pod)
    require(len(active) <= 1, 'multiple_claim_consumers')
    return active


def stable_writer(dep, pods, image, node_name):
    status = dep.get('status', {})
    if status.get('observedGeneration') != dep['metadata']['generation'] or any(
            type(status.get(k)) is not int or status[k] != 1 for k in
            ('replicas', 'updatedReplicas', 'readyReplicas', 'availableReplicas')) or len(pods) != 1:
        return None
    pod = pods[0]
    pstatus = pod.get('status', {})
    containers = pstatus.get('containerStatuses', [])
    if (pod['metadata'].get('deletionTimestamp') or pod['spec'].get('nodeName') != node_name
            or pstatus.get('phase') != 'Running' or pod['spec']['containers'][0].get('image') != image
            or not any(c.get('type') == 'Ready' and c.get('status') == 'True' for c in pstatus.get('conditions', []))
            or len(containers) != 1 or containers[0].get('name') != APP
            or containers[0].get('ready') is not True or containers[0].get('imageID') != image
            or type(containers[0].get('restartCount')) is not int or containers[0]['restartCount'] != 0
            or containers[0].get('lastState', {}).get('terminated')
            or not containers[0].get('state', {}).get('running')):
        return None
    return pod['metadata']['name'], pod['metadata']['uid']


def rollback_fence(dep, replica_sets, active, new, generation):
    require(all(p['spec']['containers'][0]['image'] == new for p in active), 'old_writer_not_gone')
    require(dep.get('status', {}).get('observedGeneration') == generation,
            'target_generation_not_observed')
    uid = dep['metadata']['uid']
    for rs in replica_sets:
        meta = rs.get('metadata', {})
        owner = [r for r in meta.get('ownerReferences', []) if r.get('controller') is True]
        if not any(r.get('kind') == 'Deployment' and r.get('uid') == uid for r in owner):
            continue
        containers = rs.get('spec', {}).get('template', {}).get('spec', {}).get('containers', [])
        require(len(owner) == 1 and owner[0].get('name') == APP and len(containers) == 1
                and containers[0].get('name') == APP, 'replicaset_contract_drift')
        if containers[0].get('image') != new:
            # Includes the reviewed prior image and any dormant historical RS.
            # Until controller-observed scale zero, an empty pod list is not a
            # sufficient proof that the old ReplicaSet cannot start a writer.
            status = rs.get('status', {})
            require(type(rs['spec'].get('replicas')) is int and rs['spec']['replicas'] == 0
                    and type(status.get('replicas')) is int and status['replicas'] == 0
                    and type(meta.get('generation')) is int
                    and status.get('observedGeneration') == meta['generation'], 'prior_replicaset_not_quiesced')


def inventory(api, allowed_images):
    api.guard_owner()
    cluster = metadata(api.get('namespace', 'kube-system'), 'Namespace', 'kube-system')
    namespace = metadata(api.get('namespace', NS), 'Namespace', NS)
    nodes = api.items('nodes')
    require(len(nodes) == 1, 'single_node_required')
    node_name = nodes[0].get('metadata', {}).get('name', '')
    require(NAME.fullmatch(node_name), 'node_identity')
    node = metadata(nodes[0], 'Node', node_name)
    require(nodes[0].get('status', {}).get('nodeInfo', {}).get('architecture') == 'amd64'
            and any(x.get('type') == 'Ready' and x.get('status') == 'True' for x in
                    nodes[0].get('status', {}).get('conditions', [])), 'node_not_ready')
    dep = api.get('deployment', APP, NS)
    meta, spec = deployment_contract(dep)
    require(current_image(spec) in allowed_images, 'image_drift')
    pvc = api.get('pvc', CLAIM, NS)
    pm = metadata(pvc, 'PersistentVolumeClaim', CLAIM, NS)
    ps = pvc['spec']
    require(pvc.get('status', {}).get('phase') == 'Bound' and ps.get('accessModes') == ['ReadWriteOnce']
            and ps.get('volumeMode', 'Filesystem') == 'Filesystem' and NAME.fullmatch(ps.get('volumeName', '')), 'pvc_contract')
    pv = api.get('pv', ps['volumeName'])
    vm = metadata(pv, 'PersistentVolume', ps['volumeName'])
    vs = pv['spec']
    ref = vs.get('claimRef', {})
    require(pv.get('status', {}).get('phase') == 'Bound' and (ref.get('namespace'), ref.get('name'), ref.get('uid'))
            == (NS, CLAIM, pm['uid']) and bool(vs.get('local') or vs.get('hostPath'))
            and not vs.get('nfs') and not vs.get('csi'), 'pv_contract')
    terms = vs.get('nodeAffinity', {}).get('required', {}).get('nodeSelectorTerms', [])
    require(bool(terms) and all(len([e for e in t.get('matchExpressions', [])
                if e.get('operator') == 'In' and e.get('key') == 'kubernetes.io/hostname'
                and e.get('values') == [node_name]]) == 1 for t in terms), 'pv_node_affinity')
    svc = api.get('service', APP, NS)
    sm = metadata(svc, 'Service', APP, NS)
    ss = svc['spec']
    ports = ss.get('ports', [])
    require(ss.get('type') == 'ClusterIP' and ss.get('selector') == LABEL and len(ports) == 1
            and ports[0].get('name') == 'http' and ports[0].get('port') == 8003
            and ports[0].get('targetPort') == 'http', 'service_contract')
    facts = {'cluster_uid': cluster['uid'], 'namespace_uid': namespace['uid'], 'node_uid': node['uid'],
             'deployment_uid': meta['uid'], 'pvc_uid': pm['uid'], 'pv_uid': vm['uid'], 'service_uid': sm['uid'],
             'pvc_spec_sha256': hash_object(ps), 'pv_spec_sha256': hash_object(vs),
             'service_spec_sha256': hash_object(ss)}
    return dep, facts, active_pods(api.items('pods', NS), api.items('replicasets', NS),
                                  meta['uid'], allowed_images, node_name), node_name


def validate_plan(plan):
    require(isinstance(plan, dict) and set(plan) == set(PROTECTED) | {'schema_version', 'context',
                'repo_commit', 'old_spec_sha256', 'old_image', 'new_image', 'reviewed_rollback_compatible',
                'slo_input_sha256', 'reviewed_slo_same_context'}
            and type(plan['schema_version']) is int and plan['schema_version'] == 1, 'plan_schema')
    require(isinstance(plan['context'], str) and CONTEXT.fullmatch(plan['context'])
            and COMMIT.fullmatch(plan['repo_commit']) and IMAGE.fullmatch(plan['old_image'])
            and IMAGE.fullmatch(plan['new_image']) and plan['old_image'] != plan['new_image']
            and SHA.fullmatch(plan['old_spec_sha256']) and SHA.fullmatch(plan['slo_input_sha256']), 'plan_release')
    for k in PROTECTED:
        require(isinstance(plan[k], str) and (UID if k.endswith('_uid') else SHA).fullmatch(plan[k]), 'plan_identity')
    require(type(plan['reviewed_rollback_compatible']) is bool and type(plan['reviewed_slo_same_context']) is bool,
            'plan_review')


def patch_for(dep, old, new):
    meta, spec = deployment_contract(dep)
    require(old == current_image(spec) and IMAGE.fullmatch(new) and new != old, 'patch_precondition')
    return [{'op': 'test', 'path': '/metadata/uid', 'value': meta['uid']},
            {'op': 'test', 'path': '/metadata/resourceVersion', 'value': meta['resourceVersion']},
            {'op': 'test', 'path': '/metadata/generation', 'value': meta['generation']},
            {'op': 'test', 'path': IMAGE_PATH, 'value': old},
            {'op': 'replace', 'path': IMAGE_PATH, 'value': new}]


class Controller:
    def __init__(self, api, plan, *, journal=lambda **_: None, clock=time.monotonic, sleep=time.sleep):
        validate_plan(plan)
        self.api, self.plan, self.journal, self.clock, self.sleep = api, plan, journal, clock, sleep
        self.old, self.new = plan['old_image'], plan['new_image']

    def guard(self, expected_spec=None, expected_generation=None):
        dep, facts, pods, node = inventory(self.api, (self.old, self.new))
        require(all(facts[key] == self.plan[key] for key in PROTECTED), 'protected_inventory_drift')
        if expected_spec is not None:
            require(dep['spec'] == expected_spec and dep['metadata']['generation'] == expected_generation,
                    'deployment_drift')
        return dep, pods, node

    def verify(self, spec, generation, seconds=150):
        deadline = self.clock() + seconds
        image = current_image(spec)
        while self.clock() < deadline:
            dep, pods, node = self.guard(spec, generation)
            writer = stable_writer(dep, pods, image, node)
            if writer:
                break
            self.sleep(3)
        else:
            raise Blocked('rollout_not_ready')
        # Three separately successful checks on the same newly selected writer.
        for round_number in range(3):
            dep, pods, node = self.guard(spec, generation)
            require(stable_writer(dep, pods, image, node) == writer, 'writer_changed')
            require(self.api.health(writer[0]), 'health_or_ready_failed')
            require(self.api.external_health(), 'external_health_failed')
            dep, pods, node = self.guard(spec, generation)
            require(stable_writer(dep, pods, image, node) == writer, 'writer_changed')
            if round_number < 2:
                self.sleep(10)

    def mutation(self, dep, old, new):
        target = changed_spec(dep['spec'], new)
        generation = dep['metadata']['generation'] + 1
        try:
            receipt = self.api.patch(patch_for(dep, old, new))
            rm, rs = deployment_contract(receipt)
            require(rm['uid'] == dep['metadata']['uid'] and rm['generation'] == generation and rs == target,
                    'patch_receipt_mismatch')
        except (Blocked, ValueError, TypeError, KeyError, AttributeError, OSError):
            # A timed-out or failed response cannot prove that the mutation did
            # not happen. Inspect once, never follow it with another write.
            observation = 'unknown'
            try:
                current, _, _ = self.guard()
                if current['spec'] == target and current['metadata']['generation'] == generation:
                    observation = 'target_observed'
                elif current['spec'] == dep['spec'] and current['metadata']['generation'] == generation - 1:
                    observation = 'prior_observed'
                else:
                    observation = 'drift_observed'
            except Exception:
                pass
            self.journal(event='patch_response_unresolved', observed=observation)
            raise Blocked('patch_response_unresolved') from None
        return target, generation

    def run(self, apply=False, check_slo=False):
        self.api.source_guard(self.plan['repo_commit'])
        dep, pods, node = self.guard()
        old_spec = deepcopy(dep['spec'])
        old_gen = dep['metadata']['generation']
        require(current_image(old_spec) == self.old and hash_object(old_spec) == self.plan['old_spec_sha256'],
                'reviewed_spec_drift')
        require(stable_writer(dep, pods, self.old, node), 'baseline_writer_unready')
        self.api.images(self.old, self.new)
        self.verify(old_spec, old_gen)
        if not apply:
            if check_slo:
                self.api.release_gate(self.plan['slo_input_sha256'])
            return {'status': 'CHECKED', 'changed': False}
        require(self.plan['reviewed_rollback_compatible'] is True, 'rollback_compatibility_review_required')
        require(self.plan['reviewed_slo_same_context'] is True, 'same_context_slo_review_required')
        self.api.window_guard()
        self.api.source_guard(self.plan['repo_commit'])
        dep, pods, node = self.guard(old_spec, old_gen)
        require(stable_writer(dep, pods, self.old, node), 'baseline_writer_unready')
        self.api.images(self.old, self.new)
        self.api.release_gate(self.plan['slo_input_sha256'])
        self.api.window_guard()
        self.journal(event='forward_intent', old_image=self.old, target_image=self.new,
                     old_spec_sha256=hash_object(old_spec), old_generation=old_gen)
        target, generation = self.mutation(dep, self.old, self.new)
        self.journal(event='forward_confirmed', generation=generation)
        try:
            self.verify(target, generation)
        except (Blocked, OSError, ValueError, KeyError, TypeError, AttributeError):
            # Only the confirmed exact image-only target generation is eligible
            # for recovery. A drift/unavailable inventory must halt instead.
            current, active, _ = self.guard(target, generation)
            # Reverting toward the prior ReplicaSet while its old pod is still
            # terminating could recreate a writer before termination finishes.
            # Kubernetes Recreate is not a cross-ReplicaSet fencing mechanism.
            rollback_fence(current, self.api.items('replicasets', NS), active, self.new, generation)
            self.api.images(self.old, self.new)
            self.journal(event='rollback_intent', generation=generation)
            reverted, recovery_gen = self.mutation(current, self.new, self.old)
            require(reverted == old_spec, 'rollback_spec_mismatch')
            self.journal(event='rollback_confirmed', generation=recovery_gen)
            self.verify(old_spec, recovery_gen)
            self.journal(event='rollback_verified', generation=recovery_gen)
            return {'status': 'ROLLED_BACK', 'changed': True}
        self.journal(event='release_verified', generation=generation)
        return {'status': 'VERIFIED', 'changed': True}


def command(args, *, timeout=15):
    try:
        run = subprocess.run(args, check=False, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             stdin=subprocess.DEVNULL, timeout=timeout)
        require(run.returncode == 0 and len(run.stdout) <= 16 * 1024 * 1024, 'command_failed')
        return run.stdout
    except (OSError, subprocess.TimeoutExpired):
        raise Blocked('command_unavailable') from None


def read_slo_file(path):
    with path.open('rb') as stream:
        raw = stream.read(32 * 1024 * 1024 + 1)
    require(0 < len(raw) <= 32 * 1024 * 1024, 'slo_input_size')
    return raw


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Native:
    def __init__(self, context, slo_input=None):
        require(CONTEXT.fullmatch(context), 'explicit_context_required')
        self.context, self.slo_input = context, slo_input
        self.kube = ['sudo', '-n', 'k3s', 'kubectl', '--context=' + context, '--request-timeout=12s']

    def get(self, kind, name, namespace=None):
        return json.loads(command(self.kube + (['-n', namespace] if namespace else []) + ['get', kind, name, '-o', 'json']))

    def items(self, kind, namespace=None):
        return json.loads(command(self.kube + (['-n', namespace] if namespace else []) + ['get', kind, '-o', 'json']))['items']

    def guard_owner(self):
        config = json.loads(command(self.kube + ['config', 'view', '--minify', '-o', 'json']))
        clusters = config.get('clusters', [])
        contexts = config.get('contexts', [])
        require(config.get('current-context') == self.context and len(contexts) == 1
                and contexts[0].get('name') == self.context and len(clusters) == 1
                and contexts[0].get('context', {}).get('cluster') == clusters[0].get('name')
                and clusters[0].get('cluster', {}).get('server') in
                ('https://127.0.0.1:6443', 'https://localhost:6443'), 'local_k3s_context_required')
        marker = command([sys.executable, str(ROOT / 'scripts/runtime-service-state-reader.py'),
                    '/var/lib/personal-server/k3s-runtime-services.state', '--require-explicit'])
        require(marker.splitlines().count(b'book-memo=k3s') == 1, 'runtime_owner_not_k3s')
        require(not command(['docker', 'ps', '--filter', 'label=com.docker.compose.service=book-memo',
                             '--format', '{{.ID}}']).strip(), 'compose_writer_present')

    def source_guard(self, expected):
        prefix = ['git', '-C', str(ROOT)]
        require(command(prefix + ['rev-parse', 'HEAD']).decode().strip() == expected
                and command(prefix + ['rev-parse', 'origin/main']).decode().strip() == expected
                and command(prefix + ['symbolic-ref', '--short', 'HEAD']).strip() == b'main'
                and not command(prefix + ['status', '--porcelain', '--untracked-files=all']).strip(), 'source_drift')

    def images(self, old, new):
        rows = command(['sudo', '-n', 'k3s', 'ctr', '--namespace', 'k8s.io', 'images', 'list']).decode().splitlines()
        for image in (old, new):
            matches = [r.split() for r in rows if r.split() and r.split()[0] == image]
            require(len(matches) == 1 and len(matches[0]) >= 3
                    and matches[0][2] == image.rsplit('@', 1)[1], 'local_image_missing')

    def patch(self, patch):
        return json.loads(command(self.kube + ['-n', NS, 'patch', 'deployment', APP, '--type=json',
                                '-p', json.dumps(patch, separators=(',', ':')), '-o', 'json']))

    def health(self, pod):
        for route, status in (('health', 'ok'), ('ready', 'ready')):
            try:
                body = json.loads(command(self.kube + ['get', '--raw',
                        f'/api/v1/namespaces/{NS}/pods/{pod}:8003/proxy/{route}']))
                if body != {'service': APP, 'status': status}:
                    return False
            except (Blocked, ValueError):
                return False
        return True

    def external_health(self):
        opener = build_opener(ProxyHandler({}), NoRedirect())
        try:
            for url, service in (('https://len.pe.kr/health', 'portal-web'),
                                 ('https://books.len.pe.kr/health', APP)):
                with opener.open(url, timeout=8) as response:
                    if response.status != 200 or json.loads(response.read(4097)) != {'service': service, 'status': 'ok'}:
                        return False
        except (OSError, ValueError):
            return False
        return True

    def release_gate(self, approved_sha):
        require(self.slo_input is not None, 'slo_input_required')
        # Only this repository's gate is executable; no custom command or override.
        raw = read_slo_file(self.slo_input)
        require(hashlib.sha256(raw).hexdigest() == approved_sha, 'slo_input_drift')
        # Give the gate the exact bytes reviewed, rather than reopening a path
        # that an unrelated writer might replace between hashing and evaluation.
        with tempfile.TemporaryDirectory(prefix='book-release-gate-') as tmp:
            evidence = Path(tmp) / 'evidence.json'
            evidence.write_bytes(raw)
            try:
                command([sys.executable, str(Path(__file__).with_name('slo-release-gate.py')),
                         '--input', str(evidence)], timeout=30)
            except Blocked:
                raise Blocked('slo_release_gate_blocked') from None

    def window_guard(self):
        local = datetime.now(KST)
        # Guard the protected 02:00-04:00 window plus rollback allowance.
        require(not (1 * 60 + 30 <= local.hour * 60 + local.minute < 4 * 60), 'backup_window')


@contextmanager
def backup_lock():
    spec = importlib.util.spec_from_file_location('_book_release_sequence',
                      Path(__file__).with_name('pvc-backup-sequence.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    with module.local_lock():
        yield


@contextmanager
def durable_journal(path):
    import stat
    parent = path.parent
    directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fd = None
    try:
        st = os.fstat(directory)
        require(st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o700, 'private_journal_directory')
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        os.fsync(directory)
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            fd = None
            def append(**fields):
                output.write(json.dumps({'at': datetime.now(timezone.utc).isoformat(), **fields}, sort_keys=True) + '\n')
                output.flush()
                os.fsync(output.fileno())
            yield append
    finally:
        if fd is not None:
            os.close(fd)
        os.close(directory)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--inspect', action='store_true', help='Produce a private plan draft without a patch')
    source.add_argument('--plan', type=Path)
    parser.add_argument('--context')
    parser.add_argument('--target-image')
    parser.add_argument('--slo-input', type=Path)
    parser.add_argument('--apply', action='store_true', help='Requires separately approved N100 operation')
    parser.add_argument('--journal', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.inspect:
            require(not args.apply and args.context and args.target_image and IMAGE.fullmatch(args.target_image)
                    and not args.journal and args.slo_input, 'inspect_arguments')
            api = Native(args.context)
            api.guard_owner()
            # Observe image first, then inventory verifies exact identity and ownership.
            _, spec = deployment_contract(api.get('deployment', APP, NS))
            old = current_image(spec)
            require(old != args.target_image, 'same_image')
            dep, facts, pods, node = inventory(api, (old,))
            require(stable_writer(dep, pods, old, node), 'baseline_writer_unready')
            api.images(old, args.target_image)
            commit = command(['git', '-C', str(ROOT), 'rev-parse', 'HEAD']).decode().strip()
            api.source_guard(commit)
            plan = {'schema_version': 1, 'context': args.context, 'repo_commit': commit,
                    'old_spec_sha256': hash_object(dep['spec']), 'old_image': old, 'new_image': args.target_image,
                    'slo_input_sha256': hashlib.sha256(read_slo_file(args.slo_input)).hexdigest(),
                    'reviewed_rollback_compatible': False, 'reviewed_slo_same_context': False, **facts}
            validate_plan(plan)
            print(json.dumps(plan, sort_keys=True))
            return 0
        require(not args.context and not args.target_image, 'plan_arguments')
        with args.plan.open('rb') as stream:
            raw = stream.read(16385)
        require(len(raw) <= 16384, 'plan_too_large')
        plan = json.loads(raw)
        validate_plan(plan)
        api = Native(plan['context'], args.slo_input)
        if args.apply:
            require(args.journal is not None and args.slo_input is not None, 'apply_arguments')
            api.window_guard()
            with backup_lock(), durable_journal(args.journal) as journal:
                try:
                    result = Controller(api, plan, journal=journal).run(apply=True)
                except Blocked as exc:
                    journal(event='workflow_stopped', reason=str(exc))
                    raise
        else:
            require(args.journal is None, 'check_has_no_journal')
            result = Controller(api, plan).run(check_slo=args.slo_input is not None)
        print(json.dumps(result, sort_keys=True))
        return 0 if result['status'] in ('CHECKED', 'VERIFIED') else 1
    except Blocked as exc:
        print('book_memo_image_release=BLOCKED_OR_UNRESOLVED reason=' + str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, ImportError):
        print('book_memo_image_release=BLOCKED_OR_UNRESOLVED', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
