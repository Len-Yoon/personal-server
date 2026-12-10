#!/usr/bin/env python3
"""Check the Book restore lab's Dockerfile pin before pushing a branch."""

import argparse
import ast
import hashlib
from pathlib import Path
import re
import subprocess
import sys


DOCKERFILE = "book-memo/Dockerfile"
RUNTIME = "book-memo/tools/container_runtime.py"
PIN = "DOCKERFILE_SHA"
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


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


def check_commit(commit):
    check(git("show", f"{commit}:{DOCKERFILE}"), git("show", f"{commit}:{RUNTIME}"), commit[:12])


def pre_push(lines):
    for line in lines:
        _, commit, ref, _ = line.split()
        if not ref.startswith("refs/heads/"):
            continue
        if not OID.fullmatch(commit):
            raise ValueError("invalid object ID in pre-push input")
        if not commit.strip("0"):
            continue
        # Older branches that predate the restore verifier have no pin to check.
        if git("ls-tree", "--name-only", commit, "--", RUNTIME):
            check_commit(commit)


def install():
    hook = Path(git("rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-push").decode().strip())
    # Leave shared or custom hooks untouched. The installed copy is standalone.
    if subprocess.run(["git", "config", "--get", "core.hooksPath"], capture_output=True).returncode == 0:
        raise ValueError("custom core.hooksPath is configured; install refused")
    source = Path(__file__).read_bytes()
    if hook.is_symlink() or (hook.exists() and (not hook.is_file() or hook.read_bytes() != source)):
        raise ValueError(f"existing hook preserved at {hook}")
    if not hook.exists():
        with hook.open("xb") as output:
            output.write(source)
    hook.chmod(0o755)
    print(f"Book Dockerfile pre-push check installed at {hook}")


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
        print("Book Dockerfile hash matches the restore verifier pin")
        return 0
    except (OSError, subprocess.CalledProcessError, SyntaxError, ValueError) as error:
        print(f"Book Dockerfile hash check failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
