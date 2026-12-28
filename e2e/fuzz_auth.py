"""Pagination token, bearer authentication and OAuth generators for `e2e/fuzz.py`."""

import base64
import json
import os
import urllib.parse

import test_cases

from fuzz_base import BAD_UTF8_SEQS, Case, JSON_CT, build_raw, mutate_str

# ---- Area 6: page_tokens -------------------------------------------------------------------

def mutate_token_pair(rng, rust_tok, blood_tok):
    """Applies the same structural mutation to each server's own sealed token."""
    op = rng.randrange(10)
    if op == 0:
        # Flip one character at the same relative index
        n = min(len(rust_tok), len(blood_tok))
        pos = rng.randrange(max(1, n))
        flip = lambda t: t[:pos] + ("B" if t[pos] == "A" else "A") + t[pos + 1 :]
        return flip(rust_tok), flip(blood_tok)
    if op == 1:
        # Truncate to same length
        cut = rng.randrange(0, min(len(rust_tok), len(blood_tok)))
        return rust_tok[:cut], blood_tok[:cut]
    if op == 2:
        # Append suffix
        suf = rng.choice(("A", "=", "==", ".extra", "%00", "%20"))
        return rust_tok + suf, blood_tok + suf
    if op == 3:
        # Mutate prefix version or key id
        pfx = rng.choice(("p0.", "p2.", "p99.", "p1.k0.", "p1.k99.", "p1..", "..", ""))
        swap = lambda t: pfx + t.split(".", 2)[-1]
        return swap(rust_tok), swap(blood_tok)
    if op == 4:
        # Cross-server token swap (both servers must reject the other's sealed token)
        return blood_tok, rust_tok
    if op == 5:
        # Invalid base64url characters
        bad = rng.choice(("+", "/", "=", "!", "*", "%20"))
        ins = lambda t: t[:10] + bad + t[11:]
        return ins(rust_tok), ins(blood_tok)
    if op == 6:
        # Oversized token
        big = "p1.k1." + "A" * rng.choice((512, 2048, 4096))
        return big, big
    if op == 7:
        # Empty or junk
        junk = rng.choice(("", "garbage", "p1", "p1.k1", "p1.k1.", "p1.k1.A", "p1.k1.AAAA"))
        return junk, junk
    if op == 8:
        # Valid token unchanged (re-verify filters/callers/tenants mismatch)
        return rust_tok, blood_tok
    # Swap dots
    return rust_tok.replace(".", "-"), blood_tok.replace(".", "-")


def gen_page_tokens(rng, index, ctx):
    if rng.randrange(2) == 0:
        service = "pages"
        rtok, btok = ctx["pages_tokens"]
        r_mut, b_mut = mutate_token_pair(rng, rtok, btok)
        caller = rng.choice(("alice", "alice", "bob", None))
        tenant = rng.choice((None, None, "t-a", "t-b"))
        size = rng.choice(("1", "2", "0", "-1", "99999999999", "x", None))
        extra_tag = rng.choice((None, None, "Oslo", "Riga"))
        dup_tok = rng.randrange(6) == 0

        def make(tok):
            params = []
            if size is not None:
                params.append(f"maxResults={size}")
            if extra_tag is not None:
                params.append(f"tag={extra_tag}")
            params.append(f"nextToken={tok}")
            if dup_tok:
                params.append(f"nextToken={tok}")
            hdrs = [("host", "service.example"), ("connection", "close")]
            if caller is not None:
                hdrs.append(("x-caller", caller))
            if tenant is not None:
                hdrs.append(("x-tenant", tenant))
            return build_raw("GET", "/cities?" + "&".join(params), hdrs)

        return Case("page_tokens", service, index, make(r_mut), make(b_mut), note="pages")

    service = "pages-versions"
    release = rng.choice(("v1", "v2"))
    path = rng.choice(("/things", "/tags"))
    param = "token" if path == "/tags" else ("nextToken" if release == "v1" else "pageToken")
    rtok, btok = ctx["pages_versions_tokens"][(path, release)]
    r_mut, b_mut = mutate_token_pair(rng, rtok, btok)
    other_path = rng.randrange(6) == 0
    if other_path:
        path = "/tags" if path == "/things" else "/things"
        param = "token" if path == "/tags" else ("nextToken" if release == "v1" else "pageToken")
    prefix = rng.choice((None, None, "a", "b"))
    limit = rng.choice((None, None, "0", "1", "2147483648"))

    def make_v(tok):
        params = [f"{param}={tok}"]
        if prefix is not None:
            params.append(f"prefix={prefix}")
        if limit is not None:
            params.append(f"{'maxResults' if path == '/things' else 'limit'}={limit}")
        return build_raw(
            "GET",
            f"{path}?" + "&".join(params),
            [("host", "service.example"), ("connection", "close"), ("crucible-version", release)],
        )

    return Case("page_tokens", service, index, make_v(r_mut), make_v(b_mut), note=f"pages-versions {release}")


