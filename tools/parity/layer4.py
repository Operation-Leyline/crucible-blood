"""Layer 4 of the parity harness: what the two CLIs write.

Every case runs the same command lines with both CLIs, each in its own empty directory laid out
the same way, and compares everything a user sees: exit codes, standard output, standard error
and the whole file tree left behind, links and the `.crucible` manifest included. Command lines
name outputs relative to that directory, so messages need no path rewriting.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

# The one intended difference between generated trees: the compiler that wrote them.
COMPILER_RE = re.compile(rb'("compiler"\s*:\s*)"[^"]*"')
# When `sdk publish` finished, in seconds: the one time a CLI writes.
COMPLETED_RE = re.compile(rb'("completedAt": )[1-9]\d{9}(?!\d)')

# What `crucible generate <target>` is given beside the model and the output, for any model.
PACKAGES: dict[str, list[str]] = {
    "ts": ["--package-name", "@example/service"],
    "python": ["--package-name", "example-service", "--module-name", "example_service"],
    "go": ["--module-path", "example.com/service", "--package-name", "service"],
    "java": ["--group-id", "com.example", "--artifact-id", "service", "--package-name", "com.example.service"],
    "kotlin": ["--group-id", "com.example", "--artifact-id", "service", "--package-name", "com.example.service"],
    "csharp": ["--namespace", "Example.Service", "--package-id", "Example.Service"],
    "swift": ["--package-name", "ExampleService", "--module-name", "ExampleService"],
    "dart": ["--package-name", "example_service"],
    "php": ["--package-name", "example/service", "--namespace", "Example\\Service"],
    "ruby": ["--package-name", "example_service", "--module-name", "ExampleService"],
    "cpp": ["--package-name", "example_service", "--namespace", "example_service"],
    "c": ["--package-name", "example_service", "--prefix", "example"],
    "r": ["--package-name", "exampleservice"],
}
FILE_TARGETS = ["openapi", "json-schema", "rust-server"]
TARGETS = [*PACKAGES, "rust", "cli", "docs", "cdk", "terraform", *FILE_TARGETS]
# The groups that are not one target's.
GROUPS = ["args", "new", "scaffold", "export-artifact", "sdk"]
# The goldens' crate for a target, where its name is another.
GOLDEN_CRATES = {"json-schema": "jsonschema", "rust-server": "rust"}
# Names a manifest or a marker has had, which own nothing now.
LEGACY_MARKERS = [".crucible-generated", ".crucible-manifest.json"]
# A Cargo that logs what it was asked and answers from files.
FAKE_CARGO = """#!/bin/sh
printf '%s\\n' "$*" >> "{root}/cargo.log"
case "$1" in
  metadata) answer=metadata ;;
  *) answer=build ;;
