"""Bounded, read-only analysis of the visible file namespace."""
import fcntl
import hashlib
import os
import stat
import time
from collections import defaultdict
from contextlib import ExitStack, contextmanager

from app.services import file_management, file_store, ha_files


MAX_ENTRIES = 10000
MAX_DEPTH = 64
MAX_SECONDS = 5
MAX_HASH_BYTES = 256 * 1024 * 1024
MAX_RESULTS = 20


class AnalysisIncomplete(ValueError):
    """No complete, stable namespace measurement can be returned."""


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


@contextmanager
def _open_at(root, parts):
    descriptor = os.dup(root)
    try:
        for part in parts:
            child = (file_store._open_scanned_child_fd(descriptor, part)
                     if isinstance(part, os.DirEntry)
                     else file_store._open_child_fd(descriptor, part))
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def _check_deadline(deadline):
    if time.monotonic() >= deadline:
        raise AnalysisIncomplete('분석 시간이 초과되었습니다. 하위 폴더에서 다시 시도해주세요.')


def _local_entries(parts, deadline):
    records, folders, snapshots = [], [], {}
    # Keep directory-provided names, never cached file descriptors or stat results.
    # Reopening every file must not scan all its siblings again.
    scanned = {}

    def reopen_parts(path):
        return (scanned[path[:i]] for i in range(len(parts) + 1, len(path) + 1))

    visited = 0

    def visit(fd, prefix, depth):
        nonlocal visited
        _check_deadline(deadline)
        if depth > MAX_DEPTH:
            raise AnalysisIncomplete('폴더 깊이 한도를 초과했습니다. 하위 폴더를 선택해주세요.')
        snapshots[prefix] = _identity(os.fstat(fd))
        with os.scandir(fd) as entries:
            for entry in entries:
                visited += 1
                _check_deadline(deadline)
                if visited > MAX_ENTRIES:
                    raise AnalysisIncomplete('항목 수 한도를 초과했습니다. 하위 폴더를 선택해주세요.')
                if entry.name.startswith('.') or '\\' in entry.name:
                    continue
                info = entry.stat(follow_symlinks=False)
                path = prefix + (entry.name,)
                scanned[path] = entry
                if stat.S_ISDIR(info.st_mode):
                    with _open_at(fd, (entry,)) as child:
                        if _identity(os.fstat(child)) != _identity(info):
                            raise AnalysisIncomplete('분석 중 파일함이 변경되었습니다. 다시 시도해주세요.')
                        folders.append('/'.join(path))
                        visit(child, path, depth + 1)
                elif stat.S_ISREG(info.st_mode):
                    snapshots[path] = _identity(info)
                    records.append({'path': '/'.join(path), 'size': info.st_size})

    with file_store._open_storage_item('') as root, ExitStack() as stack:
        try:
            # Serialize expensive analyses and namespace mutations across workers.
            # A busy writer or another analysis never makes this request wait.
            fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AnalysisIncomplete('파일함이 사용 중입니다. 잠시 후 다시 시도해주세요.') from None
        try:
            folder = stack.enter_context(_open_at(root, parts))
            if not stat.S_ISDIR(os.fstat(folder).st_mode):
                raise NotADirectoryError('폴더 경로가 아닙니다.')
            visit(folder, parts, 0)

            sizes = defaultdict(list)
            for record in records:
                sizes[record['size']].append(record)
            candidates = [record for same_size in sizes.values() if len(same_size) > 1 for record in same_size]
            duplicate_complete = sum(record['size'] for record in candidates) <= MAX_HASH_BYTES
            if duplicate_complete:
                for record in candidates:
                    _check_deadline(deadline)
                    path = tuple(record['path'].split('/'))
                    with _open_at(folder, reopen_parts(path)) as fd:
                        if _identity(os.fstat(fd)) != snapshots[path]:
                            raise AnalysisIncomplete('분석 중 파일함이 변경되었습니다. 다시 시도해주세요.')
                        digest = hashlib.sha256()
                        remaining = record['size']
                        while remaining:
                            _check_deadline(deadline)
                            chunk = os.read(fd, min(file_store.CHUNK_SIZE, remaining))
                            if not chunk:
                                raise AnalysisIncomplete('분석 중 파일함이 변경되었습니다. 다시 시도해주세요.')
                            digest.update(chunk)
                            remaining -= len(chunk)
                        if os.read(fd, 1) or _identity(os.fstat(fd)) != snapshots[path]:
                            raise AnalysisIncomplete('분석 중 파일함이 변경되었습니다. 다시 시도해주세요.')
                        record['digest'] = digest.hexdigest()

            # Out-of-process changes do not necessarily take the application lock.
            # Verify the scanned files and directory namespace again before returning.
            for path, identity in snapshots.items():
                _check_deadline(deadline)
                with _open_at(folder, reopen_parts(path)) as fd:
                    if _identity(os.fstat(fd)) != identity:
                        raise AnalysisIncomplete('분석 중 파일함이 변경되었습니다. 다시 시도해주세요.')
            with _open_at(root, parts) as current_folder:
                if _identity(os.fstat(current_folder)) != snapshots[parts]:
                    raise AnalysisIncomplete('분석 중 파일함이 변경되었습니다. 다시 시도해주세요.')
            with file_store._open_storage_item('') as current_root:
                if _identity(os.fstat(current_root))[:2] != _identity(os.fstat(root))[:2]:
                    raise AnalysisIncomplete('분석 중 파일함이 변경되었습니다. 다시 시도해주세요.')
        finally:
            fcntl.flock(root, fcntl.LOCK_UN)
    return records, folders, duplicate_complete


