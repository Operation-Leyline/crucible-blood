# Guides

These cover what is particular to Blood. Start with the [quick start](../README.md#quick-start).

- [Writing a service](services.md): handlers, errors, state, middleware, limits, tests.
- [Authentication](auth.md): API keys, tokens of an issuer, and testing with tokens.
- [OAuth server and MCP clients](oauth.md): signing users in yourself, and MCP client sign-in.
- [Streams and channels](streaming.md): server-sent events and WebSockets.
- [AWS Lambda](lambda.md): the layers to add, how to build for it, and how to try it locally.
- [Clients](clients.md): generating them, configuring the Blood one, and testing with it.
- [Generated code](generated-code.md): keeping it up to date, in CI too.
- [Deployment](deployment.md): processes, supervision, TLS, shutdown.

## The same as in Rust Crucible

Rust Crucible's documentation holds for these. Its Rust code samples do not, but the models, commands and wire formats do.

- [Language reference](https://github.com/Operation-Leyline/crucible/blob/main/docs/idl/reference.md) and [the wire format](https://github.com/Operation-Leyline/crucible/blob/main/docs/design.md)
- [API policy and compatibility](https://github.com/Operation-Leyline/crucible/blob/main/docs/api-policy.md)
- [Serving older API versions](https://github.com/Operation-Leyline/crucible/blob/main/docs/api-versions.md)
- [Permissions](https://github.com/Operation-Leyline/crucible/blob/main/docs/permissions.md), [idempotency](https://github.com/Operation-Leyline/crucible/blob/main/docs/idempotency-receipts.md) and [MCP](https://github.com/Operation-Leyline/crucible/blob/main/docs/mcp.md)
- [Clients in each language](https://github.com/Operation-Leyline/crucible/blob/main/docs/clients.md) and [the service CLI](https://github.com/Operation-Leyline/crucible/blob/main/docs/clients/cli.md)
- [OpenAPI](https://github.com/Operation-Leyline/crucible/blob/main/docs/openapi.md), [API references](https://github.com/Operation-Leyline/crucible/blob/main/docs/docs.md), [CDK and Terraform](https://github.com/Operation-Leyline/crucible/blob/main/docs/infrastructure.md)
- [Releasing SDKs](https://github.com/Operation-Leyline/crucible/blob/main/docs/sdk-releases.md)
