#!/usr/bin/env python3
"""Check Dockerfile pins before pushing a branch."""

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


DOCKERFILE = "book-memo/Dockerfile"
RUNTIME = "book-memo/tools/container_runtime.py"
PIN = "DOCKERFILE_SHA"
BASE_IMAGES = "tests/dockerfile_base_images.json"
PREVIOUS_HOOK_SHA256 = "568654ce48c3d6d7f5e4e0af6e460d0c8c9b93ade64c8eb8bcc0d765fbf6eead"
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
FROM = re.compile(r"^[ \t]*FROM\s+(?:--platform=\S+\s+)?(?P<image>\S+)(?:\s+AS\s+\S+)?\s*$", re.I)
DOCKERFILE_PATH = re.compile(r"(?:[a-zA-Z0-9_-]+/)+Dockerfile\Z")


def git(*args):
    return subprocess.check_output(["git", *args], stdin=subprocess.DEVNULL)


def check(dockerfile, runtime, source):
    pins = [node.value for node in ast.parse(runtime).body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == PIN for target in node.targets)]
    if len(pins) != 1 or not isinstance(pins[0], ast.Constant):
        raise ValueError(f"{source}: expected one literal {PIN} in {RUNTIME}")
    actual = hashlib.sha256(dockerfile).hexdigest()
    if pins[0].value != actual:
        raise ValueError(f"{source}: set {PIN} in {RUNTIME} to '{actual}' and commit it with {DOCKERFILE}")


def check_base_images(read, source):
    expected = json.loads(read(BASE_IMAGES))
    if not isinstance(expected, dict) or not expected:
        raise ValueError(f"{source} has an invalid base image list in {BASE_IMAGES}")
    mismatches = []
    for path, images in expected.items():
        if (not DOCKERFILE_PATH.fullmatch(path) or not isinstance(images, list)
                or not images or not all(isinstance(image, str) for image in images)):
            raise ValueError(f"{source} has an invalid entry for {path!r} in {BASE_IMAGES}")
        actual = [match["image"] for line in read(path).decode("utf-8").splitlines()
                  if (match := FROM.fullmatch(line))]
        if actual != images:
            mismatches.append(f"{path} FROM {actual!r} differs from {images!r}")
    if mismatches:
        raise ValueError(f"{source} has stale base image pins in {BASE_IMAGES}\n" + "\n".join(mismatches))


def check_commit(commit):
    paths = git("ls-tree", "--name-only", "-r", commit, "--", RUNTIME, BASE_IMAGES).decode().splitlines()

    def read(path):
        return git("show", f"{commit}:{path}")

    # Older branches may predate either pin contract.
    if RUNTIME in paths:
        check(read(DOCKERFILE), read(RUNTIME), commit[:12])
    if BASE_IMAGES in paths:
        check_base_images(read, commit[:12])


def pre_push(lines):
    for line in lines:
        _, commit, ref, _ = line.split()
        if not ref.startswith("refs/heads/"):
            continue
        if not OID.fullmatch(commit):
            raise ValueError("invalid object ID in pre-push input")
        if not commit.strip("0"):
            continue
        check_commit(commit)


def install():
    hook = Path(git("rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-push").decode().strip())
    # Leave shared or custom hooks untouched. The installed copy is standalone.
    if subprocess.run(["git", "config", "--get", "core.hooksPath"], capture_output=True).returncode == 0:
        raise ValueError("custom core.hooksPath is configured; install refused")
    source = Path(__file__).read_bytes()
    if hook.is_symlink() or (hook.exists() and not hook.is_file()):
        raise ValueError(f"existing hook preserved at {hook}")
    if hook.exists():
        existing = hook.read_bytes()
        if existing != source:
            if hashlib.sha256(existing).hexdigest() != PREVIOUS_HOOK_SHA256:
                raise ValueError(f"existing hook preserved at {hook}")
            with tempfile.TemporaryDirectory(dir=hook.parent) as temp:
                replacement = Path(temp) / hook.name
                replacement.write_bytes(source)
                replacement.chmod(0o755)
                replacement.replace(hook)
    else:
        with hook.open("xb") as output:
            output.write(source)
    hook.chmod(0o755)
    print(f"Dockerfile pre-push checks installed at {hook}")


def main():
    try:
        if Path(sys.argv[0]).name == "pre-push":
            pre_push(sys.stdin)
            return 0
        parser = argparse.ArgumentParser(description=__doc__)
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--install", action="store_true", help="install the local Git pre-push hook")
        mode.add_argument("--rev", help="check files from a committed revision")
        args = parser.parse_args()
        if args.install:
            install()
            return 0
        if args.rev:
            commit = git("rev-parse", "--verify", "--end-of-options", f"{args.rev}^{{commit}}").decode().strip()
            check_commit(commit)
        else:
            root = Path(__file__).resolve().parents[2]
            check((root / DOCKERFILE).read_bytes(), (root / RUNTIME).read_bytes(), "working tree")
            check_base_images(lambda path: (root / path).read_bytes(), "working tree")
        print("Dockerfile pins match")
        return 0
    except (OSError, subprocess.CalledProcessError, SyntaxError, ValueError) as error:
        print(f"Dockerfile pin check failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
