# AWS Lambda

One program can serve HTTP and run as a Lambda function. `host_from_env` serves Lambda events when `AWS_LAMBDA_RUNTIME_API` is set, which Lambda does, and HTTP otherwise.

## The layers

This is the [quick start](../README.md#quick-start)'s service with what Lambda needs:

`service/main.blood`:

```blood
/// The greeting service, on HTTP or on AWS Lambda.
namespace hello

pub layer Greeter: hello_service.SayHelloOp {
    fn say_hello(_ctx: crucible.server.RequestContext, input: hello_service.SayHelloInput) -> hello_service.SayHelloOutput {
        hello_service.SayHelloOutput { message: "Hello, ${input.name}!" }
    }
}

pub fn main() fails { crucible.server.HostError, crucible.server.BuildError, std.os.Errno } {
    provide {
        std.sys.Host, std.Log.Null, log.Stderr(log.Stderr.Config {}), crucible.server.ChannelHub.Memory, crucible.server.Pusher.Unavailable,
        crucible.lambda.LambdaContext.Memory, Greeter, hello_service.Dispatcher,
        crucible.server.Core, crucible.lambda.LambdaStages, crucible.server.App.JsonProtocol,
        crucible.server.HttpHost, crucible.lambda.RuntimeLink.Live, crucible.lambda.LambdaRunner.Aws,
    } {
        crucible.server.host_from_env()?
    }
}
```

- `LambdaContext.Memory` comes before the dispatcher. Handlers read the invocation from it.
- `LambdaStages` comes after `Core`. It passes on what the event says of the caller.
- `RuntimeLink.Live` and `LambdaRunner.Aws` come after the app.
- `Pusher.Unavailable` is for a service without channels. One with channels uses `Pusher.Management`, which calls API Gateway.

Add this line to `deps` in `service/package.blood`, replacing `REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION` with the commit your `crucible` was built from (the second line of `crucible --version`). The `Grant` list stays as it is:

```blood
        Dep { name: "crucible.lambda", source: .Git { url: "https://github.com/Operation-Leyline/crucible-blood.git", rev: "REPLACE_WITH_COMMIT_FROM_CRUCIBLE_VERSION", path: "runtime/lambda" }, caps: [.Clock, .Env, .Fs, .Net, .Process, .Random, .Scheduler, .Stdio] }
```

## Build for Amazon Linux

**A binary built on a newer Linux than Lambda's does not start there.** Amazon Linux 2023 has glibc 2.34. One built on Ubuntu 24.04 stops with ``version `GLIBC_ABI_DT_RELR' not found``. A static musl binary runs anywhere. It needs the `musl-dev` package (`sudo apt-get install musl-dev`):

```sh
blood pkg lock
blood build hello.main -o bootstrap --target x86_64-unknown-linux-musl
```

Blood builds for CPUs with AVX2 by default. `BLOOD_CPU=generic` builds for any x86-64.

## Try it locally

AWS's base image has an emulator of the Lambda service:

```sh
docker run -d --rm --name hello-lambda -p 9000:8080 \
  -v "$PWD/bootstrap:/var/runtime/bootstrap:ro" public.ecr.aws/lambda/provided:al2023 hello
```

`event.json`:

```json
{
  "version": "2.0",
  "rawPath": "/hello",
  "rawQueryString": "",
  "headers": { "content-type": "application/json" },
  "requestContext": {
    "http": { "method": "POST", "path": "/hello", "sourceIp": "203.0.113.9" },
    "requestId": "r-1",
    "stage": "$default",
    "domainName": "api.example.com"
  },
  "body": "{\"name\":\"Ada\"}",
  "isBase64Encoded": false
}
```

```console
$ curl -s http://127.0.0.1:9000/2015-03-31/functions/function/invocations -d @event.json
{"statusCode":200,"headers":{"content-type":"application/json","crucible-version":"1","vary":"crucible-version","x-request-id":"r-1"},"multiValueHeaders":{},"body":"{\"message\":\"Hello, Ada!\"}","isBase64Encoded":false,"cookies":[]}
$ docker stop hello-lambda
```

To deploy, zip the file under the name `bootstrap` and create a function with the runtime `provided.al2023` and the architecture `x86_64`.

## What it answers

| Source | Notes |
|---|---|
| HTTP API and Function URL | Payload format 2.0 |
| REST API | Payload format 1.0 |
| Application Load Balancer | |
| WebSocket API | For [channels](streaming.md#channels). A service with several names the API's one in `CRUCIBLE_CHANNEL`. |
| Direct invocation | `{"operation": "SayHello", "input": {"name": "Ada"}}`, unless `AppConfig.invoke` is off |

- **Streams** need `CRUCIBLE_LAMBDA_RESPONSE_MODE=streaming` on the function, and response streaming turned on in the Function URL or REST API. The other sources cannot stream.
- **An authorizer in API Gateway** can take the place of `Authenticate`. Say so with `AppConfig { authenticated_upstream: true }`, or the service does not start. A direct invocation passes no authorizer, so set `invoke: false` then.
- **The trace id** is `InvocationContext.trace_id`. Blood cannot set `_X_AMZN_TRACE_ID` in the environment.
- **A trap** ends the process. Lambda reports an error for that request and starts a new one.
