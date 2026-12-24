# Provisioning plan (`crucible.codegen.infra`)

What the CDK and Terraform targets share (Rust `crucible-codegen-infra`). It is a library, not a
target: it reads a bindings file and resolves it against the lowered model, once, before either
emitter runs.

```blood
let bindings = crucible.codegen.infra.Bindings.from_json(value)?    // fails DecodeError
let plan = crucible.codegen.infra.resolve(service, bindings)?       // fails PlanRefused
```

APIs describe requests, not resource ownership or safe replacement. A binding names the members
that become a resource's properties and attributes, so nothing is guessed from operation names or
HTTP methods. The model keeps the last word: a refinement may narrow its lengths and enums, never
widen them, and an attribute may not return a sensitive or write-only member.

| File | Holds |
|---|---|
| `bindings.blood` | The bindings document and its reader |
| `decode.blood` | Strict JSON reading, shared with the CDK options and the Terraform binding |
| `plan.blood` | `Plan`, `resolve` and its checks |
| `reach.blood` | Whether a value can hold a sensitive or write-only member |

A channel needs no binding: the targets provision it from the model alone. `resolve` collects every
problem. The shape walks use an explicit stack, so a model's depth costs
no call stack.

## Differences from Rust Crucible 0.10.1

- An object written as a JSON array of its fields is refused. Rust's reader (serde) accepts one.
- A reading error has no line and column: the host has already parsed the file.