# ---- Area 7: auth --------------------------------------------------------------------------

def build_auth_pool():
    """Pre-mints signed JWTs (normal + odd claims) once per run via `E2E_ISSUER`."""
    url = os.environ["E2E_ISSUER"]
    pool = []
    # Valid baselines
    pool.append(("valid_rsa_id", test_cases.minted("rsa"), ()))
    pool.append(("valid_ec_id", test_cases.minted("ec"), ()))
    pool.append(("valid_rsa_access", test_cases.minted("rsa", "access"), ()))
    pool.append(("valid_ec_mcp", test_cases.minted("ec", "access", aud="https://api.example.com/mcp", scope="weather/mcp"), ()))
    # Odd claim values
    odd_claims = (
        ("exp", 0, ()),
        ("exp", 1, ()),
        ("exp", -1, ()),
        ("exp", 1.5, ()),
        ("exp", 2**53, ()),
        ("exp", 2**63 - 1, ()),
        ("exp", 2**64 - 1, ()),
        ("exp", 2**64, ()),
        ("exp", "9999999999", ()),
        ("exp", None, ()),
        ("nbf", 0, ()),
        ("nbf", -1, ()),
        ("nbf", 1.5, ()),
        ("nbf", 9999999999, ()),
        ("nbf", 2**64 - 1, ()),
        ("nbf", 2**64, ()),
        ("nbf", "1", ()),
        ("iat", 0, ()),
        ("iat", 1.5, ()),
        ("iat", 1.999999, ()),
        ("iat", -1, ("future_iat",)),
        ("iat", "0", ("future_iat",)),
        ("iat", None, ("future_iat",)),
        ("iat", 9999999999, ("future_iat",)),
        ("iat", 1e20, ("future_iat",)),
        ("iat", 1e30, ("future_iat",)),
        ("iat", 1e308, ("future_iat",)),
        ("sub", "", ()),
        ("sub", 42, ()),
        ("sub", None, ()),
        ("sub", 'a","b', ()),
        ("sub", "x" * 512, ()),
        ("iss", "", ()),
        ("iss", f"{url}/rsa/", ()),
        ("iss", "https://wrong.example", ()),
        ("iss", 123, ()),
        ("aud", "", ()),
        ("aud", [], ()),
        ("aud", ["client", 1], ()),
        ("aud", ["client", "other"], ()),
        ("aud", {"nested": "client"}, ()),
        ("scope", "", ()),
        ("scope", "   ", ()),
        ("scope", ["read"], ()),
        ("scope", 7, ()),
        ("roles", ["admin", 1], ()),
        ("roles", "admin", ()),
        ("token_use", "access", ()),
        ("token_use", "", ()),
        ("client_id", "", ()),
        ("client_id", 123, ()),
    )
    for name, val, tags in odd_claims:
        pool.append((f"claim_{name}_{str(val)[:16]}", test_cases.minted("rsa", **{name: val}), tags))
    # Deeply nested extra claim inside a valid signed JWT
    deep = 0
    for _ in range(120):
        deep = [deep]
    pool.append(("claim_deep_120", test_cases.minted("rsa", extra=deep), ()))
    # Unknown kid & mismatched issuer
    pool.append(("unknown_kid", test_cases.minted("rsa", kid="rsa-unknown"), ()))
    pool.append(("long_kid", test_cases.minted("rsa", kid="k" * 300), ()))
    return pool


