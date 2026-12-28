#!/usr/bin/env python3
"""Proves that generated Blood compiles, lints and runs.

In a temporary workspace, outside this repository, it:

1. generates the server and the client of the Weather model (what the Rust repository's
   `e2e/weather-model` publishes), of the models `*.blood.txt` here talk to, and of the model
   `golden_tests.blood` asserts the whole output of;
2. runs `blood check` and `blood lint` on them, and on the program the README hosts Weather with,
   and expects no error and no finding;
3. runs `blood test`: generated clients call generated servers in one process, with no socket;
4. makes a workspace of a client package exactly as it is generated, its runtime from a Git
   repository, and of the program its README shows, declared as the README says, and runs that
   program against a service on this machine;
5. with `--all`, does 1 and 2 for every model of the Rust repository's `tests/models`, server and
   client, with each program the client's guide shows, under every generator option.

    python3 codegen/blood/e2e/verify.py --rust-repo /path/to/crucible [--all] [--update-golden]
"""
import argparse
import concurrent.futures
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
CLIENT_CAPS = "[.Clock, .Fs, .Net, .Process, .Random, .Scheduler]"
SERVER_CAPS = "[.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio]"
# Model, server package, client package.
RUN = [
    ("weather", "weather", "weather_sdk"),
    ("server-stream", "streams", "streams_sdk"),
    ("runner-channel", "runner-service", "runner_service_sdk"),
    ("version-line-renames", "shop", None),
]
# The README and the tests host Weather's tools too.
RUN_SERVER_OPTIONS = {"weather": ["mcp"]}
SERVER_OPTIONS = [[], ["mcp", "explorer"], ["strict"]]
CLIENT_OPTIONS = [[], ["endpoint", "sha256"]]


def blood(work, *args):
    """Runs `blood`, and answers whether it succeeded and what it said."""
    done = subprocess.run(["blood", *args], cwd=work, capture_output=True, text=True)
    return done.returncode == 0, done.stdout + done.stderr


def expect(work, *args):
    ok, said = blood(work, *args)
    findings = args[0] == "lint" and "lint[" in said
    last = said.strip().splitlines()[-1] if said.strip() else ""
    print(f"  blood {' '.join(args)}: {last if ok and not findings else 'FAILED'}", flush=True)
    if not ok or findings:
        sys.exit(said[-6000:])


def manifest(name, caps, deps):
    lines = "\n".join(f"        Dep {{ {dep} }}" for dep in deps)
    return f'Package {{\n    name: "{name}"\n    version: "0.1.0"\n    caps: {caps}\n    deps: [\n{lines}\n    ]\n}}\n'


def dep(name, caps=None, source=None):
    return f'name: "{name}"' + (f", source: {source}" if source else "") + (f", caps: {caps}" if caps else "")


SERVER_DEPS = [dep("crucible.compat_pure"), dep("crucible.wire"), dep("crucible.server", SERVER_CAPS)]
PROGRAM_DEPS = [dep("crucible.client", CLIENT_CAPS), dep("crucible.wire"), dep("http", CLIENT_CAPS, ".Blood")]


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


def prepare(work):
    """The runtime, the generator and its driver, as one workspace."""
    for folder in ("compiler", "codegen", "runtime", "apps/cli", "tools/sdk_release", "tools/host_support"):
        shutil.copytree(f"{REPO}/{folder}", f"{work}/{folder}", ignore=shutil.ignore_patterns("*_tests.blood", "e2e"))
    for file in ("package.lock", "workspace.blood"):
        shutil.copy(f"{REPO}/{file}", work)
    write(f"{work}/workspace.blood", read(f"{work}/workspace.blood").replace('"apps/*"', '"apps/*"\n        "gen/*"'))
    cli = read(f"{work}/apps/cli/cli.blood")
    write(f"{work}/apps/cli/cli.blood", cli[: cli.index("/// Process entry point")])
    shutil.copy(f"{HERE}/driver.blood.txt", f"{work}/apps/cli/driver.blood")
    cli = read(f"{work}/apps/cli/package.blood")
    added = "".join(f"        Dep {{ {dep(name)} }}\n" for name in ("crucible.codegen", "crucible.codegen.common", "crucible.codegen.blood") if f'"{name}"' not in cli)
    write(f"{work}/apps/cli/package.blood", cli.replace("    deps: [\n", "    deps: [\n" + added, 1))


