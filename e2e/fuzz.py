#!/usr/bin/env python3
"""Repeatable differential random tester comparing the Blood and Rust servers over local HTTP,
WebSocket, and Lambda Runtime API.

    python3 e2e/fuzz.py [--seed 1] [--count 4000] [--area AREA ...]
    python3 e2e/fuzz.py --seeds 1..5 --count 20000
    python3 e2e/fuzz.py --replay 1:json_body:42 [--shrink]
    python3 e2e/fuzz.py --replay path/to/case.json [--shrink]

Reuses the servers, settling rules, and `wire.KNOWN` documented differences from `e2e/run.py`,
`e2e/wire.py`, `e2e/test_cases.py`, and `e2e/lambda_events.py`. Every case compares BOTH sides;
differences are reported honestly as strictly agreed, explained by `wire.KNOWN`, accepted exact-pair
differences (not in `wire.KNOWN`), or unexpected failures. All traffic targets 127.0.0.1."""
import argparse
import json
import os
import re
import signal
import socket
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path[:0] = [HERE, f"{REPO}/codegen/blood/e2e", f"{REPO}/tools/parity"]

import fuzz_cases  # noqa: E402
import head_limits  # noqa: E402
import lambda_events  # noqa: E402
import reference  # noqa: E402
import run as e2e_run  # noqa: E402
import wire  # noqa: E402

# Which binary pair serves each service name.
WEATHER_SERVICES = {"weather", "shop", "runner"}
# Services where cases must run sequentially because requests mutate or depend on server state.
SEQUENTIAL_AREAS = {"lambda", "oauth"}


from fuzz_pairs import rss_kib, _response_complete, send_raw, awaited_fast, health_probe_for, record_rss, HttpPair, LambdaPair  # noqa: E402,F401
from fuzz_known import HAND_BUILT_RUST, SERDE_SYNTAX_RE, _BS_HEX_RE, _same_ws_close_without_reason, _is_pkg_http_error, explained_part_by_known, _known_whole_match, _only_connection_close_differs, ACCEPTED_EXACT_DIFFS, ACCEPTED_REASONS, classify_answers, format_bytes, describe_failure  # noqa: E402,F401