esac
cat "{root}/cargo/$answer.err" >&2 2>/dev/null
cat "{root}/cargo/$answer.out" 2>/dev/null
exit "$(cat "{root}/cargo/$answer.code" 2>/dev/null || echo 0)"
"""


@dataclass
class Outcome:
    codes: list[int]
    out: list[str]
    err: list[str]
    tree: dict[str, bytes]


@dataclass
class Case:
    """Command lines run one after another in a directory `setup` prepares. A step that is no
    command line changes the directory between two."""

    target: str
    name: str
    commands: list[list[str] | Callable[[Path], None]]
    setup: Callable[[Path], None] | None = None
    env: dict[str, str] = field(default_factory=dict)
    # Where in the directory the commands run.
    cwd: str = "."


def read_tree(root: Path) -> dict[str, bytes]:
    """Every entry under `root`: a file's bytes and executable bit, a link's target."""
    tree: dict[str, bytes] = {}
    for directory, names, files in os.walk(root):
        for name in [n for n in names if n.endswith(".git") and (Path(directory) / n / "objects").is_dir()]:
            # A repository is its refs, whose commits tell the rest. Its other files are Git's own.
            names.remove(name)
            path = Path(directory) / name
            refs = subprocess.run(["git", "--git-dir", str(path), "for-each-ref"], capture_output=True).stdout
            tree[path.relative_to(root).as_posix()] = refs
        for name in sorted([*names, *files]):
            path = Path(directory) / name
            key = path.relative_to(root).as_posix()
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                tree[key] = b"link to " + os.readlink(path).encode()
            elif stat.S_ISDIR(mode):
                tree[key + "/"] = b""
            elif stat.S_ISREG(mode):
                try:
                    contents = path.read_bytes()
                except PermissionError:
                    contents = b"<unreadable>"
                tree[key] = COMPLETED_RE.sub(rb"\1<now>", COMPILER_RE.sub(rb'\1"<compiler>"', contents))
            else:
                tree[key] = b"<special>"
    return tree


def run_side(binary: Path, case: Case, root: Path, timeout: int) -> Outcome:
    root.mkdir(parents=True)
    if case.setup:
        case.setup(root)
    env = {**os.environ, **{k: v.replace("{root}", str(root)) for k, v in case.env.items()}}
    outcome = Outcome([], [], [], {})
    for command in case.commands:
        if callable(command):
            command(root)
            continue
        line = [word.replace("{root}", str(root)) for word in command]
        ran = subprocess.run([str(binary), *line], cwd=root / case.cwd, env=env, capture_output=True, timeout=timeout)
        outcome.codes.append(ran.returncode)
        # Only a case that must name its own directory prints it.
        here = str(root).encode()
        outcome.out.append(ran.stdout.replace(here, b"<root>").decode("utf-8", "replace"))
        outcome.err.append(ran.stderr.replace(here, b"<root>").decode("utf-8", "replace"))
    outcome.tree = {k: v.replace(str(root).encode(), b"<root>") for k, v in read_tree(root).items()}
    return outcome


def first_difference(rust: str, blood: str) -> str:
    a, b = rust.splitlines(), blood.splitlines()
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else "<end>"
        y = b[i] if i < len(b) else "<end>"
        if x != y:
            return f"line {i + 1}: rust {x[:200]!r} blood {y[:200]!r}"
    return "only the line endings differ"


def differences(rust: Outcome, blood: Outcome) -> list[str]:
    out: list[str] = []
    for i, (r, b) in enumerate(zip(rust.codes, blood.codes)):
        if r != b:
            out.append(f"command {i + 1} exit code: rust {r} blood {b}")
    for what, theirs, ours in [("stdout", rust.out, blood.out), ("stderr", rust.err, blood.err)]:
        for i, (r, b) in enumerate(zip(theirs, ours)):
            if r != b:
                out.append(f"command {i + 1} {what}: {first_difference(r, b)}")
    missing = sorted(set(rust.tree) - set(blood.tree))
    extra = sorted(set(blood.tree) - set(rust.tree))
    if missing:
        out.append(f"{len(missing)} paths missing: {', '.join(missing[:5])}")
    if extra:
        out.append(f"{len(extra)} paths extra: {', '.join(extra[:5])}")
    changed = sorted(k for k in set(rust.tree) & set(blood.tree) if rust.tree[k] != blood.tree[k])
    for path in changed[:5]:
        detail = first_difference(rust.tree[path].decode("utf-8", "replace"), blood.tree[path].decode("utf-8", "replace"))
        out.append(f"{path}: {detail}")
    if len(changed) > 5:
        out.append(f"{len(changed)} files differ")
    return out


# ── The model corpus ─────────────────────────────────────────────────────────────────────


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


class Suite:
    """The cases, from what the Rust checkout holds."""

    def __init__(self, rust_repo: Path, rust_bin: Path):
        self.repo = rust_repo
        self.rust_bin = rust_bin
        self.models = corpus(rust_repo)
        self.weather = rust_repo / "tests/models/weather"
        self.channels = rust_repo / "tests/models/channels"
        self.shop = rust_repo / "e2e/weather-service/versioned"
        self.runtime = str(rust_repo / "crates/crucible-client-runtime-rust")
        self.cdk_config = str(rust_repo / "crates/crucible-codegen-cdk/tests/fixtures/options.json")

        # A Rust client names its runtime's version, which Cargo tells. Cargo is asked once.
        asked = subprocess.run(
            ["cargo", "metadata", "--no-deps", "--offline", "--format-version", "1", "--manifest-path", f"{self.runtime}/Cargo.toml"],
            capture_output=True,
        )
        self.answers = Path(tempfile.mkdtemp(prefix="parity-cargo-"))
        (self.answers / "metadata.json").write_bytes(asked.stdout)
        (self.answers / "cargo").write_text(f'#!/bin/sh\ncat "{self.answers}/metadata.json"\n')
        (self.answers / "cargo").chmod(0o755)
        self.told = {"CARGO": str(self.answers / "cargo")}

    def close(self) -> None:
        shutil.rmtree(self.answers, ignore_errors=True)

    def cases(self, target: str) -> Iterable[Case]:
        for case in self.group(target):
            if target in ("rust", "sdk") and not case.name.startswith("option runtime-path"):
                case.env = {**self.told, **case.env}
            yield case

    def group(self, target: str) -> Iterable[Case]:
        if target == "args":
            return self.argument_cases()
        if target == "new":
            return self.new_cases()
        if target == "scaffold":
            return self.scaffold_cases()
        if target == "export-artifact":
            return self.artifact_cases()
        if target == "sdk":
            return layer4_sdk.cases(self)
        return self.target_cases(target)

    def target_cases(self, target: str) -> Iterable[Case]:
        yield from self.model_cases(target)
        yield from self.option_cases(target)
        if target in FILE_TARGETS:
            yield from self.file_cases(target)
        else:
            yield from self.directory_cases(target)
            yield from self.golden_cases(target)

    # ── Command lines ──

    def line(self, target: str, model: Path | str, out: str = "out", *more: str) -> list[str]:
        """The command line that generates `target` from `model` into `out`."""
        if target in ("cdk", "terraform"):
            return self.provision(target, model, self.fixture_bindings(target), out, *more)
        if target == "rust-server":
            return ["generate", "rust", str(model), "--out", out, *more]
        line = ["generate", target, str(model), "--out", out]
        if target == "rust":
            line += ["--client", "--runtime-path", self.runtime]
        if target == "cli":
            line += ["--bin-name", "service", "--runtime-path", str(self.repo)]
        if target == "json-schema":
            line += ["--shape", "CreateCityInput"]
        return [*line, *PACKAGES.get(target, []), *more]

    def fixture_bindings(self, target: str) -> Path:
        return self.repo / f"crates/crucible-codegen-{target}/tests/fixtures/bindings.json"

    def provision(self, target: str, model: Path | str, bindings: Path | str, out: str = "out", *more: str) -> list[str]:
        line = ["generate", target, str(model), "--bindings", str(bindings), "--out", out]
        if target == "cdk":
            return [*line, *([] if "--config" in more else ["--config", self.cdk_config]), *more]
        provider = ["--module-path", "example.com/provider", "--provider-name", "example"]
        return [*line, *provider, "--provider-address", "registry.terraform.io/example/example", *more]

    def model_of(self, target: str) -> Path:
        """A model `target` generates from."""
        names = {"cdk": "cdk-model", "terraform": "terraform-inventory"}
        return self.repo / "tests/models" / names.get(target, "weather")

    # ── Every model ──

    def compiled(self, model: Path) -> dict:
        ran = subprocess.run([str(self.rust_bin), "compile", str(model), "--json"], capture_output=True)
        try:
            return json.loads(ran.stdout)
        except ValueError:
            return {}

    def releases(self, model: Path) -> list[str]:
        """The older releases frozen beside a model."""
        return [file.stem for file in sorted((model / "releases").glob("*.json"))]

    def model_cases(self, target: str) -> Iterable[Case]:
        for name, model in self.models:
            if target == "json-schema":
                shapes = sorted(i for i in self.compiled(model).get("shapes", {}) if not i.startswith("crucible."))
                # Every shape would compile the model once for each; a few show it.
                picked = shapes[:: max(1, len(shapes) // 4)][:5] or ["Nothing"]
                lines = [["generate", target, str(model), "--out", f"s{i}.json", "--shape", s] for i, s in enumerate(picked)]
                yield Case(target, name, lines)
                yield Case(target, f"{name} internal", [[*line, "--audience", "internal"] for line in lines[:2]])
                continue
            line = self.line(target, model)
            yield Case(target, name, [line])
            if target in ("cdk", "terraform"):
                continue
            yield Case(target, f"{name} internal", [[*line, "--audience", "internal"]])
            for release in self.releases(model):
                yield Case(target, f"{name} @{release}", [[*line, "--api-version", release]])
            if target == "docs":
                yield Case(target, f"{name} all-releases", [[*line, "--all-releases", "--openapi", "--schemas", "shared"]])

    # ── Options ──

    def option_cases(self, target: str) -> Iterable[Case]:
        model = self.model_of(target)

        def one(name: str, *more: str, setup: Callable[[Path], None] | None = None, of: Path | None = None) -> Case:
            return Case(target, f"option {name}", [self.line(target, of or model, "out", *more)], setup)

        yield one("api-version unknown", "--api-version", "v9", of=self.shop)
        yield one("service", "--service", "Shop", of=self.shop)
        yield one("service unknown", "--service", "example.none#None")
        yield Case(target, "option audience before the target", [["generate", "--audience", "internal", *self.line(target, model)[1:]]])
        yield Case(target, "option no such model", [self.line(target, "no-such-model")])
        yield Case(target, "option model is a file", [self.line(target, "model")], files({"model": "x"}))
        if target in PACKAGES or target in ("cli", "openapi"):
            yield one("endpoint", "--endpoint", "https://api.example.com/v1/")
            yield one("endpoint without a scheme", "--endpoint", "api.example.com")
            yield one("endpoint with a query", "--endpoint", "https://api.example.com/?a=b")
            yield one("endpoint empty", "--endpoint", "")
        if (target in PACKAGES and target != "go") or target in ("cli", "rust"):
            for version in ["1.2.3", "1.2.3-beta.1", "1.2", "nonsense", ""]:
                yield one(f"package-version {version!r}", "--package-version", version)
        if target in PACKAGES:
            coordinates = PACKAGES[target][::2]
            for name in coordinates:
                for value in ["", "bad name!", "9nine", "class", "\u00e9t\u00e9", "A-b.c_d/e", "../up"]:
                    changed = list(PACKAGES[target])
                    changed[changed.index(name) + 1] = value
                    yield Case(target, f"option {name} {value!r}", [["generate", target, str(model), "--out", "out", *changed]])
        if target == "cli":
            for value in ["", "bad name", "Upper", "-dash", "ok_name"]:
                changed = self.line(target, model)
                changed[changed.index("--bin-name") + 1] = value
                yield Case(target, f"option bin-name {value!r}", [changed])
            yield Case(target, "option runtime-path missing", [["generate", "cli", str(model), "--out", "out", "--bin-name", "service", "--runtime-path", "none"]])
            yield Case(target, "option runtime-path is no checkout", [["generate", "cli", str(model), "--out", "out", "--bin-name", "service", "--runtime-path", "."]])
        if target in ("ts", "rust"):
            yield from self.metadata_cases(target)
        if target == "ts":
            yield one("client-name", "--client-name", "Sky")
            yield one("client-name bad", "--client-name", "not a name")
            yield one("middleware", "--middleware", "content-sha256")
            yield one("middleware twice", "--middleware", "content-sha256", "--middleware", "content-sha256")
            yield one("npm registry", "--npm-registry", "https://npm.example.com", "--npm-access", "restricted")
            yield one("npm registry bad", "--npm-registry", "npm.example.com")
            for name, text in {
                "merged": '{"scripts":{"x":"y"},"dependencies":{"a":"1"},"keywords":["k"],"zeta":{"b":1.50,"a":[1,2,null]}}',
                "reserved": '{"name":"other"}',
                "private": '{"private":true}',
                "a list": "[1]",
                "broken": '{"a":',
                "empty": "",
            }.items():
                yield one(f"package-json {name}", "--package-json", "extra.json", setup=files({"extra.json": text}))
            yield one("package-json missing", "--package-json", "none.json")
        if target == "rust":
            server = self.line("rust-server", model)
            yield one("package-name", "--package-name", "weather-sdk")
            yield one("package-name bad", "--package-name", "Weather SDK")
            yield Case(target, "option no runtime path", [["generate", "rust", str(model), "--client", "--out", "out"]])
            for path in [self.runtime, "none", "empty", str(self.repo), str(self.repo / "crates/crucible-ir")]:
                line = ["generate", "rust", str(model), "--client", "--out", "out", "--runtime-path", path]
                yield Case(target, f"option runtime-path {Path(path).name}", [line], directories("empty"))
            yield Case(target, "option client only", [[*server, "--package-name", "x"], [*server, "--description", "x"]])
        if target == "rust-server":
            for option in ["validation-error", "internal-error", "unknown-operation-error"]:
                for value in ["ValidationError", "ThrottlingError", "example.weather#ValidationError", "City", "None", "bad id#"]:
                    yield one(f"{option} {value}", f"--{option}", value)
            yield one("strict-inputs", "--strict-inputs")
        if target == "json-schema":
            for value in ["City", "example.weather#City", "None", "", "example.weather#None", "a b", "#"]:
                yield Case(target, f"option shape {value!r}", [["generate", target, str(model), "--out", "out", "--shape", value]])
        if target == "docs":
            yield from self.docs_cases()
        if target in ("cdk", "terraform"):
            yield from self.provisioning_cases(target)

    def metadata_cases(self, target: str) -> Iterable[Case]:
        def one(name: str, *more: str) -> Case:
            given = files({"LICENSE.txt": "Mine\n", "R.md": "# Mine\n", "A.md": "# Agents", "bad.md": b"\xff\xfe"})
            return Case(target, f"option metadata {name}", [self.line(target, self.weather, "out", *more)], given)

        yield one(
            "all", "--description", "Says \"hi\" \\ <there>", "--repository", "https://github.com/example/weather", "--homepage",
            "https://example.com", "--documentation", "https://docs.example.com", "--license", "MIT OR Apache-2.0", "--author",
            "A One <a@example.com>", "--author", "B Two", "--keyword", "weather", "--keyword", "sky", "--readme", "R.md", "--agents", "A.md",
        )
        yield one("license file", "--license-file", "LICENSE.txt")
        yield one("license file missing", "--license-file", "none")
        yield one("license twice", "--license", "MIT", "--license-file", "LICENSE.txt")
        yield one("readme missing", "--readme", "none.md")
        yield one("readme not text", "--readme", "bad.md")
        yield one("agents missing", "--agents", "none.md")
        yield one("private", "--private")
        yield one("author bad", "--author", "")
        yield one("author no address", "--author", "A <a")
        yield one("repository bad", "--repository", "not a url")
        yield one("keyword bad", "--keyword", "two words", "--keyword", "")
        yield one("keywords many", *[a for i in range(7) for a in ("--keyword", f"k{i}")])
        yield one("license bad", "--license", "Nonsense!")
        yield one("description lines", "--description", "one\ntwo")

    def docs_cases(self) -> Iterable[Case]:
        def one(name: str, *more: str, model: Path = self.weather, given: dict[str, str | bytes] | None = None) -> Case:
            return Case("docs", f"option {name}", [self.line("docs", model, "out", *more)], files(given or {}))

        for schemas in ["inline", "shared", "omit"]:
            yield one(f"schemas {schemas}", "--schemas", schemas)
        yield one("openapi", "--openapi")
        yield one("openapi endpoint", "--openapi", "--endpoint", "https://api.example.com/v1")
        yield one("openapi endpoint bad", "--openapi", "--endpoint", "nowhere")
        yield one("all releases", "--all-releases", model=self.shop)
        yield one("all releases internal", "--all-releases", "--audience", "internal", "--openapi", model=self.shop)
        yield one("all releases and one", "--all-releases", "--api-version", "v1", model=self.shop)
        readiness = self.repo / "crates/crucible-codegen-python/tests/fixtures/readiness"
        for model, config in [(readiness / "model", readiness / "crucible-sdk.toml")]:
            for audience in ["external", "internal"]:
                yield one(f"sdks {audience}", "--sdks", str(config), "--audience", audience, model=model)
            for version in ["python=1.4.0", "PYTHON=1.0.0", "python", "=1", "none=1.0.0", "python=", "python=nonsense"]:
                yield one(f"sdk-version {version}", "--sdks", str(config), "--sdk-version", version, model=model)
            yield one("sdk-version twice", "--sdks", str(config), "--sdk-version", "python=1.0.0", "--sdk-version", "python=2.0.0", model=model)
        for name, text in SDK_FILES.items():
            text = text.replace("{weather}", str(self.weather)).replace("{shop}", str(self.shop))
            model = self.shop if str(self.shop) in text else self.weather
            yield one(f"sdks {name}", "--sdks", "crucible-sdk.toml", model=model, given={"crucible-sdk.toml": text})
            yield one(f"sdks {name} internal all", "--sdks", "crucible-sdk.toml", "--audience", "internal", "--all-releases", model=model, given={"crucible-sdk.toml": text})
        yield one("sdks missing", "--sdks", "none.toml")

    def provisioning_cases(self, target: str) -> Iterable[Case]:
        """Bindings and options, each value of a good file removed or replaced in turn."""
        model = self.model_of(target)
        good = json.loads(self.fixture_bindings(target).read_text())
        for name, text in broken_documents(good):
            yield Case(target, f"bindings {name}", [self.provision(target, model, "b.json")], files({"b.json": text}))
        yield Case(target, "bindings missing", [self.provision(target, model, "none.json")])
        for other in ["channels", "channel-constraints", "runner-channel", "server-stream"]:
            line = self.provision(target, self.repo / "tests/models" / other, "b.json")
            yield Case(target, f"no resource of {other}", [line], files({"b.json": '{"resources": {}}'}))
        for other in ["cdk-model", "terraform-inventory", "resource-lowering", "internal-resource"]:
            for of in ["cdk", "terraform"]:
                yield Case(target, f"bindings of {of} for {other}", [self.provision(target, self.repo / "tests/models" / other, self.fixture_bindings(of))])
        graph = self.repo / "tests/consumers/leyline/leyline-model/model"
        yield Case(target, "bindings of leyline", [self.provision(target, graph, self.repo / "examples/infra/graph.bindings.json")])
        if target == "cdk":
            options = json.loads(Path(self.cdk_config).read_text())
            for name, text in broken_documents(options):
                line = self.provision(target, model, self.fixture_bindings(target), "out", "--config", "c.json")
                yield Case(target, f"config {name}", [line], files({"c.json": text}))
            yield Case(target, "config missing", [self.provision(target, model, self.fixture_bindings(target), "out", "--config", "none.json")])
            return
        for option in ["--module-path", "--provider-name", "--provider-address"]:
            for value in ["", "bad name", "Upper", "a/b/c", "x-y_z", "9a"]:
                line = self.line(target, model)
                line[line.index(option) + 1] = value
                yield Case(target, f"option {option[2:]} {value!r}", [line])

    # ── Existing outputs ──

    def file_cases(self, target: str) -> Iterable[Case]:
        """A target that writes one file, and what may be in its way."""
        line = self.line(target, self.weather)
        yield Case(target, "output again", [line, line])
        yield Case(target, "output over another file", [line], files({"out": "mine"}))
        yield Case(target, "output is a directory", [line], directories("out"))
        yield Case(target, "output is a link", [line], links({"out": "there"}, {"there": "mine"}))
        yield Case(target, "output is a dangling link", [line], links({"out": "nowhere"}))
        yield Case(target, "output is a link to itself", [line], links({"out": "out"}))
        yield Case(target, "output in new directories", [self.line(target, self.weather, "a/b/out")])
        yield Case(target, "output below a file", [self.line(target, self.weather, "f/out")], files({"f": "x"}))
        yield Case(target, "output in a read-only directory", [self.line(target, self.weather, "ro/out")], read_only("ro"))
        yield Case(target, "output over a read-only file", [line], read_only_file("out"))
        yield Case(target, "output has no name", [self.line(target, self.weather, ""), self.line(target, self.weather, ".")])
        yield Case(target, "output with a trailing slash", [self.line(target, self.weather, "out/")])

    def directory_cases(self, target: str) -> Iterable[Case]:
        """A target that writes a directory, and what may already be there."""
        model = self.model_of(target)
        line = self.line(target, model)
        generated = self.written_by(line)
        manifest = "out/.crucible"
        paths = sorted(p for p in generated if not p.endswith("/") and p != manifest)
        if not paths:
            raise RuntimeError(f"the Rust CLI writes nothing for {target}")
        flat = paths[0]
        deep = max(paths, key=lambda p: p.count("/"))
        listed = json.loads(generated[manifest])

        def after(name: str, change: Callable[[Path], None], *lines: list[str]) -> Case:
            def setup(root: Path) -> None:
                subprocess.run([str(self.rust_bin), *line], cwd=root, env={**os.environ, **self.told}, capture_output=True, check=True)
                change(root)

            return Case(target, f"output {name}", list(lines) or [line], setup)

        def manifest_of(text: str | bytes) -> Callable[[Path], None]:
            return files({manifest: text})

        def with_paths(*more: str) -> str:
            return json.dumps([*listed, *more])

        yield Case(target, "output again", [line, line])
        if target not in ("cdk", "terraform"):
            yield Case(target, "output of another model", [line, self.line(target, self.channels), line])
            yield Case(target, "output of a refused model", [line, self.line(target, self.repo / "tests/models/void-service"), self.line(target, "none")])
        yield Case(target, "output holds other files", [line], files({"out/mine.txt": "mine", "out/src/mine.txt": "mine"}))
        yield Case(target, "output over a file of mine", [line], files({flat: "mine"}))
        yield Case(target, "output over the same file of mine", [line], files({flat: generated[flat]}))
        yield Case(target, "output over a deep file of mine", [line], files({deep: "mine"}))
        yield Case(target, "output over a directory", [line], directories(flat))
        yield Case(target, "output over a full directory", [line], files({flat + "/mine": "x"}))
        yield Case(target, "output below a file", [line], files({"out": "mine"}))
        yield Case(target, "output is a link to a file", [line], links({"out": "there"}, {"there": "x"}))
        if deep.count("/") > 1:
            above = deep.rsplit("/", 1)[0]
            yield Case(target, "output directory is a file", [line], files({above: "mine"}))
            yield Case(target, "output directory is a link", [line], links({above: str("../" * above.count("/")) + "elsewhere"}, {"elsewhere/mine": "x"}))
        yield Case(target, "output is a link", [line], links({"out": "there"}, {"there/mine": "x"}))
        yield Case(target, "output is a dangling link", [line], links({"out": "there"}))
        yield Case(target, "output file is a link", [line], links({flat: "../" * flat.count("/") + "mine"}, {"mine": "x"}))
        yield Case(target, "output in new directories", [self.line(target, model, "a/b/c")])
        yield Case(target, "output below a file of mine", [self.line(target, model, "f/out")], files({"f": "x"}))
        yield Case(target, "output in a read-only directory", [line], read_only("out"))
        yield Case(target, "output here", [self.line(target, model, ".")])
        yield Case(target, "output has no name", [self.line(target, model, "")])
        yield Case(target, "output with a trailing slash", [self.line(target, model, "out/")])
        yield Case(target, "output has a manifest directory", [line], directories(manifest))
        yield Case(target, "output has a manifest of mine", [line], files({manifest: "mine"}))
        yield Case(target, "output has an empty manifest", [line], files({manifest: "[]"}))
        yield Case(target, "output has a linked manifest", [line], links({manifest: "../m.json"}, {"m.json": "[]"}))
        yield after("edited by hand", files({flat: "edited"}))
        yield after("with a file removed", remove(flat))
        yield after("with a file now a directory", chain(remove(flat), directories(flat)))
        yield after("with a file now a link", chain(remove(flat), links({flat: "../" * flat.count("/") + "mine"}, {"mine": "x"})))
        yield after("owning a stale file", chain(manifest_of(with_paths("old/stale.txt")), files({"out/old/stale.txt": "x"})))
        yield after("owning a stale file beside mine", chain(manifest_of(with_paths("old/stale.txt")), files({"out/old/stale.txt": "x", "out/old/mine": "x"})))
        yield after("owning a stale file that is gone", manifest_of(with_paths("old/stale.txt")))
        yield after("owning a stale link", chain(manifest_of(with_paths("stale")), links({"out/stale": "../mine"}, {"mine": "x"})))
        yield after("owning a stale directory", chain(manifest_of(with_paths("stale")), files({"out/stale/mine": "x"})))
        for owned in ["../outside", "/etc/hosts", "", ".", "a/../b", "a//b", ".crucible/x", "a\\b", "./a", "a/"]:
            yield after(f"owning {owned!r}", chain(manifest_of(with_paths(owned)), files({"outside": "x"})))
        yield after("without its manifest", remove(manifest))
        for name, text in broken_documents(listed, leaves=2):
            yield after(f"with its manifest {name}", manifest_of(text))
        yield after("with a manifest that is not text", manifest_of(b"\xff\xfe"))
        yield after("with an unreadable manifest", mode(manifest, 0o000))
        yield after("with a linked manifest", chain(move(manifest, "m.json"), links({manifest: "../m.json"})))
        for marker in LEGACY_MARKERS:
            yield after(f"with a marker {marker}", chain(remove(manifest), files({f"out/{marker}": "\n".join(p[4:] for p in paths) + "\n"})))
        others = [t for t in ("go", "python", "docs") if t != target][:2]
        yield Case(target, "output shared with other targets", [*[self.line(o, self.weather) for o in others], line, line])
        yield Case(target, "output of two packages", [line, self.line(target, model, "out/nested"), line])

    def golden_cases(self, target: str) -> Iterable[Case]:
        """Over a copy of each golden directory: files a user wrote, as nothing says otherwise."""
        golden = self.repo / f"crates/crucible-codegen-{GOLDEN_CRATES.get(target, target)}/tests/golden"
        if not golden.is_dir():
            return
        models = dict(self.models)
        for directory in [golden, *sorted(p for p in golden.iterdir() if p.is_dir())]:
            name = "golden" if directory == golden else f"golden {directory.name}"
            model = models.get(directory.name.split("-external")[0].split("-internal")[0], self.model_of(target))
            yield Case(target, name, [self.line(target, model)], lambda root, d=directory: shutil.copytree(d, root / "out") and None)

    def written_by(self, line: list[str]) -> dict[str, bytes]:
        with tempfile.TemporaryDirectory(prefix="parity-") as at:
            subprocess.run([str(self.rust_bin), *line], cwd=at, env={**os.environ, **self.told}, capture_output=True, check=True)
            return read_tree(Path(at))

    # ── Command lines ──

    def help_of(self, words: list[str]) -> str:
        return subprocess.run([str(self.rust_bin), *words, "--help"], capture_output=True, text=True).stdout

    def commands_below(self, words: list[str]) -> Iterable[list[str]]:
        yield words
        listing = self.help_of(words).partition("\nCommands:\n")[2].partition("\n\n")[0]
        for line in listing.splitlines():
            name = re.match(r"^ {2}([a-z][a-z-]*)", line)
            if name and name[1] != "help":
                yield from self.commands_below([*words, name[1]])

    def argument_cases(self) -> Iterable[Case]:
        """Help and refusals for every command and option that the Rust CLI's own help lists."""

        def one(name: str, *lines: list[str]) -> Case:
            return Case("args", name, list(lines))

        for words in self.commands_below([]):
            shown = " ".join(words) or "crucible"
            yield one(f"{shown}: help", [*words, "--help"], [*words, "-h"], ["help", *words])
            yield one(f"{shown}: nothing", words)
            yield one(f"{shown}: unknown", [*words, "--bogus"], [*words, "-x"], [*words, "a", "b", "c"], [*words, "--", "--bogus"], [*words, "--hel"], [*words, "help"])
            text = self.help_of(words)
            for option in re.findall(r"^ +(?:-\w, )?(--[a-z][a-z-]*)", text, re.MULTILINE):
                if option == "--help":
                    continue
                yield one(
                    f"{shown}: {option}", [*words, option], [*words, f"{option}="], [*words, f"{option}=bogus"], [*words, option, "--bogus"],
                    [*words, f"{option}=a", f"{option}=b"], [*words, option[:-1]], [*words, option, "x", "m"], [*words, "m", option, option],
                )
        yield one("misspelt commands", ["chek"], ["generat"], ["generate", "typescript"], ["generate", "rus"], ["Check"], [""], ["help", "nope"], ["help", "generate", "nope"])
        yield one("version", ["--version"], ["-V"])
        yield one("not UTF-8 letters", ["\u00e9"], ["check", "\u00e9", "--\u00e9"], ["generate", "\U0001f600"])
        yield one("control characters", ["a\nb"], ["check", "a\tb"], ["generate", "\x1b[31m"])

    # ── new, scaffold, export-artifact ──

    def new_cases(self) -> Iterable[Case]:
        checkout = ["--runtime-path", str(self.repo)]

        def one(name: str, *lines: list[str], setup: Callable[[Path], None] | None = None) -> Case:
            return Case("new", name, [["new", *line] for line in lines], setup)

        for kind in [[], ["--client"]]:
            shown = "client" if kind else "service"
            yield one(f"{shown}", ["hello-world", *kind])
            yield one(f"{shown} at a revision", ["hello_world", *kind, "--crucible-rev", "0123abc"])
            yield one(f"{shown} from a checkout", ["hello-world", *kind, *checkout])
            yield one(f"{shown} elsewhere", ["h", *kind, "--out", "a/b"])
            yield one(f"{shown} again", ["hello", *kind], ["hello", *kind])
        for name in ["", "Hello", "9a", "a b", "a.b", "-a", "a" * 64, "a" * 65, "\u00e9", "test", "fn"]:
            yield one(f"named {name!r}", ["--", name])
        yield one("into an empty directory", ["hello"], setup=directories("hello"))
        yield one("into a full directory", ["hello"], setup=files({"hello/mine": "x"}))
        yield one("over a file", ["hello"], setup=files({"hello": "x"}))
        yield one("into a link", ["hello"], setup=links({"hello": "there"}, {"there/mine": "x"}))
        yield one("into a link to an empty directory", ["hello"], setup=chain(directories("there"), links({"hello": "there"})))
        yield one("into a dangling link", ["hello"], setup=links({"hello": "there"}))
        yield one("into a read-only directory", ["hello"], setup=read_only("hello"))
        yield one("from no checkout", ["hello", "--runtime-path", "none"], ["hello", "--runtime-path", "."])
        yield one("revision and checkout", ["hello", "--crucible-rev", "x", *checkout])
        yield one("revision with a quote", ["hello", "--crucible-rev", 'a"b\\'])
        yield one("empty revision", ["hello", "--crucible-rev", ""])
        yield one("into nothing", ["hello", "--out", ""])
        yield Case("new", "then compiled", [["new", "hello"], ["check", "hello/model"], ["generate", "rust", "hello/model", "--out", "s.rs"], ["generate", "go", "hello/model", "--out", "go", *PACKAGES["go"]]])

    def scaffold_cases(self) -> Iterable[Case]:
        def one(name: str, *lines: list[str], setup: Callable[[Path], None] | None = None) -> Case:
            return Case("scaffold", name, [["scaffold", *line] for line in lines], setup)

        for name, model in self.models:
            yield one(name, [str(model)])
        weather = str(self.weather)
        yield one("again", [weather], [weather])
        yield one("elsewhere", [weather, "--out", "a/b"])
        yield one("contract", [weather, "--contract", "crate::api", "--service-type", "crate::App"])
        yield one("empty contract", [weather, "--contract", "", "--service-type", ""])
        yield one("of a release", [str(self.shop), "--api-version", "v1"], [str(self.shop), "--api-version", "v9"], [str(self.shop)])
        yield one("service", [str(self.shop), "--service", "Shop"], [weather, "--service", "None"])
        yield one("no model", ["none"])
        whole = self.written_by(["scaffold", weather])
        modules = [p for p in whole if p.endswith("/mod.rs")]
        stubs = [p for p in whole if p.endswith(".rs") and p not in modules]
        yield one("keeps my file", [weather], setup=files({stubs[0]: "mine"}))
        yield one("keeps my modules", [weather], setup=files({p: "pub(crate) mod city; // mine\n/* mod get_city; */\nmod  create_city ;" for p in modules}))
        yield one("modules not text", [weather], setup=files({modules[0]: b"\xff"}))
        yield one("module file is a directory", [weather], setup=directories(modules[0]))
        yield one("folder is a file", [weather], setup=files({"src/operations": "x"}))
        yield one("stub is a directory", [weather], setup=directories(stubs[0]))
        yield one("read-only folder", [weather], setup=read_only("src"))
        yield one("read-only modules", [weather], setup=read_only_file(modules[0]))

    def artifact_cases(self) -> Iterable[Case]:
        ids = {"model": "path+file:///w/model#model@0.1.0", "other": "path+file:///w/other#0.1.0"}
        metadata = {"packages": [{"name": n, "id": i} for n, i in ids.items()], "workspace_members": list(ids.values())}
        ran = {"reason": "build-script-executed", "package_id": ids["model"], "out_dir": "{root}/o"}
        registry = {
            "version": 1,
            "artifacts": [
                {"name": "java", "target": "java", "path": "{root}/o/java", "files": ["pom.xml", "src/Client.java"]},
                {"name": "api", "target": "openapi", "path": "{root}/o/api", "files": ["openapi.json"]},
            ],
        }
        written = {"o/java/pom.xml": "<project/>\n", "o/java/src/Client.java": "// java\n", "o/api/openapi.json": "{}\n"}
        usual = ["export-artifact", "java", "--package", "model", "--out", "out"]

        def one(
            name: str, *lines: list[str], meta: object = metadata, build: object = None, index: object = registry,
            more: dict[str, str | bytes] | None = None, change: Callable[[Path], None] | None = None,
        ) -> Case:
            def text(value: object, root: Path) -> str:
                return (value if isinstance(value, str) else json.dumps(value)).replace("{root}", str(root))

            def setup(root: Path) -> None:
                messages = [ran] if build is None else build
                stdout = messages if isinstance(messages, str) else "".join(json.dumps(m) + "\n" for m in messages)
                files({"cargo/metadata.out": text(meta, root), "cargo/build.out": text(stdout, root), "fake": FAKE_CARGO.replace("{root}", str(root))})(root)
                (root / "fake").chmod(0o755)
                files(written)(root)
                if index is not None:
                    files({"o/crucible-artifacts.json": text(index, root)})(root)
                files(more or {})(root)
                if change:
                    change(root)

            return Case("export-artifact", name, list(lines) or [usual], setup, {"CARGO": "{root}/fake"})

        yield one("a client", usual)
        yield one("a client again", usual, usual)
        yield one("another artifact", ["export-artifact", "api", "--package", "model", "--out", "out", "--manifest-path", "w/Cargo.toml"])
        yield one("over a file of mine", more={"out/pom.xml": "mine"})
        yield one("no such artifact", ["export-artifact", "ruby", "--package", "model", "--out", "out"], ["export-artifact", "Bad Name", "--package", "model", "--out", "out"], ["export-artifact", "", "--package", "model", "--out", "out"])
        yield one("no such package", ["export-artifact", "java", "--package", "none", "--out", "out"])
        yield one("ambiguous package", meta={**metadata, "packages": [*metadata["packages"], {"name": "model", "id": ids["other"]}]})
        yield one("not a member", meta={**metadata, "workspace_members": [ids["other"]]})
        yield one("metadata fails", more={"cargo/metadata.code": "101", "cargo/metadata.err": "error: no manifest\n"})
        yield one("metadata is broken", meta="{")
        yield one("metadata is empty", meta="")
        yield one("metadata without members", meta={"packages": []})
        yield one("metadata without packages", meta={"workspace_members": []})
        yield one("metadata of odd types", meta={"packages": [1, {"name": 2}, {"id": 3}], "workspace_members": [1, None]})
        compiler = {"reason": "compiler-message", "message": {"rendered": "warning: something\n"}}
        yield one("build talks", build=[compiler, {"reason": "other"}, ran], more={"cargo/build.err": "   Compiling model\n"})
        yield one("build prints noise", build="noise\n{broken\n[1]\n\n" + json.dumps(ran) + "\n" + json.dumps(ran))
        yield one("build fails", build=[compiler], more={"cargo/build.code": "101", "cargo/build.err": "error: could not compile\n"})
        yield one("build has no script", build=[])
        yield one("build ran twice", build=[ran, {**ran, "out_dir": "{root}/p"}])
        yield one("build of another package", build=[{**ran, "package_id": ids["other"]}])
        yield one("no registry", index=None)
        for name, text in broken_documents(registry):
            yield one(f"registry {name}", index=text)
        for path in ["../up", "/etc/hosts", "", ".", "./pom.xml", "src/../pom.xml", "none", "src", "a\\b", "src//Client.java", "src/"]:
            bad = json.loads(json.dumps(registry))
            bad["artifacts"][0]["files"] = [path]
            yield one(f"artifact file {path!r}", index=bad, more={"o/up": "x"})
        twice = json.loads(json.dumps(registry))
        twice["artifacts"][0]["files"] = ["pom.xml", "pom.xml"]
        yield one("artifact file twice", index=twice)
        escaping = json.loads(json.dumps(registry))
        escaping["artifacts"][0]["files"] = ["leak"]
        yield one("artifact file links outside", index=escaping, change=links({"o/java/leak": "../../secret"}, {"secret": "x"}))
        yield one("artifact file links inside", index=escaping, change=links({"o/java/leak": "pom.xml"}))
        yield one("artifact file is not text", more={"o/java/pom.xml": b"\xff\xfe"})
        yield one("artifact is gone", change=remove("o/java"))
        yield Case("export-artifact", "no Cargo", [usual], None, {"CARGO": "{root}/none"})
        yield Case("export-artifact", "Cargo is killed", [usual], killed_cargo, {"CARGO": "{root}/fake"})


