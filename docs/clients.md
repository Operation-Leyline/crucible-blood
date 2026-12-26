# Clients

`crucible generate` writes a client package in 15 languages. For all but Blood, the files are those of Rust Crucible, so [its guides](https://github.com/Operation-Leyline/crucible/blob/main/docs/clients.md) apply. For example, for the [quick start](../README.md#quick-start)'s model:

```sh
crucible generate ts model --package-name hello-client --out ts-client
crucible generate python model --package-name hello-client --module-name hello_client --out py-client
```

`crucible generate <language> --help` lists the options. Each package has a `README.md` with samples for its own operations. To release SDKs from `crucible-sdk.toml`, see [Releasing SDKs](https://github.com/Operation-Leyline/crucible/blob/main/docs/sdk-releases.md).

## The Blood client

```sh
crucible generate blood model --client --out hello-sdk
```

The package is named after the service: `HelloService` becomes `hello_service_sdk`. Use its folder as a workspace member, or publish it in a Git repository and depend on it with a `source`. Its `README.md` lists the grants for a program that is only a client. The [quick start](../README.md#3-the-client) has a complete program.

The layers a program provides decide how calls are made:

| Layers | For |
|---|---|
| `http.Client.Host, http.Call.FromClient` | Services on the internet. Refuses cleartext and private addresses. |
| `http.Client.Reactor(config), http.Call.FromClient` | Settings of your own, such as `allow_http` and `allow_private_ips` for a service on your machine or network. Also needs `std.sys.Host`, `std.tasks.PoolTasks` and `http.DnsLookup`. |
| `http.Call.Loopback` | Tests against the service in the same process |
| `http.Client.Stub(..), http.Call.FromClient` | Tests against planned answers |

`crucible.client.Defaults` goes last. It has no credential, no interceptor and no cancellation. To replace one of these, nest a `provide`:

```blood
provide { crucible.client.TokenProvider.Fixed(crucible.client.BearerToken.new(token)) } {
    client.who_am_i()?
}
```

A `TokenProvider` layer of your own can fetch and renew tokens. Things to know:

- **There is no overall timeout by default**, as in Rust. Set one with `ClientConfig.new(endpoint).with_timeout_ms(10000)`.
- **A call is tried up to three times**, as [the retry rules](https://github.com/Operation-Leyline/crucible/blob/main/docs/clients.md#http-retry-contract) allow.
- **HTTPS requires TLS 1.3.** `http.Client.Host` and `http.Client.Reactor` try IPv4 first, then IPv6. HTTP/2 and WebSocket connections still require IPv4.
- **HTTPS needs the system's root certificates**, such as the `ca-certificates` package. An empty container has none.
- **Enums and unions are open.** A value from a newer service arrives as `UnknownValue`.

### Credentials over plain HTTP

The client sends credentials only over an encrypted connection. A call that carries them to an `http` address fails with `ClientError.Invalid` before anything is sent, and is not retried:

```text
refusing to send credentials over an unencrypted connection to http://weather.internal:3000: use https, or set allow_plaintext_credentials
```

A [channel](streaming.md#a-client-for-both) with a `ws` address fails with `ChannelError.Invalid`. A reconnect that is refused closes the channel.

- **Credentials are the token, any `Authorization` header, and API keys** set with `ClientConfig.with_api_key`, whatever their header. A header counts too when your program sets it itself, with `with_header`, a header member or an `Interceptor`.
- **A key in a header that `with_api_key` does not name is not recognised**, such as one set with `with_header("x-api-key", key)` alone. It is sent over `http` to any address. Set keys with `with_api_key`.
- **This machine needs no setting:** `localhost`, names under `.localhost`, `127.0.0.0/8` and `[::1]`.
- **An `anonymous` channel never gets the token or an API key**, over `ws` or `wss`. Neither does one whose authentication schemes are all something other than bearer. `anonymous` operations get no token, but they do get the API key. If something in front of the service needs a key on such a channel, connect it with a `ClientConfig` of its own that sets the header with `with_header` and never names it in `with_api_key`: a named header is left out, whoever set it. Do this only for a `wss` address, because the check does not recognise such a key.

**This breaks programs that send a token or an API key over plain `http` to another machine**, also inside a private or container network, and programs whose `anonymous` channels need the API key. Change the address to `https`. If you accept that anyone on the network path can read and reuse the credential, allow it for that client; its channels inherit the setting:

```blood
let config = crucible.client.ClientConfig.new("http://weather.internal:3000").with_allow_plaintext_credentials(true)
```

It is not enough on its own: `http.Client.Host` still refuses every `http` address, and `http.Client.Reactor` and `ChannelSockets.Live` until you allow cleartext there. Packages generated before this change need `crucible generate` again to keep the token and the API key off anonymous channels. Tests over `http.Call.Loopback` that send a token must use `crucible.test.loopback_config()` or an endpoint of this machine.

The client follows no redirects. If you add `http.Client.Redirects`, the check does not see where it goes; that layer drops `Authorization` when the scheme, host or port changes, but keeps other headers. **An API key in a header of its own, such as `x-api-key`, follows the redirect to the other address.** Do not use that layer with such a key unless you trust every address the service can redirect to. The check does not see headers that other layers under `http.Call.FromClient` add either, such as those of `http.Client.Bearer`.

## Testing a service with its client

[Writing a service](services.md#tests) has a test through `crucible.test.InProcess`, and [Authentication](auth.md#testing-with-tokens) one with tokens. Name the layers one by one to check every answer against the model as well. This fails when the service sends something the model does not allow:

`service/contract_tests.blood`:

```blood
/// Every answer is held to the model.
namespace tasks

test "answers are what the model says" {
    let contract = provide { std.sys.Host } { crucible.test.Contract.from_package("model")? }
    provide {
        crucible.test.TestClock(crucible.test.TEST_EPOCH), crucible.test.TestRandom(1),
        TaskStore.Memory, Tasks, task_service.Dispatcher,
        crucible.server.Core, crucible.server.App.JsonProtocol, std.test.RecordAsserts, crucible.test.Conforming(move contract),
        crucible.server.HttpApp, http.Call.Loopback, crucible.client.Defaults,
    } {
        let client = task_service_sdk.TaskServiceClient.new(crucible.test.loopback_config())
        let added = client.add_task(task_service_sdk.AddTaskInput { title: "Write the guide" })?
        assert client.get_task(task_service_sdk.GetTaskInput { id: added.task.id.clone() })?.task == added.task
    }
}
```

