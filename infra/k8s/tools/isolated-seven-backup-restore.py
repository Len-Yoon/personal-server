#!/usr/bin/env python3
"""Offline verification of seven staged encrypted recovery artifacts.

No cloud, Kubernetes, Docker, scheduler or production volume operations. A
successful run proves only the staged data checks, never a full-host RTO.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import resource
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MEMORY = Path('/dev/shm')
MIB = 1024 ** 2
MAX_MEMBERS = 100000
MAX_MANIFEST = 32 * 1024
MAX_KEY = 64 * 1024
MAX_AGE_HOURS = 48
MAX_STAGE_SECONDS = 300
HASH = re.compile(r'sha256:[0-9a-f]{64}\Z')
UTC = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z\Z')
NATIVE_AGE = re.compile(rb'AGE-SECRET-KEY-1[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}\Z')
# The ciphertext allowance includes encryption/tar framing, not general extra data.
SERVICES = {
    'portal': ('portal.tar.age', 2048 * MIB, True),
    'book-memo': ('book-memo.tar.age', 1024 * MIB, True),
    'youtube-memo': ('youtube-memo.tar.age', 1024 * MIB, True),
    'crawler-worker': ('crawler-worker.tar.age', 1024 * MIB, True),
    'car-care': ('car-care.sqlite3.age', 512 * MIB, False),
    'trade-results': ('trade-results.json.age', 65 * MIB, False),
    'homeops-executor': ('homeops-executor.sqlite3.age', 128 * MIB, False),
}
MISSING_RTO_STAGES = (
    'independent_host_install', 'code_images_secrets_recovery',
    'storage_and_application_runtime_start', 'authenticated_functional_checks',
    'ingress_and_scheduler_recovery', 'loss_boundary_and_public_cutover',
)


class RestoreError(ValueError):
    """Fixed error labels only; no paths, keys, SQL values or process output."""


def require(condition, reason='validation_failed'):
    if not condition:
        raise RestoreError(reason)


def utc_now():
    return datetime.now(timezone.utc)


def utc_text(value):
    return value.isoformat().replace('+00:00', 'Z')


def utc_input(value):
    require(isinstance(value, str) and UTC.fullmatch(value), 'invalid_timestamp')
    return datetime.fromisoformat(value[:-1] + '+00:00')


def no_duplicate_keys(items):
    result = {}
    for key, value in items:
        require(key not in result, 'duplicate_key')
        result[key] = value
    return result


@contextmanager
def private_file(path, limit):
    """Open only owned, private, regular inputs without following symlinks."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) in (0o400, 0o600)
                and 0 < info.st_size <= limit, 'invalid_private_input')
        yield stream


def private_directory(path):
    require(path.is_absolute() and path.resolve() == path, 'unsafe_directory')
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, 'unsafe_directory')


def module(name, file):
    specification = importlib.util.spec_from_file_location(name, file)
    imported = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(imported)
    return imported


def enforce_isolation(namespace_fd):
    require(sys.platform.startswith('linux'), 'linux_required')
    # The launcher opens this descriptor before unshare, avoiding unreliable
    # access to PID1's namespace from inside an unprivileged user namespace.
    require(type(namespace_fd) is int and namespace_fd >= 3, 'namespace_reference_required')
    require(re.fullmatch(r'net:\[\d+\]', os.readlink(f'/proc/self/fd/{namespace_fd}')),
            'invalid_namespace_reference')
    original, current = os.fstat(namespace_fd), os.stat('/proc/self/ns/net')
    require((original.st_dev, original.st_ino) != (current.st_dev, current.st_ino),
            'network_namespace_unchanged')
    # /proc/self/net/dev follows the current network namespace even when /sys
    # was mounted by its parent. Do not trust a caller-supplied isolation flag.
    interfaces = {line.split(':', 1)[0].strip()
                  for line in Path('/proc/self/net/dev').read_text().splitlines()[2:]}
    require(interfaces == {'lo'}, 'network_not_isolated')
    portal = module('seven_portal_memory', HERE / 'portal-backup-restore-check.py')
    require(MEMORY.resolve() == MEMORY and portal.memory_backed(MEMORY), 'tmpfs_required')


