"""The model packages the pairings generate Blood from: the Rust repository's own, and those
beside this file, which are named `e2e/...` here."""
import os
import shutil

SERVICE = "e2e/weather-service"
FIXTURES = f"{SERVICE}/tests/fixtures"
MODELS = "tests/models"
SHARED = "tests/fixtures"
CLIENT_FIXTURES = "e2e/weather-client/tests/fixtures"
# A model of this repository, which the runner also serves with Rust.
FLOATS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "floats")

# Blood package: (side, model package, generator options). Two models may name one namespace, so
# each package is generated under its own.
PACKAGES = {
    "weather": ("server", f"{MODELS}/weather", ["mcp", "explorer"]),
    "weather_sdk": ("client", f"{MODELS}/weather", []),
    "shop": ("server", f"{SERVICE}/versioned", ["mcp"]),
    "shop_sdk": ("client", f"{SERVICE}/versioned", []),
    "runner_service": ("server", f"{MODELS}/runner-channel", []),
    "runner_service_sdk": ("client", f"{MODELS}/runner-channel", []),
    # The services of the Rust tests that drive one in process.
    "additive": ("server", "additive", []),
    "audience": ("server", f"{FIXTURES}/audience", ["mcp", "explorer"]),
    "auth_chain": ("server", f"{FIXTURES}/auth-chain", ["mcp", "explorer"]),
    "auth_versions": ("server", f"{MODELS}/version-projection-auth", []),
    "clearable": ("server", f"{SERVICE}/clearable", []),
    "clearable_payloads": ("server", f"{MODELS}/clearable-json-payload", []),
    "conditions": ("server", f"{SERVICE}/conditions", []),
    "desk": ("server", f"{SHARED}/permissions-not-found", ["mcp"]),
    "freeze_after": ("server", f"{SERVICE}/versioned_freeze/after", []),
    "freeze_before": ("server", f"{SERVICE}/versioned_freeze/before", []),
    "header_named": ("server", f"{FIXTURES}/version-header-named", ["mcp", "explorer"]),
    "header_required": ("server", f"{FIXTURES}/version-header-required", ["mcp", "explorer"]),
    "identity": ("server", f"{FIXTURES}/version-identity-document", []),
    "mail": ("server", f"{SERVICE}/permissions", ["mcp"]),
    "observability": ("server", f"{MODELS}/observability", ["mcp"]),
    "pages_versions": ("server", f"{SERVICE}/versioned_pages", []),
    "permissions_versions": ("server", f"{SERVICE}/versioned_permissions", []),
    "roles_leyline": ("server", f"{MODELS}/roles-leyline", []),
    "sparse": ("server", f"{SERVICE}/sparse", []),
    "streams": ("server", f"{MODELS}/versioned-stream", []),
    # The clients, and what they call, of the Rust client's own tests: see `client_models`.
    "board_sdk": ("client", f"{CLIENT_FIXTURES}/anonymous-channel", []),
    "clearable_sdk": ("client", f"{MODELS}/clearable", []),
    "extended": ("server", f"{CLIENT_FIXTURES}/extended-runtime", []),
    "extended_sdk": ("client", f"{CLIENT_FIXTURES}/extended-runtime", []),
    "floats": ("server", FLOATS, ["mcp"]),
    "floats_sdk": ("client", FLOATS, []),
    "external_sdk": ("client", f"{MODELS}/internal", []),
    "hardening_sdk": ("client", f"{MODELS}/review-hardening", []),
    "internal_sdk": ("client", f"{MODELS}/internal", ["internal"]),
    "kinds_sdk": ("client", f"{CLIENT_FIXTURES}/payload-kinds", []),
    "leyline": ("server", f"{SHARED}/permissions", []),
    "mail_sdk": ("client", f"{SERVICE}/permissions", []),
    "payloads": ("server", f"{MODELS}/error-payloads", []),
    "payloads_sdk": ("client", f"{MODELS}/error-payloads", []),
    "presence_sdk": ("client", f"{CLIENT_FIXTURES}/presence", []),
}


def path(rust_repo, model, work):
    """Where `model` is. The additive one is `versioned` with an operation and a member added, as
    `additive` in the Rust service's build.rs makes it."""
    if model != "additive":
        # An absolute path, one of this repository's, stays as it is.
        return os.path.join(rust_repo, model)
    out = f"{work}/additive"
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(f"{rust_repo}/{SERVICE}/versioned", out)
    with open(f"{out}/shop.cru") as f:
        text = f.read()
    for old, new in (("operations [GetItem,", "operations [FindLabels, GetItem,"), ("    color?: string\n}", "    color?: string\n    shelf?: string\n}")):
        if old not in text:
            raise SystemExit(f"versioned/shop.cru no longer has {old!r}")
        text = text.replace(old, new, 1)
    text += '\nreadonly operation FindLabels {\n    http GET "/found-labels"\n    input {\n        @query\n        title: string\n    }\n    output { labels: Labels }\n}\n'
    os.chmod(f"{out}/shop.cru", 0o644)
    with open(f"{out}/shop.cru", "w") as f:
        f.write(text)
    return out