def mutate_jwt(rng, token):
    parts = token.split(".")
    if len(parts) != 3:
        return token
    h, p, s = parts
    op = rng.randrange(10)
    if op == 0:
        return f"{h}.{p}"
    if op == 1:
        return f"{h}.{p}.{s}.extra"
    if op == 2:
        return f"{h}.{p}."
    if op == 3:
        return f"{h}==.{p}==.{s}=="
    if op == 4:
        bad_h = base64.urlsafe_b64encode(rng.choice((
            b'{"alg":"none","typ":"JWT"}',
            b'{"alg":"HS256","typ":"JWT","kid":"rsa-1"}',
            b'{"alg":"RS256","kid":123}',
            b'{"alg":"RS256","crit":["exp"]}',
            b'{"alg":"RS256","jku":"http://127.0.0.1/jwks"}',
            b"{bad",
            b"[]",
        ))).decode().rstrip("=")
        return f"{bad_h}.{p}.{s}"
    if op == 5:
        bad_p = base64.urlsafe_b64encode(rng.choice((
            b'{"iss":"x","sub":"y","exp":9999999999,"iat":1e400}',
            b'{"iss":"x","sub":"y","exp":9999999999,"exp":1}',
            b"{bad",
            b"null",
            b"\xff\xfe",
        ))).decode().rstrip("=")
        return f"{h}.{bad_p}.{s}"
    if op == 6:
        return f"{h}.{p}.{mutate_str(rng, s)}"
    if op == 7:
        return f"{mutate_str(rng, h)}.{p}.{s}"
    if op == 8:
        return rng.choice(("..", "a..c", ".", "", "a" * 4096, "a" * 9000))
    return f"{h}.{mutate_str(rng, p)}.{s}"


def gen_auth(rng, index, ctx):
    pool = ctx["auth_pool"]
    pick = rng.randrange(4)
    tags = []
    if pick == 0:
        service = "auth"
        path = rng.choice(("/protected", "/public", "/bearer"))
        label, tok, ttags = rng.choice(pool)
        if path != "/public":
            tags.extend(ttags)
        if rng.randrange(2) == 0:
            tok = mutate_jwt(rng, tok)
        scheme = rng.choice(("Bearer ", "Bearer ", "bearer ", "BEARER ", "Bearer  ", "Basic ", ""))
        hdrs = [("host", "service.example"), ("connection", "close"), ("authorization", f"{scheme}{tok}")]
        if rng.randrange(8) == 0:
            hdrs.append(("authorization", f"Bearer {pool[0][1]}"))
        raw = build_raw("GET", path, hdrs)
        return Case("auth", service, index, raw, tags=tags, note=label)

    if pick == 1:
        service = "auth-headers"
        t1 = pool[0][1]
        label2, t2, ttags2 = rng.choice(pool)
        if rng.randrange(2):
            t2 = mutate_jwt(rng, t2)
        h1 = rng.choice((f"Bearer {t1}", f"Bearer {t2}", "", "Bearer bad", t1, None))
        h2 = rng.choice((f"Bearer {t1}", f"Bearer {t2}", "Basic dGVzdA==", "", None))
        if h1 == f"Bearer {t2}" or h2 == f"Bearer {t2}":
            tags.extend(ttags2)
        hdrs = [("host", "service.example"), ("connection", "close")]
        if h1 is not None:
            hdrs.append(("x-leyline-authorization", h1))
        if h2 is not None:
            hdrs.append(("authorization", h2))
        raw = build_raw("GET", "/protected", hdrs)
        return Case("auth", service, index, raw, tags=tags, note=f"auth-headers {label2}")

    if pick == 2:
        service = "auth-keys"
        path = rng.choice(("/bearer", "/protected", "/public"))
        key = rng.choice((
            "pgn_e2e_0123456789",
            "pgn_e2e_forged",
            "pgn_e2e_revoked",
            "pgn_",
            "pgx_e2e_0123456789",
            "pgn_e2e 0123456789",
            "pgn_" + "a" * rng.choice((64, 512, 2000, 8200)),
            mutate_str(rng, "pgn_e2e_0123456789"),
            pool[1][1],
            "",
        ))
        scheme = rng.choice(("Bearer ", "Bearer ", "bearer ", "", "Basic "))
        hdrs = [("host", "service.example"), ("connection", "close"), ("authorization", f"{scheme}{key}")]
        if rng.randrange(6) == 0:
            hdrs.append(("authorization", "Bearer pgn_e2e_0123456789"))
        raw = build_raw("GET", path, hdrs)
        return Case("auth", service, index, raw, tags=tags, note="auth-keys")

    service = "mcp-tokens"
    label, tok, ttags = rng.choice(pool)
    tags.extend(ttags)
    if rng.randrange(2):
        tok = mutate_jwt(rng, tok)
    body = rng.choice((
        b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}',
        b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"Ping","arguments":{}}}',
    ))
    hdrs = [
        ("host", "service.example"),
        ("connection", "close"),
        ("content-type", JSON_CT),
        ("accept", "application/json, text/event-stream"),
        ("mcp-protocol-version", "2025-06-18"),
        ("authorization", f"Bearer {tok}"),
        ("content-length", str(len(body))),
    ]
    raw = build_raw("POST", "/mcp", hdrs, body)
    return Case("auth", service, index, raw, tags=tags, note=f"mcp-tokens {label}")


