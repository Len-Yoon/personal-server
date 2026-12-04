"""Isolated PDFium worker. Its only output is page count and PNG pixels."""

import math
import resource
import struct
import sys
import zlib


MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_OUTPUT_BYTES = 6 * 1024 * 1024
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_DIMENSION = 1280


def _png_chunk(kind, contents):
    return struct.pack(">I", len(contents)) + kind + contents + struct.pack(">I", zlib.crc32(kind + contents))


def _png(bitmap):
    width, height = bitmap.width, bitmap.height
    if not (0 < width <= MAX_DIMENSION and 0 < height <= MAX_DIMENSION):
        raise ValueError("Invalid PDF bitmap dimensions")
    pixels = memoryview(bitmap.buffer).cast("B")
    rows = b"".join(b"\x00" + pixels[row:row + width * 3].tobytes()
                    for row in range(0, height * bitmap.stride, bitmap.stride))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return PNG_SIGNATURE + _png_chunk(b"IHDR", header) + _png_chunk(b"IDAT", zlib.compress(rows)) + _png_chunk(b"IEND", b"")


def main():
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_OUTPUT_BYTES, MAX_OUTPUT_BYTES))
    if sys.platform == "linux":
        memory_limit = 96 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))

    import pypdfium2 as pdfium

    data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        return 1
    document = pdfium.PdfDocument(data)
    try:
        page_count = len(document)
        page_index = int(sys.argv[1]) - 1
        if not 0 <= page_index < page_count:
            return 2
        # Render static page content. Never initialize PDF forms or actions.
        page = document[page_index]
        width, height = page.get_size()
        if not (math.isfinite(width) and math.isfinite(height) and min(width, height) > 0):
            return 1
        bitmap = page.render(
            scale=(MAX_DIMENSION - 1) / max(width, height),
            draw_annots=False, may_draw_forms=False, limit_image_cache=True,
            force_bitmap_format=pdfium.raw.FPDFBitmap_BGR, rev_byteorder=True,
        )
        sys.stdout.buffer.write(struct.pack(">I", page_count) + _png(bitmap))
        return 0
    finally:
        document.close()


if __name__ == "__main__":
    sys.exit(main())