def _ha_entries(scope):
    # The HA namespace records immutable, content-addressed objects. Logical
    # file sizes and the content hashes recorded at upload are authoritative.
    records, folders = [], []
    prefix = scope + '/' if scope else ''
    with ha_files._state() as state:
        ha_files._entry(state, scope, directory=True)
        for path, entry in state['entries'].items():
            if not path.startswith(prefix):
                continue
            parent = path.rpartition('/')[0]
            if parent and state['entries'].get(parent, {}).get('type') != 'folder':
                raise AnalysisIncomplete('폴더 구조를 확인할 수 없습니다.')
            if entry['type'] == 'folder':
                folders.append(path)
            else:
                records.append({'path': path, 'size': entry['size'], 'digest': entry['sha256']})
    return records, folders, True


def analyze(scope=''):
    parts = tuple(file_management._parts(scope, root=True))
    if len(parts) > MAX_DEPTH:
        raise ValueError('폴더 깊이 한도를 초과했습니다.')
    if ha_files.enabled():
        records, folders, duplicate_complete = _ha_entries(scope)
    else:
        records, folders, duplicate_complete = _local_entries(parts, time.monotonic() + MAX_SECONDS)

    prefix = scope + '/' if scope else ''
    totals = {path: 0 for path in folders if '/' not in path[len(prefix):]}
    duplicates = defaultdict(list)
    for record in records:
        relative = record['path'][len(prefix):]
        if '/' in relative:
            parent = prefix + relative.split('/', 1)[0]
            totals[parent] += record['size']
        if duplicate_complete and 'digest' in record:
            duplicates[(record['size'], record['digest'])].append(record['path'])
    duplicate_groups = [
        {'size': size, 'count': len(paths), 'paths': sorted(paths)[:MAX_RESULTS]}
        for (size, _), paths in duplicates.items() if len(paths) > 1
    ]
    duplicate_groups.sort(key=lambda group: (-group['size'], group['paths'][0]))
    return {
        'total_size': sum(record['size'] for record in records),
        'file_count': len(records), 'folder_count': len(folders),
        'folders': sorted(totals.items(), key=lambda item: (-item[1], item[0]))[:MAX_RESULTS],
        'direct_folder_count': len(totals),
        'largest_files': [{'path': item['path'], 'size': item['size']} for item in
                          sorted(records, key=lambda item: (-item['size'], item['path']))[:MAX_RESULTS]],
        'duplicate_groups': duplicate_groups[:MAX_RESULTS],
        'duplicate_group_count': len(duplicate_groups), 'duplicate_complete': duplicate_complete,
        'limit': MAX_RESULTS, 'ha_namespace': ha_files.enabled(),
    }
