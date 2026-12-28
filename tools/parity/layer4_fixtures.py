"""The `crucible-sdk.toml` fixtures layer 4 generates SDKs from."""

SHOP_SDKS = """schema_version = 1
model = "{shop}"

[sdk.ts]
package = "@example/shop"
out = "generated/ts"
channel = { npm = "https://npm.example.com", access = "restricted" }

[sdk.ts-v1]
language = "ts"
api_version = "v1"
package = "@example/shop-v1"
out = "generated/ts-v1"

[sdk.rust-v2]
language = "rust"
runtime = { git = "https://github.com/Operation-Leyline/crucible", rev = "0123456789abcdef0123456789abcdef01234567", version = "0.6" }
api_version = "v2"
out = "generated/rust-v2"

[sdk.ts-internal]
language = "ts"
audience = "internal"
package = "@example/shop-internal"
out = "generated/ts-internal"
"""
WEATHER_SDKS = """schema_version = 1
model = "{weather}"

[defaults]
repository = "https://github.com/example/weather"
description = "The weather."
license = "MIT"

[sdk.ts]
package = "@example/weather"
endpoint = "https://api.example.com"
client_name = "Sky"
middleware = ["content-sha256"]
out = "generated/ts"

[sdk.rust]
package = "weather-sdk"
runtime = { git = "https://github.com/Operation-Leyline/crucible", rev = "0123456789abcdef0123456789abcdef01234567", version = "0.6" }
version = "0.2.0"
out = "generated/rust"
channel = { git = "git@github.com:example/weather-rs.git", install_url = "https://github.com/example/weather-rs.git", tag = "sdk-v{version}" }

[sdk.python]
package = "example-weather"
module_name = "example_weather"
out = "generated/python"

[sdk.go]
module_path = "example.com/weather"
package = "weather"
out = "generated/go"

[sdk.java]
package = "com.example.weather"
group_id = "com.example"
artifact_id = "weather"
out = "generated/java"

[sdk.kotlin]
package = "com.example.weather"
group_id = "com.example"
artifact_id = "weather-kotlin"
out = "generated/kotlin"

[sdk.csharp]
namespace = "Example.Weather"
package_id = "Example.Weather"
out = "generated/csharp"

[sdk.swift]
package = "ExampleWeather"
module_name = "ExampleWeather"
out = "generated/swift"

[sdk.dart]
package = "example_weather"
out = "generated/dart"

[sdk.php]
package = "example/weather"
namespace = "Example\\\\Weather"
out = "generated/php"

[sdk.ruby]
package = "example_weather"
module_name = "ExampleWeather"
out = "generated/ruby"

[sdk.cpp]
package = "example_weather"
namespace = "example_weather"
out = "generated/cpp"

[sdk.c]
package = "example_weather"
prefix = "example"
out = "generated/c"

[sdk.r]
package = "exampleweather"
out = "generated/r"
"""
# SDK files for `generate docs --sdks`.
SDK_FILES: dict[str, str] = {
    "of releases": SHOP_SDKS,
    "of no such release": SHOP_SDKS.replace('"v1"', '"v0"'),
    "of every language": WEATHER_SDKS,
    "of another model": WEATHER_SDKS.replace("{weather}", "elsewhere"),
    "without an option": WEATHER_SDKS.replace('group_id = "com.example"\n', ""),
    "with an unknown option": WEATHER_SDKS.replace('prefix = "example"', 'prefix = "example"\nnope = 1'),
    "with an option of another language": WEATHER_SDKS.replace('prefix = "example"', 'module_path = "x"'),
    "with a wrong type": WEATHER_SDKS.replace('prefix = "example"', "prefix = 7"),
    "with an unknown language": WEATHER_SDKS + '\n[sdk.cobol]\nout = "x"\n',
    "with one output twice": WEATHER_SDKS.replace("generated/go", "generated/c"),
    "with a bad name": WEATHER_SDKS + '\n[sdk."Bad Name"]\nout = "x"\n',
    "with an unknown table": WEATHER_SDKS + "\n[other]\n",
    "empty": "",
    "broken": "schema_version = ",
    "wrong version": "schema_version = 9\n",
    "without SDKs": "schema_version = 1\nmodel = \"{weather}\"\n",
}
