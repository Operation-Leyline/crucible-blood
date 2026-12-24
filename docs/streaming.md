# Streams and channels

A **stream** is an operation that answers with many items, sent as server-sent events. A **channel** is a WebSocket with typed messages both ways. How to model them and what goes over the wire is the same as in Rust: see [response streams](https://github.com/Operation-Leyline/crucible/blob/main/docs/streaming.md) and [channels](https://github.com/Operation-Leyline/crucible/blob/main/docs/channels.md).

This service has one of each: progress of a job, and a channel to the runners that do the work. The files go in a workspace like the [quick start](../README.md#quick-start)'s, with the namespace `example.feed` in `model/crucible.toml`, and `feed` and `feed.main` as `name` and `entry` in `service/package.blood`.

`model/feed.cru`:

```text
/// A job runner.
service JobService {
    version "1"
    protocol json
    operations [WatchJob]
    channels [Runner]
    errors [ValidationException, InternalServerException, UnknownOperationException]
}

/// Watch a job's progress.
readonly operation WatchJob {
    http GET "/jobs/{id}/events"

    input {
        id: string
    }

    output stream JobEvent
}

union JobEvent {
    progress: Progress
    done: string
}

structure Progress {
    percent: integer
}

/// Messages exchanged with a runner.
channel Runner {
    path "/runner"
    client message RunnerMessage
    server message ServerMessage
}

union RunnerMessage {
    hello: string { length 1..64 }
}

union ServerMessage {
    welcome: string
}
```

```sh
crucible generate blood model --out service/crucible_service.blood
crucible generate blood model --client --out feed-sdk
```

`service/main.blood`:

```blood
/// The job service: a stream of progress, and a channel to runners.
namespace feed

pub layer Jobs: job_service.WatchJobOp {
    /// Opens the stream. What it returns is `cursor.state` below.
    fn watch_job(_ctx: crucible.server.RequestContext, input: job_service.WatchJobInput) -> std.json.Value {
        crucible.wire.json_str(input.id)
    }

    /// The next item. `position` counts the items sent so far.
    fn watch_job_next(_request: crucible.server.StreamRequest, mut cursor: crucible.server.StreamCursor) -> job_service.WatchJobNext {
        match cursor.position {
            0 => .Item(.Progress(job_service.Progress { percent: 50 }))
            1 => .Item(.Done(crucible.wire.json_as_str(cursor.state) ?? ""))
            _ => .End
        }
    }
}

pub layer Runners: job_service.RunnerChannel needs { crucible.server.Pusher } {
    fn connect(_ctx: crucible.server.RequestContext, _connection: crucible.server.Connection) {}

    fn message(connection: crucible.server.Connection, message: job_service.RunnerMessage) fails { crucible.server.OpError } {
        match message {
            .Hello(name) => job_service.send_runner(connection.id, .Welcome("hello, $name")) catch {
                e => fail crucible.server.OpError { failure: crucible.server.Failure.internal(e.text()) }
            }
        }
    }

    fn disconnect(_connection: crucible.server.Connection) {}
}

pub fn main() fails { crucible.server.HostError, crucible.server.BuildError, std.os.Errno } {
    provide {
        std.sys.Host, std.Log.Null, log.Stderr(log.Stderr.Config {}),
        crucible.server.ChannelHub.Memory, crucible.server.Pusher.Local,
        Jobs, Runners, job_service.Dispatcher, crucible.server.Core, crucible.server.App.JsonProtocol,
        crucible.server.HttpHost, crucible.server.LambdaRunner.None,
    } {
        crucible.server.host_from_env()?
    }
}
```

## Streams

A streamed operation has two functions:

- `watch_job` runs once. It can still refuse the request with a modelled error. What it returns, a JSON value, becomes `cursor.state`.
- `watch_job_next` runs for each item. It answers `.Item(..)`, `.End`, or `.Wait` when there is nothing yet, and is then asked again. It must not wait for the next item: all other requests would wait with it.

`AppConfig.stream` sets the largest item (1 MiB), the heartbeat (15 seconds) and an idle timeout (none).

## Channels

- `connect` accepts a connection by returning. It can refuse it with a modelled error.
- `message` gets each message, decoded and checked.
- `job_service.send_runner(id, message)` sends to a connection from any handler. It needs `Pusher.Local`.

**A push reaches only connections of the same process.** With several processes, record which process holds which connection and route the push there yourself.

**A push to a connection whose queue is full fails at once.** Rust waits up to five seconds. Delivery is at most once: nothing is queued for a connection that has gone.

## A client for both

`watcher/main.blood`:

```blood
/// Watches a job, then says hello as a runner.
namespace watcher

pub fn main() fails { job_service_sdk.ValidationException, job_service_sdk.InternalServerException, job_service_sdk.UnknownOperationException, crucible.client.ClientError, crucible.client.ChannelError, std.sys.IoError } {
    let local = http.ClientReactorConfig { allow_http: true, allow_private_ips: true }
    provide {
        std.sys.Host, std.tasks.PoolTasks, http.DnsLookup, http.Client.Reactor(local), http.Call.FromClient,
        crucible.client.Defaults, crucible.client.ChannelSockets.Live(true, true),
    } {
        let config = crucible.client.ClientConfig.new(std.sys.Env.var("JOBS_ENDPOINT") ?? "http://127.0.0.1:8080")
        let channel = job_service_sdk.RunnerClient.config(config)?

        let events = job_service_sdk.JobServiceClient.new(move config).watch_job(job_service_sdk.WatchJobInput { id: "j-1" })?
        defer events.close()
        while events.next()? is .Some(event) {
            match event {
                .Progress(progress) => std.sys.Stdio.write_out("${progress.percent}%\n")?
                .Done(id) => std.sys.Stdio.write_out("$id is done\n")?
                .UnknownValue { .. } => {}
            }
        }

        let runner = job_service_sdk.RunnerClient.connect(move channel)?
        defer runner.close()
        runner.send(.Hello("r-1"))?
        if runner.recv_message() is .Some(.Welcome(text)) {
            std.sys.Stdio.write_out("$text\n")?
        }
    }
}
```

`watcher/package.blood`:

```blood
Package {
    name: "watcher"
    version: "0.1.0"
    entry: "watcher.main"
    caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio]
    deps: [
        Dep { name: "job_service_sdk", caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Dep { name: "http", source: .Blood, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
    ]
}
```

`ChannelSockets.Live(true, true)` allows cleartext and private addresses, as `local` does for HTTP. Use `ChannelSockets.Live(false, false)` for a service on the internet. Whatever is allowed here, a token or an API key goes over `ws` only to this machine unless `ClientConfig.with_allow_plaintext_credentials` allows more: see [Credentials over plain HTTP](clients.md#credentials-over-plain-http).

With the members `["service", "feed-sdk", "watcher"]` in `workspace.blood`:

```sh
blood pkg lock
blood build feed.main -o feed
blood build watcher.main -o watcher-bin
CRUCIBLE_ADDR=127.0.0.1:8080 ./feed
```

```console
$ curl -sN http://127.0.0.1:8080/jobs/j-1/events
event: message
data: {"progress":{"percent":50}}

event: message
data: {"done":"j-1"}

event: crucible.complete
data: {}

$ ./watcher-bin
50%
j-1 is done
hello, r-1
```

On Lambda, a stream needs a Function URL or REST API with response streaming, and a channel needs a WebSocket API. See [AWS Lambda](lambda.md).