def generate(work, side, model, out, options):
    done = subprocess.run([f"{work}/driver", side, model, out, *options], capture_output=True, text=True)
    return done.returncode == 0, done.stderr.strip()


def renamed(text, old, new):
    """`text` with the namespace `old` as `new`: packages of one workspace may not share one."""
    text = re.sub(rf"(?m)^namespace {re.escape(old)}(?=[.\n])", f"namespace {new}", text)
    return re.sub(rf'(?<![\w."#]){re.escape(old)}\.(?=[a-zA-Z])', f"{new}.", text)


def programs(work, name, root):
    """The programs a client's guide shows, as a package beside the client `name`, whose namespace was `root`."""
    shown = f"{work}/gen/{name}/snippets"
    if not os.path.isdir(shown):
        return
    ns = re.sub(r"\W", "_", name)
    program = f"{work}/gen/{name}_app"
    for i, file in enumerate(sorted(os.listdir(shown))):
        snippet = renamed(read(f"{shown}/{file}"), root, ns)
        write(f"{program}/s{i}.blood", snippet.replace("namespace app\n", f"namespace {ns}_app_{i}\n", 1))
    write(f"{program}/package.blood", manifest(f"{name}_app", SERVER_CAPS, [dep(name, CLIENT_CAPS), *PROGRAM_DEPS]))
    shutil.rmtree(shown)


def golden(work, update):
    """The model whose whole output the unit tests assert, generated beside the others."""
    tests, files = f"{HERE}/../golden_tests.blood", f"{HERE}/../golden_files_tests.blood"
    model = re.search(r'(?s)const DEPOT: str = r##"\n(.*?)"##', read(tests)).group(1)
    write(f"{work}/golden/model.cru", model)
    write(f"{work}/golden/crucible.toml", 'schema_version = 1\n\n[model]\nnamespace = "example.test"\nlanguage = 1\nsources = ["."]\nimports = []\n')
    text = "/// What `DEPOT` generates. Written by `e2e/verify.py --update-golden`: do not edit by hand.\nnamespace crucible.codegen.blood\n"
    for side, name, file in (("server", "depot", "crucible_service"), ("client", "depot_sdk", "client")):
        ok, said = generate(work, side, f"{work}/golden", f"{work}/gen/{name}", [])
        if not ok:
            sys.exit(f"golden: {said}")
        text += f'\nconst DEPOT_{side.upper()}: str = r##"{read(f"{work}/gen/{name}/{file}.blood")}"##\n'
    write(f"{work}/gen/depot/package.blood", manifest("depot", SERVER_CAPS, SERVER_DEPS))
    shown = ""
    for file in sorted(os.listdir(f"{work}/gen/depot_sdk/snippets")):
        title = file[: -len(".txt")].replace("example.test_", "example.test#").replace("_pages", ", pages")
        shown += f"=====> {title}\n" + read(f"{work}/gen/depot_sdk/snippets/{file}")
    text += f'\nconst DEPOT_PROGRAMS: str = r##"{shown}"##\n'
    programs(work, "depot_sdk", "depot_sdk")
    if update:
        write(files, text)
    elif read(files) != text:
        sys.exit("golden_files_tests.blood is not what golden_tests.blood generates: run with --update-golden")


def corpus_model(work, models, side, options, path):
    """One model of the corpus, as a package of its own. Answers why it was refused, if it was."""
    name = f"{side[0]}_" + re.sub(r"[^a-z0-9]+", "_", os.path.relpath(path, models).lower())
    out = f"{work}/gen/{name}"
    ok, said = generate(work, side, path, out, options)
    if not ok:
        shutil.rmtree(out, ignore_errors=True)
        return name, said or "the driver stopped"
    if side == "server":
        text = read(f"{out}/crucible_service.blood")
        write(f"{out}/crucible_service.blood", renamed(text, re.search(r"(?m)^namespace (\w+)$", text).group(1), name))
        write(f"{out}/package.blood", manifest(name, SERVER_CAPS, SERVER_DEPS))
        return name, None
    text = read(f"{out}/client.blood")
    root = re.search(r"(?m)^namespace ([\w.]+)$", text).group(1)
    write(f"{out}/client.blood", renamed(text, root, name))
    write(f"{out}/package.blood", re.sub(r'name: "[^"]*"', f'name: "{name}"', read(f"{out}/package.blood"), count=1))
    programs(work, name, root)
    return name, None


