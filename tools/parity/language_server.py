"""Layer 5 of the parity harness: editing sessions with both language servers, and the formatter.

A session opens some files of a model, changes them at random, and asks both servers the same
questions about the same places. It is judged like any case (`judging.py`): each answer is one
output, and the diagnostics published for a file are its contents.
"""

from __future__ import annotations

import contextlib
import json
import queue
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
import tomllib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterable

import sources
from commands import copy_of
from judging import Case, Outcome, Verdict, read_tree, verdict
from mutations import WORD

GROUPS = ["sessions", "fmt"]
# How many sessions a routine run has, and the rounds of questions in each.
SESSIONS = 200
ROUNDS = 12
# How long an answer, and the end of a server, may take.
PATIENCE = 30.0
# How long servers are idle and silent once they have said everything.
QUIET = 0.1
INSERTED = [
    "", "@", " ", "x", "{", "\n", '"', "resource ", "é🦀", "http ", "input {\n", 'example "', "$", "$X.", ".", "errors [", " = ", ": ", "<",
    "\n/// See [é](https://é.example/a b), and [no host](https://é@/a).\n",]
NAME = re.compile(r"\b[A-Z]\w+")
PLAIN_STRING = re.compile(r": string\b(?! \{)")
NEW_NAMES = ["Zed", "zed", "9x", "A b", "order", "é"]
CLIENTS: list[dict[str, Any]] = [
    {},
    {
        "workspace": {"didChangeWatchedFiles": {"dynamicRegistration": True}},
        "textDocument": {"completion": {"completionItem": {"snippetSupport": True}}},
    },
]
# Asked at a place in a file.
AT_PLACE = ["completion", "definition", "typeDefinition", "prepareRename", "documentHighlight", "signatureHelp", "hover"]
# Asked of a whole file.
OF_FILE = ["documentSymbol", "foldingRange", "documentLink", "codeLens", "semanticTokens/full"]
QUESTIONS = [
    *(f"textDocument/{name}" for name in [*AT_PLACE, *OF_FILE, "references", "rename", "codeAction", "formatting", "rangeFormatting", "inlayHint"]),
    "workspace/symbol",
]
FORMAT = {"tabSize": 4, "insertSpaces": True}


class Stopped(Exception):
    """The server ended."""


