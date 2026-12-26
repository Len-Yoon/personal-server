"""Stream only manifest-bound frozen files over an authenticated transport."""
from contextlib import contextmanager
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile

from ha_runtime import seven_capture
from ha_runtime.seven_migration import HEX, json_payload, read_verified

from .legacy_writers import TransitionBlocked, _need


MAGIC = b"N100HA-FROZEN-1\n"
END = b"N100HA-END-1\n"
MAX_METADATA = 32 * 1024 * 1024
MAX_ARTIFACT = 1024 * 1024 * 1024
NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,149}\Z")


def _entry(value, names, maximum):
    _need(type(value) is dict and set(value) == {"file", "sha256", "bytes"},
          "frozen_transport_descriptor_invalid")
    name, digest, size = value["file"], value["sha256"], value["bytes"]
    # All send, receive and restore paths consume the same validated snapshot.
    # Never join a path directly from the mutable wire descriptor.
    match = NAME.fullmatch(name) if type(name) is str else None
    if not match or os.path.basename(name) != name:
        raise TransitionBlocked("frozen_transport_descriptor_invalid")
    leaf = match.group(0)
    _need(leaf not in names and type(digest) is str and HEX.fullmatch(digest)
          and type(size) is int and 0 <= size <= maximum,
          "frozen_transport_descriptor_invalid")
    names.add(leaf)
    return {"file": leaf, "sha256": digest, "bytes": size}


def _catalog(raw, metadata):
    manifest = json_payload(raw)
    artifacts = manifest["artifacts"]
    _need(type(artifacts) is dict and 1 <= len(artifacts) <= 20000, "frozen_transport_catalog_invalid")
    names = {"manifest.json"}
    freeze = json_payload(metadata(_entry(manifest["freeze_receipt"], names, MAX_METADATA)))
    audit = json_payload(metadata(_entry(freeze["capture_audit"], names, MAX_METADATA)))
    evidence = audit["evidence"]
    _need(type(evidence) is dict and set(evidence) == {"runtime", "writer_graph", "writer_closure", "dispositions"},
          "frozen_transport_catalog_invalid")
    return ([_entry(evidence[key], names, MAX_METADATA) for key in sorted(evidence)]
            + [_entry(artifacts[key], names, MAX_ARTIFACT) for key in sorted(artifacts)])


def _manifest_digest(expected):
    _need(type(expected) is str and HEX.fullmatch(expected), "frozen_transport_manifest_unbound")
    return expected


def _read(stream, size):
    value = stream.read(size)
    _need(type(value) is bytes and len(value) == size, "frozen_transport_truncated")
    return value


