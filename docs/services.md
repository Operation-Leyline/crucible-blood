# Writing a service

This builds a small task service. The files go in a workspace like the [quick start](../README.md#quick-start)'s, with the same `workspace.blood`, a `model/crucible.toml` with the namespace `example.tasks`, and a `service/package.blood` whose `name` is `tasks` and whose `entry` is `tasks.main`.

## The model

`model/tasks.cru`:

```text
/// Tasks to do.
service TaskService {
    version "1"
    protocol json
    operations [AddTask, GetTask]
    errors [ValidationException, InternalServerException, UnknownOperationException]
}

/// Add a task.
operation AddTask {
    http POST "/tasks" -> 201

    input {
        title: string { length 1..200 }
    }

    output {
        task: Task
    }
}

/// Read a task.
readonly operation GetTask {
    http GET "/tasks/{id}"
    errors [TaskNotFound]

    input {
        id: string
    }

    output {
        task: Task
    }
}

structure Task {
    id: string
    title: string
}

error TaskNotFound {
    status 404
    message: string
}
```

```sh
crucible generate blood model --out service/crucible_service.blood
```

The generated file has the namespace `task_service`, after the service. It holds:

- a type for each structure, input, output and error;
- a Blood `service` for each operation, such as `task_service.AddTaskOp`;
- `task_service.Dispatcher`, the layer that joins them to the runtime.

## The handlers

`service/main.blood`:

```blood
/// The task service.
namespace tasks

/// Where tasks are kept.
pub service TaskStore {
    fn add(title: str) -> task_service.Task
    fn find(id: str) -> Option<task_service.Task>
}

/// Tasks in memory, gone when the process ends.
pub layer TaskStore.Memory: TaskStore {
    let tasks: std.sync.Mutex<Vec<task_service.Task>> = std.sync.Mutex.new([])

    fn add(title: str) -> task_service.Task {
        tasks.with { mut all => append(mut all, title) }
    }

    fn find(id: str) -> Option<task_service.Task> {
        tasks.with { mut all => all.find { task => task.id == id } }
    }
}

priv fn append(mut all: Vec<task_service.Task>, title: str) -> task_service.Task {
    let task = task_service.Task { id: "t-${all.len()}", title: title.clone() }
    all.push(task.clone())
    task
}

/// The handlers.
pub layer Tasks: task_service.AddTaskOp, task_service.GetTaskOp needs { TaskStore } {
    fn add_task(_ctx: crucible.server.RequestContext, input: task_service.AddTaskInput) -> task_service.AddTaskOutput {
        task_service.AddTaskOutput { task: TaskStore.add(input.title) }
    }

    fn get_task(_ctx: crucible.server.RequestContext, input: task_service.GetTaskInput) -> task_service.GetTaskOutput fails { task_service.TaskNotFound } {
        let .Some(task) = TaskStore.find(input.id) else {
            fail task_service.TaskNotFound { message: "no such task" }
        }
        task_service.GetTaskOutput { task }
    }
}

pub fn main() fails { crucible.server.HostError, crucible.server.BuildError, std.os.Errno } {
    let config = crucible.server.AppConfig { body_limit: 65536, request_timeout_ms: .Some(5000) }
    provide {
        std.sys.Host, std.Log.Null, log.Stderr(log.Stderr.Config {}), crucible.server.ChannelHub.Memory,
        TaskStore.Memory, Tasks, task_service.Dispatcher,
        crucible.server.Core,
        crucible.server.LogSink.Structured, crucible.server.Middleware.ServiceLog(crucible.server.LogOptions {}),
        crucible.server.HealthCheck.Always, crucible.server.Middleware.Health(crucible.server.HealthPaths {}),
        crucible.server.App.With(config), crucible.server.HttpHost, crucible.server.LambdaRunner.None,
    } {
        crucible.server.host_from_env()?
    }
}
```

- **A handler is a layer** that implements the operation's service. One layer can take several operations, as `Tasks` does, or each can have its own.
- **Input is already decoded and checked** against the model. An empty title is answered with a `ValidationException` and never reaches `add_task`.
- **A modelled error is a type you `fail` with.** The caller gets its status and members. To fail with something the model does not name, such as a store that is down, fail with `crucible.server.OpError { failure: crucible.server.Failure.internal("why") }`: the caller gets a 500 without the reason, and the service log gets the reason. Without `Middleware.ServiceLog` no failed request is logged.
- **A model with a `pattern`** makes `Dispatcher` fail with `crucible.compat_pure.PatternRefused` too. Add it to the `fails` of `main`; the compiler asks for it.
- **State is a service of your own** that the handlers `need`, such as `TaskStore`. Tests can then provide another layer for it.
- `ctx` has the request id, headers, the caller and the deadline.

## The layers of `main`

`provide` wires the program. The order matters where a layer wraps the one before it:

1. The host: `std.sys.Host`, logging, `ChannelHub.Memory`.
2. Your own layers, then the generated `Dispatcher`.
3. `crucible.server.Core`, then any middleware, in the same `provide`. The last one listed sees a request first.
4. `App.JsonProtocol`, or `App.With(config)` to change settings.
5. `HttpHost` and `LambdaRunner.None`. See [AWS Lambda](lambda.md) for the other choice.

`host_from_env` listens on `CRUCIBLE_ADDR`, else on port `PORT` of every address, else on port 8080 of every address.

Middleware that comes with the runtime:

| Layer | What it does |
|---|---|
| `Middleware.ServiceLog(LogOptions {})` | Logs a line for each request that failed. `LogOptions { policy: LogPolicy.everything() }` logs all of them, with their members except those the model marks `sensitive`. Needs `LogSink.Structured`. |
| `Middleware.Health(HealthPaths {})` | Answers `/healthz` and `/readyz`. Needs a `HealthCheck`; `HealthCheck.Always` is always ready. |
| `Middleware.Cors(CorsOptions { origins: [..] })` | Lets pages of other origins call the service. |
| `Middleware.Metrics` | Records each request, for Prometheus to read. Needs a `Recorder`, such as `Recorder.Registry`. |
| `OperationAwareMiddleware.Authenticate(chain)` | [Authentication](auth.md). |

All are in `crucible.server`. `AppConfig` has the limits: a body may have 10 MiB unless you set `body_limit`, and there is no deadline unless you set `request_timeout_ms`.

## Mind the thread and traps

**One thread runs every handler.** While a handler works or waits, no other request is answered. Keep handlers short, give calls to other systems a timeout, and run [several processes](deployment.md#several-processes).

**A deadline does not interrupt a handler.** It is checked before the handler starts, and again when it returns: a late answer becomes an error, although the work is done. A long handler asks `ctx.remaining_ns()` how long it has left.

**A trap ends the process**, with every request in it. Traps come from `v[i]` out of range, from integer overflow, from division by zero and from slicing text inside a character. On anything a caller sent:

- use `v.get_cloned(i)` or `v.get_view(i)`, not `v[i]`;
- use `checked_add`, `checked_mul` and the like, not `+` and `*`;
- key maps with `std.SecureMap`, not `std.Map`, so that nobody can choose keys that collide.

## Tests

A test can call the service through its generated client, with real HTTP framing and routing and no socket. Generate the client:

```sh
crucible generate blood model --client --out tasks-sdk
```

Add `"tasks-sdk"` to the members of `workspace.blood`, and this to `service/package.blood`, after `deps`. Replace `REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION` with the commit your `crucible` was built from, the second line of `crucible --version`:

```blood
    test_deps: [
        Dep { name: "task_service_sdk", caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Dep { name: "crucible.client", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION", path: "runtime/client" }, caps: [.Clock, .Fs, .Net, .Process, .Random, .Scheduler] }
        Dep { name: "crucible.test", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION", path: "runtime/test" }, caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }
    ]
```

`service/main_tests.blood`:

```blood
/// The task service, called through its generated client with no socket.
namespace tasks

test "a task is added and read back" {
    provide {
        crucible.test.TestClock(crucible.test.TEST_EPOCH), crucible.test.TestRandom(1),
        TaskStore.Memory, Tasks, task_service.Dispatcher, crucible.test.InProcess,
    } {
        let client = task_service_sdk.TaskServiceClient.new(crucible.test.loopback_config())
        let added = client.add_task(task_service_sdk.AddTaskInput { title: "Write the guide" })?
        let read = client.get_task(task_service_sdk.GetTaskInput { id: added.task.id })?
        assert read.task.title == "Write the guide"

        let missing = try { client.get_task(task_service_sdk.GetTaskInput { id: "none" })?.task.title } catch {
            task_service_sdk.TaskNotFound { message } => message
            other => fail other
        }
        assert missing == "no such task"
    }
}
```

```sh
blood pkg lock
blood test service/
```

`InProcess` cannot read a stream: `http.Call.Loopback` gives whole answers only. `crucible.test` has more: an issuer of test tokens, checks of every answer against the model, and a table test of who may call what. See the top of [`runtime/test/test.blood`](../runtime/test/test.blood).

## More

- **Tools for agents (MCP):** `AppConfig.mcp`, explained in [codegen/blood](../codegen/blood/README.md).
- **The API explorer:** `AppConfig.explorer`. Over HTTP it refuses callers unless `remote` is set or an `EndpointGuard` admits them, because the host does not know their address.
- **Older API versions, permissions, idempotency:** the generated code has what they need. See the headers of `versioning.blood`, `permissions.blood` and `idempotency.blood` in [`runtime/server`](../runtime/server).
