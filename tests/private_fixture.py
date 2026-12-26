"""Create synthetic test inputs with owner-only access, even under a permissive umask."""
import os


def write_fixture(path, contents, *, executable=False):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    mode = 0o700 if executable else 0o600
    with os.fdopen(os.open(path, flags, mode), "w", encoding="utf-8") as stream:
        stream.write(contents)
