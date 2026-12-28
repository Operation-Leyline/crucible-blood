"""Layer 6 of the parity harness: inputs nobody wrote. Models, manifests, policies, patterns and
frozen releases are changed at random, and what the Rust tests write in the model language is
taken out of them.

Each case draws from its own generator, seeded with the run's seed and the case's name, so a
longer run holds the cases of a shorter one, and `--filter` repeats a single case.
"""

from __future__ import annotations

import json
import random
import re
import tomllib
from pathlib import Path
from typing import Callable, Iterable

import sources
from commands import copy_of
from judging import Case
from layer4 import PACKAGES
from layer4_setup import chain, files

# The groups, and how many cases a routine run has of each.
SIZES = {
    "mutated models": 1500,
    "mutated manifests": 700,
    "mutated policies": 700,
    "damaged releases": 700,
    "texts of tests": 1500,
    "patterns": 1000,
}
MANIFEST = '[model]\nnamespace = "example.shop"\n'
WORD = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|[A-Za-z_]\w*|\d+(?:\.\d+)?|\s+|.', re.DOTALL)
TOML_WORD = re.compile(r'"(?:\\.|[^"\\])*"|[\w.-]+|\n|.', re.DOTALL)
JSON_VALUE = re.compile(r'"[^"]*"|\d+|true|false|null')
# What no model holds.
ODD_WORDS = [
    "999999999999999999999999", "-1", "0", "1e400", '"\\u{110000}"', '"\\x"', "é", "🦀", "\t", "@", "@@", "}", "{", "[", "]", "(", ")",
    "<", ">", "?", "!", "=", "::", "..", '"', "\\", "/*", "///", "\r\n", "\0",
]
ODD_VALUES = ['"error"', '"off"', '"warning"', '"PascalCase"', '"kebab-case"', "true", "false", "1", "[]", "{}", '""', '"("', '"é"', "2025-01-01", "1.5"]
# One pattern of each construct, and mistakes in them.
PATTERNS = [
    "", "a", "a|", "|a", "()", "(?:a|b)", "(", "a)", "[a", "[]a]", "[^]", "[]", "[z-a]", "*a", "+", "?", "{2}", "^*", "$^",
    "a**", "a+*", "a??", "a*?", "a++a", "a*+a", "a?+a", "a{2}+a", "b?{2}", "$++", r"\w*{1,3}", "a{", "a{,2}", "a{2,}", "a{2,}?", "a{2,1}", "a{ 2}", "a{2 , 3}",
    "a{1000}{1000}", "a{1001}", ".{0,65535}", "(a{100}){100}", "((a{100}){100}){100}", r"\d{2}-\d", r"^\w+$", r"[\w-]+", r"[a-\d]", r"[\w-a]",
    "(?i)a", "(?i)ß", "(?i)K", "(?i", "(?z)a", "(?s).", "(?m)^a$", "(?U)a*", "(?R)a", "(?x) a b #c", r"(?-u)\w", r"(?-u:\xFF)",
    "(?P<n>a)", "(?<n>a)", "(?P<n>a)(?P<n>b)", "(?P=n)", r"\1", r"\k<n>", "(?=a)", "(?!a)", "(?<=a)", "(?<!a)", "(?>a)", "(?#c)",
    r"\p{L}", r"\pL", r"\P{Lu}", r"\p{Greek}", r"\p{Script=Han}", r"\p{sc=Greek}", r"\p{scx:Latin}", r"\p{gc!=L}", r"\p{Emoji}", r"\p{Foo}",
    "[[:alpha:]]", "[[:foo:]]", "[[a]]", "[a&&b]", "[&&]", "[a--b]", "[a~~b]", "[[a-z]&&[^b]]", r"[^\d]", r"[\]]", r"[\b]", r"[\s\S]*",
    r"\A", r"\z", r"\Z", r"\G", r"\b", r"\B", r"\<", r"\>", r"\b{start}", r"\b{start-half}", r"\x41", r"\x{1F600}", r"\u{41}", r"\u0041", r"\U00000041",
    r"\cA", r"\0", r"\a", r"\e", r"\f\v\n\r\t", r"\q", r"\-", r"\/", r"\@", r"\é", r"\X", r"\h", r"\K", r"\R", r"\Qa\E", "🦀+", "x" * 1000,
    *("(" * depth + "a" + ")" * depth for depth in (31, 32, 249, 250, 251, 300)), "(?:" * 60 + "a" + ")" * 60,
]
ATOMS = [
    "a", "b", "é", ".", r"\d", r"\w", r"\s", r"\W", r"\b", r"\B", "^", "$", "(", "(?:", "(?i:", "(?P<x>", ")", "[a-c]", "[^a]", "[", "[^", "]",
    "|", "*", "+", "?", "{2}", "{1,3}", "{,3}", "{", "}", "\\", r"\p{L}", r"\pN", r"\x41", r"\u0061", r"\u{61}", "-", "&&", "--", "[:digit:]",
    "(?=", "(?!", "(?<=", r"\1", r"\k<x>", "/", r"\/", r"\-", r"\n", "0", "9", " ", "#", '"',
]
# Each pattern is tried on all of these: `check` names those it refuses.
SUBJECTS = ["", "a", "b", "abc", "aaa", "é", "a1", "9", "aa-", "A", "\n", "_", "ab b", "K", "ß", "SS", "🦀", "x" * 1000]


