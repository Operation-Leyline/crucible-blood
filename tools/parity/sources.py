"""What the comparisons are made from: the models, API policies and model texts that the Rust
repository holds."""

from __future__ import annotations

import os
import re
from functools import cache
from pathlib import Path

# A model with one operation, for a text that declares none.
SERVICE = 'service Shop {\n version "1"\n protocol json\n operations [Ping]\n}\n'
KEYWORDS = re.compile(
    r"\b(service|operation|resource|struct|enum|union|error|shape|list|map|trait|channel|role|permission|migration"
    r"|template|property|scalar|string|import|namespace)\b"
)
RAW_STRING = re.compile(r'r(#*)"(.*?)"\1', re.DOTALL)
STRING = re.compile(r'(?<![r#\\])"((?:[^"\\]|\\.)*)"', re.DOTALL)


def corpus(rust_repo: Path) -> list[tuple[str, Path]]:
    """Every model package of the Rust repository, by its path there."""
    found: dict[str, Path] = {}
    skipped = {"target", "node_modules", ".git"}
    for directory, names, files in os.walk(rust_repo):
        names[:] = sorted(n for n in names if n not in skipped)
        if "crucible.toml" not in files:
            continue
        path = Path(directory)
        text = (path / "crucible.toml").read_text(encoding="utf-8", errors="replace")
        if re.search(r"^\[model\]", text, re.MULTILINE):
            name = path.relative_to(rust_repo).as_posix().removeprefix("tests/models/")
            found[name] = path
    return sorted(found.items())


def releases(model: Path) -> list[str]:
    """The releases frozen beside a model, oldest first."""
    return [file.stem for file in sorted((model / "releases").glob("*.json"))]


@cache
def strings(rust_repo: Path) -> list[tuple[str, list[str]]]:
    """The string literals of each Rust file under `crates`, by its path there."""
    found = []
    for path in sorted((rust_repo / "crates").rglob("*.rs")):
        text = path.read_text(encoding="utf-8")
        raw = [literal[2] for literal in RAW_STRING.finditer(text)]
        plain = [unescaped(literal[1]) for literal in STRING.finditer(RAW_STRING.sub('""', text))]
        found.append((path.relative_to(rust_repo / "crates").as_posix(), list(dict.fromkeys([*raw, *plain]))))
    return found


def unescaped(literal: str) -> str:
    text = re.sub(r"\\\n\s*", "", literal)
    return text.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t").replace("\\\\", "\\")


def tables(rust_repo: Path) -> list[tuple[str, str]]:
    """The TOML of the Rust tests and of the documentation, by where it is: API policies, and
    manifests of model packages."""
    found = []
    for name, literals in strings(rust_repo):
        texts = [text for text in literals if re.search(r"^\s*\[(model|rules|compatibility|exceptions)\b[^\n]*\]?\s*$", text, re.MULTILINE)]
        found += [(f"{name} {i + 1}", text) for i, text in enumerate(texts)]
    for page in sorted((rust_repo / "docs").rglob("*.md")):
        blocks = re.findall(r"^```toml\n(.*?)^```", page.read_text(encoding="utf-8"), re.MULTILINE | re.DOTALL)
        texts = [text for text in blocks if re.search(r"^\[+(model|rules|compatibility|exceptions)\b", text, re.MULTILINE)]
        found += [(f"{page.relative_to(rust_repo).as_posix()} {i + 1}", text) for i, text in enumerate(texts)]
    return found


def policies(rust_repo: Path) -> list[tuple[str, str]]:
    return [(name, text) for name, text in tables(rust_repo) if not re.search(r"^\s*\[model\b", text, re.MULTILINE)]


def manifests(rust_repo: Path) -> list[tuple[str, str]]:
    return [(name, text) for name, text in tables(rust_repo) if re.search(r"^\s*\[model\b", text, re.MULTILINE)]


def model_texts(rust_repo: Path) -> list[tuple[str, str]]:
    """What the Rust tests write in the model language: each text by itself, and after each service
    of its file when it has none. Few are whole models, so most show how a mistake is reported."""
    found: dict[str, str] = {}
    for name, literals in strings(rust_repo):
        texts = [text for text in literals if "{" in text and KEYWORDS.search(text) and len(text) >= 8]
        services = [text for text in texts if "\n" in text and has_service(text)][:3]
        count = 0
        for text in texts:
            whole = [text]
            if not has_service(text):
                whole += [f"{service}\n{text}" for service in services or [SERVICE]]
            for model in whole:
                count += 1
                found.setdefault(model, f"{name} {count}")
    return [(name, model) for model, name in found.items()]


def has_service(text: str) -> bool:
    return re.search(r"^\s*service \w+ *\{", text, re.MULTILINE) is not None