# ---- Area 8: oauth -------------------------------------------------------------------------

REDIRECT_SEEDS = (
    "https://client.example/callback",
    "http://127.0.0.1:8787/callback",
    "http://127.0.0.1/callback",
    "http://127.0.0.2/callback",
    "http://[::1]:8787/callback",
    "http://[::ffff:127.0.0.1]/callback",
    "http://localhost:8787/callback",
    "http://localhost/callback",
    "http://0.0.0.0:8787/callback",
    "http://2130706433/callback",
    "http://0x7f000001/callback",
    "https://localhost/callback",
    "https://127.0.0.1/callback",
    "https://client.example/callback#frag",
    "https://user:pass@client.example/callback",
    "https://client.example:0/callback",
    "https://client.example:65535/callback",
    "https://client.example:65536/callback",
    "https://client.example:99999999999/callback",
    "https://client.example./callback",
    "https://..client.example/callback",
    "https://xn--bcher-kva.example/cb",
    "https://xn--invalid---punycode.example/cb",
    "https://b\u00fccher.example/cb",
    "cursor://anysphere.cursor-mcp/oauth/callback",
    "cursor://anysphere.cursor-mcp/oauth/callback/",
    "cursor://anysphere.cursor-mcp/x/../oauth/callback",
    "ftp://client.example/callback",
    "data:text/plain,callback",
    "custom-app:/callback",
    "http://[::1/callback",
    "",
)


def mutate_redirect(rng):
    uri = rng.choice(REDIRECT_SEEDS)
    if rng.randrange(2) == 0:
        folded = "\u0430\u0435\u200b\u3002\uff0f\u0130\u212a"
        at = rng.randrange(len(uri) + 1)
        add = rng.choice(("./:?#%@\\[]", "%2e", "%2F", "//", "/../", "/./", "%00", " ", "\t", rng.choice(folded)))
        op = rng.randrange(4)
        if op == 0:
            uri = uri[:at] + add + uri[at:]
        elif op == 1 and uri:
            uri = uri[:at] + uri[at + 1 :]
        elif op == 2:
            uri = uri[:at] + uri[at : at + 1].swapcase() + uri[at + 1 :]
        else:
            uri = uri[:at] + add + uri[at + 1 :]
        # Avoid `^` which Rust's older url crate parses differently (see test_cases.py).
        uri = uri.replace("^", "")
    return uri