# ── What a case starts from ──────────────────────────────────────────────────────────────

Setup = Callable[[Path], None]


def files(contents: dict[str, str | bytes]) -> Setup:
    def setup(root: Path) -> None:
        for name, text in contents.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())

    return setup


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


SHOP_SDKS = """schema_version = 1
model = "{shop}"

[sdk.ts]
package = "@example/shop"
out = "generated/ts"
channel = { npm = "https://npm.example.com", access = "restricted" }

[sdk.ts-v1]
language = "ts"
api_version = "v1"
package = "@example/shop-v1"
out = "generated/ts-v1"

[sdk.rust-v2]
language = "rust"
runtime = { git = "https://github.com/Operation-Leyline/crucible", rev = "0123456789abcdef0123456789abcdef01234567", version = "0.6" }
api_version = "v2"
out = "generated/rust-v2"

[sdk.ts-internal]
language = "ts"
audience = "internal"
package = "@example/shop-internal"
out = "generated/ts-internal"
"""
WEATHER_SDKS = """schema_version = 1
model = "{weather}"

[defaults]
repository = "https://github.com/example/weather"
description = "The weather."
license = "MIT"

[sdk.ts]
package = "@example/weather"
endpoint = "https://api.example.com"
client_name = "Sky"
middleware = ["content-sha256"]
out = "generated/ts"

[sdk.rust]
package = "weather-sdk"
runtime = { git = "https://github.com/Operation-Leyline/crucible", rev = "0123456789abcdef0123456789abcdef01234567", version = "0.6" }
version = "0.2.0"
out = "generated/rust"
channel = { git = "git@github.com:example/weather-rs.git", install_url = "https://github.com/example/weather-rs.git", tag = "sdk-v{version}" }

[sdk.python]
package = "example-weather"
module_name = "example_weather"
out = "generated/python"

[sdk.go]
module_path = "example.com/weather"
package = "weather"
out = "generated/go"

[sdk.java]
package = "com.example.weather"
group_id = "com.example"
artifact_id = "weather"
out = "generated/java"

[sdk.kotlin]
package = "com.example.weather"
group_id = "com.example"
artifact_id = "weather-kotlin"
out = "generated/kotlin"

[sdk.csharp]
namespace = "Example.Weather"
package_id = "Example.Weather"
out = "generated/csharp"

[sdk.swift]
package = "ExampleWeather"
module_name = "ExampleWeather"
out = "generated/swift"

[sdk.dart]
package = "example_weather"
out = "generated/dart"

[sdk.php]
package = "example/weather"
namespace = "Example\\\\Weather"
out = "generated/php"

[sdk.ruby]
package = "example_weather"
module_name = "ExampleWeather"
out = "generated/ruby"

[sdk.cpp]
package = "example_weather"
namespace = "example_weather"
out = "generated/cpp"

[sdk.c]
package = "example_weather"
prefix = "example"
out = "generated/c"

[sdk.r]
package = "exampleweather"
out = "generated/r"
"""
# SDK files for `generate docs --sdks`.
SDK_FILES: dict[str, str] = {
    "of releases": SHOP_SDKS,
    "of no such release": SHOP_SDKS.replace('"v1"', '"v0"'),
    "of every language": WEATHER_SDKS,
    "of another model": WEATHER_SDKS.replace("{weather}", "elsewhere"),
    "without an option": WEATHER_SDKS.replace('group_id = "com.example"\n', ""),
    "with an unknown option": WEATHER_SDKS.replace('prefix = "example"', 'prefix = "example"\nnope = 1'),
    "with an option of another language": WEATHER_SDKS.replace('prefix = "example"', 'module_path = "x"'),
    "with a wrong type": WEATHER_SDKS.replace('prefix = "example"', "prefix = 7"),
    "with an unknown language": WEATHER_SDKS + '\n[sdk.cobol]\nout = "x"\n',
    "with one output twice": WEATHER_SDKS.replace("generated/go", "generated/c"),
    "with a bad name": WEATHER_SDKS + '\n[sdk."Bad Name"]\nout = "x"\n',
    "with an unknown table": WEATHER_SDKS + "\n[other]\n",
    "empty": "",
    "broken": "schema_version = ",
    "wrong version": "schema_version = 9\n",
    "without SDKs": "schema_version = 1\nmodel = \"{weather}\"\n",
}

