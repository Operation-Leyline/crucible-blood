#!/usr/bin/env python3
"""Runs the end-to-end pairings of the Blood and Rust runtimes over real HTTP.

    python3 e2e/run.py --rust-repo /path/to/crucible [PAIRING ...]

See README.md beside this file for the pairings and for what covers each Rust test."""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
WORK = os.path.join(HERE, ".work")
sys.path.insert(0, f"{REPO}/codegen/blood/e2e")
import verify  # noqa: E402  the generator's own workspace, driver and manifests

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
    stamp = digest(*(f"{REPO}/{folder}" for folder in ("compiler", "codegen", "apps/cli")))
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


import re  # noqa: E402

from models import PACKAGES  # noqa: E402


def generate(rust_repo):
    """Every package of `models.PACKAGES`, under `gen/` of the runner's Blood workspace."""
    tool = driver()
    names = {}
    for name, (side, model, options) in PACKAGES.items():
        out = f"{WORK}/out/{name}"
        shutil.rmtree(out, ignore_errors=True)
        ok, said = verify.generate(f"{WORK}/gen", side, f"{rust_repo}/{model}", out, options)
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
    for package in ("weather_service", "weather_client"):
        mirror(f"{HERE}/{package}", f"{work}/e2e/{package}")
    root = open(f"{REPO}/workspace.blood").read()
    put(f"{work}/workspace.blood", re.sub(r'(?s)members: \[.*?\]', 'members: [\n        "compiler/*"\n        "runtime/*"\n        "gen/*"\n        "e2e/*"\n    ]', root, count=1))
    if not os.path.isfile(f"{work}/package.lock"):
        shutil.copy(f"{REPO}/package.lock", work)
        shutil.copytree(f"{WORK}/gen/.blood/pkgs", f"{work}/.blood/pkgs", dirs_exist_ok=True)
        blood(work, "pkg", "fetch")
    blood(work, "pkg", "lock")
    return work