class FuzzHarness:
    """Owns persistent servers, context setup, execution, health checks, and shrinking."""

    def __init__(self, rust_repo, timeout=3.0, slow=1.5, raw_diffs=False, skip_build=False):
        self.runner = e2e_run.Run(os.path.abspath(rust_repo))
        self.timeout = timeout
        self.slow = slow
        self.raw_diffs = raw_diffs
        self.skip_build = skip_build
        self.http_pairs = {}
        self.lambda_pairs = {}
        self.ctx = {}
        self.issuer_started = False
        self._extended_checked = False
        self._extended_rust = None

    def _rust_prog(self, service):
        if service == "extended":
            return self._extended_rust
        ex = "e2e_server" if service in WEATHER_SERVICES else "e2e_tests"
        if self.skip_build:
            p = f"{e2e_run.WORK}/rust/e2e/target/debug/examples/{ex}"
            if os.path.isfile(p):
                return p
        return self.runner.rust_server(ex)

    def _blood_prog(self, service):
        pkg = "weather_service" if service in WEATHER_SERVICES else "test_services"
        if self.skip_build:
            p = f"{e2e_run.WORK}/bin/{pkg}"
            if os.path.isfile(p):
                return p
        return self.runner.blood_server(pkg)

    def ensure_issuer(self):
        if not self.issuer_started:
            prog = self._rust_prog("auth")
            os.environ["E2E_ISSUER"] = f"http://{self.runner.servers.serve(prog, 'issuer')}"
            self.issuer_started = True

    def ensure_extended(self):
        if self._extended_checked:
            return self.ctx.get("has_extended", False)
        self._extended_checked = True
        ext_rs = os.path.join(HERE, "rust", "extended.rs")
        if not os.path.isfile(ext_rs):
            self.ctx["has_extended"] = False
            return False
        ext_bin = f"{e2e_run.WORK}/rust/e2e/target/debug/examples/e2e_extended"
        if not (self.skip_build and os.path.isfile(ext_bin)):
            work = self.runner.rust()
            e2e_run.put(f"{work}/e2e/weather-client/examples/e2e_extended.rs", open(ext_rs).read())
            e2e_run.cargo(f"{work}/e2e", "build", "--locked", "-p", "weather-client", "--example", "e2e_extended")
        self._extended_rust = ext_bin
        self.ctx["has_extended"] = True
        return True

    def get_http_pair(self, service):
        if service not in self.http_pairs:
            if service in ("auth", "auth-headers", "auth-keys", "mcp-tokens", "mcp-clients"):
                self.ensure_issuer()
            if service == "extended":
                self.ensure_extended()
            self.http_pairs[service] = HttpPair(
                self.runner, service, self._rust_prog(service), self._blood_prog(service)
            )
        return self.http_pairs[service]

    def get_lambda_pair(self, suite):
        if suite not in self.lambda_pairs:
            if suite in ("lambda mcp", "lambda clients"):
                self.ensure_issuer()
            which, svc, _, _ = lambda_events.SUITES[suite]
            r_prog = self._rust_prog(svc)
            b_prog = self._blood_prog(svc)
            self.lambda_pairs[suite] = LambdaPair(self.runner, suite, r_prog, b_prog)
        return self.lambda_pairs[suite]

    def prepare_area(self, area):
        if area == "numbers_time":
            self.ensure_extended()
        if area == "page_tokens" and "pages_tokens" not in self.ctx:
            p = self.get_http_pair("pages")
            for addr in (p.rust_addr, p.blood_addr):
                for name in ("Lisbon", "Oslo", "Porto", "Quito", "Riga"):
                    send_raw(addr, wire.request("POST", "/cities", {"x-expected-revision": "7"}, {"name": name}), timeout=self.timeout)
            req = wire.request("GET", "/cities?maxResults=1", {"x-caller": "alice"})
            r_tok = json.loads(wire.exchange(p.rust_addr, req)[1])["nextToken"]
            b_tok = json.loads(wire.exchange(p.blood_addr, req)[1])["nextToken"]
            self.ctx["pages_tokens"] = (r_tok, b_tok)

            pv = self.get_http_pair("pages-versions")
            pv_tokens = {}
            for path in ("/things", "/tags"):
                for release in ("v1", "v2"):
                    field = "token" if path == "/tags" else ("nextToken" if release == "v1" else "pageToken")
                    q = wire.request("GET", path, {"crucible-version": release})
                    rt = json.loads(wire.exchange(pv.rust_addr, q)[1])[field]
                    bt = json.loads(wire.exchange(pv.blood_addr, q)[1])[field]
                    pv_tokens[(path, release)] = (rt, bt)
            self.ctx["pages_versions_tokens"] = pv_tokens
        if area == "auth" and "auth_pool" not in self.ctx:
            self.ensure_issuer()
            self.ctx["auth_pool"] = fuzz_cases.build_auth_pool()
        if area == "oauth" and "oauth_clients" not in self.ctx:
            pair = self.get_http_pair("mcp-clients")
            reg = wire.request(
                "POST",
                "/oauth/register",
                {"host": "api.example.com", "origin": "https://client.example", "content-type": "application/json"},
                json.dumps({"redirect_uris": [fuzz_cases.REDIRECT_SEEDS[0]], "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": "none"}),
            )
            rc = json.loads(wire.exchange(pair.rust_addr, reg)[1])["client_id"]
            bc = json.loads(wire.exchange(pair.blood_addr, reg)[1])["client_id"]
            self.ctx["oauth_clients"] = (rc, bc)
        if area == "lambda" and "auth_pool" not in self.ctx:
            self.ensure_issuer()
            self.ctx["auth_pool"] = fuzz_cases.build_auth_pool()

    def run_case(self, case):
        """Runs one case against both Rust and Blood and returns `(outcome, detail, r_ans, b_ans)`.
        Passing outcomes are `"STRICT"`, `"KNOWN"`, or `"ACCEPTED"`; failing outcomes are
        `"BLOOD_CRASH"`, `"RUST_CRASH"`, `"BLOOD_HANG"`, `"RUST_HANG"`, `"BLOOD_SLOW"`, `"DIFF"`."""
        if case.lambda_event is not None:
            pair = self.get_lambda_pair(case.service)
            r_ans, r_t, r_err, b_ans, b_t, b_err = pair.invoke_both(case.lambda_event)
            if pair.blood_proc.poll() is not None:
                code = pair.blood_proc.returncode
                pair.restart_side("blood")
                return "BLOOD_CRASH", f"blood {case.service} exited with code {code}", r_ans, b_ans
            if pair.rust_proc.poll() is not None:
                code = pair.rust_proc.returncode
                pair.restart_side("rust")
                return "RUST_CRASH", f"rust {case.service} exited with code {code}", r_ans, b_ans
            if b_err == "TimeoutError" and r_err != "TimeoutError":
                pair.restart_side("blood")
                return "BLOOD_HANG", f"blood {case.service} timed out ({b_t:.2f}s) while rust took {r_t:.2f}s", r_ans, b_ans
            if r_err == "TimeoutError" and b_err != "TimeoutError":
                pair.restart_side("rust")
                return "RUST_HANG", f"rust {case.service} timed out ({r_t:.2f}s) while blood took {b_t:.2f}s", r_ans, b_ans
            if b_t > self.slow and b_t > r_t * 4 + 0.5:
                return "BLOOD_SLOW", f"blood took {b_t:.2f}s vs rust {r_t:.2f}s", r_ans, b_ans
            outcome, cause, mismatches = classify_answers(case, r_ans, b_ans, raw_diffs=self.raw_diffs)
            if outcome == "DIFF":
                parts = "; ".join(f"{p}: rust={rv!r:.200} vs blood={bv!r:.200}" for p, rv, bv in mismatches[:4])
                return "DIFF", parts, r_ans, b_ans
            return outcome, cause, r_ans, b_ans

        pair = self.get_http_pair(case.service)
        with pair._lock:
            r_proc, r_addr = pair.rust_proc, pair.rust_addr
            b_proc, b_addr = pair.blood_proc, pair.blood_addr
        r_ans, r_t, r_err = send_raw(r_addr, case.raw_rust, case.frames, timeout=self.timeout, half_close=case.half_close)
        b_ans, b_t, b_err = send_raw(b_addr, case.raw_blood, case.frames, timeout=self.timeout, half_close=case.half_close)

        if b_proc.poll() is not None:
            code = b_proc.returncode
            pair.restart_side("blood", crashed_proc=b_proc)
            return "BLOOD_CRASH", f"blood {case.service} exited with code {code}", r_ans, b_ans
        if r_proc.poll() is not None:
            code = r_proc.returncode
            pair.restart_side("rust", crashed_proc=r_proc)
            return "RUST_CRASH", f"rust {case.service} exited with code {code}", r_ans, b_ans
        if b_err == "TimeoutError" and r_err != "TimeoutError":
            return "BLOOD_HANG", f"blood timed out ({b_t:.2f}s) while rust returned {r_ans.get('status')!r} in {r_t:.2f}s", r_ans, b_ans
        if r_err == "TimeoutError" and b_err != "TimeoutError":
            return "RUST_HANG", f"rust timed out ({r_t:.2f}s) while blood returned {b_ans.get('status')!r} in {b_t:.2f}s", r_ans, b_ans
        if b_t > self.slow and b_t > r_t * 4 + 0.5:
            return "BLOOD_SLOW", f"blood took {b_t:.2f}s vs rust {r_t:.2f}s", r_ans, b_ans
        outcome, cause, mismatches = classify_answers(case, r_ans, b_ans, raw_diffs=self.raw_diffs)
        if outcome == "DIFF":
            parts = "; ".join(f"{p}: rust={rv!r:.200} vs blood={bv!r:.200}" for p, rv, bv in mismatches[:4])
            return "DIFF", parts, r_ans, b_ans
        return outcome, cause, r_ans, b_ans

    def shrink(self, case, target_kind):
        """Shrinks a failing case toward the smallest input preserving `target_kind`."""
        def still_fails(cand):
            res = self.run_case(cand)
            return res[0] == target_kind

        cur = case
        if cur.lambda_event is not None:
            try:
                obj = json.loads(cur.lambda_event)
            except Exception:
                return cur
            if isinstance(obj, dict):
                for key in list(obj.keys()):
                    smaller = {k: v for k, v in obj.items() if k != key}
                    cand = fuzz_cases.Case(cur.area, cur.service, cur.index, lambda_event=json.dumps(smaller).encode(), tags=cur.tags, note=cur.note)
                    if still_fails(cand):
                        obj, cur = smaller, cand
            return cur

        if cur.frames:
            frames = list(cur.frames)
            i = 0
            while i < len(frames) and len(frames) > 1:
                trial = frames[:i] + frames[i + 1 :]
                cand = fuzz_cases.Case(cur.area, cur.service, cur.index, cur.raw_rust, cur.raw_blood, frames=trial, half_close=cur.half_close, tags=cur.tags, note=cur.note)
                if still_fails(cand):
                    frames, cur = trial, cand
                else:
                    i += 1
            return cur

        if cur.raw_rust != cur.raw_blood:
            return cur

        head_b, sep, body_b = cur.raw_rust.partition(b"\r\n\r\n")
        if not sep:
            return cur
        lines = head_b.split(b"\r\n")
        req_line, hdr_lines = lines[0], lines[1:]

        # 1. Try dropping non-essential headers
        i = 0
        while i < len(hdr_lines):
            lower = hdr_lines[i].lower()
            if lower.startswith((b"host:", b"connection:", b"content-length:")):
                i += 1
                continue
            trial_hdrs = hdr_lines[:i] + hdr_lines[i + 1 :]
            raw = b"\r\n".join([req_line, *trial_hdrs]) + b"\r\n\r\n" + body_b
            cand = fuzz_cases.Case(cur.area, cur.service, cur.index, raw, half_close=cur.half_close, tags=cur.tags, note=cur.note)
            if still_fails(cand):
                hdr_lines, cur = trial_hdrs, cand
            else:
                i += 1

        # 2. Try shrinking JSON body by dropping keys or shortening long strings
        if body_b:
            def rebuild(new_body):
                updated = []
                for h in hdr_lines:
                    if h.lower().startswith(b"content-length:"):
                        updated.append(f"content-length: {len(new_body)}".encode("ascii"))
                    else:
                        updated.append(h)
                return b"\r\n".join([req_line, *updated]) + b"\r\n\r\n" + new_body

            try:
                parsed = json.loads(body_b)
            except Exception:
                parsed = None
            if isinstance(parsed, dict):
                for key in list(parsed.keys()):
                    smaller = {k: v for k, v in parsed.items() if k != key}
                    nb = json.dumps(smaller).encode()
                    cand = fuzz_cases.Case(cur.area, cur.service, cur.index, rebuild(nb), half_close=cur.half_close, tags=cur.tags, note=cur.note)
                    if still_fails(cand):
                        parsed, body_b, cur = smaller, nb, cand
            while len(body_b) > 32:
                half = body_b[: len(body_b) // 2]
                cand = fuzz_cases.Case(cur.area, cur.service, cur.index, rebuild(half), half_close=cur.half_close, tags=cur.tags, note=cur.note)
                if still_fails(cand):
                    body_b, cur = half, cand
                else:
                    break
        return cur

    def stop(self):
        for lp in self.lambda_pairs.values():
            lp.stop()
        self.runner.servers.stop()


def parse_seeds(seed, seeds_spec):
    if not seeds_spec:
        return [seed]
    out = []
    for part in seeds_spec.split(","):
        part = part.strip()
        if ".." in part:
            lo, hi = part.split("..", 1)
            out.extend(range(int(lo), int(hi) + 1))
        elif part:
            out.append(int(part))
    return out


def parse_areas(area_args):
    if not area_args:
        return list(fuzz_cases.AREAS)
    out = []
    for item in area_args:
        for name in item.split(","):
            name = name.strip()
            if name not in fuzz_cases.AREAS:
                sys.exit(f"unknown area {name!r}; choose from {', '.join(fuzz_cases.AREAS)}")
            if name not in out:
                out.append(name)
    return out


PASSING_OUTCOMES = {"STRICT", "KNOWN", "ACCEPTED"}


def run_replay(harness, spec, do_shrink):
    if os.path.isfile(spec):
        rec = json.load(open(spec))
        seed = rec.get("seed", 0)
        case = fuzz_cases.Case.from_record(rec)
        harness.prepare_area(case.area)
    else:
        parts = spec.split(":")
        if len(parts) != 3:
            sys.exit("--replay expects a file path or SEED:AREA:INDEX")
        seed, area, idx = int(parts[0]), parts[1], int(parts[2])
        harness.prepare_area(area)
        case = fuzz_cases.generate_case(seed, area, idx, harness.ctx)

    outcome, detail, r_ans, b_ans = harness.run_case(case)
    if outcome in PASSING_OUTCOMES:
        extra = f" ({detail})" if detail else ""
        e2e_run.say(f"PASS [{outcome}{extra}] replay {spec}")
        return 0
    e2e_run.say(describe_failure(seed, case, outcome, detail, r_ans, b_ans))
    if do_shrink:
        e2e_run.say("shrinking...")
        shrunk = harness.shrink(case, outcome)
        o2, d2, r2, b2 = harness.run_case(shrunk)
        if o2 not in PASSING_OUTCOMES:
            e2e_run.say("=== SHRUNK CASE ===")
            e2e_run.say(describe_failure(seed, shrunk, o2, d2, r2, b2))
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seed", type=int, default=1, help="PRNG seed (default: 1)")
    parser.add_argument("--seeds", default="", help="multiple seeds, e.g. 1..5 or 1,2,3")
    parser.add_argument("--count", type=int, default=4000, help="total cases per seed across selected areas (default: 4000; <2 min)")
    parser.add_argument("--long", action="store_true", help="shortcut for --seeds 1..4 --count 25000 (100,000 cases)")
    parser.add_argument("--area", action="append", default=[], help=f"areas to run ({', '.join(fuzz_cases.AREAS)})")
    parser.add_argument("--batch", type=int, default=250, help="cases per batch before health + RSS check (default: 250)")
    parser.add_argument("--workers", type=int, default=8, help="concurrent workers for stateless areas (default: 8)")
    parser.add_argument("--timeout", type=float, default=3.0, help="per-request timeout seconds (default: 3.0)")
    parser.add_argument("--slow", type=float, default=1.5, help="flag blood response slower than this seconds (default: 1.5)")
    parser.add_argument("--max-failures", type=int, default=20, help="max reported failures per area (0=unlimited, default: 20)")
    parser.add_argument("--replay", default="", help="replay one case: SEED:AREA:INDEX or path/to/case.json")
    parser.add_argument("--save-failures", default="", help="directory to save failing case JSON files")
    parser.add_argument("--shrink", action="store_true", help="shrink failures to smallest reproducer")
    parser.add_argument("--raw-diffs", action="store_true", help="do not filter differences explained by wire.KNOWN or ACCEPTED_EXACT_DIFFS")
    parser.add_argument("--skip-build", action="store_true", help="reuse already-built e2e/.work binaries without rebuilding")
    parser.add_argument("--rust-repo", default=str(reference.CHECKOUT), help="read-only Rust checkout")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    os.makedirs(e2e_run.WORK, exist_ok=True)
    if args.save_failures:
        os.makedirs(args.save_failures, exist_ok=True)

    harness = FuzzHarness(args.rust_repo, timeout=args.timeout, slow=args.slow, raw_diffs=args.raw_diffs, skip_build=args.skip_build)
    try:
        if args.replay:
            sys.exit(run_replay(harness, args.replay, args.shrink))

        seeds = parse_seeds(args.seed, "1..4" if args.long and not args.seeds else args.seeds)
        total_per_seed = 25000 if args.long and args.count == 4000 else args.count
        areas = parse_areas(args.area)

        base_n, rem = divmod(total_per_seed, len(areas))
        per_area = {a: base_n + (1 if i < rem else 0) for i, a in enumerate(areas)}

        t_start = time.monotonic()
        area_counts = Counter()
        area_strict = Counter()
        area_known = Counter()
        area_accepted = Counter()
        known_by_rule = Counter()
        accepted_by_cause = Counter()
        area_failures = defaultdict(list)
        health_failures = []
        rust_faults = []

        for seed in seeds:
            e2e_run.say(f"\n--- seed {seed} ({total_per_seed} cases across {len(areas)} areas) ---")
            for area in areas:
                n = per_area[area]
                if n <= 0:
                    continue
                harness.prepare_area(area)
                workers = 1 if area in SEQUENTIAL_AREAS else max(1, args.workers)
                area_t0 = time.monotonic()
                seen_sigs = set()
                touched_http = set()
                touched_lambda = set()

                for batch_start in range(0, n, args.batch):
                    batch_end = min(n, batch_start + args.batch)
                    cases = [fuzz_cases.generate_case(seed, area, i, harness.ctx) for i in range(batch_start, batch_end)]
                    for c in cases:
                        if c.lambda_event is not None:
                            touched_lambda.add(c.service)
                        else:
                            touched_http.add(c.service)
                            harness.get_http_pair(c.service)

                    if workers == 1:
                        results = [(c, harness.run_case(c)) for c in cases]
                    else:
                        with ThreadPoolExecutor(workers) as pool:
                            results = list(zip(cases, pool.map(harness.run_case, cases)))

                    area_counts[area] += len(cases)
                    for c, (outcome, detail, r_ans, b_ans) in results:
                        if outcome == "STRICT":
                            area_strict[area] += 1
                            continue
                        if outcome == "KNOWN":
                            area_known[area] += 1
                            known_by_rule[detail] += 1
                            continue
                        if outcome == "ACCEPTED":
                            area_accepted[area] += 1
                            accepted_by_cause[detail] += 1
                            continue
                        sig = (outcome, c.service, detail[:100])
                        if outcome in ("RUST_CRASH", "RUST_HANG"):
                            rust_faults.append((seed, c, outcome, detail))
                            e2e_run.say(describe_failure(seed, c, outcome, detail, r_ans, b_ans))
                            continue
                        area_failures[area].append((seed, c, outcome, detail))
                        if sig not in seen_sigs and (args.max_failures == 0 or len(seen_sigs) < args.max_failures):
                            seen_sigs.add(sig)
                            e2e_run.say(describe_failure(seed, c, outcome, detail, r_ans, b_ans))
                            if args.save_failures:
                                path = os.path.join(args.save_failures, f"s{seed}_{area}_{c.index}_{outcome}.json")
                                with open(path, "w") as f:
                                    json.dump(c.to_record(seed), f, indent=2)
                            if args.shrink:
                                shrunk = harness.shrink(c, outcome)
                                o2, d2, r2, b2 = harness.run_case(shrunk)
                                if o2 not in PASSING_OUTCOMES:
                                    e2e_run.say("--- shrunk ---")
                                    e2e_run.say(describe_failure(seed, shrunk, o2, d2, r2, b2))

                    for svc in sorted(touched_http):
                        issues, br, rr = harness.http_pairs[svc].check_health(timeout=args.timeout)
                        for kind, msg in issues:
                            health_failures.append((seed, area, batch_end, kind, msg))
                            e2e_run.say(f"HEALTH [{kind}] {msg}")
                    for suite in sorted(touched_lambda):
                        issues, br, rr = harness.lambda_pairs[suite].check_health()
                        for kind, msg in issues:
                            health_failures.append((seed, area, batch_end, kind, msg))
                            e2e_run.say(f"HEALTH [{kind}] {msg}")

                elapsed = time.monotonic() - area_t0
                fails = len(area_failures[area])
                rss_notes = []
                for svc in sorted(touched_http):
                    h = harness.http_pairs[svc].blood_rss_history
                    if h:
                        rss_notes.append(f"{svc}:blood={h[0]}->{h[-1]}KiB(peak={max(h)})")
                for suite in sorted(touched_lambda):
                    h = harness.lambda_pairs[suite].blood_rss_history
                    if h:
                        rss_notes.append(f"{suite}:blood={h[0]}->{h[-1]}KiB(peak={max(h)})")
                e2e_run.say(f"{'ok' if fails == 0 else 'FAIL'}  seed={seed} {area:12} {n:6} cases in {elapsed:5.1f}s  fails={fails}  {' '.join(rss_notes)}")

        total_elapsed = time.monotonic() - t_start
        total_cases = sum(area_counts.values())
        total_strict = sum(area_strict.values())
        total_known = sum(area_known.values())
        total_accepted = sum(area_accepted.values())
        total_fails = sum(len(v) for v in area_failures.values()) + len(health_failures) + len(rust_faults)
        e2e_run.say(f"\n=== SUMMARY ({total_cases} cases in {total_elapsed:.1f}s across seeds {seeds}) ===")
        e2e_run.say(f"  {'area':14} {'cases':>7} {'strict':>8} {'known':>7} {'accepted':>9} {'unexpected':>10}")
        for area in areas:
            e2e_run.say(
                f"  {area:14} {area_counts[area]:7} {area_strict[area]:8} "
                f"{area_known[area]:7} {area_accepted[area]:9} {len(area_failures[area]):10}"
            )
        e2e_run.say(
            f"  {'TOTAL':14} {total_cases:7} {total_strict:8} "
            f"{total_known:7} {total_accepted:9} {total_fails:10}"
        )
        e2e_run.say(f"  health_checks  {len(health_failures)} failures")
        if rust_faults:
            e2e_run.say(f"  rust_faults    {len(rust_faults)}")
        if known_by_rule:
            e2e_run.say("\nDifferences explained by wire.KNOWN:")
            for rule, count in known_by_rule.most_common():
                e2e_run.say(f"  {count:6}  {rule}")
        if accepted_by_cause:
            e2e_run.say("\nAccepted exact-pair differences (not in wire.KNOWN):")
            for cause, count in accepted_by_cause.most_common():
                e2e_run.say(f"  {count:6}  {cause}: {ACCEPTED_REASONS.get(cause, '')}")
        e2e_run.say("\nMemory (Blood RSS KiB: start -> end, peak):")
        for svc, p in sorted(harness.http_pairs.items()):
            if p.blood_rss_history:
                h = p.blood_rss_history
                r = p.rust_rss_history
                e2e_run.say(f"  {svc:20} blood={h[0]:7} -> {h[-1]:7} (peak {max(h):7}, delta {h[-1]-h[0]:+7})  rust={r[0] if r else 0:7} -> {r[-1] if r else 0:7}")
        for suite, p in sorted(harness.lambda_pairs.items()):
            if p.blood_rss_history:
                h = p.blood_rss_history
                r = p.rust_rss_history
                e2e_run.say(f"  {suite:20} blood={h[0]:7} -> {h[-1]:7} (peak {max(h):7}, delta {h[-1]-h[0]:+7})  rust={r[0] if r else 0:7} -> {r[-1] if r else 0:7}")
        sys.exit(1 if total_fails else 0)
    finally:
        harness.stop()


if __name__ == "__main__":
    main()
