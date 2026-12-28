"""The loader helpers copied into runtime/test must match the shared host_support originals."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHARED = sorted((ROOT / "tools/host_support").glob("*.blood"))
COPY = ROOT / "runtime/test/package_dir.blood"

# The helpers `runtime/test` keeps its own copy of because `crucible.test` must stay free of a
# transitive `.Fs` dependency (services using it in tests may not need another workspace Grant).
SYNCHRONIZED = [
    "NOT_UTF8",
    "MAX_DEPENDENCY_DEPTH",
    "io_text",
    "read_file",
    "file_text",
    "kind_at",
    "is_dir",
    "is_file",
    "canonical",
    "path_parts",
    "path_cmp",
    "resolves_outside",
    "extension",
    "file_name",
    "is_package",
    "package_facts",
    "collect_cru",
    "source_root",
    "manifest_errors",
    "loaded_from",
    "parent_of",
    "load_release_store",
]


def declarations(text: str) -> dict[str, str]:
    """Top-level Blood functions and constants by name, without visibility keywords."""
    found: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        const = re.match(r"(?:pub |priv )?const ([A-Z][A-Z0-9_]*)\b", lines[i])
        fn = re.match(r"(?:pub |priv )?fn ([a-z_][a-z0-9_]*)\(", lines[i])
        if const:
            found[const.group(1)] = re.sub(r"^(?:pub |priv )", "", lines[i])
            i += 1
        elif fn:
            start = i
            i += 1
            while i < len(lines) and lines[i] != "}":
                i += 1
            assert i < len(lines), f"unclosed function {fn.group(1)}"
            body = "\n".join(lines[start : i + 1])
            found[fn.group(1)] = re.sub(r"^(?:pub |priv )", "", body, count=1)
            i += 1
        else:
            i += 1
    return found


class HostSupportSyncTest(unittest.TestCase):
    def test_runtime_test_loader_copy_matches_host_support(self) -> None:
        shared: dict[str, str] = {}
        for path in SHARED:
            shared.update(declarations(path.read_text()))
        copied = declarations(COPY.read_text())
        for name in SYNCHRONIZED:
            with self.subTest(name=name):
                self.assertIn(name, shared)
                self.assertIn(name, copied)
                self.assertEqual(copied[name], shared[name])


if __name__ == "__main__":
    unittest.main()