class Server:
    def __init__(self, binary: Path):
        self.process = subprocess.Popen([str(binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.messages: queue.Queue[dict | None] = queue.Queue()
        self.diagnostics: dict[str, list[dict]] = {}
        self.requests: list[dict] = []
        self.sent = 0
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self) -> None:
        stream = self.process.stdout
        while True:
            length = 0
            while (line := stream.readline()) not in (b"\r\n", b""):
                name, _, value = line.partition(b":")
                if name.lower() == b"content-length":
                    length = int(value)
            if not line:
                self.messages.put(None)
                return
            self.messages.put(json.loads(stream.read(length)))

    def send(self, message: dict) -> None:
        body = json.dumps({"jsonrpc": "2.0", **message}).encode()
        try:
            self.process.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            self.process.stdin.flush()
        except BrokenPipeError:
            pass  # The next question finds that the server has ended.

    def notify(self, method: str, params: Any) -> None:
        self.send({"method": method, "params": params})

    def ask(self, method: str, params: Any) -> Any:
        self.sent += 1
        self.send({"id": self.sent, "method": method, "params": params})
        until = time.monotonic() + PATIENCE
        while (left := until - time.monotonic()) > 0:
            try:
                message = self.next(left)
            except queue.Empty:
                break
            if "method" not in message and message.get("id") == self.sent:
                return message.get("result", message.get("error"))
        raise TimeoutError(f"{self.process.args[0]} did not answer {method} in {PATIENCE} s")

    def next(self, timeout: float) -> dict:
        """The next message, noted if it is not an answer."""
        message = self.messages.get(timeout=timeout)
        if message is None:
            raise Stopped(f"stopped with exit code {self.end()}")
        if message.get("method") == "textDocument/publishDiagnostics":
            self.diagnostics[message["params"]["uri"]] = message["params"]["diagnostics"]
        elif "method" in message:
            self.requests.append({key: value for key, value in message.items() if key != "id"})
            if "id" in message:
                self.send({"id": message["id"], "result": None})
        return message

    def drain(self) -> bool:
        """Notes what has arrived, and says whether anything had. That the server has ended is left
        for the next question to find, which writes it down."""
        arrived = False
        for _ in range(self.messages.qsize()):
            if self.messages.queue[0] is None:
                break
            self.next(0)
            arrived = True
        return arrived

    def is_busy(self) -> bool:
        """Whether a thread of the server is running, or waiting for a processor to run on."""
        try:
            stats = [(task / "stat").read_text() for task in Path(f"/proc/{self.process.pid}/task").iterdir()]
        except OSError:
            return False
        return any(stat.rpartition(")")[2].split()[0] in "RD" for stat in stats)

    def end(self) -> int | str:
        try:
            return self.process.wait(PATIENCE)
        except subprocess.TimeoutExpired:
            self.process.kill()
            return "none"

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        self.reader.join()
        self.process.stdout.close()
        with contextlib.suppress(BrokenPipeError):  # What a server that ended had not read.
            self.process.stdin.close()


class Session:
    """Both servers side by side over one copy of a model, and what each has said."""

    def __init__(self, servers: list[Server], root: Path, answered: Counter[str]):
        self.servers = servers
        self.root = root
        self.outcomes = [Outcome([], [], [], {}) for _ in servers]
        self.answered = answered

    def ask(self, method: str, params: Any) -> None:
        said, stopped = [], False
        for server in self.servers:
            try:
                answer = server.ask(method, params)
            except Stopped as why:
                said.append(f"the server {why}")
                stopped = True
                continue
            if answer and "code" not in answer:
                self.answered[method] += 1
            said.append(self.shown(answer))
        for outcome, text in zip(self.outcomes, said):
            # Where one server stopped there is nothing to compare the other's answer with.
            text = "the server answered" if stopped and not text.startswith("the server ") else text
            outcome.out.append(f"{method} {self.shown(params)}\n{text}\n")
        if stopped:
            raise Stopped

    def shown(self, value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True).replace(self.root.as_uri(), "").replace(str(self.root), "")

    def notify(self, method: str, params: Any) -> None:
        for server in self.servers:
            server.notify(method, params)

    def settle(self) -> None:
        """Waits for the work the servers do while nobody asks them anything: until both have been
        idle and silent for a while."""
        quiet = started = time.monotonic()
        while time.monotonic() - quiet < QUIET:
            restless = [str(server.process.args[0]) for server in self.servers if server.drain() or server.is_busy()]
            if restless:
                quiet = time.monotonic()
                if quiet - started > PATIENCE:
                    raise TimeoutError(f"{' and '.join(restless)} never came to rest in {PATIENCE} s")
            time.sleep(0.01)

    def finish(self) -> None:
        for server, outcome in zip(self.servers, self.outcomes):
            for uri, diagnostics in server.diagnostics.items():
                name = uri.removeprefix(self.root.as_uri() + "/m/")
                outcome.tree[name] = "".join(self.line(name, diagnostic) for diagnostic in diagnostics).encode()
            outcome.out.append("".join(self.shown(request) + "\n" for request in server.requests))

    def line(self, name: str, diagnostic: dict) -> str:
        start, end = (f"{at['line'] + 1}:{at['character'] + 1}" for at in (diagnostic["range"]["start"], diagnostic["range"]["end"]))
        rest = {key: value for key, value in diagnostic.items() if key not in ("range", "message")}
        return f"{name}:{start}-{end}: {diagnostic['message'].replace(str(self.root), '')} {self.shown(rest)}\n"


def edit(session: Session, model: Path, draw: random.Random) -> None:
    folder = session.root / "m"
    start = {
        "processId": None,
        "rootUri": folder.as_uri(),
        "capabilities": draw.choice(CLIENTS),
        "workspaceFolders": [{"uri": folder.as_uri(), "name": "m"}],
    }
    if draw.random() < 0.6:
        start["initializationOptions"] = {"showReferences": True}
    session.ask("initialize", start)
    session.notify("initialized", {})
    # Finding the packages is work the servers do beside the first requests.
    session.settle()
    paths = [folder / path.relative_to(model) for path in sorted(model.rglob("*.cru"))]
    manifest = folder / "crucible.toml"
    # With a manifest it cannot read, the Rust server takes the open files alone, in no fixed order.
    # So a session that changes the manifest opens one.
    changes_manifest = draw.random() < 0.25
    paths = draw.sample(paths, min(1 if changes_manifest else 3, len(paths)))
    text = {path: path.read_text(encoding="utf-8") for path in [*paths, manifest]}
    for path in text:
        document = {"uri": path.as_uri(), "languageId": "crucible", "version": 1, "text": text[path]}
        session.notify("textDocument/didOpen", {"textDocument": document})
        session.ask("textDocument/documentSymbol", {"textDocument": {"uri": path.as_uri()}})
    for version in range(2, ROUNDS + 2):
        path = manifest if changes_manifest and draw.random() < 0.5 else draw.choice(paths or [manifest])
        at = draw.randrange(len(text[path]) + 1)
        if draw.random() < 0.5 and (path != manifest or changes_manifest):
            names, strings = (list(word.finditer(text[path])) for word in (NAME, PLAIN_STRING))
            kind = draw.random()
            if strings and kind < 0.1:
                at, added, dropped = draw.choice(strings).end(), ' { pattern "(" }', 0
            elif names and kind < 0.4:
                # A misspelt name, for which there are quick fixes.
                name = draw.choice(names)
                at = draw.randrange(name.start() + 1, name.end())
                added, dropped = draw.choice([("", 1), ("e", 0)])
            else:
                added, dropped = draw.choice(INSERTED), draw.choice([0, 0, 1, 5, 20])
            text[path] = text[path][:at] + added + text[path][at + dropped :]
            at += len(added)
            change = {"textDocument": {"uri": path.as_uri(), "version": version}, "contentChanges": [{"text": text[path]}]}
            session.notify("textDocument/didChange", change)
        if draw.random() < 0.1:
            path.write_text(text[path], encoding="utf-8", newline="")
            session.notify("textDocument/didSave", {"textDocument": {"uri": path.as_uri()}})
        question(session, path, text[path], at, draw)
    session.settle()
    session.ask("workspace/symbol", {"query": ""})
    session.ask("shutdown", None)
    session.notify("exit", None)
    for server, outcome in zip(session.servers, session.outcomes):
        outcome.out.append(f"the server ended with exit code {server.end()}\n")


def question(session: Session, path: Path, text: str, at: int, draw: random.Random) -> None:
    """Asks everything there is to ask about one place."""
    before = text[:at]
    line = before.count("\n")
    here = {"line": line, "character": len(before.rpartition("\n")[2].encode("utf-16-le")) // 2}
    other = draw.randrange(text.count("\n") + 1)
    whole = {"start": {"line": 0, "character": 0}, "end": {"line": 99999, "character": 0}}
    part = {"start": {"line": min(line, other), "character": 0}, "end": {"line": max(line, other), "character": 0}}
    document = {"textDocument": {"uri": path.as_uri()}}
    place = {**document, "position": here}
    for name in AT_PLACE:
        session.ask(f"textDocument/{name}", place)
    session.ask("textDocument/references", {**place, "context": {"includeDeclaration": draw.random() < 0.5}})
    session.ask("textDocument/rename", {**place, "newName": draw.choice(NEW_NAMES)})
    chosen = draw.choice([whole, part, {"start": here, "end": here}])
    # Both are told of the first server's diagnostics, so both are asked the same.
    reported = session.servers[0].diagnostics.get(path.as_uri(), [])
    session.ask("textDocument/codeAction", {**document, "range": chosen, "context": {"diagnostics": reported}})
    for name in OF_FILE:
        session.ask(f"textDocument/{name}", document)
    session.ask("textDocument/formatting", {**document, "options": FORMAT})
    session.ask("textDocument/rangeFormatting", {**document, "range": part, "options": FORMAT})
    session.ask("textDocument/inlayHint", {**document, "range": whole})
    session.ask("workspace/symbol", {"query": draw.choice(["", "city", "O", "x"])})


def copy_session_model(model: Path, root: Path) -> None:
    """Keep sibling dependencies such as leyline-graph's ../standards. Without them the
    servers fall back to just the open files, whose order varies in Rust."""
    copy_of(model)(root)
    try:
        manifest = tomllib.loads((model / "crucible.toml").read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        return
    package = manifest.get("model")
    dependencies = package.get("dependencies") if isinstance(package, dict) else None
    if not isinstance(dependencies, dict):
        return
    for entry in dependencies.values():
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str):
            continue
        # Only a direct sibling can be copied beside m in the session directory.
        parts = Path(path).parts
        if len(parts) != 2 or parts[0] != ".." or parts[1] == "..":
            continue
        sibling = model.with_name(parts[1])
        target = root / sibling.name
        if not target.exists() and not sibling.is_symlink() and (sibling / "crucible.toml").is_file():
            shutil.copytree(sibling, target, symlinks=True)


def hold_session(case: Case, model: Path, draw: random.Random, binaries: list[Path], scratch: Path, answered: Counter[str]) -> Verdict:
    started = time.monotonic()
    root = Path(tempfile.mkdtemp(prefix="session-", dir=scratch))
    copy_session_model(model, root)
    servers = [Server(binary) for binary in binaries]
    session = Session(servers, root, answered)
    try:
        edit(session, model, draw)
        session.finish()
    except Stopped:
        pass
    except TimeoutError as why:
        return Verdict(case, "fail", f"the case did not run: {why}")
    finally:
        for server in servers:
            server.close()
        shutil.rmtree(root, ignore_errors=True)
    return verdict(case, *session.outcomes, started)


def format_model(case: Case, model: Path, draw: random.Random, server: Path, blood: Path, scratch: Path) -> Verdict:
    """The files of a model as `crucible fmt` of Blood writes them, and as the Rust language server
    does: the Rust CLI has no such command. Their spaces and indents are changed first."""
    started = time.monotonic()
    roots = [Path(tempfile.mkdtemp(prefix="format-", dir=scratch)) for _ in range(2)]
    for path in sorted(model.rglob("*.cru")):
        words = WORD.findall(path.read_text(encoding="utf-8"))
        text = "".join(re.sub(r" +", lambda _: " " * draw.randint(1, 5), word) if word.isspace() else word for word in words)
        for root in roots:
            (root / path.relative_to(model)).parent.mkdir(parents=True, exist_ok=True)
            (root / path.relative_to(model)).write_text(text, encoding="utf-8", newline="")
    rust = Server(server)
    try:
        rust.ask("initialize", {"processId": None, "rootUri": roots[0].as_uri(), "capabilities": {}})
        rust.notify("initialized", {})
        for path in sorted(roots[0].rglob("*.cru")):
            document = {"uri": path.as_uri(), "languageId": "crucible", "version": 1, "text": path.read_text(encoding="utf-8")}
            rust.notify("textDocument/didOpen", {"textDocument": document})
            edits = rust.ask("textDocument/formatting", {"textDocument": {"uri": path.as_uri()}, "options": FORMAT})
            path.write_text(applied(document["text"], edits or []), encoding="utf-8", newline="")
        ran = subprocess.run([str(blood), "fmt", str(roots[1])], capture_output=True, timeout=PATIENCE)
        sides = [Outcome([0], [], [], read_tree(roots[0])), Outcome([ran.returncode], [], [], read_tree(roots[1]))]
        return verdict(case, *sides, started)
    except (Stopped, TimeoutError, subprocess.SubprocessError) as why:
        return Verdict(case, "fail", f"the case did not run: {why}")
    finally:
        rust.close()
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)


def applied(text: str, edits: list[dict]) -> str:
    """`text` after a server's edits, whose columns count UTF-16 units."""
    lines = re.findall(r"[^\n]*\n|[^\n]+$", text) or [""]
    starts = [0]
    for line in lines:
        starts.append(starts[-1] + len(line))

    def offset(at: dict) -> int:
        if at["line"] >= len(lines):
            return len(text)
        return starts[at["line"]] + len(lines[at["line"]].encode("utf-16-le")[: 2 * at["character"]].decode("utf-16-le"))

    for change in sorted(edits, key=lambda e: offset(e["range"]["start"]), reverse=True):
        text = text[: offset(change["range"]["start"])] + change["newText"] + text[offset(change["range"]["end"]) :]
    return text


def run(
    servers: list[Path], blood: Path, rust_repo: Path, matches: Callable[[str], bool], jobs: int, seed: int, scale: int
) -> Iterable[tuple[str, list[Verdict]]]:
    models = sources.corpus(rust_repo)
    answered: Counter[str] = Counter()
    with tempfile.TemporaryDirectory(prefix="parity-") as scratch, ThreadPoolExecutor(jobs) as pool:

        def session(number: int) -> Verdict | None:
            draw = random.Random(f"{seed} sessions {number}")
            name, model = draw.choice(models)
            case = Case("sessions", f"{number}: {name}", [])
            return hold_session(case, model, draw, servers, Path(scratch), answered) if matches(f"sessions {case.name}") else None

        def formatted(model: tuple[str, Path]) -> Verdict | None:
            case = Case("fmt", model[0], [])
            draw = random.Random(f"{seed} fmt {model[0]}")
            return format_model(case, model[1], draw, servers[0], blood, Path(scratch)) if matches(f"fmt {case.name}") else None

        held = [held for held in pool.map(session, range(SESSIONS * scale)) if held]
        if len(held) == SESSIONS * scale:
            # A question nobody ever answers compares nothing.
            held += [Verdict(Case("sessions", name, []), "fail", "no session had an answer to it") for name in QUESTIONS if not answered[name]]
        yield "sessions", held
        yield "fmt", [done for done in pool.map(formatted, models) if done]