def cases(group: str, rust_repo: Path, seed: int, scale: int) -> Iterable[Case]:
    """`scale` times as many random cases as a routine run has, after the written ones."""
    count = SIZES[group] * scale
    if group == "texts of tests":
        yield from text_cases(rust_repo, seed, count)
        return
    if group == "patterns":
        yield from pattern_cases(seed, count)
        return
    draw = {"mutated models": model_cases, "mutated manifests": manifest_cases, "mutated policies": policy_cases, "damaged releases": release_cases}[group](rust_repo)
    if group == "mutated models":
        yield unseen_characters(rust_repo)
        yield padded_doc_links()
        yield from member_changes(seed)
    if group == "mutated manifests":
        yield from package_keys()
    yield from (draw(f"{group} {i}", random.Random(f"{seed} {group} {i}")) for i in range(count))


Draw = Callable[[str, random.Random], Case]


def named(group_and_number: str, what: str) -> tuple[str, str]:
    group, number = group_and_number.rsplit(" ", 1)
    return group, f"{number}: {what}"


def with_mutation(text: str, word: re.Pattern[str], pool: list[str], draw: random.Random, times: int, rough: float) -> str:
    """`text` with some of its words exchanged for others of their sort or, for `rough` of the
    changes, with any of its words dropped, replaced, added, exchanged or repeated."""
    words = word.findall(text)
    for _ in range(times):
        places = [i for i, w in enumerate(words) if not w.isspace()]
        if not places:
            break
        at = draw.choice(places)
        if draw.random() >= rough:
            at = draw.choice([i for i in places if sort(words[i])] or places)
            words[at] = draw.choice([w for w in pool if sort(w) == sort(words[at])] or [words[at]])
            continue
        kind = draw.random()
        if kind < 0.35:
            words[at] = ""
        elif kind < 0.6:
            words[at] = draw.choice(pool)
        elif kind < 0.75:
            words.insert(at, draw.choice(pool) + " ")
        elif kind < 0.85:
            other = draw.choice(places)
            words[at], words[other] = words[other], words[at]
        else:
            end = min(len(words), at + draw.randint(1, 25))
            words[at:end] = [] if draw.random() < 0.5 else words[at:end] * 2
    return "".join(words)


def sort(word: str) -> str:
    """What kind of word it is, or nothing for punctuation."""
    if word in ("true", "false"):
        return "boolean"
    return "text" if word[:1] == '"' else "number" if word[:1].isdigit() else "name" if word[:1].isalpha() else ""


def words_of(texts: Iterable[str], word: re.Pattern[str]) -> list[str]:
    return sorted({w for text in texts for w in word.findall(text) if not w.isspace() and not w.startswith("//")})


def unseen_characters(rust_repo: Path) -> Case:
    """An error that quotes a value with characters nobody sees. A routine run may draw none."""
    model = rust_repo / "tests/models/roles-leyline"
    text = (model / "service.cru").read_text(encoding="utf-8")
    changed = text.replace('HISTORY = "history"', 'HISTORY = "a\u2028b\u2029c\ufeffd"')
    return Case("mutated models", "a value with characters nobody sees", [["check", "m"]], chain(copy_of(model), files({"m/service.cru": changed})))


def padded_doc_links() -> Case:
    """A space at the edge of a reference label still leaves a link to resolve."""
    model = '/// [ Ping.value ] and [the input][Ping.value ].\n' + sources.SERVICE
    model += '/// See [the call][ Ping], [ Ping ] and [ Ping ][].\noperation Ping { http POST "/ping" input { value: string } }\n'
    lines = [
        ["check", "m"], ["compile", "m", "--json"],
        ["generate", "docs", "m", "--out", "docs"],
        ["generate", "ts", "m", "--out", "ts", *PACKAGES["ts"]],
    ]
    return Case("mutated models", "padded doc links", lines, files({"m/crucible.toml": MANIFEST, "m/shop.cru": model}))


