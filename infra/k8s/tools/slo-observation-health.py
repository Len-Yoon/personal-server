#!/usr/bin/env python3
"""Read-only archive integrity monitoring; never creates or repairs archive files.

Verification runs in one bounded child, independently of scrapes. A preserved
search series is not evidence of full sample coverage or a calculated SLO.
"""
import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import select
import stat
import subprocess
import sys
import threading
import time
import zlib

SPEC = importlib.util.spec_from_file_location('observation_archive', Path(__file__).with_name('slo-observation-archive.py'))
ARCHIVE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ARCHIVE)
PREFIX = 'slo_observation_archive_'
FIELDS = frozenset(('present_days', 'stored_bytes', 'filesystem_available_bytes',
                    'latest_preserved_day_timestamp_seconds', 'partial_replica_days',
                    'search_series_unobserved_days', 'news_series_unobserved_days', 'required_days',
                    'missing_required_days', 'unacknowledged_missing_required_days'))
LATEST_FIELDS = frozenset(('latest_partial', 'latest_replica_unknown_samples',
                           'latest_search_unobserved', 'latest_news_unobserved', 'latest_minor_news_gap',
                           'latest_planned_reboot_gap'))


def latest_coverage(rows):
    if not rows:
        return {}
    summary = max(rows, key=lambda row: row['date'])['summary']
    unknown = summary['samples']['unknown']
    search = summary['search_archive']['status'] != 'preserved'
    news = summary['news_archive']['status'] != 'preserved'
    return {'latest_planned_reboot_gap': int(summary.get('planned_reboot_gap', False)),
            'latest_partial': int(bool(unknown or search or news)),
            'latest_minor_news_gap': int(ARCHIVE.minor_news_gap(summary)),
            'latest_replica_unknown_samples': unknown,
            'latest_search_unobserved': int(search),
            'latest_news_unobserved': int(news)}


def acknowledged_days(window, required_from, today):
    if window is None:
        return frozenset()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}\.\.\d{4}-\d{2}-\d{2}', window):
        raise ValueError('invalid_acknowledged_window')
    start, end = map(date.fromisoformat, window.split('..'))
    if not required_from <= start <= end < today or (end - start).days >= ARCHIVE.RETENTION_DAYS:
        raise ValueError('invalid_acknowledged_window')
    return frozenset(start + timedelta(days=offset) for offset in range((end - start).days + 1))


class ConcurrentChange(RuntimeError):
    """The immutable directory changed while being observed; retry next cycle."""


