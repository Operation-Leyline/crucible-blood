"""Deterministic request, WebSocket frame, and Lambda event generators for `e2e/fuzz.py`.

The generators are split by protocol area and re-exported here as the public dispatcher."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from fuzz_base import *  # noqa: E402,F401,F403
from fuzz_http import *  # noqa: E402,F401,F403
from fuzz_json import *  # noqa: E402,F401,F403
from fuzz_auth import *  # noqa: E402,F401,F403
from fuzz_ws_lambda import *  # noqa: E402,F401,F403

import random  # noqa: E402

GENERATORS = {
    "http_line": gen_http_line,
    "headers": gen_headers,
    "framing": gen_framing,
    "json_body": gen_json_body,
    "numbers_time": gen_numbers_time,
    "page_tokens": gen_page_tokens,
    "auth": gen_auth,
    "oauth": gen_oauth,
    "websocket": gen_websocket,
    "lambda": gen_lambda,
}


def generate_case(seed, area, index, ctx):
    rng = random.Random(f"{seed}:{area}:{index}")
    return GENERATORS[area](rng, index, ctx)
