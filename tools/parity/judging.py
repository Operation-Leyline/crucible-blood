"""How the parity harness judges a case: what is run, what is compared, and which differences are
accepted.

A case runs the same command lines with both CLIs, each in its own empty directory laid out the
same way, and compares everything a user sees: exit codes, standard output, standard error and
the whole file tree left behind, links and the `.crucible` manifest included. Command lines name
outputs relative to that directory, so messages need no path rewriting.
"""

from __future__ import annotations

import fnmatch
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


@dataclass(frozen=True)
class Known:
    """A difference that is accepted, and why.

    `pattern` is replaced in what both sides printed and wrote (in one side's only, when `only`
    names it), after which the case must match in full. Without a pattern the whole case may
    differ, as long as Blood printed something that `when` matches."""

    group: str
    case: str
    reason: str
    pattern: str = ""
    replacement: str = ""
    only: str = ""  # "rust" | "blood"
    when: str = ""

    def explains(self, case: Case) -> bool:
        return self.group == case.target and fnmatch.fnmatchcase(case.name, self.case)


# What the parsers say about text that is no TOML: Rust's `toml`, then Blood's `pkg/toml`. What
# Crucible itself says about a value names it, between backquotes or after a colon.
TOML_ERROR = (
    r"(?:invalid [a-z -]+|expected (?:`.`, `=`|newline, `#`)|"
    r"(?:expected (?:a|')|duplicate key|control character in|unterminated|inline tables must|an inline table cannot|table is defined more than once|"
    r"cannot (?:open|extend|redefine) an? |(?:a key|value|document) nests|(?:a|an) (?:decimal|line-ending|leap|underscore) |escape is not|integer out of range|"
    r"fractional seconds|(?:day|month|hour|minute|second|offset hour|offset minute) (?:is out of|must be) )[^\n{]*|)"
    r"(?:\n(?:expected|duplicate key|dotted key) [^\n{]*)?"
)
TOML_REASON = "each CLI words TOML syntax errors as its parser does"
PATTERN_REASON = "each CLI words the errors of patterns as its regular expression engine does"
NO_HOST_LINK = r'\{"range": \{[^{}]*\{[^{}]*\}, [^{}]*\{[^{}]*\}\}, "target": "https?://[^"/]*@/[^"]*"\}'