def open_readonly(path):
    # Never flock: the production writer takes LOCK_EX|LOCK_NB with no retry.
    # Its files are immutable, atomically published and cooperatively pruned.
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    lock = None
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError('unsafe_archive')
        marker = os.open('.owner', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        try:
            ARCHIVE.regular(marker)
            if os.read(marker, len(ARCHIVE.MARKER) + 1) != ARCHIVE.MARKER:
                raise ValueError('unsafe_archive')
        finally:
            os.close(marker)
        lock = os.open('.lock', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        ARCHIVE.regular(lock)
        return directory, lock
    except BaseException:
        if lock is not None:
            os.close(lock)
        os.close(directory)
        raise


def fingerprint(directory, path):
    info = os.fstat(directory)
    current = os.stat(path, follow_symlinks=False)
    if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
        raise ConcurrentChange()
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns


def pending_publication(directory):
    names = os.listdir(directory)
    pending = [n for n in names if re.fullmatch(r'\.pending-[a-f0-9]{32}', n)]
    if len(names) > 66 or any(n not in ('.owner', '.lock') and not ARCHIVE.NAME.fullmatch(n) and n not in pending for n in names):
        raise ValueError('unexpected_files')
    for name in pending:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        age = time.time() - info.st_mtime
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or info.st_nlink not in (1, 2) or info.st_size > ARCHIVE.LIMIT + 65536 or not 0 <= age <= 200):
            raise ValueError('invalid_pending')
    if pending:
        raise ConcurrentChange()


def snapshot(path, *, required_from, acknowledged_window=None, today=None, now=None, verified=None):
    now = now or (datetime.combine(today, datetime.min.time(), timezone.utc) + timedelta(hours=12)
                  if today else datetime.now(timezone.utc))
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError('UTC_clock_required')
    today = now.date()
    if type(required_from) is not date or required_from > today:
        raise ValueError('invalid_retention_start')
    acknowledged = acknowledged_days(acknowledged_window, required_from, today)
    directory, lock = open_readonly(path)
    try:
        before = fingerprint(directory, path)
        error = None
        try:
            pending_publication(directory)
            rows = ARCHIVE.entries(directory, today, verified=verified)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, EOFError, zlib.error, ConcurrentChange) as caught:
            error = caught
        try:
            after = fingerprint(directory, path)
        except OSError:
            raise ConcurrentChange() from None
        if after != before:
            raise ConcurrentChange() from None
        if error is not None:
            raise error
        fs = os.fstatvfs(directory)
        latest = max((datetime.combine(r['date'], datetime.min.time(), timezone.utc).timestamp()
                      for r in rows), default=0)
        first = max(required_from, today - timedelta(days=ARCHIVE.RETENTION_DAYS))
        last = (now - timedelta(seconds=2700)).date() - timedelta(days=1)
        wanted = {first + timedelta(days=i) for i in range(max(0, (last - first).days + 1))}
        observed = {r['date'] for r in rows}
        missing = wanted - observed
        return {**latest_coverage(rows), 'present_days': len(rows), 'stored_bytes': sum(r['bytes'] for r in rows),
                'filesystem_available_bytes': fs.f_bavail * fs.f_frsize,
                'latest_preserved_day_timestamp_seconds': latest,
                'partial_replica_days': sum(bool(r['summary']['samples']['unknown']) for r in rows),
                'search_series_unobserved_days': sum(r['summary']['search_archive']['status'] != 'preserved' for r in rows),
                'news_series_unobserved_days': sum(r['summary']['news_archive']['status'] != 'preserved' for r in rows),
                'required_days': len(wanted), 'missing_required_days': len(missing),
                'unacknowledged_missing_required_days': len(missing - acknowledged)}
    finally:
        os.close(lock)
        os.close(directory)


VERIFICATION_TIMEOUT_SECONDS = 60


def check_output(raw):
    if len(raw) > 4096 or not raw.endswith(b'\n'):
        return 'invalid', None
    if raw == b'{"status":"busy"}\n':
        return 'busy', None
    values = json.loads(raw)
    if not isinstance(values, dict):
        return 'invalid', None
    expected = FIELDS | LATEST_FIELDS if values.get('present_days') else FIELDS
    if set(values) != expected or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in values.values()):
        return 'invalid', None
    return 'verified', values


def verification_loop(path, required_from, acknowledged_window):
    verified = {}
    while sys.stdin.buffer.read(1) == b'?':
        try:
            values = snapshot(path, required_from=required_from,
                              acknowledged_window=acknowledged_window, verified=verified)
        except ConcurrentChange:
            verified.clear()
            values = {'status': 'busy'}
        # A single atomic pipe write. Errors escape to main and end this child.
        os.write(1, (json.dumps(values, separators=(',', ':'), allow_nan=False) + '\n').encode())


class Verifier:
    """Keep summaries private to one killable child between scheduled checks."""
    def __init__(self, path, required_from, acknowledged_window=None):
        self.command = [sys.executable, '-B', str(Path(__file__).resolve()), '--verification-loop',
                        '--directory', str(path), '--required-from', required_from.isoformat()]
        if acknowledged_window is not None:
            self.command.extend(('--acknowledged-missing-window', acknowledged_window))
        self.child = None

    def close(self):
        if self.child is not None:
            with self.child:
                self.child.kill()
            self.child = None

    def read(self):
        try:
            if self.child is None or self.child.poll() is not None:
                self.close()
                self.child = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                              stderr=subprocess.PIPE, bufsize=0)
            self.child.stdin.write(b'?')
            streams = [self.child.stdout, self.child.stderr]
            ready, _, _ = select.select(streams, [], [], VERIFICATION_TIMEOUT_SECONDS)
            if not ready:
                status, values = 'timeout', None
            elif self.child.stderr in ready or self.child.poll() is not None:
                status, values = 'invalid', None
            else:
                status, values = check_output(self.child.stdout.read(4097))
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            status, values = 'invalid', None
        if status not in ('verified', 'busy'):
            self.close()
        return status, values


def worker(path, required_from, *, acknowledged_window=None):
    verifier = Verifier(path, required_from, acknowledged_window)
    try:
        return verifier.read()
    finally:
        verifier.close()


