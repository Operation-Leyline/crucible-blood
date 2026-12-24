# Real client metadata

What MCP clients send, so that tests check the real shapes without a network.
Refresh a file by fetching its URL again, update the date here, and run
`python3 runtime/oauth/testdata/clients.py`. The files are the ones Rust Crucible tests with.

| File | Source | Read on |
|---|---|---|
| `claude.json` | <https://claude.ai/oauth/mcp-oauth-client-metadata>, unmodified | 2026-12-24 |
| `claude-code.json` | <https://claude.ai/oauth/claude-code-client-metadata>, unmodified | 2026-12-24 |
| `chatgpt.json` | <https://chatgpt.com/oauth/client.json>, unmodified. [OpenAI's guide](https://developers.openai.com/plugins/build/auth) explains the plural auth method field. | 2026-12-24 |
| `vscode.json` | <https://vscode.dev/oauth/client-metadata.json>, unmodified | 2026-12-24 |
| `cursor.json` | <https://cursor.com/oauth/mcp-client.json>, unmodified | 2026-12-24 |
| `vscode-registration.json` | Built from `fetchDynamicRegistration` in [`src/vs/base/common/oauth.ts`](https://github.com/microsoft/vscode/blob/37fc5ba5256bac94e4b5be1c9a0d8c2d7d1e9d6d/src/vs/base/common/oauth.ts#L955) for a server that supports two grant types. The scope is an example. | 2026-12-24 |
| `cursor-registration.json` | Reconstructed, not captured. The callback list is from [Cursor staff](https://forum.cursor.com/t/171877) (post 5, 2026-09-16). The other fields are from an [observed request](https://github.com/better-auth/better-auth/issues/10946) (2026-08-23). The name is assumed. | 2026-12-24 |
