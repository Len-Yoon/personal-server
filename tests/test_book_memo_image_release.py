"""Synthetic Kubernetes adapter; tests must never reach a cluster or network."""
from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

P = Path(__file__).resolve().parents[1] / 'infra/k8s/tools/book-memo-image-release.py'
S = importlib.util.spec_from_file_location('book_memo_image_release', P)
m = importlib.util.module_from_spec(S)
S.loader.exec_module(m)

OLD = 'docker.io/library/personal-server-book-memo@sha256:' + 'a' * 64
NEW = 'docker.io/library/personal-server-book-memo@sha256:' + 'b' * 64


def obj(kind, name, *, namespace=None, uid=None, spec=None, status=None):
    meta = {'name': name, 'uid': uid or 'id-' + name, 'resourceVersion': '1'}
    if namespace:
        meta['namespace'] = namespace
    value = {'kind': kind, 'metadata': meta}
    if spec is not None:
        value['spec'] = deepcopy(spec)
    if status is not None:
        value['status'] = deepcopy(status)
    return value


def podspec(image):
    return {'automountServiceAccountToken': False,
            'securityContext': {'runAsNonRoot': True, 'runAsUser': 10001, 'runAsGroup': 10001,
                                'fsGroup': 10001, 'seccompProfile': {'type': 'RuntimeDefault'}},
            'containers': [{'name': m.APP, 'image': image, 'imagePullPolicy': 'Never',
                            'envFrom': [{'secretRef': {'name': 'book-memo-runtime'}}],
                            'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True,
                                                'capabilities': {'drop': ['ALL']}},
                            'readinessProbe': {'httpGet': {'path': '/ready', 'port': 'http'}},
                            'livenessProbe': {'httpGet': {'path': '/health', 'port': 'http'}},
                            'volumeMounts': [{'name': m.CLAIM, 'mountPath': '/data/book-memo'},
                                             {'name': 'tmp', 'mountPath': '/tmp'}]}],
            'volumes': [{'name': m.CLAIM, 'persistentVolumeClaim': {'claimName': m.CLAIM}},
                        {'name': 'tmp', 'emptyDir': {'medium': 'Memory', 'sizeLimit': '64Mi'}}]}


