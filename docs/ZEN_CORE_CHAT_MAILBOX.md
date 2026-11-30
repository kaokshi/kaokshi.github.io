# ZEN CORE: private chat mailbox (read-only pilot)

Purpose: authorized ordinary-chat GitHub integration through the existing private repository. No external MCP connection, new hosting, new secrets, arbitrary code execution, or change to the editorial production policy.

## Contract
One outstanding request at `zen-core/v1/chat-control/request.json` in the verified private repository. The client must use a fresh UUID v4 and epoch milliseconds (UTC), expiry at most one hour after issuance, and exactly the five keys below. Before replacing a request, verify its matching receipt and use GitHub's compare-and-swap file SHA. Do not overwrite an outstanding request. Treat private repository write permission as the trust boundary for this read-only pilot; never expand its audience to grant access to chat. Example, synthetic only:

```json
{"schema":"zen-core/chat-request-v1","id":"00000000-0000-4000-8000-000000000001","command":"get_status","issuedAt":1796050000000,"expiresAt":1796053600000}
```

Allowed: get_status (live stop gate and account hold flags); get_jobs (recent recorded ledger stages, not article text); get_budget (live owner limit and ledger accounting, not provider balance). Missing or invalid input fails closed; no paid calls, no production mutations. Receipts under `zen-core/v1/chat-control/receipts/<id>.json` are immutable and include the SHA-256 of exact request bytes, ID, command, status, scope and observation time. Do not claim completion until a matching receipt exists. Do not expose private receipts publicly. Expired and unavailable are terminal for a request; retry with a new UUID if needed. No commands that modify settings, start, stop, resume, release stages, clear holds or publish are accepted in this version.

## Controlled activation
After CI and PR review, manually run the workflow ZEN CORE private chat mailbox on main for an end-to-end smoke test with a single read-only request. The workflow reuses existing GitHub and intake secrets; it logs only fixed statuses. The live read-only status smoke test passed on 2026-11-30. The owner explicitly approved scheduled processing without manually creating a variable. On main, the schedule is enabled if `ZEN_CHAT_MAILBOX_ENABLED` is unset or `true`; explicit `false` or any other nonempty value disables scheduled processing. Schedule requests processing every 15 minutes; GitHub may delay scheduled jobs. No publication or RSS changes. To roll back, set `ZEN_CHAT_MAILBOX_ENABLED=false` or disable this workflow in GitHub Actions; no changes to ZEN CORE or Cloudflare deployment are necessary.

Future write commands require a separate reviewed design for owner authorization, typed intent validation, per-job scope, existing emergency/budget guards and durable idempotency; the current mailbox deliberately cannot execute them.