@dataclass
class Known:
    """A difference that is meant. `pattern` is replaced on both sides, after which the case must
    match in full; without one the whole case may differ."""

    group: str
    case: str
    reason: str
    pattern: str = ""
    replacement: str = ""

    def explains(self, case: Case) -> bool:
        return fnmatch.fnmatchcase(case.target, self.group) and fnmatch.fnmatchcase(case.name, self.case)


KNOWN = [
    Known("args", "*", "the program is called crucible, not crucible-cli", r"^crucible-cli (?=\d)", "crucible "),
    Known("args", "*", "the Blood CLI also names its own commit", r"^crucible-blood .*\n"),
    Known("args", "*", "`blood` is a target of the Blood CLI only", r"^  blood  .*\n|(?<=, r), blood(?=[],])|(?<=^\{\n)  \"blood\": \[\n(?:    .*\n)*  \],\n"),
    Known("args", "*", "`fmt` is a command of the Blood CLI only", r"^  fmt  .*\n"),
    Known("args", "*", "`check --json` is an option of the Blood CLI only", r"^ +--json +Print the diagnostics as JSON\n"),
    Known("docs", "option sdks broken*", "each CLI words TOML syntax errors as its parser does", r"(?<=\.toml:1:18: ).*"),
    Known("sdk", "file broken", "each CLI words TOML syntax errors as its parser does", r"(?<=\.toml:1:18: ).*"),
    Known("sdk", "file at sdk/README.md", "each CLI words TOML syntax errors as its parser does", r"(?<=\.md:3:5: ).*"),
    Known("sdk", "lock broken", "each CLI words TOML syntax errors as its parser does", r"(?<=is not a Cargo lockfile: )(.*\n)+"),
    Known("sdk", "release record empty", "each CLI words JSON syntax errors in release records as its parser does", r"(?<=release\.json is not JSON: ).*"),
    Known("ts", "option middleware twice", "a middleware named twice runs once"),
    Known(
        "terraform", "bindings *.terraform list", "a list is refused as one, not as a struct's members in order",
        r"invalid length 1, expected struct TerraformBinding with 4 elements", "invalid type: sequence, expected struct TerraformBinding",
    ),
]


