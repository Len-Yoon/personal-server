"""Synthetic offline tests; never access credentials, cloud or production volumes."""
import hashlib
import importlib.util
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'infra/k8s/tools/isolated-seven-backup-restore.py'
SPEC = importlib.util.spec_from_file_location('isolated_seven_backup_restore', SCRIPT)
TOOL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TOOL)
NOW = datetime(2026, 12, 31, 0, tzinfo=timezone.utc)


def sha(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


class StagedRestoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.root.chmod(0o700)
        self.identity = self.root / 'fixture-identity'
        # Native format only; deliberately fictitious, not a valid age checksum.
        self.write(self.identity, b'# synthetic\nAGE-SECRET-KEY-1' + b'Q' * 58 + b'\n')
        self.manifest = {'schema_version': 1, 'backups': {}}
        for service, (filename, _, is_tar) in TOOL.SERVICES.items():
            self.write(self.root / filename, service.encode())
            self.manifest['backups'][service] = {
                'artifact_digest': sha(service.encode()),
                'backup_completed_at': TOOL.utc_text(NOW - timedelta(hours=12)),
                **({'source_digest': sha(b'synthetic')} if is_tar else {}),
            }
        self.write_manifest()

    def write(self, target, data):
        target.write_bytes(data)
        target.chmod(0o600)

    def write_manifest(self):
        self.write(self.root / 'manifest.json', json.dumps(self.manifest).encode())

    def test_preflight_never_calls_age_or_restore_and_is_not_a_success(self):
        with patch.object(TOOL, 'restore_one', side_effect=AssertionError('restore must not run')):
            report = TOOL.run(self.root, None, 'periodic', clock=lambda: NOW)
        self.assertEqual(report['status'], 'preflight_ready_not_restored')
        self.assertEqual({stage['status'] for stage in report['stages']}, {'input_metadata_checked'})
        self.assertEqual(report['full_host_rto']['status'], 'not_measured')
        self.assertEqual(report['rpo']['status'], 'not_measured')
        self.assertEqual(len(report['stages']), 7)

    def test_periodic_requires_fresh_backup_but_rehearsal_keeps_old_age_visible(self):
        self.manifest['backups']['portal']['backup_completed_at'] = TOOL.utc_text(NOW - timedelta(hours=49))
        self.write_manifest()
        periodic = TOOL.run(self.root, None, 'periodic', clock=lambda: NOW)
        self.assertEqual(periodic['status'], 'failed')
        self.assertEqual(periodic['stages'][0]['reason'], 'backup_stale')
        rehearsal = TOOL.run(self.root, None, 'rehearsal', clock=lambda: NOW)
        self.assertEqual(rehearsal['status'], 'preflight_ready_not_restored')
        self.assertFalse(rehearsal['stages'][0]['backup_fresh'])

    def test_future_missing_invalid_or_duplicate_manifest_rejected(self):
        cases = [
            lambda: self.manifest['backups']['portal'].__setitem__('backup_completed_at', TOOL.utc_text(NOW + timedelta(seconds=1))),
            lambda: self.manifest['backups'].pop('portal'),
            lambda: self.manifest['backups']['portal'].__setitem__('source_digest', 'bad-hash'),
            lambda: self.manifest['backups']['portal'].__setitem__('filename', '../../not-allowed'),
        ]
        original = json.dumps(self.manifest)
        for change in cases:
            self.manifest = json.loads(original)
            change()
            self.write_manifest()
            self.assertEqual(TOOL.run(self.root, None, 'periodic', clock=lambda: NOW)['reason'], 'preflight_failed')
        self.write(self.root / 'manifest.json', b'{"schema_version":1,"schema_version":1,"backups":{}}')
        self.assertEqual(TOOL.run(self.root, None, 'periodic', clock=lambda: NOW)['reason'], 'preflight_failed')

    def test_symlink_world_readable_and_networked_restore_are_rejected(self):
        artifact = self.root / TOOL.SERVICES['portal'][0]
        artifact.chmod(0o644)
        self.assertEqual(TOOL.run(self.root, None, 'periodic', clock=lambda: NOW)['reason'], 'preflight_failed')
        artifact.unlink()
        artifact.symlink_to(self.identity)
        self.assertEqual(TOOL.run(self.root, None, 'periodic', clock=lambda: NOW)['reason'], 'preflight_failed')
        artifact.unlink()
        self.write(artifact, b'portal')
        with patch.object(TOOL, 'enforce_isolation', side_effect=TOOL.RestoreError('network_not_isolated')), \
                patch.object(TOOL, 'restore_one') as restore:
            report = TOOL.run(self.root, self.identity, 'periodic', go=True, clock=lambda: NOW)
        self.assertEqual(report['status'], 'failed')
        restore.assert_not_called()

    def test_each_restore_stage_must_actually_succeed_no_rto_claim(self):
        with patch.object(TOOL, 'enforce_isolation'), patch.object(TOOL, 'restore_one') as restore:
            report = TOOL.run(self.root, self.identity, 'periodic', go=True, clock=lambda: NOW)
        self.assertEqual(restore.call_count, 7)
        self.assertEqual(report['status'], 'success')
        self.assertEqual({item['status'] for item in report['stages']}, {'restored_and_verified'})
        self.assertTrue(report['full_host_rto']['missing_stages'])
        self.assertNotIn(str(self.identity), json.dumps(report))
        with patch.object(TOOL, 'enforce_isolation'), patch.object(TOOL, 'restore_one', side_effect=[
                None, TOOL.RestoreError('private details do not enter report'), None, None, None, None, None]):
            report = TOOL.run(self.root, self.identity, 'periodic', go=True, clock=lambda: NOW)
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(report['stages'][1]['reason'], 'restore_failed')
        self.assertNotIn('private details', json.dumps(report))
        self.assertEqual(len(report['stages']), 7)

    def test_native_identity_rejects_plugins_and_multiple_keys(self):
        self.assertEqual(TOOL.native_identity(self.identity), b'AGE-SECRET-KEY-1' + b'Q' * 58 + b'\n')
        for invalid in (b'AGE-PLUGIN-example-1ABC\n', b'-----BEGIN OPENSSH PRIVATE KEY-----\n',
                        b'AGE-SECRET-KEY-1' + b'Q' * 58 + b'\nAGE-PLUGIN-example-1ABC\n'):
            self.write(self.identity, invalid)
            with self.assertRaises(TOOL.RestoreError):
                TOOL.native_identity(self.identity)
        with patch.object(TOOL, 'enforce_isolation'), patch.object(TOOL, 'restore_one') as restore:
            report = TOOL.run(self.root, self.identity, 'periodic', go=True, clock=lambda: NOW)
        self.assertEqual(report['reason'], 'preflight_failed')
        self.assertNotIn('AGE-PLUGIN', json.dumps(report))
        restore.assert_not_called()

    def test_same_network_namespace_is_rejected_even_without_external_interface_checks(self):
        descriptor = os.open('/proc/self/ns/net', os.O_RDONLY)
        try:
            with self.assertRaisesRegex(TOOL.RestoreError, 'network_namespace_unchanged'):
                TOOL.enforce_isolation(descriptor)
        finally:
            os.close(descriptor)

    def test_launcher_passes_real_pre_unshare_namespace_descriptor(self):
        def fake_run(command, **kwargs):
            self.assertEqual(command[:2], ['/usr/bin/unshare', '-Urn'])
            reference, = kwargs['pass_fds']
            self.assertEqual(os.fstat(reference).st_ino, os.stat('/proc/self/ns/net').st_ino)
            self.assertEqual(command[-2:], ['--namespace-fd', str(reference)])
            self.assertNotIn('AGE-SECRET-KEY', ' '.join(command))
            return subprocess.CompletedProcess(command, 0, stdout=b'{"status":"success"}')
        with patch.object(TOOL.subprocess, 'run', side_effect=fake_run):
            report, code = TOOL.launch_isolated(self.root, self.identity, 'periodic')
        self.assertEqual((report['status'], code), ('success', 0))

    def test_ciphertext_snapshot_requires_matching_hash(self):
        source = self.root / 'portal.tar.age'
        target = self.root / 'copied'
        import time
        TOOL.copy_verified(source, target, sha(b'portal'), 1024, time.monotonic() + 5)
        self.assertEqual(target.read_bytes(), b'portal')
        with self.assertRaises(TOOL.RestoreError):
            TOOL.copy_verified(source, self.root / 'different', sha(b'wrong'), 1024, time.monotonic() + 5)

    def test_tar_rejects_traversal_symlink_duplicate_and_oversize(self):
        cases = [('..', tarfile.REGTYPE, b'x'), ('link', tarfile.SYMTYPE, b''),
                 ('big', tarfile.REGTYPE, b'xx')]
        for index, (name, entry_type, data) in enumerate(cases):
            archive = self.root / f'bad-{index}.tar'
            with tarfile.open(archive, 'w') as stream:
                member = tarfile.TarInfo(name)
                member.type = entry_type
                member.size = len(data)
                if entry_type == tarfile.SYMTYPE:
                    member.linkname = '/etc/passwd'
                stream.addfile(member, io.BytesIO(data))
            with self.assertRaises(TOOL.RestoreError):
                TOOL.extract_regular_tar(archive, self.root / f'out-{index}', 1)
        archive = self.root / 'duplicate.tar'
        with tarfile.open(archive, 'w') as stream:
            for _ in range(2):
                member = tarfile.TarInfo('same')
                member.size = 1
                stream.addfile(member, io.BytesIO(b'x'))
        with self.assertRaises(TOOL.RestoreError):
            TOOL.extract_regular_tar(archive, self.root / 'duplicate-out', 4)


class PlainRestoreContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def db(self, path, statements):
        with sqlite3.connect(path) as connection:
            for command in statements:
                connection.execute(command)

    def tar(self, source, target):
        with tarfile.open(target, 'w') as archive:
            for item in sorted(source.rglob('*')):
                archive.add(item, arcname=item.relative_to(source).as_posix(), recursive=False)

    def verify(self, service, plain, digest='-'):
        # A fresh interpreter avoids collisions with other tests' `app` modules.
        # Only synthetic data is supplied; no worker isolation checks are bypassed in production.
        work = self.root / f'work-{service}'
        work.mkdir()
        source = (
            'import importlib.util,sys,tempfile; from pathlib import Path; '
            'spec=importlib.util.spec_from_file_location("tool",sys.argv[1]); '
            'tool=importlib.util.module_from_spec(spec); spec.loader.exec_module(tool); '
            'sys.path.insert(0,str(tool.HERE)); tempfile.tempdir=sys.argv[4]; '
            'tool.verify_plain(sys.argv[2],Path(sys.argv[3]),Path(sys.argv[4]),sys.argv[5])'
        )
        result = subprocess.run([sys.executable, '-I', '-B', '-c', source, str(SCRIPT), service, str(plain), str(work), digest],
                                capture_output=True, cwd=work, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        return work

    def test_portal_tree_digest_and_rollback_probe(self):
        source = self.root / 'portal-source'
        (source / 'data/files').mkdir(parents=True)
        (source / 'data/files/example.txt').write_bytes(b'synthetic')
        (source / 'data/portal-web-state').mkdir()
        self.db(source / 'data/portal-web-state/homeops.sqlite3', ['CREATE TABLE fixture(value TEXT)'])
        portal = TOOL.module('fixture_portal', TOOL.HERE / 'portal-backup-restore-check.py')
        digest = portal.source_digest(source / 'data')
        (source / 'manifest.txt').write_text('source_runtime=k3s-pvc\nsource_digest=' + digest + '\n')
        archive = self.root / 'portal.tar'
        self.tar(source, archive)
        work = self.verify('portal', archive, digest)
        with sqlite3.connect(work / 'restored/data/portal-web-state/homeops.sqlite3') as connection:
            self.assertIsNone(connection.execute('SELECT name FROM sqlite_master WHERE name="__seven_restore_probe__"').fetchone())

    def test_book_youtube_and_news_real_service_contracts(self):
        with patch.object(sys, 'path', [str(TOOL.HERE), *sys.path]):
            for service, db_name, table in (('book-memo', 'book_memo.sqlite3', 'books'),
                                            ('youtube-memo', 'youtube_memo.sqlite3', 'videos')):
                source = self.root / service
                source.mkdir()
                self.db(source / db_name, [f'CREATE TABLE {table}(value TEXT)', f'INSERT INTO {table} VALUES ("fixture")'])
                verifier = TOOL.module('fixture_' + service, TOOL.HERE / (service.split('-')[0] + '-pvc-backup-verify.py'))
                archive = self.root / f'{service}.tar'
                self.tar(source, archive)
                work = self.verify(service, archive, verifier.tree_digest(source))
                with sqlite3.connect(work / 'restored' / db_name) as connection:
                    self.assertEqual(connection.execute(f'SELECT value FROM {table}').fetchall(), [('fixture',)])
            news = TOOL.module('fixture_news', TOOL.HERE / 'crawler-pvc-backup-verify.py')
            source = self.root / 'news'
            source.mkdir()
            (source / news.ARCHIVE_NAME).write_text(json.dumps({'schema_version': news.ARCHIVE_SCHEMA, 'articles': []}))
            (source / news.STATUS_NAME).write_text('{}')
            archive = self.root / 'news.tar'
            self.tar(source, archive)
            self.verify('crawler-worker', archive, news.tree_digest(source))

    def test_car_trade_and_homeops_real_service_contracts(self):
        car = self.root / 'car.sqlite3'
        self.db(car, [f'CREATE TABLE {table}(value TEXT)' for table in (
            'maintenance_records', 'vehicle_snapshots', 'alert_states', 'tire_changes', 'telegram_command_results')])
        self.verify('car-care', car)
        homeops = self.root / 'homeops.sqlite3'
        self.db(homeops, ['CREATE TABLE restart_claims(request_id TEXT,payload_hash TEXT,created_at TEXT,state TEXT,result TEXT)'])
        self.verify('homeops-executor', homeops)
        trade = self.root / 'trade.json'
        trade.write_text(json.dumps({'version': 1, 'files': {'closed-trades.json': {
            'text': '{}', 'sha256': hashlib.sha256(b'{}').hexdigest()}}}))
        self.verify('trade-results', trade)


if __name__ == '__main__':
    unittest.main()