class Collector:
    def __init__(self, path, required_from, *, reader=worker, clock=time.time):
        self.path, self.required_from, self.reader, self.clock = path, required_from, reader, clock
        self.lock = threading.Lock()
        self.running = threading.Lock()
        self.values = {}
        self.success = self.busy = self.timed_out = self.last_attempt = self.last_verified = 0
        self.last_duration = 0

    def refresh(self):
        # Concurrent scrapes never create parallel whole-archive verification.
        if not self.running.acquire(blocking=False):
            return
        try:
            started = time.monotonic()
            status, values = self.reader(self.path, self.required_from)
            duration = time.monotonic() - started
            with self.lock:
                self.last_attempt = self.clock()
                self.last_duration = duration
                self.timed_out = int(status == 'timeout')
                self.busy = int(status == 'busy')
                if status == 'verified':
                    self.values = values
                    self.last_verified = self.last_attempt
                    self.success = 1
                elif status != 'busy':
                    self.success = 0
                    self.values = {}
        finally:
            self.running.release()

    def render(self):
        with self.lock:
            values = dict(self.values, verification_success=self.success, verification_busy=self.busy,
                          verification_timed_out=self.timed_out,
                          last_verification_duration_seconds=self.last_duration,
                          last_verification_attempt_timestamp_seconds=self.last_attempt,
                          last_verified_timestamp_seconds=self.last_verified,
                          quota_bytes=ARCHIVE.QUOTA, reserve_bytes=ARCHIVE.RESERVE)
        return ''.join(f'# TYPE {PREFIX}{key} gauge\n{PREFIX}{key} {value}\n'
                       for key, value in sorted(values.items())).encode('ascii')


def serve(path, required_from, port=9091, *, acknowledged_window=None):
    verifier = Verifier(path, required_from, acknowledged_window)
    collector = Collector(path, required_from, reader=lambda *_: verifier.read())
    stopped = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        # Fixed numerical metrics only. Never echo URI, filesystem or errors.
        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path not in ('/metrics', '/health', '/ready'):
                self.send_error(404)
                return
            data = collector.render() if self.path == '/metrics' else b'ok\n'
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; version=0.0.4; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    def refresh_loop():
        try:
            while not stopped.is_set():
                collector.refresh()
                stopped.wait(300)
        finally:
            verifier.close()

    class BoundedServer(HTTPServer):
        def handle_error(self, *_args):
            pass

        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(3)
            return connection, address

    server = BoundedServer(('0.0.0.0', port), Handler)
    server.timeout = 5
    threading.Thread(target=refresh_loop, daemon=True).start()
    try:
        server.serve_forever()
    finally:
        stopped.set()
        server.server_close()


def code_mount(path, name, target):
    source = path.read_text(encoding='utf-8')
    digest = hashlib.sha256(source.encode()).hexdigest()
    ref = name + '-' + digest[:16]
    code = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'immutable': True,
            'metadata': {'name': ref, 'namespace': 'monitoring',
                         'annotations': {'personal-server/code-sha256': digest}},
            'data': {path.name: source}}
    volume = {'name': name, 'configMap': {'name': ref, 'defaultMode': 0o444}}
    mount = {'name': name, 'mountPath': target + '/' + path.name, 'subPath': path.name, 'readOnly': True}
    return code, volume, mount


def archive_mounts():
    code, volume, mount = code_mount(Path(__file__).with_name('slo-observation-archive.py'),
                                     'slo-archive-code', '/opt/observations')
    events = {'name': 'planned-reboots', 'configMap': {'name': 'slo-planned-reboots', 'optional': True}}
    directory = {'name': 'planned-reboots', 'mountPath': '/var/run/slo-reboots', 'readOnly': True}
    return code, [volume, events], [mount, directory]


def job_patches():
    # Strategic merge only. Never replace live schedules, images, PVCs or credentials.
    archive, volumes, mounts = archive_mounts()
    daily, volume, mount = code_mount(Path(__file__).resolve().parents[3] / 'sre-telegram-relay/app/daily_check.py',
                                      'slo-daily-check-code', '/app/app')

    def patch(container, volumes, mounts):
        pod = {'containers': [{'name': container, 'volumeMounts': mounts}], 'volumes': volumes}
        return {'spec': {'jobTemplate': {'spec': {'template': {'spec': pod}}}}}

    return {'configMaps': [archive, daily], 'patches': {
        'slo-observation-archive': patch('archive', volumes, mounts),
        'backup-notification-check': patch('check', [volume], [mount])}}