def explained(case: Case, rust: Outcome, blood: Outcome) -> str | None:
    """Why the two sides differ, when what is meant to differ explains all of it."""
    reasons: list[str] = []
    for known in KNOWN:
        if not known.explains(case):
            continue
        if not known.pattern:
            return known.reason
        change = re.compile(known.pattern, re.MULTILINE)
        changed = [changed_by(change, known.replacement, side) for side in (rust, blood)]
        if changed != [rust, blood]:
            reasons.append(known.reason)
        rust, blood = changed
    return None if differences(rust, blood) else "; ".join(reasons)


def changed_by(change: re.Pattern[str], replacement: str, side: Outcome) -> Outcome:
    def text(value: str) -> str:
        return change.sub(replacement, value)

    tree = {path: text(contents.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape") for path, contents in side.tree.items()}
    return Outcome(side.codes, [text(v) for v in side.out], [text(v) for v in side.err], tree)


@dataclass
class Verdict:
    case: Case
    status: str  # "pass" | "known" | "fail" | "not_implemented"
    detail: str
    rust_rc: int
    blood_rc: int
    ms: int


def named(directory: Path, binary: Path) -> Path:
    directory.mkdir()
    (directory / "crucible").symlink_to(binary)
    return directory / "crucible"


def judge(case: Case, rust_bin: Path, blood_bin: Path, scratch: Path, timeout: int) -> Verdict:
    started = time.monotonic()
    at = Path(tempfile.mkdtemp(prefix="case-", dir=scratch))
    try:
        # Both roots have one length, so nothing that depends on a path's length differs.
        rust = run_side(rust_bin, case, at / "r" / "case", timeout)
        blood = run_side(blood_bin, case, at / "b" / "case", timeout)
        found = differences(rust, blood)
        status, detail = ("fail", "; ".join(found)) if found else ("pass", "")
        if found and any("not yet implemented" in e for e in blood.err):
            status = "not_implemented"
        elif found and (reason := explained(case, rust, blood)):
            status, detail = "known", f"{reason}: {detail}"
        return Verdict(case, status, detail, rust.codes[-1], blood.codes[-1], int((time.monotonic() - started) * 1000))
    except (OSError, subprocess.SubprocessError) as problem:
        return Verdict(case, "fail", f"the case did not run: {problem}", -1, -1, int((time.monotonic() - started) * 1000))
    finally:
        for directory, _, _ in os.walk(at):
            os.chmod(directory, 0o755)
        shutil.rmtree(at, ignore_errors=True)


def run(
    rust_bin: Path, blood_bin: Path, rust_repo: Path, targets: list[str], matches: Callable[[str], bool], jobs: int, timeout: int = 120,
) -> Iterable[tuple[str, list[Verdict]]]:
    """Judges every case of each target whose `<target> <case>` name matches, `jobs` at a time."""
    suite = Suite(rust_repo, rust_bin)
    try:
        with tempfile.TemporaryDirectory(prefix="parity-") as scratch, ThreadPoolExecutor(jobs) as pool:
            # Usage lines show the name a CLI is run by, so both have one.
            rust_bin, blood_bin = (named(Path(scratch) / side, binary) for side, binary in [("r", rust_bin), ("b", blood_bin)])
            for target in targets:
                cases = [case for case in suite.cases(target) if matches(f"{target} {case.name}")]
                yield target, list(pool.map(lambda case: judge(case, rust_bin, blood_bin, Path(scratch), timeout), cases))
    finally:
        suite.close()


import layer4_sdk  # noqa: E402  (it is written with the names above)
