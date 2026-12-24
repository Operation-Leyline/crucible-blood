"""The Rust Crucible this repository is compared with: the one place that names the commit."""

from __future__ import annotations

import subprocess
from pathlib import Path

COMMIT = "f906cca362550432c1c687d9f3a22cf7ce89f4d3"
# A checkout of it on the shared machine, which is only read.
CHECKOUT = Path("/home/orca/orca/workspaces/crucible/blood-eval")


def problem(checkout: Path) -> str | None:
    """Why `checkout` is not the reference, or None when it is."""
    head = git(checkout, "rev-parse", "HEAD")
    if head != COMMIT:
        return f"{checkout} is at {head or 'no commit'}, not the reference {COMMIT}"
    changed = git(checkout, "status", "--porcelain=v1", "--untracked-files=no")
    if changed:
        return f"{checkout} has changes to tracked files:\n{changed}"
    return None


def git(checkout: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(checkout), *args], capture_output=True, text=True, check=False).stdout.strip()
