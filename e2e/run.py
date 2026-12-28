#!/usr/bin/env python3
"""Runs the end-to-end pairings of the Blood and Rust runtimes over real HTTP.

    python3 e2e/run.py [--rust-repo /path/to/crucible] [PAIRING ...]

See README.md beside this file for the pairings and for what covers each Rust test."""
import argparse
import atexit
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
WORK = os.path.join(HERE, ".work")
sys.path[:0] = [f"{REPO}/codegen/blood/e2e", f"{REPO}/tools/parity"]
import floats_proxy  # noqa: E402
import head_limits  # noqa: E402
import lambda_events  # noqa: E402
import models  # noqa: E402  the model of each generated package
import reference  # noqa: E402  the Rust commit this repository is compared with
import test_cases  # noqa: E402
import verify  # noqa: E402  the generator's own workspace, driver and manifests
import wire  # noqa: E402

# The Blood packages beside this file.
BLOOD = ("client_models", "floats_client", "hosting", "test_services", "weather_client", "weather_service")

SLOT = os.environ.get("BLOOD_SLOT", "").split()


def say(text):
    print(text, flush=True)


def mirror(source, target, skip=lambda path: False):
    """Makes `target` hold what `source` does, writing only what differs, so that builds stay
    incremental."""
    wanted = set()
    for folder, _, files in os.walk(source):
        for file in files:
            path = os.path.join(folder, file)
            inside = os.path.relpath(path, source)
            if skip(inside):
                continue
            wanted.add(inside)
            put(os.path.join(target, inside), open(path, "rb").read())
    for folder, _, files in os.walk(target):
        for file in files:
            path = os.path.join(folder, file)
            if os.path.relpath(path, target) not in wanted:
                os.remove(path)


def put(path, data):
    if isinstance(data, str):
        data = data.encode()
    if os.path.isfile(path) and open(path, "rb").read() == data:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def contents(root):
    """The bytes of every file under `root`, by its path there."""
    paths = [os.path.join(folder, file) for folder, _, files in os.walk(root) for file in files]
    return {os.path.relpath(path, root): open(path, "rb").read() for path in paths}


def digest(*folders):
    h = hashlib.sha256()
    for root in folders:
        for folder, names, files in os.walk(root):
            names.sort()
            for file in sorted(files):
                path = os.path.join(folder, file)
                h.update(path.encode())
                h.update(open(path, "rb").read())
    return h.hexdigest()


def blood(cwd, *args):
    done = subprocess.run([*SLOT, "blood", *args], cwd=cwd, capture_output=True, text=True)
    said = done.stdout + done.stderr
    if done.returncode != 0 or (args[0] == "lint" and "lint[" in said):
        sys.exit(f"blood {' '.join(args)}\n{said[-8000:]}")
    return said


def driver():
    """The generator, built from this checkout."""
    work = f"{WORK}/gen"
    stamp = digest(*(f"{REPO}/{folder}" for folder in ("compiler", "codegen", "apps/cli", "tools/sdk_release")))
    if os.path.isfile(f"{work}/stamp") and open(f"{work}/stamp").read() == stamp:
        return f"{work}/driver"
    say("building the generator")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    verify.prepare(work)
    blood(work, "pkg", "fetch")
    blood(work, "pkg", "lock")
    blood(work, "build", "--dev", "crucible.cli.main", "-o", f"{work}/driver")
    put(f"{work}/stamp", stamp)
    return f"{work}/driver"