def member_changes(seed: int) -> Iterable[Case]:
    """Keep both services valid so diff reaches each member, in both directions."""
    for side in ("input", "output"):
        draw = random.Random(f"{seed} {side} bounds")
        limit = draw.randint(2, 100)
        changes = {
            "presence": ("value: string", "value?: string"),
            "default": ("value: integer = 0", f"value: integer = {limit}"),
            "timestamp": ("value: timestamp", "value: timestamp { format epoch-seconds }"),
            "length": (f"value: string {{ length 1..{limit} }}", f"value: string {{ length 2..{limit + 1} }}"),
            "pattern": ('value: string { pattern "^a" }', 'value: string { pattern "^ab" }'),
            "unique": ("value: Names", "value: Names { unique }"),
            "binding": ('@header("x-one") value?: string', '@header("x-two") value?: string'),
        }
        if side == "input":
            changes["clearable"] = ("value?: string", "clearable value?: string")
        # These bounds differ exactly but can round to the same integer or float.
        for kind in ("integer", "float", "double", "bigDecimal"):
            prefix = f"value: {kind} {{ range ..{limit}"
            changes[f"{kind} range"] = (prefix + " }", prefix + draw.choice([".5", ".00000001", ".000000000000000001"]) + " }")
        for what, pair in changes.items():
            contents = {}
            for folder, member in zip(("old", "new"), pair):
                contents[f"{folder}/crucible.toml"] = MANIFEST
                contents[f"{folder}/shop.cru"] = (
                    f'{sources.SERVICE}operation Ping {{\n http POST "/ping"\n {side} {{ {member} }}\n}}\n'
                    "list Names: string\n"
                )
            lines = [["check", "old"], ["check", "new"], ["diff", "old", "new", "--json"], ["diff", "new", "old", "--json"]]
            yield Case("mutated models", f"{side} {what}", lines, files(contents))


def package_keys() -> Iterable[Case]:
    """Only one corpus package declares exports and one declares dependencies."""
    dependency = '[model.dependencies]\n"example.types" = '
    for name, setting in {
        "exports short and qualified": 'exports = ["Name", "example.shop#Name"]',
        "exports operation": 'exports = ["Ping"]',
        "exports member": 'exports = ["Name$member"]',
        "exports bad namespace": 'exports = ["bad..name#Name"]',
        "exports mixed types": 'exports = ["Name", 1]',
        "dependency sibling": dependency + '{ path = "../types" }',
        "dependency absent": dependency + '{ path = "../absent" }',
        "dependency wrong namespace": '[model.dependencies]\n"wrong.name" = { path = "../types" }',
        "dependency non-string path": dependency + '{ path = 1 }',
        "dependency unknown key": dependency + '{ paths = [] }',
        "dependency bare path": dependency + '"../types"',
        "naming collision": 'naming.input = "{Operation}Output"',
        "naming punctuation": 'naming.input = "{Operation}-Input"',
        "baseline outside package": 'baseline.path = "../types/v1.json"',
        "baseline wrong file": 'baseline.path = "shop.cru"',
    }.items():
        contents = {
            "m/crucible.toml": MANIFEST + setting + "\n",
            "m/shop.cru": sources.SERVICE + 'operation Ping { http POST "/ping" }\nstring Name\n',
            "types/crucible.toml": '[model]\nnamespace = "example.types"\n',
            "types/types.cru": "string Other\n",
        }
        yield Case("mutated manifests", name, [["check", "m"], ["compile", "m", "--json"]], files(contents))