class Fake:
    def __init__(self):
        self.dep = obj('Deployment', m.APP, namespace=m.NS, spec={'replicas': 1, 'strategy': {'type': 'Recreate'},
            'selector': {'matchLabels': m.LABEL}, 'template': {'metadata': {'labels': m.LABEL}, 'spec': podspec(OLD)}})
        self.dep['metadata']['generation'] = 1
        self.cluster = obj('Namespace', 'kube-system')
        self.ns = obj('Namespace', m.NS)
        self.node = obj('Node', 'fake-node', status={'nodeInfo': {'architecture': 'amd64'},
                                'conditions': [{'type': 'Ready', 'status': 'True'}]})
        self.pvc = obj('PersistentVolumeClaim', m.CLAIM, namespace=m.NS,
                       spec={'accessModes': ['ReadWriteOnce'], 'volumeName': 'fake-pv'}, status={'phase': 'Bound'})
        self.pv = obj('PersistentVolume', 'fake-pv', spec={'claimRef': {'namespace': m.NS, 'name': m.CLAIM,
                'uid': self.pvc['metadata']['uid']}, 'hostPath': {'path': '/synthetic'},
                'nodeAffinity': {'required': {'nodeSelectorTerms': [{'matchExpressions': [
                    {'operator': 'In', 'key': 'kubernetes.io/hostname', 'values': ['fake-node']}]}]}}}, status={'phase': 'Bound'})
        self.service = obj('Service', m.APP, namespace=m.NS,
                           spec={'type': 'ClusterIP', 'selector': m.LABEL,
                                 'ports': [{'name': 'http', 'port': 8003, 'targetPort': 'http'}]})
        self.patches = []
        self.events = []
        self.elapsed = 0
        self.health_break = False
        self.rollback_health_break = False
        self.drift = False
        self.unknown_patch_response = False
        self.bad_patch_receipt = False
        self.block_gate = False
        self.bad_owner = False
        self.bad_images = False
        self.bad_window = False
        self.multiple = False
        self.never_ready_new = False
        self.stuck_old_writer = False
        self.lagging_old_rs = False
        self.old_rs = None
        self.set_ready()

    def set_ready(self):
        gen = self.dep['metadata']['generation']
        image = m.current_image(self.dep['spec'])
        self.dep['status'] = {'observedGeneration': gen, **{k: 1 for k in
            ('replicas', 'updatedReplicas', 'readyReplicas', 'availableReplicas')}}
        self.rs = obj('ReplicaSet', 'rs-' + str(gen), namespace=m.NS,
                      spec={'template': {'spec': podspec(image)}, 'replicas': 1},
                      status={'replicas': 1, 'observedGeneration': 1})
        self.rs['metadata']['generation'] = 1
        self.rs['metadata']['ownerReferences'] = [{'controller': True, 'kind': 'Deployment', 'name': m.APP,
                                                   'uid': self.dep['metadata']['uid']}]
        self.pod = obj('Pod', 'pod-' + str(gen), namespace=m.NS,
                      spec={**podspec(image), 'nodeName': 'fake-node'},
                      status={'phase': 'Running', 'conditions': [{'type': 'Ready', 'status': 'True'}],
                              'containerStatuses': [{'name': m.APP, 'imageID': image, 'ready': True, 'restartCount': 0,
                                                     'state': {'running': {'startedAt': 'synthetic'}}}]})
        self.pod['metadata']['labels'] = deepcopy(m.LABEL)
        self.pod['metadata']['ownerReferences'] = [{'controller': True, 'kind': 'ReplicaSet',
              'name': self.rs['metadata']['name'], 'uid': self.rs['metadata']['uid']}]
        if self.never_ready_new and image == NEW:
            self.dep['status']['availableReplicas'] = 0

    def get(self, kind, name, namespace=None):
        return deepcopy({('namespace', 'kube-system'): self.cluster, ('namespace', m.NS): self.ns,
            ('deployment', m.APP): self.dep, ('pvc', m.CLAIM): self.pvc, ('pv', 'fake-pv'): self.pv,
            ('service', m.APP): self.service}[kind, name])

    def items(self, kind, namespace=None):
        return deepcopy({'nodes': [self.node], 'pods': [self.pod] * (2 if self.multiple else 1),
                         'replicasets': [self.rs] + ([self.old_rs] if self.old_rs else [])}[kind])

    def guard_owner(self):
        m.require(not self.bad_owner, 'runtime_owner_not_k3s')

    def source_guard(self, expected):
        m.require(expected == 'c' * 40, 'source_drift')

    def images(self, old, new):
        m.require(not self.bad_images, 'local_image_missing')

    def health(self, name):
        if self.patches and m.current_image(self.dep['spec']) == NEW and self.health_break:
            if self.drift:
                self.dep['spec']['minReadySeconds'] = 3
                self.dep['metadata']['generation'] += 1
            return False
        return not (len(self.patches) == 2 and self.rollback_health_break)

    def external_health(self):
        return True

    def release_gate(self, expected_sha):
        self.events.append({'event': 'gate', 'sha': expected_sha})
        m.require(not self.block_gate, 'gate_hold')

    def window_guard(self):
        m.require(not self.bad_window, 'backup_window')

    def patch(self, patch):
        self.patches.append(deepcopy(patch))
        assert patch[1]['value'] == self.dep['metadata']['resourceVersion']
        assert patch[2]['value'] == self.dep['metadata']['generation']
        assert patch[-2]['value'] == m.current_image(self.dep['spec'])
        old_pod, old_rs = deepcopy(self.pod), deepcopy(self.rs)
        self.dep['spec'] = m.changed_spec(self.dep['spec'], patch[-1]['value'])
        self.dep['metadata']['generation'] += 1
        self.dep['metadata']['resourceVersion'] = str(self.dep['metadata']['generation'])
        self.set_ready()
        if self.lagging_old_rs and patch[-1]['value'] == NEW:
            self.old_rs = old_rs
        if self.stuck_old_writer and patch[-1]['value'] == NEW:
            self.pod, self.rs = old_pod, old_rs
            self.pod['metadata']['deletionTimestamp'] = 'synthetic-terminating'
            self.dep['status']['availableReplicas'] = 0
        if self.unknown_patch_response:
            raise m.Blocked('command_unavailable')
        receipt = deepcopy(self.dep)
        if self.bad_patch_receipt:
            receipt['metadata']['uid'] = 'foreign'
        return receipt

    def sleep(self, number):
        self.elapsed += number

    def plan(self):
        dep, facts, _, _ = m.inventory(self, (OLD, NEW))
        return {'schema_version': 1, 'context': 'test', 'repo_commit': 'c' * 40,
                'old_spec_sha256': m.hash_object(dep['spec']), 'old_image': OLD, 'new_image': NEW,
                'reviewed_rollback_compatible': True, 'reviewed_slo_same_context': True,
                'slo_input_sha256': 'd' * 64, **facts}

    def controller(self, plan=None):
        return m.Controller(self, plan if plan is not None else self.plan(),
                 journal=lambda **fields: self.events.append(fields), clock=lambda: self.elapsed, sleep=self.sleep)


