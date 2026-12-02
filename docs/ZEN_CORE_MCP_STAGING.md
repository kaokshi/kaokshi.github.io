# ZEN CORE MCP staging — read-only
This branch provides a disabled-by-default HTTP JSON-RPC endpoint at `/internal/zen-core/mcp` on the existing ZEN CONTROL Worker. It is not a deployed or connected ChatGPT plugin.

## Scope
- `get_status`: stored control mode, emergency gate and scheduling status.
- `get_jobs`: up to ten recent job records and recorded stage/accepted-image-slot progress; absence of a receipt is represented by null, not by readiness.
- `get_budget`: owner budget and ledger report freshness; unknown spending is null.
No provider inference, dispatch, arbitrary URLs, shell, financial reconciliation, publication, RSS or write tools. Production flags are unchanged.

## Staging activation and acceptance
Offline CI must pass before review/merge. Do not enable this endpoint in production as a side effect of deployment. A dedicated, revocable 256-bit secret must be supplied through Cloudflare secret storage by an authorized operator, independently of existing credentials; the environment flag `ZEN_CORE_MCP_STAGING_ENABLED` must be explicitly set to true in a controlled staging deployment. Never paste the secret into chat, a public file, a plugin manifest, logs or a URL. The current bearer gate is for controlled test clients; it is not an implemented OAuth flow for ChatGPT.

Verify disabled/unauthenticated requests, initialization, tool discovery, all three reads, stale/absent receipts, rejection of unknown tools and the absence of paid calls. Use the existing guarded Worker deployment process, keeping its current private executor and other settings unchanged. A successful staging smoke test is not evidence that a ChatGPT connector can authenticate. Confirm the host's supported authorization mechanism; implement a scoped, revocable, host-compatible authorization flow and test it before packaging a private plugin against a verified endpoint. Do not expose private reports without authentication. Production mutations remain out of scope and require separate authorization, idempotency, existing budget checks and end-to-end testing.

## Host connection checkpoint (2026-11-30)
Official ChatGPT documentation distinguishes personal plugins hosted on ChatGPT Sites from direct external custom MCP connections. Full direct custom MCP support is documented for Business/Enterprise/Edu, with read/fetch access on Pro; Plus is not listed for direct custom MCP connections. Creating a plugin archive does not grant server connection permission. A raw staging bearer secret is not a supported ChatGPT authentication mechanism: production integration requires a verified host-supported auth flow (for example OAuth 2.1 with PKCE and protected-resource discovery).

References:
- https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt
- https://help.openai.com/en/articles/20001256-plugins-in-chatgpt
- https://developers.openai.com/plugins/build/auth

Keep the interface disabled until the actual owner account has a supported connection route; do not deploy, register a plugin pointing at an unverified endpoint, or grant public/anonymous access to work around plan or authorization restrictions. This checkpoint does not change any editorial or production settings.
