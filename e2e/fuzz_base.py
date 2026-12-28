"""Deterministic request, WebSocket frame, and Lambda event generators for `e2e/fuzz.py`.

Each area starts from valid requests of `wire.py`, `test_cases.py`, and `lambda_events.py` and
applies structured and byte-level mutations so most cases reach past initial framing checks."""
import base64
import json
import os
import random
import struct
import urllib.parse

import lambda_events
import test_cases
import wire

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

JSON_CT = "application/json"

# Canonical area names in execution order.
AREAS = (
    "http_line",
    "headers",
    "framing",
    "json_body",
    "numbers_time",
    "page_tokens",
    "auth",
    "oauth",
    "websocket",
    "lambda",
)


class Case:
    """One deterministic test case sent to both Rust and Blood."""

    __slots__ = (
        "area",
        "service",
        "index",
        "raw_rust",
        "raw_blood",
        "frames",
        "half_close",
        "lambda_event",
        "tags",
        "note",
    )

    def __init__(
        self,
        area,
        service,
        index,
        raw_rust=b"",
        raw_blood=None,
        frames=(),
        half_close=False,
        lambda_event=None,
        tags=(),
        note="",
    ):
        self.area = area
        self.service = service
        self.index = index
        self.raw_rust = raw_rust
        self.raw_blood = raw_rust if raw_blood is None else raw_blood
        self.frames = tuple(frames)
        self.half_close = half_close
        self.lambda_event = lambda_event
        self.tags = frozenset(tags)
        self.note = note

    def to_record(self, seed):
        rec = {
            "seed": seed,
            "area": self.area,
            "service": self.service,
            "index": self.index,
            "half_close": self.half_close,
            "tags": sorted(self.tags),
            "note": self.note,
        }
        if self.lambda_event is not None:
            rec["lambda_event_b64"] = base64.b64encode(self.lambda_event).decode("ascii")
        else:
            rec["raw_rust_b64"] = base64.b64encode(self.raw_rust).decode("ascii")
            if self.raw_blood != self.raw_rust:
                rec["raw_blood_b64"] = base64.b64encode(self.raw_blood).decode("ascii")
            if self.frames:
                rec["frames_b64"] = [base64.b64encode(f).decode("ascii") for f in self.frames]
        return rec

    @classmethod
    def from_record(cls, rec):
        if "lambda_event_b64" in rec:
            return cls(
                area=rec["area"],
                service=rec["service"],
                index=rec.get("index", 0),
                lambda_event=base64.b64decode(rec["lambda_event_b64"]),
                tags=rec.get("tags", ()),
                note=rec.get("note", ""),
            )
        raw_rust = base64.b64decode(rec["raw_rust_b64"])
        raw_blood = base64.b64decode(rec["raw_blood_b64"]) if "raw_blood_b64" in rec else raw_rust
        frames = tuple(base64.b64decode(f) for f in rec.get("frames_b64", ()))
        return cls(
            area=rec["area"],
            service=rec["service"],
            index=rec.get("index", 0),
            raw_rust=raw_rust,
            raw_blood=raw_blood,
            frames=frames,
            half_close=rec.get("half_close", False),
            tags=rec.get("tags", ()),
            note=rec.get("note", ""),
        )


def build_raw(method, target, headers, body=b"", version="HTTP/1.1"):
    """Builds raw HTTP/1.1 bytes preserving duplicate headers and exact byte values."""
    if isinstance(method, str):
        method = method.encode("latin-1")
    if isinstance(target, str):
        target = target.encode("latin-1")
    if isinstance(version, str):
        version = version.encode("latin-1")
    if isinstance(body, str):
        body = body.encode("utf-8")
    lines = [method + b" " + target + b" " + version]
    for name, value in headers:
        nb = name.encode("latin-1") if isinstance(name, str) else name
        vb = value.encode("latin-1") if isinstance(value, str) else value
        lines.append(nb + b": " + vb)
    return b"\r\n".join(lines) + b"\r\n\r\n" + body


def mutate_bytes(rng, data, max_edits=3):
    """Applies small random byte edits to `data`."""
    buf = bytearray(data)
    edits = rng.randint(1, max_edits)
    for _ in range(edits):
        op = rng.randrange(5)
        if not buf or op == 0:
            pos = rng.randrange(len(buf) + 1)
            buf.insert(pos, rng.choice((0, 9, 10, 13, 32, 37, 47, 61, 127, 128, 255, rng.randrange(256))))
        elif op == 1:
            pos = rng.randrange(len(buf))
            del buf[pos]
        elif op == 2:
            pos = rng.randrange(len(buf))
            buf[pos] ^= 1 << rng.randrange(8)
        elif op == 3:
            pos = rng.randrange(len(buf))
            buf[pos] = rng.randrange(256)
        else:
            pos = rng.randrange(len(buf) + 1)
            chunk = rng.choice((b"%00", b"%2F", b"%ff", b"%zz", b"..", b"//", b"\r\n", b"\\uD800", b"\xef\xbb\xbf"))
            buf[pos:pos] = chunk
    return bytes(buf)


def mutate_str(rng, text, alphabet=None):
    """Applies 1-2 character edits to `text`."""
    if not text:
        return rng.choice(("a", " ", "%2F", "..", "\x00"))
    op = rng.randrange(5)
    pos = rng.randrange(len(text))
    if op == 0:
        return text[:pos] + text[pos + 1 :]
    if op == 1:
        ch = rng.choice(alphabet) if alphabet else chr(rng.randrange(32, 127))
        return text[:pos] + ch + text[pos + 1 :]
    if op == 2:
        ch = rng.choice(alphabet) if alphabet else chr(rng.randrange(32, 127))
        return text[:pos] + ch + text[pos:]
    if op == 3:
        return text[:pos]
    return text + rng.choice(("A", "=", ".", "/", "%20", " ", "\t"))