class Tests(unittest.TestCase):
    def test_continue_reference_survives_release_and_rollback(self):
        for fail, status in ((False, 'VERIFIED'), (True, 'ROLLED_BACK')):
            with self.subTest(status=status):
                api = Fake()
                api.dep['spec']['template']['spec']['containers'][0]['env'] = [
                    {'name': 'PORTAL_CONTINUE_TOKEN', 'valueFrom': {'secretKeyRef': {
                        'name': 'portal-continue-auth', 'key': 'PORTAL_CONTINUE_TOKEN'}}}]
                before = deepcopy(api.dep['spec'])
                api.health_break = fail
                self.assertEqual(api.controller().run(apply=True)['status'], status)
                self.assertEqual(api.dep['spec'], before if fail else m.changed_spec(before, NEW))

    def test_reject_unexpected_environment_before_patch(self):
        name = 'PORTAL_CONTINUE_TOKEN'
        ref = {'name': 'portal-continue-auth', 'key': name}
        entry = {'name': name, 'valueFrom': {'secretKeyRef': ref}}
        for env in (None, {}, [entry, entry], [entry, {'name': 'OTHER', 'value': 'test'}],
                    [dict(entry, name='OTHER')], [{'name': name, 'value': 'test'}],
                    [dict(entry, value='test')], [dict(entry, valueFrom={'secretKeyRef': dict(ref, optional=True)})],
                    [dict(entry, valueFrom={'secretKeyRef': dict(ref, key='OTHER')})],
                    [dict(entry, valueFrom={'secretKeyRef': dict(ref, name='other')})]):
            with self.subTest(env=env):
                api = Fake()
                controller = api.controller()
                api.dep['spec']['template']['spec']['containers'][0]['env'] = env
                with self.assertRaisesRegex(m.Blocked, 'container_contract'):
                    controller.run(apply=True)
                self.assertEqual(api.patches, [])

    def test_check_never_patches(self):
        api = Fake()
        self.assertEqual(api.controller().run(check_slo=True), {'status': 'CHECKED', 'changed': False})
        self.assertEqual(api.patches, [])
        self.assertEqual(api.events, [{'event': 'gate', 'sha': 'd' * 64}])

    def test_forward_single_replace_and_cas(self):
        api = Fake()
        old_spec = deepcopy(api.dep['spec'])
        self.assertEqual(api.controller().run(apply=True)['status'], 'VERIFIED')
        self.assertEqual(api.dep['spec'], m.changed_spec(old_spec, NEW))
        self.assertEqual(len(api.patches), 1)
        self.assertEqual([x for x in api.patches[0] if x['op'] != 'test'],
                         [{'op': 'replace', 'path': m.IMAGE_PATH, 'value': NEW}])
        self.assertEqual(api.events[0]['event'], 'gate')

    def test_probe_failure_restores_exact_old_image(self):
        api = Fake()
        api.health_break = True
        before = deepcopy(api.dep['spec'])
        self.assertEqual(api.controller().run(apply=True)['status'], 'ROLLED_BACK')
        self.assertEqual(api.dep['spec'], before)
        self.assertEqual(len(api.patches), 2)
        self.assertEqual(api.patches[1][-1]['value'], OLD)

    def test_unready_timeout_rolls_back(self):
        api = Fake()
        api.never_ready_new = True
        self.assertEqual(api.controller().run(apply=True)['status'], 'ROLLED_BACK')
        self.assertEqual(len(api.patches), 2)
        self.assertGreaterEqual(api.elapsed, 150)

    def test_terminating_old_writer_blocks_rollback(self):
        api = Fake()
        api.stuck_old_writer = True
        with self.assertRaisesRegex(m.Blocked, 'old_writer_not_gone'):
            api.controller().run(apply=True)
        self.assertEqual(len(api.patches), 1)

    def test_unreconciled_prior_replicaset_blocks_rollback(self):
        api = Fake()
        api.lagging_old_rs = api.health_break = True
        with self.assertRaisesRegex(m.Blocked, 'prior_replicaset_not_quiesced'):
            api.controller().run(apply=True)
        self.assertEqual(len(api.patches), 1)

    def test_drift_after_patch_never_rolls_back(self):
        api = Fake()
        api.health_break = api.drift = True
        with self.assertRaisesRegex(m.Blocked, 'deployment_drift'):
            api.controller().run(apply=True)
        self.assertEqual(len(api.patches), 1)

    def test_unknown_write_response_inspects_but_never_retries(self):
        for flag in ('unknown_patch_response', 'bad_patch_receipt'):
            with self.subTest(flag=flag):
                api = Fake()
                setattr(api, flag, True)
                with self.assertRaisesRegex(m.Blocked, 'patch_response_unresolved'):
                    api.controller().run(apply=True)
                self.assertEqual(len(api.patches), 1)
                self.assertEqual(api.events[-1], {'event': 'patch_response_unresolved', 'observed': 'target_observed'})

    def test_rollback_health_failure_is_not_success(self):
        api = Fake()
        api.health_break = api.rollback_health_break = True
        with self.assertRaisesRegex(m.Blocked, 'health_or_ready_failed'):
            api.controller().run(apply=True)
        self.assertEqual(len(api.patches), 2)
        self.assertNotIn('rollback_verified', [x['event'] for x in api.events])

    def test_guards_fail_closed_before_write(self):
        for flag in ('block_gate', 'bad_owner', 'bad_images', 'bad_window', 'multiple'):
            with self.subTest(flag=flag):
                api = Fake()
                controller = api.controller()
                setattr(api, flag, True)
                with self.assertRaises(m.Blocked):
                    controller.run(apply=True)
                self.assertEqual(api.patches, [])

    def test_review_and_uid_mandatory(self):
        for key, value in [('reviewed_rollback_compatible', False), ('reviewed_slo_same_context', False),
                           ('deployment_uid', 'foreign'), ('cluster_uid', 'foreign')]:
            with self.subTest(key=key):
                api = Fake()
                plan = api.plan()
                plan[key] = value
                with self.assertRaises(m.Blocked):
                    api.controller(plan).run(apply=True)
                self.assertEqual(api.patches, [])

    def test_fixed_native_gate_only(self):
        native = m.Native('test', Path('nonexistent-synthetic-file'))
        with patch.object(m, 'read_slo_file', return_value=b'approved'), patch.object(m, 'command') as cmd:
            with self.assertRaisesRegex(m.Blocked, 'slo_input_drift'):
                native.release_gate('0' * 64)
            cmd.assert_not_called()
            native.release_gate(m.hashlib.sha256(b'approved').hexdigest())
            argv = cmd.call_args.args[0]
            self.assertEqual(Path(argv[1]).name, 'slo-release-gate.py')
            self.assertEqual(argv[2], '--input')
            self.assertEqual(cmd.call_args.kwargs['timeout'], 30)


if __name__ == '__main__':
    unittest.main()