def model_cases(rust_repo: Path) -> Draw:
    written = [
        (name, model, path.relative_to(model), path.read_text(encoding="utf-8"))
        for name, model in sources.corpus(rust_repo)
        for path in sorted(model.rglob("*.cru"))
    ]
    # A sixth of the changes put in something odd.
    pool = words_of((text for *_, text in written), WORD)
    odd = ODD_WORDS * (len(pool) // len(ODD_WORDS) // 5)

    def case(number: str, draw: random.Random) -> Case:
        name, model, path, text = draw.choice(written)
        changed = with_mutation(text, WORD, pool + odd, draw, draw.choice([1, 1, 1, 2, 3]), rough=0.6)
        lines = [["check", "m"], ["compile", "m", "--json"], ["diff", str(model), "m", "--json"]]
        return Case(*named(number, f"{name} {path}"), lines, chain(copy_of(model), files({f"m/{path}": changed.encode()})))

    return case


def toml_pool(rust_repo: Path) -> list[str]:
    texts = [text for _, text in sources.tables(rust_repo)]
    texts += [(model / "crucible.toml").read_text(encoding="utf-8") for _, model in sources.corpus(rust_repo)]
    return words_of(texts, TOML_WORD) + ODD_VALUES * 4


def manifest_cases(rust_repo: Path) -> Draw:
    models, pool = sources.corpus(rust_repo), toml_pool(rust_repo)

    def case(number: str, draw: random.Random) -> Case:
        name, model = draw.choice(models)
        text = (model / "crucible.toml").read_text(encoding="utf-8")
        changed = with_mutation(text, TOML_WORD, pool, draw, draw.choice([1, 1, 2]), rough=0.2)
        lines = [["check", "m"], ["compile", "m", "--json"], ["diff", str(model), "m", "--json"]]
        return Case(*named(number, name), lines, chain(copy_of(model), files({"m/crucible.toml": changed})))

    return case


def is_toml(text: str) -> bool:
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return False
    return True


def policy_cases(rust_repo: Path) -> Draw:
    models, pool = sources.corpus(rust_repo), toml_pool(rust_repo)
    policies = [(name, text) for name, text in sources.policies(rust_repo) if is_toml(text)]

    def case(number: str, draw: random.Random) -> Case:
        (name, model), (other, new), (policy, text) = draw.choice(models), draw.choice(models), draw.choice(policies)
        changed = with_mutation(text, TOML_WORD, pool, draw, draw.choice([0, 1, 1, 2]), rough=0.2)
        lines = [["check", str(model), "--config", "p.toml"], ["diff", str(model), str(new), "--config", "p.toml", "--json"]]
        return Case(*named(number, f"{policy} over {name} and {other}"), lines, files({"p.toml": changed}))

    return case


def release_cases(rust_repo: Path) -> Draw:
    models = [(name, model) for name, model in sources.corpus(rust_repo) if (model / "releases").is_dir()]

    def case(number: str, draw: random.Random) -> Case:
        name, model = draw.choice(models)
        path = draw.choice(sorted((model / "releases").iterdir()))
        text, kind = path.read_text(encoding="utf-8"), draw.random()
        at = draw.randrange(len(text))
        if kind < 0.5:
            value = draw.choice(list(JSON_VALUE.finditer(text)))
            text = text[: value.start()] + draw.choice(['"x"', "1", "null", "true", "[]", "{}", '""', "5", "999"]) + text[value.end() :]
        elif kind < 0.7:
            text = text[:at]
        elif kind < 0.85:
            text = text[:at] + text[at + 1 :]
        else:
            text = re.sub(r'"format":\s*\d+', f'"format": {draw.randrange(7)}', text)
        oldest = sorted((model / "releases").glob("*.json"))[0].stem
        lines = [["check", "m"], ["freeze", "m"], ["diff", "m", str(model), "--json"], ["upgrade-guide", "m", "--from", oldest]]
        damaged = {f"m/{path.relative_to(model).as_posix()}": text}
        return Case(*named(number, f"{name} {path.name}"), lines, chain(copy_of(model), files(damaged)))

    return case


def text_cases(rust_repo: Path, seed: int, count: int) -> Iterable[Case]:
    texts = sources.model_texts(rust_repo)
    random.Random(f"{seed} texts of tests").shuffle(texts)
    for name, text in texts[:count]:
        lines = [["check", "m"], ["compile", "m", "--json"], ["generate", "rust", "m", "--out", "rust"], ["generate", "openapi", "m", "--out", "openapi.json"]]
        yield Case("texts of tests", name, lines, files({"m/crucible.toml": MANIFEST, "m/shop.cru": text}))


def pattern_cases(seed: int, count: int) -> Iterable[Case]:
    drawn = []
    for i in range(count):
        draw = random.Random(f"{seed} patterns {i}")
        drawn.append((f"{i}: ", "".join(draw.choice(ATOMS) for _ in range(draw.randint(1, 7)))))
    for prefix, pattern in [*(("", pattern) for pattern in PATTERNS), *drawn]:
        examples = "".join(f" example {quoted(f'x{i}')} {{ input {{ a: {quoted(subject)} }} }}\n" for i, subject in enumerate(SUBJECTS))
        model = f'{sources.SERVICE}operation Ping {{\n http POST "/ping"\n input {{\n  a?: string {{ pattern {quoted(pattern)} }}\n }}\n{examples}}}\n'
        lines = [["check", "m"], *(["generate", language, "m", "--out", language, *PACKAGES[language]] for language in ("ts", "python"))]
        name = pattern if len(pattern) <= 60 else f"{pattern[:40]}... of {len(pattern)}"
        yield Case("patterns", prefix + name, lines, files({"m/crucible.toml": MANIFEST, "m/shop.cru": model}))


def quoted(text: str) -> str:
    return json.dumps(text, ensure_ascii=False)
