"""What a layer 4 case starts from: directories, files, links and edited model documents."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Callable, Iterable

Setup = Callable[[Path], None]


def files(contents: dict[str, str | bytes]) -> Setup:
    def setup(root: Path) -> None:
        for name, text in contents.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())

    return setup


def link_documentation(model: Path) -> None:
    """Documents every operation, structure and resource of the model at `model` with links to one of its
    operations that have whitespace before the target, on one line and across two."""
    sources = sorted(model.rglob("*.cru"))
    declared = re.compile(r"^\s*operation\s+([A-Z]\w*)", re.MULTILINE)
    name = next(found[1] for file in sources if (found := declared.search(file.read_text(encoding="utf-8"))))
    links = [f"/// See [one call][ {name}], [two][  {name} ], [three][\t {name}] and [four][", f"/// {name}]."]
    for file in sources:
        out: list[str] = []
        for line in file.read_text(encoding="utf-8").splitlines():
            if re.match(r"\s*(operation|structure|union|resource)\s+[A-Z]", line):
                # Above its traits, which a doc comment may not follow.
                at = len(out)
                while at and out[at - 1].lstrip().startswith("@"):
                    at -= 1
                indent = line[: len(line) - len(line.lstrip())]
                out[at:at] = [indent + link for link in links]
            out.append(line)
        file.write_text("\n".join(out) + "\n", encoding="utf-8")


def directories(*names: str) -> Setup:
    return lambda root: [(root / name).mkdir(parents=True, exist_ok=True) for name in names] and None


def links(targets: dict[str, str], contents: dict[str, str | bytes] | None = None) -> Setup:
    def setup(root: Path) -> None:
        files(contents or {})(root)
        for name, target in targets.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).symlink_to(target)

    return setup


def remove(name: str) -> Setup:
    def setup(root: Path) -> None:
        path = root / name
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()

    return setup


def move(name: str, to: str) -> Setup:
    return lambda root: (root / name).rename(root / to) and None


def mode(name: str, bits: int) -> Setup:
    return lambda root: (root / name).chmod(bits)


def read_only(name: str) -> Setup:
    return chain(directories(name), mode(name, 0o555))


def read_only_file(name: str) -> Setup:
    return chain(files({name: "mine"}), mode(name, 0o444))


def chain(*steps: Setup) -> Setup:
    def setup(root: Path) -> None:
        for step in steps:
            step(root)

    return setup


def killed_cargo(root: Path) -> None:
    files({"fake": "#!/bin/sh\nkill -9 $$\n"})(root)
    (root / "fake").chmod(0o755)


def broken_documents(good: object, leaves: int = 1000) -> Iterable[tuple[str, str]]:
    """`good` as text that is not JSON, or with one of its values gone or of another type. Of a
    long list only the first `leaves` values are changed."""
    text = json.dumps(good, indent=2)
    yield "good", text
    yield "empty", ""
    yield "cut short", text[: len(text) // 2]
    yield "followed by more", text + " x"
    yield "with a trailing comma", text[:-1].rstrip() + ",}"
    yield "unquoted", "{a: 1}"
    yield "with a repeated key", text[:-1].rstrip() + "," + text.strip()[1:]
    yield "a list", "[]"
    yield "null", "null"
    yield "an empty object", "{}"

    def places(value: object, at: tuple) -> Iterable[tuple]:
        entries = value.items() if isinstance(value, dict) else enumerate(value[:leaves]) if isinstance(value, list) else []
        for key, inner in entries:
            yield (*at, key)
            yield from places(inner, (*at, key))

    for at in places(good, ()):
        shown = ".".join(str(k) for k in at)
        for what, new in [("gone", None), ("null", None), ("number", 7), ("text", "text"), ("list", ["x"]), ("object", {"x": 1}), ("true", True), ("renamed", None)]:
            document = json.loads(json.dumps(good))
            holder = document
            for key in at[:-1]:
                holder = holder[key]
            if what == "gone":
                del holder[at[-1]]
            elif what == "renamed":
                if not isinstance(holder, dict):
                    continue
                holder[f"{at[-1]}X"] = holder.pop(at[-1])
            else:
                holder[at[-1]] = new
            yield f"{shown} {what}", json.dumps(document, indent=2)