def gen_oauth(rng, index, ctx):
    service = "mcp-clients"
    r_client, b_client = ctx["oauth_clients"]
    at = [("host", "api.example.com"), ("connection", "close"), ("origin", "https://client.example")]
    sub = rng.randrange(5)
    tags = []

    if sub == 0:
        # Client registration metadata mutations (keep most invalid so MemoryOAuthStore stays bounded)
        uri = mutate_redirect(rng)
        choice = rng.randrange(6)
        if choice == 0:
            body = json.dumps({"redirect_uris": [uri], "token_endpoint_auth_method": rng.choice(("client_secret_basic", "invalid", None, "none"))}).encode()
        elif choice == 1:
            body = json.dumps({
                "redirect_uris": [uri] * rng.choice((0, 1, 11)),
                "grant_types": rng.choice(([], ["implicit"], ["authorization_code", 1], "authorization_code")),
                "response_types": rng.choice(([], ["token"], "code")),
            }).encode()
        elif choice == 2:
            body = json.dumps({"redirect_uris": [uri], "client_name": "n" * rng.choice((0, 256, 2000)), "token_endpoint_auth_method": "bad"}).encode()
        elif choice == 3:
            body = rng.choice((b"{", b"[]", b"null", b"", b'{"redirect_uris":["a"],"redirect_uris":["b"]}', b'{"redirect_uris":' + b"[" * 140 + b"]" * 140 + b"}"))
        elif choice == 4:
            body = b'{"redirect_uris":["https://client.example/' + rng.choice(BAD_UTF8_SEQS) + b'"]}'
        else:
            # Test metadata with unusual fields + invalid auth method
            body = json.dumps({"redirect_uris": [uri], "jwks_uri": uri, "token_endpoint_auth_methods_supported": rng.choice(([], ["bad"], "none"))}).encode()
        hdrs = at + [("content-type", rng.choice((JSON_CT, f"{JSON_CT}; charset=utf-8", "text/plain"))), ("content-length", str(len(body)))]
        raw = build_raw("POST", "/oauth/register", hdrs, body)
        return Case("oauth", service, index, raw, tags=tags, note=f"register choice={choice}")

    if sub == 1:
        # Authorization endpoint query & redirect URI mutations
        uri = mutate_redirect(rng)
        challenge = rng.choice(("E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM", "short", "a" * 200, "bad+char/="))
        method = rng.choice(("S256", "plain", "none", ""))
        state = rng.choice(("st-1", "", "x" * 1025, "a&b=c"))
        scope = rng.choice(("weather/mcp", "", "unknown", "weather/mcp extra"))
        resp_type = rng.choice(("code", "token", "", "code token"))
        extra = rng.choice(("", "&state=dup", "&response_mode=fragment", "&response_mode=query", "&extra=1", "&extra=%FF"))

        use_mode = rng.randrange(5)
        def make_auth_det(cid):
            c = cid if use_mode < 2 else ("dcr_unknown", "https://client.example/native", "")[use_mode - 2]
            q = urllib.parse.urlencode({
                "response_type": resp_type,
                "client_id": c,
                "redirect_uri": uri,
                "scope": scope,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": method,
                "resource": "https://api.example.com/mcp",
            }) + extra
            return build_raw("GET", f"/oauth/authorize?{q}", [("host", "api.example.com"), ("connection", "close")])

        return Case("oauth", service, index, make_auth_det(r_client), make_auth_det(b_client), tags=tags, note="authorize")

    if sub == 2:
        # Token endpoint form & PKCE & Basic auth mutations
        form = rng.choice((
            "grant_type=authorization_code&code=oac_none&client_id=dcr_none&redirect_uri=https://client.example/callback&code_verifier=" + "a" * rng.choice((42, 43, 128, 129)),
            "grant_type=authorization_code&code=oac_none&code_verifier=bad!char@here",
            "grant_type=refresh_token&refresh_token=ort_none&client_id=dcr_none",
            "grant_type=password&username=a&password=b",
            "grant_type=refresh_token&grant%5ftype=authorization_code",
            "grant_type=authorization_code&code=%FF",
            "grant_type=&code=",
            "=",
            "",
            "&".join(f"k{i}=v{i}" for i in range(rng.choice((10, 80, 200)))),
            "grant_type=authorization_code&pad=" + "x" * rng.choice((1024, 16385)),
        )).encode()
        hdrs = at + [
            ("content-type", rng.choice((test_cases.OAUTH_FORM, f"{test_cases.OAUTH_FORM}; charset=utf-8", JSON_CT))),
            ("content-length", str(len(form))),
        ]
        auth_h = rng.choice((None, None, "Basic dGVzdDpzZWNyZXQ=", "Basic dGVzdA==", "Basic !!!", "Bearer tok", ""))
        if auth_h is not None:
            hdrs.append(("authorization", auth_h))
        raw = build_raw("POST", "/oauth/token", hdrs, form)
        return Case("oauth", service, index, raw, tags=tags, note="token")

    if sub == 3:
        # Revocation endpoint form mutations
        form = rng.choice((
            "token=oat_unknown",
            "token=a&token=b",
            "token=&token_type_hint=access_token",
            "token=a&token_type_hint=invalid",
            "token=a&extra=%FF",
            "token=a&client_id=dcr_none",
            "",
            "=",
        )).encode()
        hdrs = at + [("content-type", test_cases.OAUTH_FORM), ("content-length", str(len(form)))]
        raw = build_raw("POST", "/oauth/revoke", hdrs, form)
        return Case("oauth", service, index, raw, tags=tags, note="revoke")

    # Discovery & CORS preflight mutations
    path = rng.choice((*test_cases.OAUTH_DOCUMENTS, "/oauth/register", "/oauth/token", "/oauth/revoke"))
    method = rng.choice(("OPTIONS", "GET", "HEAD", "POST", "PUT"))
    if method == "HEAD":
        tags.append("head")
    hdrs = [
        ("host", rng.choice(("api.example.com", "api.example.com", "other.example"))),
        ("connection", "close"),
        ("origin", rng.choice(("https://client.example", "https://other.example", "null", ""))),
    ]
    if method == "OPTIONS":
        hdrs.append(("access-control-request-method", rng.choice(("POST", "GET", "PUT", "DELETE", ""))))
        acrh = rng.choice(("content-type", "content-type,", ",content-type", "a,,b", "", "authorization, content-type", None))
        if acrh is not None:
            hdrs.append(("access-control-request-headers", acrh))
    raw = build_raw(method, path, hdrs)
    return Case("oauth", service, index, raw, tags=tags, note="discovery_cors")
