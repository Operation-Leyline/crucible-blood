# crucible-blood

[Crucible](https://github.com/Operation-Leyline/crucible) written in Blood `0.0.25`. You describe an API in a `.cru` model. Crucible generates the server side of it, clients in 15 languages, OpenAPI and API references.

This repository has:

- `crucible`, the command line tool: it checks, formats and compares models, and generates code;
- `crucible-lsp`, the language server for `.cru` files;
- the packages a Blood service or client runs on (`runtime/*`).

The modelling language, the generated files and the wire format are those of Rust Crucible at the commit in [`tools/parity/reference.py`](tools/parity/reference.py). Its [documentation](https://github.com/Operation-Leyline/crucible/blob/main/docs/README.md) covers them. The guides in [`docs/`](docs/README.md) cover what is particular to Blood.

Blood `0.0.25` is pre-release software, and its cryptography and TLS have not been audited. There is no released version of this repository: you build it from source.

## Build and install

You need Blood `0.0.25` (`blood --version`), with `~/.blood/bin` on your `PATH`. [Blood's README](https://github.com/anomalyco/blood#readme) says how to install it. Everything here is tested on Linux x86-64.

```sh
git clone https://github.com/Operation-Leyline/crucible-blood.git
cd crucible-blood
blood pkg fetch
tools/build_cli.sh crucible
blood build crucible.lsp.main -o crucible-lsp
install -Dt ~/.local/bin crucible crucible-lsp
crucible --version
```

The second line of the version names the commit you built. `tools/build_cli.sh` puts it there; a CLI built with plain `blood build` has none, and cannot generate a Blood client that depends on this repository.

Point your editor's language client at `crucible-lsp`, for `.cru` files and `crucible.toml`. It speaks the language server protocol over standard input and output, and takes no arguments.

## Quick start

This makes a service with one operation, runs it, and calls it from a generated client. Start in an empty directory outside this repository.

### 1. The model

`model/crucible.toml`:

```toml
schema_version = 1

[model]
namespace = "example.hello"
language = 1
sources = ["."]
imports = ["crucible.errors"]
```

`model/hello.cru`:

```text
/// A greeting service.
service HelloService {
    version "1"
    protocol json
    operations [SayHello]
    errors [ValidationException, InternalServerException, UnknownOperationException]
}

/// Return a greeting for the supplied name.
operation SayHello {
    http POST "/hello" -> 200

    input {
        name: string { length 1.. }
    }

    output {
        message: string
    }
}
```

Check it, then generate the server side:

```sh
crucible check model
crucible generate blood model --out service/crucible_service.blood
```

### 2. The service

You write the handler and `main`.

`service/main.blood`:

```blood
/// The greeting service.
namespace hello

/// The handlers.
pub layer Greeter: hello_service.SayHelloOp {
    fn say_hello(_ctx: crucible.server.RequestContext, input: hello_service.SayHelloInput) -> hello_service.SayHelloOutput {
        hello_service.SayHelloOutput { message: "Hello, ${input.name}!" }
    }
}

pub fn main() fails { crucible.server.HostError, crucible.server.BuildError, std.os.Errno } {
    provide {
        std.sys.Host, std.Log.Null, log.Stderr(log.Stderr.Config {}), crucible.server.ChannelHub.Memory,
        Greeter, hello_service.Dispatcher, crucible.server.Core, crucible.server.App.JsonProtocol,
        crucible.server.HttpHost, crucible.server.LambdaRunner.None,
    } {
        crucible.server.host_from_env()?
    }
}
```

`service/package.blood`:

```blood
Package {
    name: "hello"
    version: "0.1.0"
    entry: "hello.main"
    caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio]
    deps: [
        Dep { name: "crucible.server", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION", path: "runtime/server" }, caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }
        Dep { name: "crucible.wire", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION", path: "runtime/wire" } }
        Dep { name: "crucible.compat_pure", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION", path: "runtime/compat_pure" } }
        Dep { name: "http", source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Dep { name: "log", source: .Blood, caps: [.Clock, .Env, .Fs, .Stdio] }
    ]
}
```

Blood has no package registry, so the runtime comes from this repository by commit. Replace `REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION` with the commit your `crucible` was built from, which is the second line of `crucible --version`.

`workspace.blood`:

```blood
Workspace {
    toolchain: "0.0.25"
    members: ["service"]
    grants: [
        Grant { via: ["crucible.server", "crucible.auth"], caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Grant { via: ["crucible.server", "crucible.compat"], caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Grant { via: ["crucible.server", "crucible.compat", "http.tls"], caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Grant { via: ["http", "schedule"], caps: [.Clock] }
        Grant { via: ["http", "tls"], caps: [.Fs] }
        Grant { via: ["http", "tls.io"], caps: [.Fs, .Net] }
    ]
}
```

A dependency gets no access to the network, files or clock unless the program that is built grants it. These six [grants](#grants) are what a service needs.

```sh
blood pkg lock
blood build hello.main -o hello
CRUCIBLE_ADDR=127.0.0.1:8080 ./hello
```

In another terminal:

```console
$ curl -s http://127.0.0.1:8080/hello -H 'content-type: application/json' -d '{"name":"World"}'
{"message":"Hello, World!"}
```

An empty name never reaches the handler: the caller gets the model's `ValidationException` with status 400.

### 3. The client

```sh
crucible generate blood model --client --out hello-sdk
```

`caller/main.blood`:

```blood
/// Calls the greeting service.
namespace caller

pub fn main() fails { hello_service_sdk.InternalServerException, hello_service_sdk.UnknownOperationException, crucible.client.ClientError, std.sys.IoError } {
    // The service is on this machine and speaks cleartext, which a client refuses by default.
    let local = http.ClientReactorConfig { allow_http: true, allow_private_ips: true }
    provide { std.sys.Host, std.tasks.PoolTasks, http.DnsLookup, http.Client.Reactor(local), http.Call.FromClient, crucible.client.Defaults } {
        let endpoint = std.sys.Env.var("HELLO_ENDPOINT") ?? "http://127.0.0.1:8080"
        let client = hello_service_sdk.HelloServiceClient.new(crucible.client.ClientConfig.new(endpoint))
        let output = client.say_hello(hello_service_sdk.SayHelloInput { name: "Ada" }) catch {
            hello_service_sdk.ValidationException { message, .. } => {
                std.sys.Stdio.eprintln("refused: $message")
                return
            }
            error => fail error
        }
        std.sys.Stdio.write_out("${output.message}\n")?
    }
}
```

`caller/package.blood`:

```blood
Package {
    name: "caller"
    version: "0.1.0"
    entry: "caller.main"
    caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio]
    deps: [
        Dep { name: "hello_service_sdk", caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
    ]
}
```

Add both folders to `workspace.blood`:

```blood
    members: ["service", "hello-sdk", "caller"]
```

```console
$ blood pkg lock
$ blood build caller.main -o caller-bin
$ ./caller-bin
Hello, Ada!
```

The package's own `README.md` shows its operations, and the grants for a program that is only a client. After each change to the model, generate again. [Generated code](docs/generated-code.md) shows how CI notices when someone forgot.

## Grants

`blood pkg lock` refuses a dependency that needs more than it was given, and prints the `Grant` to add. It names one at a time. A service needs these in its root `workspace.blood`:

| `via` | Why |
|---|---|
| `crucible.server`, `crucible.auth` | Fetches and caches token keys |
| `crucible.server`, `crucible.compat` | The one package that touches TLS and the HTTP client |
| `crucible.server`, `crucible.compat`, `http.tls` | HTTPS to other services |
| `http`, `schedule` | Timers |
| `http`, `tls` | Reads the system's root certificates |
| `http`, `tls.io` | TLS connections |

Two rules decide what your list looks like:

- **A path starts at a direct dependency** of one of your packages.
- **A package you depend on directly takes its rights from its `Dep` line, and must not have a `Grant`.** So when you add `crucible.auth` to `package.blood`, remove its `Grant`. This holds for the whole workspace.

`crucible.oauth` as a direct dependency needs one more: `Grant { via: ["crucible.oauth", "crucible.lambda"], caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }`, unless you also depend on `crucible.lambda` directly.

## Differences from Rust Crucible

| Difference | What it means for you |
|---|---|
| One thread runs the HTTP host and every handler | A slow handler holds up all requests. Run [several processes on one port](docs/deployment.md#several-processes). |
| A trap ends the process | An index out of range or an integer overflow in a handler loses every request in flight. Rust answers a panic with a 500. Run the service [under a supervisor](docs/deployment.md#a-supervisor). |
| The server has no TLS | It serves HTTP/1.1 in the clear. Put [a proxy](docs/deployment.md#a-proxy-for-tls) in front. |
| The default HTTP/1.1 head limit is 16 KiB | Both hosts accept 100 header lines. Rust accepts larger heads. Set `HostConfig.max_head` and `max_headers` to suit the [proxy and connection budget](docs/deployment.md#limits-and-logs). |
| Outbound HTTPS requires TLS 1.3 | The HTTP/1.1 reactor tries IPv4 before IPv6. HTTP/2, WebSockets and OAuth client metadata fetches still need IPv4. |
| `bigDecimal` has bounds | A value of more than 100,000 digits, or with a scale past ±100,000, is refused as `number out of range`. Rust takes any 64-bit exponent. |
| No wasm32 server | Rust's runtime also builds for wasm32. Blood's runs on Linux, over HTTP or on AWS Lambda. |
| Declared authentication must be checked | A service whose model declares `auth` does not start when nothing checks it. Rust starts and serves everyone. See [Authentication](docs/auth.md). |
| `Authenticate` has no `only` or `except` | One chain covers every operation. A credential kind is matched by what it looks like, not by operation. |
| Page tokens are sealed with another cipher | Neither runtime opens the other's tokens. Callers in the middle of a list start again when a service moves. |
| The HTTP host does not know its caller's address | The API explorer needs `remote` or a guard, and all OAuth client registrations count as one caller. |
| A push to a channel whose queue is full fails at once | Rust waits up to five seconds. |
| A few patterns behave differently | A model `pattern` that Rust refuses for its compiled size, such as `^.{1,20000}$`, works here. For MCP tools, Blood reads a pattern as the model does, where Rust refuses `a**` and reads `a++` another way. |
| No `crucible-build` | Nothing generates code during the build. Run `crucible generate` and [check for stale files](docs/generated-code.md). |
| `crucible new`, `crucible scaffold` and `crucible generate cli` write Rust | For a Blood service, start from the quick start above. |
| No release, installer or package | Build from source, and depend on a commit. |

Smaller ones are listed at the top of each runtime package's main file: [`server`](runtime/server/server.blood), [`auth`](runtime/auth/auth.blood), [`oauth`](runtime/oauth/oauth.blood), [`lambda`](runtime/lambda/lambda.blood).

## Working on this repository

[AGENTS.md](AGENTS.md) has the rules, the package table and the checks a change must pass. [PLAN.md](PLAN.md) explains the design.

```sh
blood check
blood test
```

[`tools/parity`](tools/parity/README.md) compares this CLI with Rust's, and [`e2e`](e2e/README.md) runs the servers and clients of both against each other.

## License

crucible-blood is licensed under the [Apache License, Version 2.0](LICENSE).
