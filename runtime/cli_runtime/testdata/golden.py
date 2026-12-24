"""Records what the Rust `crucible-cli-runtime` does, as `golden_tests.blood`.

Usage: python3 golden.py DUMP

DUMP is an executable over the Rust crate: `DUMP SPEC.json NAME ARGS...` calls
`crucible_cli_runtime::parse(spec, [NAME, ARGS...])` and prints
`{operation} {input} paginate={paginate} {output:?}`, or the error and its exit code.
"""

import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent

WEATHER = """
|--|-h|--help|-V|--version|help|help help|help ping|help mcp|help update-city|help nope|help ping x|help help x
-hV|-Vh|-Vx|-hx|-x|ping -V|ping -hx|ping -h|update-city --help|mcp --help|ping --help=1|ping -h=1|--profile a --help=2
updat|pin mcp|pong|hel|-|ping -|ping extra|update-city extra|mcp x|-- ping|-- pong|update-city -- --id|ping --
--profile -- ping|update-city --id -- a|update-city --enabled --|update-city --enabled -- x
--bogus|---|--=x|--=|ping --bogus|mcp --bogus|mcp --input-json x|--bogus ping --id|--id 3 update-city|--id 3|--ID 3
--helq|--helpp|--versio|--outpt|--en update-city|ping --profil x|ping --outpu xml|update-city --versio|update-city --ID x
--output json --generate-completio x|--profile a --config b --profil x|--config b --profile a --bogus
update-city --id a --enabled --generate-input --max-coun 3|--profile a update-city --id a --confi 3|update-city --id a --dat x
update-city --version 1 --max-count 2 --id 1 --bogus|update-city --id a --versi 3 --bogus|ping --output --bogus
update-city --id a --id b --bogus|ping --output xml --bogus|--output xml --bogus|update-city --id --bogus|update-city --id --enabled
--config a --profile b --help=2|ping --generate-input --no-paginate=1|ping --generate-input=1|ping --generate-input 1
--profile|--profile --output xml|update-city --id|update-city --max-count|update-city --data --id a|update-city --id --help
update-city --config b --config|--output=|--output|--generate-completion=|ping --generate-input --generate-input
update-city --enabled false --enabled|update-city --id a --id b|--profile a --profile b|--output xml --profile
--output xml|--output jsonx|--output JSON|--output xml --help|--output xml ping --help|--output=xml ping|ping --output xml
--generate-completion zs|--generate-completion fishy|--generate-completion bash ping --bogus
--output jsonl ping --output json|--output json ping --output jsonl|--output jsonl ping|ping --output=jsonl
update-city --id a -5|update-city --id -5|update-city --id=-5|update-city --id=--x|update-city --id - --max-count 7
update-city --max-count -5x --id a|update-city --max-count -.5 --id a|update-city --max-count -e|update-city --max-count -1
update-city --max-count -1 --id a|update-city --max-count -1e5 --id a|update-city --max-count -1e --id a|update-city --max-count -
update-city --max-count -1.2.3 --id a|update-city --max-count -1. --id a|update-city --max-count -0 --id a|update-city --max-count 0 --id a
update-city --max-count 1.0 --id a|update-city --max-count 1e2 --id a|update-city --max-count x --id a|update-city --max-count= --id a
update-city --max-count 9223372036854775808 --id a|update-city --max-count 18446744073709551615 --id a
update-city --max-count 18446744073709551616 --id a|update-city --max-count -9223372036854775809 --id a
update-city --id a --enabled|update-city --enabled --id a|update-city --enabled= --id a|update-city --enabled True --id a
update-city --enabled false --id a|update-city --enabled=true --id a|update-city --id=|update-city --id=a=b
update-city --id a --data !!|update-city --id a --data AP8BgA==|update-city --id a --data AP8BgA|update-city --id a --data fileb:///nope
update-city --id a --options 5|update-city --id a --options null|update-city --id a --options {}|update-city --id a --options []
update-city --id a --options {"typo":1}|update-city --id a --options {"value":null}|update-city --id a --options {"value":1}
update-city|update-city --generate-input|ping --generate-input|update-city --generate-input --bogus
update-city --id a --no-paginate|update-city --no-paginate --id a --output jsonl
update-city --input-json {"id":"j"}|update-city --input-json {"id":"j"} --id flag|update-city --input-json {"id":"j","id":"k"}
update-city --input-json {"zz":1,"id":"j"}|update-city --input-json {"id":null}|update-city --input-json {"id":null,"enabled":null}
update-city --input-json []|update-city --input-json 5|update-city --input-json {"id":}|update-city --input-json {"id":1}x
update-city --input-json {"id":|update-city --input-json=|update-city --input-json - --id a|update-city --input-json {"id":"a"
update-city --input-json file:///nope|update-city --input-json file://|ping --input-json {}|ping --input-json {"typo":1}
--config /nope ping|--profile x ping|--endpoint-url foo ping|--endpoint-url ftp://a ping|--endpoint-url https:// ping
--endpoint-url https://u:p@a ping|--endpoint-url https://a?x ping|--endpoint-url https://a#x ping|--endpoint-url= ping
--endpoint-url http://a ping|mcp|mcp --endpoint-url https://agent.example.com|--endpoint-url foo update-city --id a --options 5
""".replace("\n", "|").strip("|").split("|")