def validate_manifest(raw, now, mode):
    require(mode in ('periodic', 'rehearsal'), 'invalid_mode')
    require(isinstance(raw, dict) and set(raw) == {'schema_version', 'backups'}
            and type(raw['schema_version']) is int and raw['schema_version'] == 1,
            'invalid_manifest')
    backups = raw['backups']
    require(isinstance(backups, dict) and set(backups) == set(SERVICES), 'missing_or_unknown_backup')
    clean = {}
    for service, (_, _, is_tar) in SERVICES.items():
        entry = backups[service]
        expected_fields = {'artifact_digest', 'backup_completed_at'} | ({'source_digest'} if is_tar else set())
        require(isinstance(entry, dict) and set(entry) == expected_fields, 'invalid_backup_entry')
        require(all(isinstance(entry[name], str) and HASH.fullmatch(entry[name])
                    for name in expected_fields - {'backup_completed_at'}), 'invalid_digest')
        completed = utc_input(entry['backup_completed_at'])
        age_hours = (now - completed).total_seconds() / 3600
        require(age_hours >= 0, 'future_backup')
        clean[service] = {**entry, 'age_hours': round(age_hours, 3),
                          'fresh': age_hours <= MAX_AGE_HOURS}
    return clean


def read_manifest(directory, now, mode):
    with private_file(directory / 'manifest.json', MAX_MANIFEST) as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    require(len(raw) <= MAX_MANIFEST, 'manifest_too_large')
    return validate_manifest(json.loads(raw, object_pairs_hook=no_duplicate_keys), now, mode)


def ciphertext_limit(maximum):
    return maximum + MAX_MEMBERS * 1024 + MIB


def copy_verified(source, target, expected, maximum, deadline):
    """Copy the exact hashed bytes into owned tmpfs before invoking age."""
    digest = hashlib.sha256()
    written = 0
    with private_file(source, maximum) as incoming, target.open('xb') as outgoing:
        while True:
            require(time.monotonic() <= deadline, 'stage_deadline_exceeded')
            block = incoming.read(MIB)
            if not block:
                break
            written += len(block)
            require(written <= maximum, 'ciphertext_too_large')
            digest.update(block)
            outgoing.write(block)
    require('sha256:' + digest.hexdigest() == expected, 'ciphertext_digest_mismatch')


def restrict_file_size(limit):
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))


def remaining(deadline):
    value = deadline - time.monotonic()
    require(value > 0, 'stage_deadline_exceeded')
    return value


def decrypt(ciphertext, plaintext, identity, work, limit, deadline):
    # Only a validated native identity is supplied, never an age-plugin identity
    # that could invoke an external executable. The anonymous key file is tmpfs.
    with tempfile.TemporaryFile(dir=work) as key, plaintext.open('xb') as output:
        key.write(native_identity(identity))
        key.seek(0)
        try:
            subprocess.run(['/usr/bin/age', '--decrypt', '--identity',
                            f'/proc/self/fd/{key.fileno()}', str(ciphertext)],
                           pass_fds=(key.fileno(),), stdout=output,
                           stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           cwd=work, env={'PATH': '/usr/bin:/bin', 'HOME': str(work), 'LANG': 'C.UTF-8'},
                           timeout=remaining(deadline), check=True,
                           preexec_fn=lambda: restrict_file_size(limit))
        except (OSError, subprocess.SubprocessError):
            raise RestoreError('decrypt_failed') from None
    require(0 < plaintext.stat().st_size <= limit, 'plaintext_size_invalid')


