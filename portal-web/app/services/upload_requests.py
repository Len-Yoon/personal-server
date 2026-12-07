import hashlib
import json
import os
import re
import secrets
import time


_LEDGER = ".upload-requests.json"
_MAX_RECORDS = 512
_MAX_SIZE = 256 * 1024
_LIFETIME = 86400
_ID = re.compile(r"([0-9]{10})-[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_TEMP = re.compile(r"\.upload-requests-[0-9a-f]{16}\.tmp")


class UploadRequestConflict(ValueError):
    pass


class UploadRequestUnavailable(RuntimeError):
    pass


def is_private_file(name):
    return name == _LEDGER or _TEMP.fullmatch(name) is not None


def validate(request_id):
    match = _ID.fullmatch(request_id)
    now = time.time()
    if not match or not now - _LIFETIME < int(match[1]) <= now + 300:
        raise ValueError("업로드 요청이 만료됐거나 올바르지 않습니다.")


def fingerprint(path, uploads, *, chunk_size, file_limit, batch_limit):
    files = []
    total = 0
    for upload in uploads:
        digest = hashlib.sha256()
        size = 0
        start = upload.file.tell()
        try:
            while chunk := upload.file.read(chunk_size):
                size += len(chunk)
                total += len(chunk)
                if size > file_limit:
                    raise ValueError(f"파일은 {file_limit // chunk_size}MB 이하만 업로드할 수 있습니다.")
                if total > batch_limit:
                    raise ValueError(f"일괄 업로드 파일의 합계는 {batch_limit // chunk_size}MB 이하만 허용됩니다.")
                digest.update(chunk)
        finally:
            upload.file.seek(start)
        files.append((upload.filename, size, digest.hexdigest()))
    raw = json.dumps([path, files], ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _check_records(records):
    if not isinstance(records, dict) or len(records) > _MAX_RECORDS:
        raise UploadRequestUnavailable("업로드 요청 기록을 확인할 수 없습니다.")
    for key, record in records.items():
        if (not isinstance(key, str) or not _ID.fullmatch(key)
                or not isinstance(record, dict)
                or not isinstance(record.get("signature"), str) or not _DIGEST.fullmatch(record["signature"])
                or record.get("status") not in ("pending", "failed", "saved")
                or (record["status"] == "saved" and (type(record.get("count")) is not int or record["count"] < 1))):
            raise UploadRequestUnavailable("업로드 요청 기록을 확인할 수 없습니다.")


def status(records, request_id):
    _check_records(records)
    record = records.get(request_id)
    if record is None:
        return {"status": "missing"}
    state = record["status"]
    if state == "saved":
        return {"status": state, "count": record["count"]}
    return {"status": state}


def prior_count(records, request_id, signature):
    validate(request_id)
    _check_records(records)
    record = records.get(request_id)
    if record:
        if record["signature"] != signature:
            raise UploadRequestConflict("이 요청에 처음 선택한 파일과 폴더를 사용해주세요.")
        if record["status"] == "saved":
            return record["count"]
        if record["status"] == "pending":
            raise UploadRequestUnavailable("저장 결과 확인이 끝나지 않았습니다.")
    cutoff = time.time() - _LIFETIME
    for key in list(records):
        if int(key.split("-", 1)[0]) <= cutoff:
            del records[key]
    if request_id not in records and len(records) >= _MAX_RECORDS:
        raise UploadRequestUnavailable("업로드 요청을 잠시 후 다시 시도해주세요.")
    return None


def read_local(root_fd):
    try:
        fd = os.open(_LEDGER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root_fd)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as source:
        raw = source.read(_MAX_SIZE + 1)
    try:
        records = json.loads(raw)
        if len(raw) > _MAX_SIZE or not isinstance(records, dict):
            raise ValueError
        return records
    except (ValueError, UnicodeError) as error:
        raise UploadRequestUnavailable("업로드 요청 기록을 확인할 수 없습니다.") from error


def write_local(root_fd, records):
    name = f".upload-requests-{secrets.token_hex(8)}.tmp"
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600, dir_fd=root_fd)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(records, output, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, _LEDGER, src_dir_fd=root_fd, dst_dir_fd=root_fd)
        os.fsync(root_fd)
    finally:
        try:
            os.unlink(name, dir_fd=root_fd)
        except FileNotFoundError:
            pass