def render(image, required_from, *, acknowledged_window=None):
    # Source-bound immutable code CM keeps the already scanned collector image
    # unchanged. No workflow/build allowlist or production CronJob is edited.
    import yaml
    if not re.fullmatch(r'docker\.io/library/personal-server-slo-observation-archive@sha256:[a-f0-9]{64}', image):
        raise ValueError('immutable_archive_image_required')
    today = datetime.now(timezone.utc).date()
    if type(required_from) is not date or required_from > today:
        raise ValueError('invalid_retention_start')
    acknowledged_days(acknowledged_window, required_from, today)
    source = Path(__file__).read_text(encoding='utf-8')
    sha = hashlib.sha256(source.encode('utf-8')).hexdigest()
    name = 'slo-observation-health-code-' + sha[:16]
    docs = list(yaml.safe_load_all((Path(__file__).resolve().parents[1] / 'slo-evidence/archive/health-monitor.yaml').read_text()))
    deployment = next(d for d in docs if d['kind'] == 'Deployment')
    template = deployment['spec']['template']
    template['metadata']['annotations'] = {'personal-server/health-code-sha256': sha}
    pod = template['spec']
    pod['containers'][0]['image'] = image
    pod['containers'][0]['args'] = ['--directory', '/archive/observations', '--required-from', required_from.isoformat()]
    if acknowledged_window is not None:
        pod['containers'][0]['args'].extend(('--acknowledged-missing-window', acknowledged_window))
    pod['containers'][0]['volumeMounts'].append({'name': 'health-code', 'mountPath': '/opt/observations/slo-observation-health.py', 'subPath': 'slo-observation-health.py', 'readOnly': True})
    pod['volumes'].append({'name': 'health-code', 'configMap': {'name': name, 'defaultMode': 0o444}})
    code = {'apiVersion': 'v1', 'kind': 'ConfigMap', 'immutable': True,
            'metadata': {'name': name, 'namespace': 'monitoring', 'annotations': {'personal-server/health-code-sha256': sha}},
            'data': {'slo-observation-health.py': source}}
    archive, volumes, mounts = archive_mounts()
    pod['volumes'].extend(volumes)
    pod['containers'][0]['volumeMounts'].extend(mounts)
    return {'apiVersion': 'v1', 'kind': 'List', 'items': [code, archive, *docs]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--snapshot', action='store_true')
    mode.add_argument('--verification-loop', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--render', action='store_true')
    parser.add_argument('--job-patches', action='store_true')
    parser.add_argument('--image')
    parser.add_argument('--required-from')
    parser.add_argument('--acknowledged-missing-window', metavar='YYYY-MM-DD..YYYY-MM-DD')
    args = parser.parse_args(argv)
    try:
        if args.job_patches:
            if any((args.render, args.directory, args.snapshot, args.verification_loop, args.image, args.required_from, args.acknowledged_missing_window)):
                raise ValueError('invalid_arguments')
            print(json.dumps(job_patches(), sort_keys=True))
            return 0
        required_from = date.fromisoformat(args.required_from)
        if required_from.isoformat() != args.required_from:
            raise ValueError('invalid_retention_start')
        if args.render:
            if args.directory or args.snapshot or args.verification_loop or not args.image:
                raise ValueError('invalid_arguments')
            print(json.dumps(render(args.image, required_from, acknowledged_window=args.acknowledged_missing_window),
                             sort_keys=True))
            return 0
        if args.directory is None or args.image:
            raise ValueError('invalid_arguments')
        if args.verification_loop:
            verification_loop(args.directory, required_from, args.acknowledged_missing_window)
        elif args.snapshot:
            result = snapshot(args.directory, required_from=required_from,
                              acknowledged_window=args.acknowledged_missing_window)
            print(json.dumps(result, separators=(',', ':'), allow_nan=False))
        else:
            acknowledged_days(args.acknowledged_missing_window, required_from, datetime.now(timezone.utc).date())
            serve(args.directory, required_from, acknowledged_window=args.acknowledged_missing_window)
        return 0
    except ConcurrentChange:
        print('{"status":"busy"}')
        return 3
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, EOFError, zlib.error):
        print('{"status":"invalid"}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