def native_identity(path):
    with private_file(path, MAX_KEY) as stream:
        raw = stream.read(MAX_KEY + 1)
    require(len(raw) <= MAX_KEY, 'invalid_identity')
    lines = [line for line in raw.splitlines() if line and not line.startswith(b'#')]
    require(len(lines) == 1 and NATIVE_AGE.fullmatch(lines[0]), 'native_age_identity_required')
    # age checks the native Bech32 checksum itself. Do not expose comments/key.
    return lines[0] + b'\n'


def extract_regular_tar(archive, destination, maximum):
    """Validate bounded, uncompressed, regular tar entries before extraction."""
    require(archive.stat().st_size <= ciphertext_limit(maximum), 'archive_too_large')
    destination.mkdir(mode=0o700)
    with tarfile.open(archive, 'r:') as stream:
        entries, seen, total = [], set(), 0
        for member in stream:
            path = PurePosixPath(member.name)
            require(len(entries) < MAX_MEMBERS and path.parts and not path.is_absolute()
                    and '..' not in path.parts and '\\' not in member.name
                    and path.as_posix() not in seen and not member.issparse()
                    and (member.isfile() or member.isdir()) and member.size >= 0,
                    'unsafe_tar_member')
            total += member.size
            require(total <= maximum, 'archive_too_large')
            seen.add(path.as_posix())
            entries.append((member, path))
        for member, relative in entries:
            target = destination.joinpath(*relative.parts)
            if member.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
            else:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with stream.extractfile(member) as source, target.open('xb') as output:
                    shutil.copyfileobj(source, output, MIB)


def sqlite_probe(path, required_table=None):
    """Verify a restored scratch DB and roll back a concrete write, not production."""
    require(path.is_file() and not path.is_symlink(), 'sqlite_missing')
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=5)) as connection:
        connection.execute('PRAGMA trusted_schema=OFF')
        require(connection.execute('PRAGMA integrity_check').fetchall() == [('ok',)], 'sqlite_integrity_failed')
        if required_table:
            require(connection.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',
                                       ('table', required_table)).fetchone() == (1,), 'sqlite_schema_invalid')
        require(not connection.execute('PRAGMA foreign_key_check').fetchone(), 'sqlite_foreign_key_failed')
        connection.execute('BEGIN IMMEDIATE')
        try:
            connection.execute('CREATE TABLE "__seven_restore_probe__"(value TEXT)')
            connection.execute('INSERT INTO "__seven_restore_probe__" VALUES (?)', ('ok',))
            require(connection.execute('SELECT value FROM "__seven_restore_probe__"').fetchall() == [('ok',)])
        finally:
            connection.rollback()
        require(not connection.execute('SELECT 1 FROM sqlite_master WHERE name=?',
                                       ('__seven_restore_probe__',)).fetchone(), 'sqlite_rollback_failed')


def verify_plain(service, plaintext, work, source_digest):
    """Use the existing service-specific restore contracts in disposable scratch."""
    _, maximum, is_tar = SERVICES[service]
    if service == 'portal':
        portal = module('seven_portal_restore', HERE / 'portal-backup-restore-check.py')
        restored = work / 'restored'
        restored.mkdir(mode=0o700)
        portal.extract_safe(plaintext, restored)
        require(portal.read_pairs(restored / 'manifest.txt') == {
            'source_runtime': 'k3s-pvc', 'source_digest': source_digest}, 'portal_manifest_mismatch')
        require(portal.source_digest(restored / 'data') == source_digest, 'restored_digest_mismatch')
        sqlite_probe(restored / 'data/portal-web-state/homeops.sqlite3')
    elif is_tar:
        verifier = module('seven_' + service.replace('-', '_'), HERE / (service.split('-')[0] + '-pvc-backup-verify.py'))
        restored = work / 'restored'
        extract_regular_tar(plaintext, restored, maximum)
        require(verifier.tree_digest(restored) == source_digest, 'restored_digest_mismatch')
        if service == 'crawler-worker':
            verifier.check_crawler_data(restored)
        else:
            verifier.check_sqlite(restored)
            sqlite_probe(restored / verifier.DB_NAME, 'books' if service == 'book-memo' else 'videos')
    elif service == 'trade-results':
        verifier = module('seven_trade_restore', HERE / 'trade-results-recovery.py')
        verifier.verify(plaintext)
    elif service == 'car-care':
        verifier = module('seven_car_restore', ROOT / 'car-care-worker/tools/backup.py')
        verifier.inspect_database(plaintext)
        sqlite_probe(plaintext)
    else:
        verifier = module('seven_homeops_restore', HERE / 'homeops-ledger-backup.py')
        verifier.verify(plaintext)