def corpus(work, models, side, options):
    shutil.rmtree(f"{work}/gen", ignore_errors=True)
    found = [d for d, _, files in os.walk(models) if "crucible.toml" in files and "[model]" in read(f"{d}/crucible.toml")]
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        done = list(pool.map(lambda path: corpus_model(work, models, side, options, path), sorted(found)))
    # A model that does not compile is one of the corpus's negative cases.
    refused = [(name, why) for name, why in done if why]
    print(f"{side} {' '.join(options) or '(no options)'}: {len(done) - len(refused)} of {len(done)} models generate", flush=True)
    if side == "server" and not options:
        for name, why in refused:
            print(f"    {name}: {why.splitlines()[0][:150]}")
    expect(work, "pkg", "lock")
    expect(work, "check", "gen/")
    expect(work, "lint", "gen/")


HELLO = """/// A greeting service.
service HelloService {
    version "1"
    protocol json
    operations [SayHello]
}

/// Return a greeting for the supplied name.
operation SayHello {
    http POST "/hello" -> 200
    input { name: string { length 1.. } }
    output { message: string }
}
"""


class Greeter(http.server.BaseHTTPRequestHandler):
    """The service of `HELLO`."""

    def do_POST(self):
        name = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["name"]
        body = json.dumps({"message": f"Hello, {name}!"}).encode()
        self.send_response(200 if self.path == "/hello" else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


def committed(folder):
    """Makes `folder` a Git repository, and answers its only commit."""
    git = lambda *args: subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("add", "-A")
    git("commit", "-q", "-m", "generated")
    return git("rev-parse", "HEAD")


def package_as_generated(work, scratch):
    """A client package as a workspace member and fetched from Git, and its README's program against a local service."""
    origin, place = f"{work}/origin", f"{work}/member"
    # The runtime this checkout has, as the repository a released generator pins.
    for folder in ("compiler", "runtime"):
        shutil.copytree(f"{work}/{folder}", f"{origin}/{folder}")
    shutil.copy(f"{REPO}/package.lock", origin)
    write(f"{origin}/workspace.blood", re.sub(r"(?s)members: \[.*?\]", 'members: ["compiler/*", "runtime/*"]', read(f"{REPO}/workspace.blood"), count=1))
    runtime = committed(origin)

    write(f"{work}/hello/hello.cru", HELLO)
    write(f"{work}/hello/crucible.toml", 'schema_version = 1\n\n[model]\nnamespace = "example.hello"\nlanguage = 1\nsources = ["."]\nimports = []\n')
    ok, said = generate(work, "client", f"{work}/hello", f"{place}/sdk", [f"runtime=file://{origin}#{runtime}"])
    if not ok:
        sys.exit(f"hello: {said}")
    shutil.rmtree(f"{place}/sdk/snippets")
    declared, program = (re.search(rf"(?ms)^```blood\n({start}.*?)^```", read(f"{place}/sdk/README.md")).group(1) for start in ("caps:", "namespace app\n"))
    # As the README says: in a workspace the grants go in its `workspace.blood`.
    whole = declared
    declared, grants = declared[: declared.index("grants: [")], declared[declared.index("grants: [") :]
    write(f"{place}/app/package.blood", f'Package {{\n    name: "app"\n    version: "0.1.0"\n{declared}}}\n')
    write(f"{place}/app/app.blood", f"/// The program the README shows.\n{program}")
    toolchain = re.search(r'toolchain: "([0-9.]+)"', read(f"{REPO}/workspace.blood")).group(1)
    write(f"{place}/workspace.blood", f'Workspace {{\n    toolchain: "{toolchain}"\n    members: ["sdk", "app"]\n{grants}}}\n')
    print("a client package as generated, in a workspace:", flush=True)
    # Blood takes a runtime from this machine only in tests.
    os.environ["BLOOD_PKG_ALLOW_LOCAL"] = "1"
    os.environ["BLOOD_DB"] = f"{scratch}/member-store"
    expect(place, "pkg", "lock")
    expect(place, "check")
    expect(place, "build", "--dev", "app.main", "-o", f"{place}/program")
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Greeter) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = {**os.environ, "HELLO_SERVICE_ENDPOINT": f"http://localhost:{server.server_port}"}
        ran = subprocess.run([f"{place}/program"], env=env, capture_output=True, text=True, timeout=60)
        server.shutdown()
    print(f"  the README's program: {ran.stdout.strip() or 'FAILED'}", flush=True)
    if ran.returncode != 0 or not re.fullmatch(r"Hello, \w+!\n", ran.stdout):
        sys.exit(f"exit {ran.returncode}\n{ran.stdout}{ran.stderr}")
    # Blood is stricter about the name of a package it fetches than about a member's.
    print("the same package from Git, without a workspace:", flush=True)
    source = f'source: .Git {{ url: "file://{place}/sdk", rev: "{committed(f"{place}/sdk")}" }}, '
    fetched, own = re.subn(r'(Dep \{ name: "hello_service_sdk", )', lambda found: found[1] + source, whole)
    if own != 1:
        sys.exit(f"the README does not depend on hello_service_sdk:\n{whole}")
    shutil.copytree(f"{place}/app", f"{work}/alone")
    write(f"{work}/alone/package.blood", f'Package {{\n    name: "app"\n    version: "0.1.0"\n{fetched}}}\n')
    os.environ["BLOOD_DB"] = f"{scratch}/alone-store"
    expect(f"{work}/alone", "pkg", "lock")
    expect(f"{work}/alone", "check")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--rust-repo", required=True, help="a checkout of Rust Crucible, which is only read")
    parser.add_argument("--all", action="store_true", help="also generate and check every model of tests/models")
    parser.add_argument("--update-golden", action="store_true", help="rewrite golden_files_tests.blood")
    parser.add_argument("--keep", metavar="DIR", help="work in this new directory, and leave it")
    args = parser.parse_args()
    models = os.path.join(os.path.abspath(args.rust_repo), "tests/models")
    # Default stores outlive temporary workspaces. Give each workspace a disposable
    # store outside the source tree, while sharing the package and object caches.
    with tempfile.TemporaryDirectory(prefix="crucible-blood-e2e-") as scratch:
        work = args.keep or f"{scratch}/source"
        os.makedirs(work, exist_ok=True)
        if os.listdir(work):
            sys.exit(f"{work} is not empty")
        os.environ["BLOOD_DB"] = f"{scratch}/generator-store"
        prepare(work)
        expect(work, "pkg", "fetch")
        expect(work, "build", "--dev", "crucible.cli.main", "-o", f"{work}/driver")
        deps = [*PROGRAM_DEPS, *(dep(f"crucible.{name}", SERVER_CAPS) for name in ("server", "test")), dep("crucible.auth", CLIENT_CAPS)]
        for model, server, client in RUN:
            for side, name in (("server", server), ("client", client)):
                if name is None:
                    continue
                ok, said = generate(work, side, f"{models}/{model}", f"{work}/gen/{name}", RUN_SERVER_OPTIONS.get(model, []) if side == "server" else [])
                if not ok:
                    sys.exit(f"{model}: {said}")
                shutil.rmtree(f"{work}/gen/{name}/snippets", ignore_errors=True)
                if side == "server":
                    write(f"{work}/gen/{name}/package.blood", manifest(name, SERVER_CAPS, SERVER_DEPS))
                deps.append(dep(name, SERVER_CAPS if side == "server" else CLIENT_CAPS))
        golden(work, args.update_golden)
        deps.append(dep("depot", SERVER_CAPS))
        write(f"{work}/gen/e2e/package.blood", manifest("e2e", SERVER_CAPS, deps))
        for file in ("weather.blood.txt", "features.blood.txt"):
            shutil.copy(f"{HERE}/{file}", f"{work}/gen/e2e/{file[:-4]}")
        # The README's program, whose `Cities` is the one of `weather.blood.txt`.
        example = re.search(r"(?s)```blood\n(.*?)```", read(f"{HERE}/../README.md")).group(1)
        write(f"{work}/gen/e2e/readme.blood", f"/// The program the README shows.\nnamespace e2e\n\n{example}")
        print("generated servers and clients:", flush=True)
        expect(work, "pkg", "lock")
        expect(work, "check", "gen/")
        expect(work, "lint", "gen/")
        expect(work, "test", "gen/e2e")
        package_as_generated(work, scratch)
        if args.all:
            os.environ["BLOOD_DB"] = f"{scratch}/generator-store"
            for side, choices in (("server", SERVER_OPTIONS), ("client", CLIENT_OPTIONS)):
                for options in choices:
                    corpus(work, models, side, options)


if __name__ == "__main__":
    main()
