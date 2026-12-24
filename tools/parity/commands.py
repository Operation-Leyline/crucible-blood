"""Layers 1 to 3 of the parity harness: the commands that read models and compare releases."""

from __future__ import annotations

import os
import random
import re
import shutil
import subprocess
from pathlib import Path
from typing import Iterable

import sources
from judging import Case
from layer4 import PACKAGES, Setup, chain, files

# The layer each group of cases belongs to.
LAYERS = {1: ["check"], 2: ["compile"], 3: ["diff", "upgrade-guide", "freeze"]}
LANGUAGES = [*PACKAGES, "rust"]
# The models each policy is run over, and the pairs of them it judges the changes between.
POLICED = ["weather", "channels", "cdk-model"]
# How many pairs of unrelated models `diff` compares, besides every pair of related ones.
PAIRS = 1000


def cases(group: str, rust_repo: Path, seed: int, scale: int) -> Iterable[Case]:
    models = sources.corpus(rust_repo)
    if group == "check":
        return check_cases(models, rust_repo)
    if group == "compile":
        return compile_cases(models)
    if group == "diff":
        return diff_cases(models, rust_repo, seed, scale)
    if group == "upgrade-guide":
        return upgrade_guide_cases(models)
    return freeze_cases(models)


def releases(model: Path) -> list[str]:
    """The releases frozen beside a model, oldest first."""
    return [file.stem for file in sorted((model / "releases").glob("*.json"))]


def check_cases(models: list[tuple[str, Path]], rust_repo: Path) -> Iterable[Case]:
    for name, model in models:
        yield Case("check", name, [["check", str(model)]])
        yield Case("check", f"{name} for each language", [["check", str(model), "--target", language] for language in LANGUAGES])
        for release in releases(model):
            yield Case("check", f"{name} @{release}", [["check", str(model), "--api-version", release]])
    policed = [dict(models)[name] for name in POLICED]
    for name, policy in sources.policies(rust_repo):
        lines = [["check", str(model), "--config", "policy.toml"] for model in policed]
        yield Case("check", f"policy {name}", lines, files({"policy.toml": policy}))
    for name, manifest in sources.manifests(rust_repo):
        yield Case("check", f"manifest {name}", [["check", "m"]], chain(copy_of(policed[0]), files({"m/crucible.toml": manifest})))


def compile_cases(models: list[tuple[str, Path]]) -> Iterable[Case]:
    for name, model in models:
        lines = [["compile", str(model), "--json"], ["compile", str(model)], ["compile", str(model), "--json", "--out", "model.json"]]
        yield Case("compile", name, lines)
        yield Case("compile", f"{name} service unknown", [["compile", str(model), "--json", "--service", "X"]])
        for release in releases(model):
            yield Case("compile", f"{name} @{release}", [["compile", str(model), "--json", "--api-version", release]])


def diff_cases(models: list[tuple[str, Path]], rust_repo: Path, seed: int, scale: int) -> Iterable[Case]:
    """Different models with each other, both ways round. Models whose names begin alike are often
    versions of one service, so they show single changes; the others show wholesale ones."""
    pairs = [(old, new) for old in models for new in models if old != new]
    related = [(old, new) for old, new in pairs if old[0].split("-")[0] == new[0].split("-")[0]]
    unrelated = [pair for pair in pairs if pair not in set(related)]
    picked = random.Random(f"{seed} diff").sample(unrelated, min(len(unrelated), PAIRS * scale))
    for (old, before), (new, after) in [*related, *picked]:
        line = ["diff", str(before), str(after)]
        yield Case("diff", f"{old} to {new}", [line, [*line, "--json"]])
    for name, model in models:
        yield Case("diff", f"{name} to itself", [["diff", str(model), str(model)], ["diff", str(model), str(model), "--json"]])
    policed = [str(dict(models)[name]) for name in POLICED]
    for name, policy in sources.policies(rust_repo):
        lines = [["diff", old, new, "--config", "policy.toml", *json] for old, new in zip(policed, policed[1:]) for json in ([], ["--json"])]
        yield Case("diff", f"policy {name}", lines, files({"policy.toml": policy}))


def upgrade_guide_cases(models: list[tuple[str, Path]]) -> Iterable[Case]:
    for name, model in models:
        frozen = releases(model)
        for release in frozen or ["v1"]:
            line = ["upgrade-guide", str(model), "--from", release]
            lines = [line, [*line, "--audience", "internal"], [*line, "--out", "guide.md"], *([*line, "--to", to] for to in frozen)]
            yield Case("upgrade-guide", f"{name} from {release}", lines)


def freeze_cases(models: list[tuple[str, Path]]) -> Iterable[Case]:
    for name, model in models:
        again = [["freeze", "m"], ["check", "m"], ["freeze", "m"]]
        yield Case("freeze", name, again, copy_of(model))
        yield Case("freeze", f"{name} without its releases", again, chain(copy_of(model), without_releases))
        yield Case("freeze", f"{name} as a first release", again, chain(copy_of(model), without_releases, without_baseline))
        lines = [["freeze", "m", "--from", ref, *out] for ref, out in [("v1", []), ("v1", ["--out", "o"]), ("nope", [])]]
        yield Case("freeze", f"{name} from Git", lines, chain(copy_of(model), committed))


def copy_of(model: Path) -> Setup:
    def setup(root: Path) -> None:
        shutil.copytree(model, root / "m", symlinks=True)

    return setup


def without_releases(root: Path) -> None:
    shutil.rmtree(root / "m/releases", ignore_errors=True)


def without_baseline(root: Path) -> None:
    manifest = root / "m/crucible.toml"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(re.sub(r"^\[model\.baseline\].*?(?=^\[|\Z)", "", text, flags=re.MULTILINE | re.DOTALL), encoding="utf-8")


def committed(root: Path) -> None:
    """Commits the directory and tags it v1, at a fixed date."""
    date = {"GIT_AUTHOR_DATE": "2025-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2025-01-01T00:00:00Z"}
    env = {**os.environ, **date, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    identity = ["-c", "user.name=x", "-c", "user.email=x@example.com"]
    for args in (["init", "--quiet"], ["add", "--all"], [*identity, "commit", "--quiet", "--message", "x"], ["tag", "v1"]):
        subprocess.run(["git", *args], cwd=root, env=env, check=True, capture_output=True)