def worker(service, work, source_digest, namespace_fd):
    # This worker is invoked only for files named 'plain' in an owned tmpfs
    # scratch directory. It cannot be pointed at a live DB or arbitrary command.
    enforce_isolation(namespace_fd)
    private_directory(work)
    require(work.parent == MEMORY and work.name.startswith('seven-restore-'), 'unsafe_worker_directory')
    require(service in SERVICES, 'unknown_service')
    _, limit, is_tar = SERVICES[service]
    require(bool(HASH.fullmatch(source_digest)) if is_tar else source_digest == '-', 'invalid_digest')
    plaintext = work / 'plain'
    with private_file(plaintext, ciphertext_limit(limit) if is_tar else limit):
        pass
    # Modules use sibling contracts and temporary files; never inherit the
    # application's environment or PYTHONPATH. Force all temporary files to tmpfs.
    sys.path.insert(0, str(HERE))
    tempfile.tempdir = str(work)
    verify_plain(service, plaintext, work, source_digest if is_tar else None)


def restore_one(service, directory, identity, entry, namespace_fd):
    filename, maximum, is_tar = SERVICES[service]
    deadline = time.monotonic() + MAX_STAGE_SECONDS
    with tempfile.TemporaryDirectory(prefix='seven-restore-', dir=MEMORY) as scratch:
        work = Path(scratch)
        ciphertext, plaintext = work / 'ciphertext', work / 'plain'
        copy_verified(directory / filename, ciphertext, entry['artifact_digest'], ciphertext_limit(maximum), deadline)
        decrypt(ciphertext, plaintext, identity, work, ciphertext_limit(maximum) if is_tar else maximum, deadline)
        ciphertext.unlink()
        try:
            subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--worker',
                            service, str(work), entry.get('source_digest', '-'), str(namespace_fd)],
                           pass_fds=(namespace_fd,),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           cwd=work, env={'PATH': '/usr/bin:/bin', 'HOME': str(work), 'LANG': 'C.UTF-8',
                                          'TMPDIR': str(work)}, timeout=remaining(deadline), check=True,
                           preexec_fn=lambda: restrict_file_size(ciphertext_limit(maximum)))
        except (OSError, subprocess.SubprocessError):
            raise RestoreError('service_restore_failed') from None