# ---- Shared boundary value pools -----------------------------------------------------------

ODD_NUMBERS = (
    "0", "-0", "0.0", "-0.0", "1e0", "1e+0", "1e-0", "0e99999999",
    "127", "128", "-128", "-129",
    "32767", "32768", "-32768", "-32769",
    "2147483647", "2147483648", "-2147483648", "-2147483649",
    "9223372036854775807", "9223372036854775808", "-9223372036854775808", "-9223372036854775809",
    "18446744073709551615", "18446744073709551616",
    "999999999999999999999999999999", "-999999999999999999999999999999",
    "1e308", "1.7976931348623157e308", "1e309", "-1e309", "1e999", "-1e999",
    "1e-308", "5e-324", "1e-325", "1e-999",
    "3.4028235e38", "3.4028236e38", "1e39", "-1e39",
    "10000000000000000", "1e16", "1e-6", "0.000001", "1e-7", "0.0000001",
    "1." + "0" * 400, "1." + "0" * 4000, "1." + "0" * 4000 + "1",
    "1e10000", "1e10001", "1e100000", "1e100001", "1e-100000", "1e-100001",
    "01", "+1", ".5", "1.", "1e", "1e+", "-", "NaN", "Infinity", "-Infinity",
)

SCHEMA_NUMBERS = (
    "0", "-0", "0.0", "-0.0", "1e0", "1e+0", "1e-0", "0e99999999",
    "127", "128", "-128", "-129",
    "32767", "32768", "-32768", "-32769",
    "2147483647", "2147483648", "-2147483648", "-2147483649",
    "9223372036854775807", "9223372036854775808", "-9223372036854775808", "-9223372036854775809",
    "18446744073709551615", "18446744073709551616",
    "999999999999999999999999999999", "-999999999999999999999999999999",
    "1e308", "1.7976931348623157e308", "1e309", "-1e309", "1e400", "1e9999",
    "1e-308", "5e-324", "1e-325", "1e-999",
    "3.4028235e38", "3.4028236e38", "1e39", "-1e39",
    "10000000000000000", "1e16", "1e-6", "0.000001", "1e-7", "0.0000001",
    "1." + "0" * 400, "1." + "0" * 400 + "1", "1." + "0" * 4000,
    "1e" + "1" + "0" * 39, "1e-" + "1" + "0" * 39,
    "01", "+1", ".5", "1.", "1e", "1e+", "-", "NaN", "Infinity", "-Infinity",
)

BAD_UTF8_SEQS = (
    b"\x80", b"\xbf", b"\xc0\xaf", b"\xc1\xbf", b"\xc2",
    b"\xe0\x80\x80", b"\xe0\xa0", b"\xed\xa0\x80", b"\xed\xbf\xbf",
    b"\xf0\x80\x80\x80", b"\xf4\x90\x80\x80", b"\xfe", b"\xff",
)

SURROGATE_ESCAPES = (
    r"\uD800", r"\uDBFF", r"\uDC00", r"\uDFFF",
    r"\uDC00\uD800", r"\uD800\u0041", r"\uD800x", r"\uD83D\uDE00",
    r"\uD83d\uDe00", r"\\uD800", r"\uD8", r"\uD80G", r"\u0000",
)

TIMESTAMPS = (
    "2026-01-02T03:04:05Z",
    "2026-01-02t03:04:05z",
    "2026-01-02 03:04:05Z",
    "2026-01-02T03:04:05+00:00",
    "2026-01-02T03:04:05-00:00",
    "2026-01-02T03:04:05+23:59",
    "2026-01-02T03:04:05-23:59",
    "2026-01-02T03:04:05+24:00",
    "2026-01-02T03:04:05+00:60",
    "2026-06-30T23:59:60Z",
    "2026-06-30T23:59:60.5Z",
    "2026-06-30T23:59:61Z",
    "0000-01-01T00:00:00Z",
    "9999-12-31T23:59:59.999999999Z",
    "9999-12-31T23:59:59.9999999999Z",
    "10000-01-01T00:00:00Z",
    "-0001-01-01T00:00:00Z",
    "2024-02-29T12:00:00Z",
    "2025-02-29T12:00:00Z",
    "2000-02-29T12:00:00Z",
    "1900-02-29T12:00:00Z",
    "2026-01-02T03:04:05.1234567890123456789Z",
    "2026-01-02T03:04:05." + "0" * 60 + "Z",
    "2026-01-02T03:04:05.Z",
    "2026-01-02T03:04:05",
    "2026-13-01T00:00:00Z",
    "2026-00-01T00:00:00Z",
    "2026-01-00T00:00:00Z",
    "2026-01-02T24:00:00Z",
    "2026-01-02T03:04:05Z ",
    " 2026-01-02T03:04:05Z",
    "",
    "yesterday",
)

EPOCH_TIMESTAMPS = (
    "0", "-0", "0.0", "-0.0", "1700000000", "1700000000.123456789",
    "1700000000.1234567890", "1700000000.1234567891",
    "-0.000000001", "-0.0000000001", "-1.5", "-1.000000000",
    "1e9", "1e-9", "1e-10", "0.0000000001e1", "1000000000e-9",
    "253402300799", "253402300800", "-62135596800", "-62135596801",
    "8210298412799", "8334632851199", "8334632851200", "-8334632851200",
    "9223372036854775807", "-9223372036854775808",
    "1e30", "1e2147483647", "1e2147483648", "1e-2147483648", "1e-2147483649",
    "0e99999999", "1." + "0" * 500,
)
