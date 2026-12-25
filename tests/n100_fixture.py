"""Give local deployment fixtures a deterministic kernel, independent of the test host."""

import shlex
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def copy_runtime_scripts(root: Path, *, wsl: bool = False) -> Path:
    """Copy into a fresh scratch tree; never change the host or the real scripts."""
    scripts = root / "scripts"
    shutil.copytree(ROOT / "scripts", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    release = scripts / "fixture-osrelease"
    release.write_text("6.6-microsoft-standard-WSL2\n" if wsl else "6.6-generic\n", encoding="ascii")
    probe = "/proc/sys/kernel/osrelease"
    for name in ("deploy-n100.sh", "deploy-n100-safe.sh", "windows-bootstrap.sh", "runtime-service-state.sh"):
        path = scripts / name
        source = path.read_text(encoding="utf-8")
        # Exercise the same Linux branches on macOS, native Linux and WSL.
        kernel = "${OSTYPE:-}" if name == "windows-bootstrap.sh" else "$(/usr/bin/uname -s)"
        if source.count(probe) != 1 or source.count(kernel) != 1:
            raise AssertionError(f"Check kernel detection in {name}")
        source = source.replace(kernel, "linux-gnu" if name == "windows-bootstrap.sh" else "Linux")
        path.write_text(source.replace(probe, shlex.quote(str(release.resolve()))), encoding="utf-8")
    return scripts


def bootstrap_fixture(root: Path, *, wsl: bool = False) -> Path:
    scripts = copy_runtime_scripts(root, wsl=wsl)
    contract = Path("infra/k8s/tools/homeops-auth-contract.py")
    (root / contract.parent).mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / contract, root / contract)
    return scripts / "windows-bootstrap.sh"