KNOWN = [
    Known("check", "policy *", TOML_REASON, rf"(?<=^policy\.toml: ){TOML_ERROR}$"),
    Known("diff", "policy *", TOML_REASON, rf"(?<=^policy\.toml: ){TOML_ERROR}$"),
    Known("mutated policies", "*", TOML_REASON, rf"(?<=^p\.toml: ){TOML_ERROR}$"),
    Known(
        "damaged releases", "* crucible.lock", f"{TOML_REASON}, and may place them some characters apart",
        rf", column \d+$|^ +\| +\^+$|^{TOML_ERROR}$",
    ),
    Known(
        "mutated models", "*", "Rust escapes every character without a shape in a value it quotes, and Blood control characters only",
        r"\\u\{(?:2028|2029|feff)\}|[\u2028\u2029\ufeff]",
    ),
    Known(
        "sessions", "*", f"{TOML_REASON}, and may place them some characters apart",
        rf"(?:^crucible\.toml:\d+:\d+-\d+:\d+: |(?<=/m/crucible\.toml:)\d+:\d+: ){TOML_ERROR}(?= \{{)",
    ),
    Known("sessions", "*", PATTERN_REASON, r"(?<=this pattern cannot be checked: )(?:regex parse error:\n(?: {4}.*\n)+error: .*|.*)(?= \{)"),
    Known(
        "sessions", "*", "Blood links an address with a user and no host, and Rust does not",
        rf', {NO_HOST_LINK}|(?<=\[)(?:{NO_HOST_LINK}(?:, )?)+', only="blood",
    ),
    Known(
        "sessions", "*", "Blood gives an address with characters that need escaping as the model has it, and Rust escaped",
        r'"target": "[^"]*(?:xn--|%[0-9A-F]{2}|[^\x21-\x7e]|@[^"/]*@)[^"]*"',
    ),
    Known(
        "sessions", "*", "the Rust server stops (a panic) when asked about a place after 🦀 in a manifest",
        r"^the server stopped with exit code 101$", "the server answered", only="rust",
    ),
    Known(
        "freeze", "* from Git", "`freeze --from` names the files of a commit by a directory the user never sees",
        r"\S*/\.tmp\w{6}(?=/)|(?<![\w/])/package(?=/)",
    ),
    Known(
        "freeze", "docs/idl/examples/leyline-graph from Git", "Rust cannot read a dependency table from a commit, and Blood says the dependency is not in it",
        when=r"/package/crucible\.toml:\d+:\d+: `/package/\.\./standards` is not a package: ",
    ),
    Known(
        "damaged releases", "* crucible.lock", "a release without a name is read as a directory, or as no file",
        r"(?:Is a directory \(os error 21\)|No such file or directory \(os error 2\))$",
    ),
    Known("texts of tests", "*", PATTERN_REASON, r"(?:(?<=the pattern does not run: )|(?<=this pattern cannot be checked: ))(?:regex parse error:\n(?: {4}.*\n)+error: .*|.*)"),
    Known("patterns", "*", PATTERN_REASON, r"(?<=this pattern cannot be checked: )(?:regex parse error:\n(?: {4}.*\n)+error: .*|.*)"),
    Known(
        "patterns", "*", "Blood refuses a repetition of a repetition, and groups 32 deep, which Rust accepts",
        when=r"cannot be checked: (?:a repetition(?: bound)? has nothing before it to repeat|a possessive repeat needs .*|groups nest too deep)$",
    ),
    Known(
        "patterns", "*[+*?}]+*", "Blood takes `a++` for a repeat that gives nothing back, so `a++a` matches no text, where Rust repeats `a+`",
        when=r"does not match the pattern",
    ),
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


def explained(case: Case, rust: Outcome, blood: Outcome) -> tuple[list[Known], bool]:
    """The listed differences the case shows, and whether they explain all of it."""
    shown: list[Known] = []
    said = "\n".join([*blood.out, *blood.err])
    for known in KNOWN:
        if not known.explains(case):
            continue
        if shown and not differences(rust, blood):
            break
        if not known.pattern:
            if re.search(known.when, said, re.MULTILINE):
                return [*shown, known], True
            continue
        change = re.compile(known.pattern, re.MULTILINE)
        seen = {side: matched(change, outcome) for side, outcome in [("rust", rust), ("blood", blood)]}
        if seen[known.only] if known.only else seen["rust"] != seen["blood"]:
            shown.append(known)
        if known.only != "blood":
            rust = changed_by(change, known.replacement, rust)
        if known.only != "rust":
            blood = changed_by(change, known.replacement, blood)
    return shown, not differences(rust, blood)


def texts(side: Outcome) -> Iterable[str]:
    yield from side.out
    yield from side.err
    for path in sorted(side.tree):
        yield side.tree[path].decode("utf-8", "surrogateescape")


def matched(change: re.Pattern[str], side: Outcome) -> list[str]:
    return [found.group() for text in texts(side) for found in change.finditer(text)]


def changed_by(change: re.Pattern[str], replacement: str, side: Outcome) -> Outcome:
    def text(value: str) -> str:
        return change.sub(replacement, value)

    tree = {path: text(contents.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape") for path, contents in side.tree.items()}
    return Outcome(side.codes, [text(v) for v in side.out], [text(v) for v in side.err], tree)


@dataclass
class Verdict:
    case: Case
    status: str  # "pass" | "known" | "fail" | "not_implemented"
    detail: str = ""
    rust_rc: int | None = None
    blood_rc: int | None = None
    ms: int = 0
    known: list[Known] = field(default_factory=list)


def verdict(case: Case, rust: Outcome, blood: Outcome, started: float) -> Verdict:
    """Compares what the two sides did with `case`."""
    ms = int((time.monotonic() - started) * 1000)
    codes = [side.codes[-1] if side.codes else None for side in (rust, blood)]
    found = differences(rust, blood)
    if not found:
        return Verdict(case, "pass", "", *codes, ms)
    detail = "; ".join(found)
    if any("not yet implemented" in e for e in blood.err):
        return Verdict(case, "not_implemented", detail, *codes, ms)
    known, whole = explained(case, rust, blood)
    if whole:
        detail = "; ".join(dict.fromkeys(k.reason for k in known)) + f": {detail}"
    return Verdict(case, "known" if whole else "fail", detail, *codes, ms, known)


def unseen(group: str, verdicts: list[Verdict]) -> list[Verdict]:
    """A failure for each difference listed for `group` that no case of it shows any more."""
    seen = {known for verdict in verdicts for known in verdict.known}
    return [
        Verdict(Case(group, f"listed difference in {known.case!r}", []), "fail", f"no case shows it any more, so remove it from KNOWN: {known.reason}")
        for known in KNOWN
        if known.group == group and known not in seen
    ]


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
        return verdict(case, rust, blood, started)
    except (OSError, subprocess.SubprocessError) as problem:
        return Verdict(case, "fail", f"the case did not run: {problem}", ms=int((time.monotonic() - started) * 1000))
    finally:
        for directory, _, _ in os.walk(at):
            os.chmod(directory, 0o755)
        shutil.rmtree(at, ignore_errors=True)


def run(
    groups: Iterable[tuple[str, Iterable[Case]]], rust_bin: Path, blood_bin: Path, matches: Callable[[str], bool], jobs: int, timeout: int = 120,
) -> Iterable[tuple[str, list[Verdict]]]:
    """Judges every case of each group whose `<group> <case>` name matches, `jobs` at a time."""
    with tempfile.TemporaryDirectory(prefix="parity-") as scratch, ThreadPoolExecutor(jobs) as pool:
        # Usage lines show the name a CLI is run by, so both have one.
        rust_bin, blood_bin = (named(Path(scratch) / side, binary) for side, binary in [("r", rust_bin), ("b", blood_bin)])
        for group, cases in groups:
            picked = [case for case in cases if matches(f"{group} {case.name}")]
            yield group, list(pool.map(lambda case: judge(case, rust_bin, blood_bin, Path(scratch), timeout), picked))