def run(directory, identity, mode, *, go=False, clock=utc_now, namespace_fd=None):
    start, started_elapsed = clock(), time.monotonic()
    report = {'schema_version': 1, 'mode': mode, 'scope': 'staged_encrypted_data_only',
              'source_provenance': 'operator_staged_not_remote_authenticated',
              'status': 'failed', 'started_at': utc_text(start), 'stages': [],
              'full_host_rto': {'status': 'not_measured', 'missing_stages': list(MISSING_RTO_STAGES)},
              'rpo': {'status': 'not_measured', 'basis': 'operator_supplied_backup_timestamps_not_loss_boundary'}}
    try:
        private_directory(directory)
        backups = read_manifest(directory, start, mode)
        for service, (name, maximum, _) in SERVICES.items():
            with private_file(directory / name, ciphertext_limit(maximum)):
                pass
        if go:
            enforce_isolation(namespace_fd)
            require(identity is not None and identity.is_absolute(), 'identity_required')
            native_identity(identity)
        for service, entry in backups.items():
            began, elapsed = clock(), time.monotonic()
            stage = {'service': service, 'backup_age_hours': entry['age_hours'],
                     'backup_fresh': entry['fresh'], 'started_at': utc_text(began), 'status': 'not_run'}
            if mode == 'periodic' and not entry['fresh']:
                stage.update(status='failed', reason='backup_stale')
            elif not go:
                stage['status'] = 'input_metadata_checked'
            else:
                try:
                    restore_one(service, directory, identity, entry, namespace_fd)
                    stage['status'] = 'restored_and_verified'
                except (OSError, RestoreError, ValueError, subprocess.SubprocessError):
                    stage.update(status='failed', reason='restore_failed')
            stage.update(completed_at=utc_text(clock()), elapsed_seconds=round(time.monotonic() - elapsed, 3))
            report['stages'].append(stage)
        if all(stage['status'] == ('restored_and_verified' if go else 'input_metadata_checked')
               for stage in report['stages']):
            report['status'] = 'success' if go else 'preflight_ready_not_restored'
    except (OSError, RestoreError, ValueError, TypeError, KeyError, OverflowError):
        report['reason'] = 'preflight_failed'
    finally:
        report.update(completed_at=utc_text(clock()),
                      elapsed_seconds=round(time.monotonic() - started_elapsed, 3))
    return report


def launch_isolated(staging, identity, mode):
    """Create and verify a new namespace without relying on root/foreign PIDs."""
    try:
        require(identity is not None and identity.is_absolute(), 'identity_required')
        anchor = os.open('/proc/self/ns/net', os.O_RDONLY)
        try:
            result = subprocess.run(['/usr/bin/unshare', '-Urn', sys.executable, '-I', '-B',
                                     str(Path(__file__).resolve()), '--staging', str(staging),
                                     '--identity', str(identity), '--mode', mode, '--go',
                                     '--namespace-fd', str(anchor)],
                                    pass_fds=(anchor,), stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                    env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'},
                                    timeout=7 * MAX_STAGE_SECONDS + 60)
        finally:
            os.close(anchor)
        report = json.loads(result.stdout)
        require(isinstance(report, dict) and report.get('status') in ('success', 'failed'), 'invalid_child_report')
        return report, result.returncode
    except (OSError, RestoreError, ValueError, subprocess.SubprocessError):
        return {'schema_version': 1, 'mode': mode, 'scope': 'staged_encrypted_data_only', 'status': 'failed',
                'reason': 'isolation_launcher_failed', 'stages': [],
                'full_host_rto': {'status': 'not_measured', 'missing_stages': list(MISSING_RTO_STAGES)},
                'rpo': {'status': 'not_measured'}}, 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    os.umask(0o077)
    if argv and argv[0] == '--worker':
        try:
            require(len(argv) == 5)
            worker(argv[1], Path(argv[2]), argv[3], int(argv[4]))
            return 0
        except Exception:
            # No private DB content, internal path, file names or command output.
            return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--staging', required=True, type=Path)
    parser.add_argument('--identity', type=Path, help='existing private age identity file; never its contents')
    parser.add_argument('--mode', choices=('periodic', 'rehearsal'), default='periodic')
    parser.add_argument('--go', action='store_true', help='perform decryption and isolated data checks')
    parser.add_argument('--namespace-fd', type=int, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.go and args.namespace_fd is None:
        report, code = launch_isolated(args.staging, args.identity, args.mode)
        print(json.dumps(report, ensure_ascii=True, sort_keys=True, allow_nan=False))
        return code
    report = run(args.staging, args.identity, args.mode, go=args.go, namespace_fd=args.namespace_fd)
    print(json.dumps(report, ensure_ascii=True, sort_keys=True, allow_nan=False))
    return 0 if report['status'] in ('success', 'preflight_ready_not_restored') else 1


if __name__ == '__main__':
    raise SystemExit(main())