def generate(rust_repo):
    """Every package of `models.PACKAGES`, under `gen/` of the runner's Blood workspace."""
    tool = driver()
    names = {}
    for name, (side, model, options) in models.PACKAGES.items():
        out = f"{WORK}/out/{name}"
        shutil.rmtree(out, ignore_errors=True)
        ok, said = verify.generate(f"{WORK}/gen", side, models.path(rust_repo, model, WORK), out, options)
        if not ok:
            sys.exit(f"{model}: {said}")
        file = f"{out}/{'crucible_service' if side == 'server' else 'client'}.blood"
        text = open(file).read()
        root = re.search(r"(?m)^namespace ([\w.]+)$", text).group(1)
        put(file, verify.renamed(text, root, name))
        if side == "server":
            put(f"{out}/package.blood", verify.manifest(name, verify.SERVER_CAPS, verify.SERVER_DEPS))
        else:
            manifest = open(f"{out}/package.blood").read()
            put(f"{out}/package.blood", re.sub(r'name: "[^"]*"', f'name: "{name}"', manifest, count=1))
        shutil.rmtree(f"{out}/snippets", ignore_errors=True)
        mirror(out, f"{WORK}/blood/gen/{name}")
        names[name] = side
    for stale in set(os.listdir(f"{WORK}/blood/gen")) - set(names):
        shutil.rmtree(f"{WORK}/blood/gen/{stale}")


def workspace(rust_repo):
    """The runtime, the generated packages and the end-to-end packages, as one workspace."""
    work = f"{WORK}/blood"
    generate(rust_repo)
    mirror(f"{REPO}/runtime", f"{work}/runtime", lambda path: path.endswith("_tests.blood"))
    for folder in ("ir", "lang", "revision"):
        mirror(f"{REPO}/compiler/{folder}", f"{work}/compiler/{folder}", lambda path: path.endswith("_tests.blood"))
    mirror(f"{REPO}/tools/host_support", f"{work}/tools/host_support")
    for package in BLOOD:
        mirror(f"{HERE}/{package}", f"{work}/e2e/{package}")
    put(f"{work}/e2e/test_services/additive.blood", additive_shop())
    root = open(f"{REPO}/workspace.blood").read()
    put(f"{work}/workspace.blood", re.sub(r'(?s)members: \[.*?\]', 'members: [\n        "compiler/*"\n        "runtime/*"\n        "tools/host_support"\n        "gen/*"\n        "e2e/*"\n    ]', root, count=1))
    # Refresh an older workspace too. Blood shares fetched packages between workspaces.
    put(f"{work}/package.lock", verify.read(f"{REPO}/package.lock"))
    blood(work, "pkg", "fetch")
    blood(work, "pkg", "lock")
    return work


def additive_shop():
    """The shop's handlers and hooks over the additive model: they are to compile against it
    unchanged, with the one operation it adds."""
    text = open(f"{HERE}/weather_service/shop.blood").read()
    for old, new in (
        ("namespace weather_service", "namespace test_services"),
        ("pub layer Shop:\n    shop.DeleteItemOp,", "pub layer Additive:\n    shop.FindLabelsOp, shop.DeleteItemOp,"),
        ("    fn get_item(", "    fn find_labels(_ctx: crucible.server.RequestContext, input: shop.FindLabelsInput) -> shop.FindLabelsOutput {\n"
         "        shop.FindLabelsOutput { labels: [shop.Label { title: input.title.clone(), size: .Some(\"4\"), shelf: .Some(\"top\") }] }\n    }\n\n    fn get_item("),
    ):
        text = replaced(text, old, new)
    return re.sub(r"\bshop\.", "additive.", text)


def rust_overlay(rust_repo):
    """The Rust repository as Cargo sees it, with `e2e/` copied so that its builds, generated
    clients and the changes below stay out of the checkout."""
    work = f"{WORK}/rust"
    os.makedirs(work, exist_ok=True)
    for entry in ("crates", "tests", "docs", "Cargo.toml", "Cargo.lock", "LICENSE", "README.md"):
        link = f"{work}/{entry}"
        if os.path.islink(link) and os.readlink(link) != f"{rust_repo}/{entry}":
            os.remove(link)
            # Cargo goes by a file's date, and those of another checkout may be older.
            shutil.rmtree(f"{work}/e2e/target", ignore_errors=True)
        if not os.path.islink(link):
            os.symlink(f"{rust_repo}/{entry}", link)
    changed = rust_changes(rust_repo)
    copied = lambda path: path in changed or path.split("/")[0] in ("target", "generated") or "/dist/" in path
    mirror_over(f"{rust_repo}/e2e", f"{work}/e2e", copied)
    for path, text in changed.items():
        put(f"{work}/e2e/{path}", text)
    return work