def _rename_exclusive(fd, source, destination):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "linux" and hasattr(libc, "renameat2"):
        rename, flag = libc.renameat2, 1  # RENAME_NOREPLACE
    elif sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
        rename, flag = libc.renameatx_np, 4  # RENAME_EXCL
    else:
        raise TransitionBlocked("frozen_transport_exclusive_publish_unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(fd, os.fsencode(source), fd, os.fsencode(destination), flag):
        if ctypes.get_errno() in (errno.EEXIST, errno.ENOTEMPTY):
            raise TransitionBlocked("frozen_transport_destination_exists")
        raise TransitionBlocked("frozen_transport_exclusive_publish_failed")


def _publish(staging, target):
    fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _rename_exclusive(fd, staging.name, target.name)
        try:
            os.fsync(fd)
        except OSError:
            raise TransitionBlocked("frozen_transport_publish_unconfirmed") from None
    finally:
        os.close(fd)


def _source_files(root):
    """Resolve catalog keys against one directory listing, never against the filesystem."""
    with os.scandir(root) as children:
        return {child.name: root / child.name for child in children
                if NAME.fullmatch(child.name) and child.is_file(follow_symlinks=False)}


def _source_path(files, entry):
    path = files.get(entry["file"])
    _need(path is not None, "frozen_transport_source_missing")
    return path


def send_bundle(source, manifest_sha256, stream, *, wire_limit=None):
    """Send from a private directory into a blocking, buffered binary stream."""
    root = seven_capture.trusted(Path(source), directory=True)
    expected = _manifest_digest(manifest_sha256)
    files = _source_files(root)
    manifest = root / "manifest.json"
    raw = read_verified(manifest, expected, manifest.stat().st_size)
    stream.write(MAGIC)
    stream.write(struct.pack(">Q", len(raw)))
    stream.write(raw)
    written = len(MAGIC) + 8 + len(raw)

    def send_metadata(entry):
        nonlocal written
        value = read_verified(_source_path(files, entry), entry["sha256"], entry["bytes"])
        stream.write(value)
        written += len(value)
        return value

    entries = _catalog(raw, send_metadata)
    _need(wire_limit is None or written + sum(entry["bytes"] for entry in entries) + len(END) <= wire_limit,
          "frozen_transport_wire_size_invalid")
    for entry in entries:
        with tempfile.TemporaryFile(dir=root) as checked:
            read_verified(_source_path(files, entry), entry["sha256"], entry["bytes"], load=False, sink=checked)
            checked.seek(0)
            shutil.copyfileobj(checked, stream, 65536)
    stream.write(END)
    stream.flush()
    return expected


@contextmanager
def _new_file(directory_fd, name):
    # dir_fd anchors creation but does not itself reject absolute or nested paths.
    leaf = os.path.basename(name)
    if leaf != name or leaf in ("", ".", "..") or not NAME.fullmatch(leaf):
        raise TransitionBlocked("frozen_transport_descriptor_invalid")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    # Sequential transfer reserves a single name outside the catalog grammar.
    # Only a fully written, verified file may acquire a catalog name.
    pending = ".incoming"
    descriptor = os.open(pending, flags, 0o600, dir_fd=directory_fd)
    try:
        with os.fdopen(descriptor, "wb") as output:
            yield output
            output.flush()
            os.fsync(output.fileno())
        _rename_exclusive(directory_fd, pending, leaf)
    except BaseException:
        os.unlink(pending, dir_fd=directory_fd)
        raise


def _write_metadata(directory_fd, name, raw):
    with _new_file(directory_fd, name) as output:
        output.write(raw)


def receive_bundle(destination, manifest_sha256, stream, *, max_bytes, wire_bytes=None):
    """Verify every file before publishing a new private restore directory."""
    target = Path(destination)
    _need(target.is_absolute() and ".." not in target.parts and not os.path.lexists(target)
          and type(max_bytes) is int and max_bytes > 0, "frozen_transport_destination_invalid")
    seven_capture.trusted(target.parent, directory=True)
    expected = _manifest_digest(manifest_sha256)
    _need(_read(stream, len(MAGIC)) == MAGIC, "frozen_transport_version_invalid")
    (size,) = struct.unpack(">Q", _read(stream, 8))
    _need(0 < size <= min(MAX_METADATA, max_bytes), "frozen_transport_size_invalid")
    raw = _read(stream, size)
    _need(hashlib.sha256(raw).hexdigest() == expected, "frozen_transport_manifest_unbound")
    consumed = size
    with tempfile.TemporaryDirectory(prefix=".frozen-transfer-", dir=target.parent) as directory:
        staging = Path(directory)
        directory_fd = os.open(staging, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            _write_metadata(directory_fd, "manifest.json", raw)

            def receive_metadata(entry):
                nonlocal consumed
                consumed += entry["bytes"]
                _need(consumed <= max_bytes, "frozen_transport_size_invalid")
                data = _read(stream, entry["bytes"])
                _need(hashlib.sha256(data).hexdigest() == entry["sha256"], "frozen_transport_hash_mismatch")
                _write_metadata(directory_fd, entry["file"], data)
                return data

            entries = _catalog(raw, receive_metadata)
            remaining = sum(entry["bytes"] for entry in entries)
            _need(consumed + remaining <= max_bytes and remaining <= shutil.disk_usage(staging).free,
                  "frozen_transport_size_invalid")
            _need(wire_bytes is None or wire_bytes == consumed + remaining + len(MAGIC) + 8 + len(END),
                  "frozen_transport_wire_size_invalid")
            for entry in entries:
                digest = hashlib.sha256()
                with _new_file(directory_fd, entry["file"]) as output:
                    left = entry["bytes"]
                    while left:
                        chunk = _read(stream, min(left, 65536))
                        output.write(chunk)
                        digest.update(chunk)
                        left -= len(chunk)
                    _need(digest.hexdigest() == entry["sha256"], "frozen_transport_hash_mismatch")
            _need(_read(stream, len(END)) == END and not os.path.lexists(target), "frozen_transport_unconfirmed")
            os.fsync(directory_fd)
            before = os.fstat(directory_fd)
            _need(os.path.samestat(before, staging.lstat()), "frozen_transport_unconfirmed")
        finally:
            os.close(directory_fd)
        _publish(staging, target)
    return expected