# Arguments a space cannot separate.
WEATHER_LISTS = [
    [""], ["ping", ""], ["update-city", "--id", ""], ["--output", ""], ["a\nb"], ["update-city", "-é"], ["update-city", "--é"],
    ["update-city", "--input-json", '{\n  "id": x}'], ["update-city", "--input-json", '{"id":\n'], ["update-city", "--input-json", " "],
    ["update-city", "--id", "a", "--options", ' {"value" : "x y"} '], ["update-city", "--id", "a b"], ["--config", "/no pe", "ping"],
]

MY_APP = """
|-V|--help|list-all-things --help|helper --help|put --help|help list-all-things|list-all-things|list-all-things x
list-all-things --generate-input|helper --generate-input|put --generate-input|list|lis|hel|helpe|put --secre 1
put --since 2023-11-14T22:13:20Z|put --since 1700000000|put --since 2023-11-14T22:13:20.5Z|put --since x|put --since "x"
put --until 2023-11-14T22:13:20Z|put --at x|put --ratio 1.5|put --ratio 1|put --ratio true|put --ratio -2|put --ratio x
put --doc null|put --doc [1,{"b":1,"a":2}]|put --doc x|put --doc "x"|put --tags {"a":{"text":"x"}}|put --tags []|put --tags {"k":{"typo":1}}
put --tags {"k":{"text":"x","loop":{}}}|put --tags {"k":{}}|put --tags {"k":1}|put --tags {"k":null}
put --secret credential|put --secret 7|put --vault {"key":"x"}|put --vault {}|put --vault {"typo":1}|put --vault {"key":{"typo":1}}
put --choice {"text":"x"}|put --choice {"loop":{"next":{"next":{"typo":1}}}}|put --choice {"loop":{"a":[{},{"b":{"nope":1}}]}}
put --choice {}|put --none {}|put --none {"x":1}|put --none 1|put --zeta 0|put --zeta
put --input-json {"vault":1}|put --input-json {"tags":5}|put --input-json {"zeta":"kept"}|put --input-json {"ratio":1.0}
helper --a [{"next":null}]|helper --a [1]|helper --a {}|helper --next []
""".replace("\n", "|").strip("|").split("|")

MY_APP_LISTS = [["put", "--until", "Tue, 14 Nov 2023 22:13:20 GMT"]]


def raw(text):
    fence = "#"
    while f'"{fence}' in text:
        fence += "#"
    return f'r{fence}"{text}"{fence}'


def run(dump, spec, name, args):
    done = subprocess.run(
        [dump, HERE / spec, name, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, env={}, check=False
    )
    return done.returncode, done.stdout, done.stderr


def cases(dump, spec, name, lines, lists):
    out = []
    for args in [line.split() for line in dict.fromkeys(lines)] + lists:
        code, stdout, stderr = run(dump, spec, name, args)
        out.append({"args": args, "code": code, "out": stdout, "err": stderr})
    return out


def main():
    dump = str(pathlib.Path(sys.argv[1]).resolve())
    lines = [
        "/// What the Rust `crucible-cli-runtime` 0.10.1 does with two descriptors: every message, help text",
        "/// and completion script. Generated by `testdata/golden.py`; do not edit.",
        "namespace crucible.cli_rt",
        "",
    ]
    for spec, name, plain, lists in [("weather.json", "weather", WEATHER, WEATHER_LISTS), ("my-app.json", "my-app", MY_APP, MY_APP_LISTS)]:
        const = name.upper().replace("-", "_")
        lines.append(f"pub const {const}_SPEC: str = {raw((HERE / spec).read_text())}")
        lines.append("")
        found = cases(dump, spec, name, plain, lists)
        lines.append(f"pub const {const}_CASES: [str; {len(found)}] = [")
        lines += [f"    {raw(json.dumps(case, ensure_ascii=False))}," for case in found]
        lines += ["]", ""]
        for shell in ["bash", "elvish", "fish", "powershell", "zsh"]:
            code, stdout, stderr = run(dump, spec, name, ["--generate-completion", shell])
            assert code == 0, stderr
            lines.append(f"pub const {const}_{shell.upper()}: str = {raw(stdout)}")
            lines.append("")
    (HERE.parent / "golden_tests.blood").write_text("\n".join(lines).rstrip("\n") + "\n")


main()