def mirror_over(source, target, skip):
    """`mirror`, keeping what `target` has of its own."""
    for folder, names, files in os.walk(source):
        names[:] = [name for name in names if name not in ("target", "node_modules")]
        for file in files:
            path = os.path.join(folder, file)
            inside = os.path.relpath(path, source)
            if not skip(inside):
                put(os.path.join(target, inside), open(path, "rb").read())


def replaced(text, old, new):
    """`text` with its one `old` as `new`: a Rust test that moved on must not pass unpatched."""
    if text.count(old) != 1:
        sys.exit(f"the Rust test has {text.count(old)} of:\n{old}")
    return text.replace(old, new)


def rust_function(text, head):
    """The top-level function that starts with `head`, whole."""
    start = text.index(head)
    return text[start : text.index("\n}\n", start) + 3]


def rust_changes(rust_repo):
    """What of the Rust `e2e/` differs in the overlay: its client tests, unchanged but for where
    their server comes from."""
    read = lambda path: open(f"{rust_repo}/e2e/{path}").read()
    live = open(f"{HERE}/rust/live.rs").read()
    client = read("weather-client/tests/client.rs")
    serve = rust_function(client, "async fn serve() -> String {")
    client = replaced(client, serve, 'async fn serve() -> String {\n    live::endpoint("weather")\n}\n')
    client = replaced(client, "use weather_service::MemoryCities;\n", "\nmod live;\n")
    channels = read("weather-client/tests/channels.rs")
    channels = replaced(channels, rust_function(channels, "struct Server {"), open(f"{HERE}/rust/hub.rs").read().split("\n\n", 1)[1])
    channels = replaced(channels, rust_function(channels, "async fn serve() -> Server {\n    let hub"), "mod live;\n")
    channels = replaced(channels, "use weather_service::runner::{self, Hub, RunnerChannelSender, RunnerEvent as ServerEvent};\n", "")
    channels = replaced(channels, "use crucible_server_runtime_rust::Crucible;\n", "")
    ours = lambda path: open(f"{HERE}/rust/{path}").read()
    # The model of this repository that the Rust test services also serve.
    floats = {f"weather-service/e2e-floats/{file}": open(f"{models.FLOATS}/{file}").read() for file in sorted(os.listdir(models.FLOATS))}
    build = replaced(read("weather-service/build.rs"), "fn main() {\n", "fn main() {\n    e2e_floats();\n") + "\n" + ours("floats_build.rs")
    client_build = replaced(read("weather-client/build.rs"), "fn main() {\n", "fn main() {\n    e2e_floats_client();\n") + "\n" + ours("floats_client_build.rs")
    served = {f"weather-service/tests/{file}": read(f"weather-service/tests/{file}") + "\n" + ours(f"tests/{file}") for file in sorted(os.listdir(f"{HERE}/rust/tests"))}
    return {
        **served,
        **floats,
        "weather-service/build.rs": build,
        "weather-service/examples/e2e_floats/mod.rs": ours("floats.rs"),
        "weather-service/examples/e2e_server.rs": ours("server.rs"),
        "weather-service/examples/e2e_tests.rs": ours("test_services.rs"),
        "weather-service/examples/serving/mod.rs": ours("serving.rs"),
        "weather-client/build.rs": client_build,
        "weather-client/examples/e2e_floats_client.rs": ours("floats_client.rs"),
        "weather-client/tests/live/mod.rs": live,
        "weather-client/tests/live_client.rs": client,
        "weather-client/tests/live_channels.rs": channels,
    }


