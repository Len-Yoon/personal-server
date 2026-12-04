import base64
import os
import re
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import BoundedSemaphore

from app.services import file_preview_pdf, file_store, ha_files


MAX_TEXT_BYTES = 128 * 1024
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_PDF_PAGES = 10_000
_TEXT_SUFFIXES = {".txt", ".md", ".csv", ".tsv", ".log", ".json", ".yaml", ".yml", ".ini"}
_IMAGES = {
    ".png": ("image/png", (file_preview_pdf.PNG_SIGNATURE,)),
    ".jpg": ("image/jpeg", (b"\xff\xd8\xff",)),
    ".jpeg": ("image/jpeg", (b"\xff\xd8\xff",)),
    ".gif": ("image/gif", (b"GIF87a", b"GIF89a")),
    ".webp": ("image/webp", (b"RIFF",)),
}
_PDF_RENDERER = BoundedSemaphore()
_PDF_HEADER = re.compile(rb"%PDF-[12]\.[0-9](?:\r|\n)")
_BINARY_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


class PreviewUnavailable(ValueError):
    def __init__(self, message: str, status: int = 415):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Preview:
    text: str | None = None
    image_url: str | None = None
    page_count: int = 0


def read_bytes(path: str, maximum: int) -> bytes:
    if ha_files.enabled():
        return ha_files.read_preview_bytes(path, maximum)
    with file_store._open_storage_item(path) as descriptor:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise FileNotFoundError("파일을 찾을 수 없습니다.")
        if info.st_size > maximum:
            raise ha_files.PreviewSizeExceeded
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            payload = source.read(maximum + 1)
        if len(payload) > maximum:
            raise ha_files.PreviewSizeExceeded
        return payload


def load(path: str, page: int) -> Preview:
    if "\x00" in path:
        raise FileNotFoundError
    extension = Path(path).suffix.lower()
    if extension in _TEXT_SUFFIXES:
        data = read_bytes(path, MAX_TEXT_BYTES)
        try:
            contents = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise PreviewUnavailable("UTF-8 텍스트 파일만 미리 볼 수 있습니다.") from None
        if _BINARY_CONTROLS.search(contents):
            raise PreviewUnavailable("텍스트 파일 형식을 확인할 수 없습니다.")
        return Preview(text=contents)
    if extension == ".pdf":
        data = read_bytes(path, file_preview_pdf.MAX_INPUT_BYTES)
        if not _PDF_HEADER.match(data):
            raise PreviewUnavailable("PDF 파일 형식을 확인할 수 없습니다.")
        return _render_pdf(data, page)
    if extension in _IMAGES:
        data = read_bytes(path, MAX_IMAGE_BYTES)
        media_type, signatures = _IMAGES[extension]
        if not data.startswith(signatures) or (extension == ".webp" and data[8:12] != b"WEBP"):
            raise PreviewUnavailable("이미지 파일 형식을 확인할 수 없습니다.")
        return Preview(image_url=_data_url(media_type, data))
    raise PreviewUnavailable("이 파일 형식은 미리보기를 지원하지 않습니다.")


def _data_url(media_type: str, data: bytes) -> str:
    return f"data:{media_type};base64,{base64.b64encode(data).decode('ascii')}"


def _render_pdf(data: bytes, page: int) -> Preview:
    if not _PDF_RENDERER.acquire(blocking=False):
        raise PreviewUnavailable("다른 PDF를 미리 보는 중입니다. 잠시 후 다시 시도해주세요.", 503)
    try:
        with tempfile.TemporaryFile() as output:
            result = subprocess.run(
                [sys.executable, "-I", str(Path(file_preview_pdf.__file__).resolve()), str(page)],
                input=data, stdout=output, stderr=subprocess.DEVNULL, timeout=5,
                cwd=tempfile.gettempdir(), env={"PATH": os.defpath, "LANG": "C.UTF-8"},
            )
            output.seek(0)
            payload = output.read(file_preview_pdf.MAX_OUTPUT_BYTES + 1)
    except (OSError, subprocess.TimeoutExpired):
        raise PreviewUnavailable("PDF 미리보기를 만들 수 없습니다.", 503) from None
    finally:
        _PDF_RENDERER.release()
    if result.returncode == 2:
        raise PreviewUnavailable("해당 PDF 페이지를 찾을 수 없습니다.", 404)
    if (result.returncode or len(payload) > file_preview_pdf.MAX_OUTPUT_BYTES
            or not payload[4:].startswith(file_preview_pdf.PNG_SIGNATURE)):
        raise PreviewUnavailable("PDF 미리보기를 만들 수 없습니다.")
    page_count = int.from_bytes(payload[:4], "big")
    if not page <= page_count <= MAX_PDF_PAGES:
        raise PreviewUnavailable("PDF 미리보기를 만들 수 없습니다.")
    return Preview(image_url=_data_url("image/png", payload[4:]), page_count=page_count)