class Servers:
    """The processes of one pairing. Each has a process group of its own, so that stopping it
    also stops what it started."""

    def __init__(self):
        self.running = []
        atexit.register(self.stop)

    def spawn(self, command, **options):
        process = subprocess.Popen(command, start_new_session=True, **options)
        self.running.append(process)
        return process

    def start(self, program, name, **env):
        """Starts `program NAME`, which logs to a file."""
        with open(f"{WORK}/{os.path.basename(program)}-{name}.log", "w") as log:
            return self.spawn([program, name], stdout=subprocess.PIPE, stderr=log, text=True, env={**os.environ, **env})

    def serve(self, program, name, **env):
        """Starts `program NAME` on a free local port, and returns its address."""
        line = self.start(program, name, **env).stdout.readline()
        if not line.startswith("listening on "):
            sys.exit(f"{program} {name} did not start: {line}{open(f'{WORK}/{os.path.basename(program)}-{name}.log').read()[-2000:]}")
        return line.split()[-1]

    def run(self, command, cwd, timeout=1800, **env):
        """Runs a test program to its end, and returns whether it succeeded and what it said.

        It speaks to a file, not to a pipe: a server one of its tests started may outlive it, and
        would keep the pipe open."""
        with tempfile.TemporaryFile("w+") as out:
            process = self.spawn(command, cwd=cwd, stdout=out, stderr=subprocess.STDOUT, env={**os.environ, **env})
            try:
                process.wait(timeout=timeout)
                late = ""
            except subprocess.TimeoutExpired:
                late = f"\nno end after {timeout} s: {' '.join(command)}"
            self.end(process)
            out.seek(0)
            return process.returncode == 0 and not late, out.read() + late

    def end(self, process):
        for sent in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sent)
            except ProcessLookupError:
                break
            for _ in range(20):
                if process.poll() is not None and not group_lives(process.pid):
                    break
                time.sleep(0.05)
        process.wait()
        self.running.remove(process)

    def stop(self):
        for process in list(self.running):
            self.end(process)


def group_lives(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False


class Tally:
    """What each pairing passed and failed."""

    def __init__(self):
        self.rows = []
        self.group = None

    def add(self, pairing, passed, failed, said=""):
        self.rows.append((self.group, pairing, passed, failed))
        say(f"{'ok' if passed and not failed else 'FAILED'}  {pairing}: {passed} passed, {failed} failed")
        if failed or not passed:
            say(said[-8000:])

    def by_group(self):
        order = []
        totals = {}
        for group, label, passed, failed in self.rows:
            key = group if group is not None else label
            if key not in totals:
                order.append(key)
                totals[key] = [0, 0]
            totals[key][0] += passed
            totals[key][1] += failed
        return [(key, totals[key][0], totals[key][1]) for key in order]

    def totals(self):
        return (
            sum(passed for _, _, passed, _ in self.rows),
            sum(failed for _, _, _, failed in self.rows),
        )

    def format_summary(self):
        lines = [""]
        for _, pairing, passed, failed in self.rows:
            lines.append(f"{passed:5} passed {failed:3} failed  {pairing}")
        lines.append("")
        for group, passed, failed in self.by_group():
            lines.append(f"{passed:5} passed {failed:3} failed  pairing {group}")
        total_passed, total_failed = self.totals()
        lines.append(f"{total_passed:5} passed {total_failed:3} failed  overall")
        return lines

    def failed(self):
        return not self.rows or any(failed or not passed for _, _, passed, failed in self.rows)


class Run:
    """What the pairings share: the checkouts and programs, each made when it is first asked
    for."""

    def __init__(self, rust_repo):
        self.rust_repo = rust_repo
        self.servers = Servers()
        self.tally = Tally()
        self.made = {}
        # Which of the accepted differences from Rust some answer still showed.
        self.reasons = set()

    def once(self, name, make):
        if name not in self.made:
            say(f"building {name}")
            self.made[name] = make()
        return self.made[name]

    def blood(self):
        return self.once("the Blood workspace", lambda: workspace(self.rust_repo))

    def rust(self):
        return self.once("the Rust overlay", lambda: rust_overlay(self.rust_repo))

    def blood_server(self, package="weather_service"):
        def make():
            program = f"{WORK}/bin/{package}"
            os.makedirs(f"{WORK}/bin", exist_ok=True)
            blood(work, "build", "--dev", f"{package}.main", "-o", program)
            return program

        work = self.blood()
        return self.once(f"the Blood {package}", make)

    def rust_server(self, example="e2e_server"):
        def make():
            cargo(f"{work}/e2e", "build", "--locked", "-p", "weather-service", "--example", example)
            return f"{work}/e2e/target/debug/examples/{example}"

        work = self.rust()
        return self.once(f"the Rust {example}", make)

    def cli(self):
        def make():
            os.makedirs(f"{WORK}/bin", exist_ok=True)
            done(subprocess.run([*SLOT, f"{REPO}/tools/build_cli.sh", f"{WORK}/bin/crucible", "--dev"], capture_output=True, text=True))
            return f"{WORK}/bin/crucible"

        return self.once("the Blood crucible", make)

    def typescript(self):
        """The TypeScript tests, built with clients this checkout generates."""
        def make():
            root, ours = self.rust(), self.cli()
            cargo(root, "build", "--locked", "-p", "crucible-cli")
            for options in (
                ["weather", "tests/models/weather"],
                ["shop-v1", "e2e/weather-service/versioned", "--api-version", "v1"],
                ["runner", "tests/models/runner-channel"],
            ):
                name, *options = options
                trees = []
                for tool, out in ((ours, f"e2e/generated/{name}-ts"), ("target/debug/crucible", f"e2e/generated-by-rust/{name}-ts")):
                    shutil.rmtree(f"{root}/{out}", ignore_errors=True)
                    done(subprocess.run([tool, "generate", "ts", *options, "--out", out, "--package-name", f"@example/{name}"], cwd=root, capture_output=True, text=True))
                    trees.append(contents(f"{root}/{out}"))
                differ = [file for file in sorted({*trees[0], *trees[1]}) if trees[0].get(file) != trees[1].get(file)]
                same = len({*trees[0], *trees[1]}) - len(differ)
                self.tally.add(f"files of the TypeScript client {name}: Blood's and Rust's compared", same, len(differ), "\n".join(differ))
            shutil.rmtree(f"{root}/e2e/ts/dist", ignore_errors=True)
            compiler = os.environ.get("TSC", "npx --yes -p typescript@5.9.3 tsc").split()
            done(subprocess.run([*compiler, "-p", "e2e/ts"], cwd=root, capture_output=True, text=True))
            return f"{root}/e2e/ts/dist/ts"

        return self.once("the TypeScript clients", make)


def done(process):
    if process.returncode != 0:
        sys.exit(f"{' '.join(process.args)}\n{(process.stdout + process.stderr)[-8000:]}")


def cargo(cwd, *args):
    done(subprocess.run(["cargo", *args], cwd=cwd, capture_output=True, text=True))


def cargo_tests(run, pairing, package, target, server, only=()):
    """Runs one Rust test file against servers `server` starts, one for each test that asks."""
    started = f"{WORK}/started"
    put(started, "")
    ok, said = run.servers.run(
        ["cargo", "test", "--locked", "-p", package, "--test", target, "--", *only],
        f"{run.rust()}/e2e", E2E_SERVER=server, E2E_STARTED=started,
    )
    found = re.search(r"test result: \w+\. (\d+) passed; (\d+) failed", said)
    passed, failed = (int(n) for n in found.groups()) if found else (0, 1)
    if not open(started).read():
        failed, said = failed + 1, f"no test started the server under test\n{said}"
    run.tally.add(pairing, passed, failed or int(not ok), said)


def node_tests(run, pairing, file, **env):
    path = file if "/" in file else f"{run.typescript()}/{file}"
    ok, said = run.servers.run(["node", "--test", "--test-reporter=tap", path], run.rust(), **env)
    count = lambda word: int((re.search(rf"(?m)^# {word} (\d+)$", said) or [0, 0])[1])
    run.tally.add(pairing, count("pass"), count("fail") or int(not ok), said)


def blood_tests(run, pairing, target, **env):
    """Runs the Blood tests of `target`, natively, since they use sockets."""
    ok, said = run.servers.run([*SLOT, "blood", "test", target, "--engine", "native"], run.blood(), **env)
    found = re.search(r"passed=(\d+) failed=(\d+)", said)
    passed, failed = (int(n) for n in found.groups()) if found else (0, 1)
    run.tally.add(pairing, passed, failed or int(not ok), said)


def rust_to_blood(run):
    cargo_tests(run, "Rust client -> Blood weather service", "weather-client", "live_client", run.blood_server())
    cargo_tests(run, "Rust channel client -> Blood runner service", "weather-client", "live_channels", run.blood_server())


EXPLORER_TEST = "crates/crucible-server-runtime-rust/tests/explorer/served.test.mjs"


def ts_to_blood(run):
    weather, runner = (run.servers.serve(run.blood_server(), name) for name in ("weather", "runner"))
    node_tests(run, "TypeScript client -> Blood weather service", "weather.e2e.test.js", WEATHER_URL=f"http://{weather}")
    node_tests(run, "TypeScript channel client -> Blood runner service", "channels.test.js", RUNNER_URL=f"http://{runner}")
    node_tests(run, "the explorer's page in a browser -> Blood weather service", EXPLORER_TEST, EXPLORER_URL=f"http://{weather}")


def shop(run):
    address = run.servers.serve(run.blood_server(), "shop")
    node_tests(run, "TypeScript client of v1 -> Blood versioned shop", "shop-v1.e2e.test.js", SHOP_URL=f"http://{address}")


def blood_client(run, side, program):
    addresses = {f"E2E_{name.upper()}": f"http://{run.servers.serve(program, name)}" for name in ("weather", "shop", "runner")}
    blood_tests(run, f"Blood clients -> {side} services", "e2e/weather_client", **addresses)


def client_models(run):
    blood_tests(run, "Blood clients of the Rust client tests' models", "e2e/client_models", E2E_RUST=run.rust_repo)


def floats(run):
    """The clients of `e2e/floats`, Rust's and Blood's, each against both servers: every request the
    one sends and every answer the one gives beside the other's."""
    servers = {"Rust": run.rust_server("e2e_tests"), "Blood": run.blood_server("test_services")}
    cargo(f"{run.rust()}/e2e", "build", "--locked", "-p", "weather-client", "--example", "e2e_floats_client")
    sent, answered = {}, {}
    for side, program in servers.items():
        address = run.servers.serve(program, "floats")
        for client in ("Rust", "Blood"):
            proxy = floats_proxy.Proxy(address)
            pairing = f"{client} floats client -> {side} service"
            try:
                if client == "Blood":
                    blood_tests(run, pairing, "e2e/floats_client", E2E_FLOATS=f"http://{proxy.address}")
                else:
                    ok, said = run.servers.run([f"{run.rust()}/e2e/target/debug/examples/e2e_floats_client", f"http://{proxy.address}"], run.rust())
                    run.tally.add(pairing, int(ok), int(not ok), said)
            finally:
                proxy.close()
            sent[client, side], answered[client, side] = proxy.requests, proxy.answers
    for side in servers:
        agreed, found = floats_proxy.differences("request", sent["Rust", side], sent["Blood", side])
        run.tally.add(f"floats: requests of the Rust and Blood clients to the {side} service compared", agreed, len(found), "\n".join(found[:10]))
    for client in ("Rust", "Blood"):
        agreed, found = floats_proxy.differences("answer", answered[client, "Rust"], answered[client, "Blood"])
        run.tally.add(f"floats: answers of Rust and Blood to the {client} client compared", agreed, len(found), "\n".join(found[:10]))


def compared(run, name, results):
    """Tallies one comparison of the two servers' answers."""
    agreed, found, used = results
    run.reasons |= used
    run.tally.add(f"{name}: answers of Rust and Blood compared", agreed, len(found), "\n".join(found))


def trust_issuer(run):
    """Starts the issuer of the tokens that the services of the Rust tests trust."""
    os.environ["E2E_ISSUER"] = f"http://{run.servers.serve(run.rust_server('e2e_tests'), 'issuer')}"


def same_answers(run):
    """The same bytes to both servers over HTTP: the end-to-end services, and those of the Rust
    tests that need models or handlers of their own."""
    trust_issuer(run)
    head_limits.check(run.tally, run.servers.serve(run.rust_server(), "weather"), run.servers.serve(run.blood_server(), "weather"))
    services = [
        (name, cases, programs)
        for suite, programs in (
            (wire.CASES, (run.rust_server(), run.blood_server())),
            (test_cases.CASES, (run.rust_server("e2e_tests"), run.blood_server("test_services"))),
        )
        for name, cases in suite.items()
    ]

    def answers(service):
        name, cases, programs = service
        return wire.differences(name, cases, *(run.servers.serve(program, name) for program in programs))

    with ThreadPoolExecutor(8) as pool:
        for (name, *_), results in zip(services, pool.map(answers, services)):
            compared(run, name, results)


def paired(rust, blood):
    """The answers to the same events side by side. A service that ended early left some out."""
    nothing = ("no answer", {})
    for i in range(max(len(rust), len(blood))):
        title, theirs = rust[i] if i < len(rust) else nothing
        yield title, theirs, (blood[i] if i < len(blood) else nothing)[1]


def same_events(run):
    """The same Lambda events to both, each started by a Runtime API of its own."""
    trust_issuer(run)
    programs = {"weather_service": (run.rust_server(), run.blood_server()), "test_services": (run.rust_server("e2e_tests"), run.blood_server("test_services"))}
    with ThreadPoolExecutor(2 * len(lambda_events.SUITES)) as pool:
        started = {name: [pool.submit(lambda_events.answers, run.servers, program, name) for program in programs[which]] for name, (which, *_) in lambda_events.SUITES.items()}
        for name, (rust, blood) in started.items():
            compared(run, name, wire.compare(name, paired(rust.result(), blood.result())))


PAIRINGS = {
    "rust-blood": rust_to_blood,
    "ts-blood": ts_to_blood,
    "shop": shop,
    "blood-rust": lambda run: blood_client(run, "Rust", run.rust_server()),
    "blood-blood": lambda run: blood_client(run, "Blood", run.blood_server()),
    "models": client_models,
    "floats": floats,
    "wire": same_answers,
    "lambda": same_events,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rust-repo", default=str(reference.CHECKOUT), help="a checkout of Rust Crucible, which is only read (default: %(default)s)")
    parser.add_argument("pairings", nargs="*", metavar="PAIRING", help=f"any of {', '.join(PAIRINGS)}; all when none is named")
    args = parser.parse_args()
    unknown = [name for name in args.pairings if name not in PAIRINGS]
    if unknown:
        parser.error(f"no pairing {', '.join(unknown)}: choose from {', '.join(PAIRINGS)}")
    # A stop from outside unwinds like any other end, so nothing is left running.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    os.makedirs(WORK, exist_ok=True)
    run = Run(os.path.abspath(args.rust_repo))
    for name in args.pairings or PAIRINGS:
        run.tally.group = name
        try:
            PAIRINGS[name](run)
        finally:
            run.tally.group = None
            run.servers.stop()
    if {"wire", "lambda"} <= set(args.pairings or PAIRINGS):
        unused = [f"{key}: {why}" for key, (_, why) in wire.KNOWN.items() if key not in run.reasons]
        run.tally.group = "known-differences"
        run.tally.add("accepted differences from Rust that still show", len(run.reasons), len(unused), "\n".join(unused))
        run.tally.group = None
    for line in run.tally.format_summary():
        say(line)
    sys.exit(1 if run.tally.failed() else 0)


if __name__ == "__main__":
    main()
