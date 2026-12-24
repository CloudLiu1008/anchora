# Evidence-backed review workflows in Python

**0.2.0rc1 · experimental module**. One local SQLite ledger coordinates runs across restarts. A host owns the documents, authorization, receipt store, model client, application rules and reviewer interface. Importing the A1 citation API opens no database.

## Run two consumers

From the checkout with all extras installed, run `uv run --locked --all-extras python examples/review.py`. The [offline example](../examples/review.py) creates eight synthetic files in memory. An inspection adapter checks a decimal tolerance and method in XLSX. A quotation adapter checks pack size and tax basis in DOCX. Both use the same `Plan`, ledger, extraction checks and review operation. The printed counters compare literal values, source coordinates and routing against fixed expectations. The provider and reviewer are deterministic test doubles. The numbers measure fixture behavior only.

The following instructions describe an ordinary Ledger. For identity-bound operations and managed receipt storage, see [access control](access.md). Choose a separate database file for that mode.

## Integrate

1. Derive the scope from your authenticated application. Keep originals and A1 archives together. Rehydrate selected blocks from the same snapshot object. Use [retrieve and extract](extraction.md) to understand the provider contract. Pass a trusted policy and an adapter revision that changes with model, prompt, routing, pricing or configuration.
2. Create `Ledger(Path("runs.db"))` on local disk. Build a `Plan(source, policy, blocks, adapter_revision)`. Use `ledger.submit(scope=scope, subject=subject, key=request_key, inputs=plan.digest(scope), budget=token_cap)`. Use opaque IDs without personal information. The subject identifies one logical item within a scope.
3. Your worker calls `plan.execute(ledger, scope=scope, run_id=run.run_id, provider=provider, store=store, reserve_tokens=cap)`. Only set `local=True` in place of the reservation for trusted, side-effect-free, non-billable code. A host must disable SDK transport retries and enforce timeouts and a hard provider limit. A callback can execute arbitrary code and must be trusted.
4. Implement `store(digest, payload)` as a durable, private, idempotent write under the caller's scope. The digest is `anchora.runtime.fingerprint(payload)`. Payload contains evidence text. Retain only artifacts referenced by committed runs after a suitable grace period. Scope the store separately from the ledger. A write may succeed before a worker crashes or loses its lease.
5. Only a **current** run in `review` can receive a decision. Load its receipt by digest, display exact field excerpts and surrounding context, and recheck reviewer access. Call `plan.review(ledger, scope=scope, ticket=run, payload=payload, actor=actor_id, accept=decision)`. It checks the plan, selected blocks, receipt digest, field set, whole-block constraints and original source before the atomic decision. A receipt must be UTF-8 JSON with only plan and fields, with unique keys. An operator must cancel invalid legacy receipts and resubmit after checking the source. Generic ledger primitives trust the calling host. Use Plan for extraction and evidence verification.
6. Before using an acceptance, read the latest row, check current scope permission and original availability, and match the exact run, plan and receipt again. A stale cached ticket cannot authorize an external action. Business exceptions, sign-off policy and external effects belong to the caller.

## Local recovery semantics

| Event | Behavior |
| --- | --- |
| Submit twice | Within a scope the request key returns the same run's current state. Reusing the key with a changed subject, inputs, budget, predecessor or attempt limit conflicts. |
| Replace a source or policy | Submit a new key with `replace=prior` using the latest ticket. The old decision stays in history with `current=False`. The successor starts unreviewed. |
| Restart | Reopen the same path, inspect `pending(scope)`, reload the exact plan inputs and artifacts from host storage. A queued or expired local run can be claimed. A new generation rejects stale writes. Attempts default to three. Exhaustion becomes visible on the next claim. |
| Cancel | Call `ledger.cancel(scope,ticket,actor=actor_id)` for queued, running or review states. Cancellation fences future writes. It cannot interrupt arbitrary code or undo a request already sent. |
| Unknown external outcome | The ledger reserves before dispatch. A missing receipt, missing token usage, late write or crash can leave `dispatched`. No automatic retry, cancellation or replacement. Check the provider record first. An authorized operator calls `ledger.reconcile(scope,ticket,actor=actor_id,charge=confirmed_tokens)` to close without approval. |
| Reported usage | A reservation limits the allowed per-run token estimate. Reported excess is recorded as `over_budget` and blocks review. This detects overruns after a call. It cannot prevent a provider charging more or enforce account-wide currency limits. |
| Partial or invalid output | No reviewable receipt. Local invalid attempts close as cancelled. Known metered failures close with charges. Valid reported usage survives refusals, truncation and malformed choices. Over-budget proposals never go to the host receipt store. A successful provider answer alone cannot change the run to accepted. |

`history(scope,run_id)` returns ordered transitions, opaque actor IDs, timestamps, generations, reserves and charges. SQLite serializes short writes using BEGIN IMMEDIATE. Provider and artifact I/O occur outside the lock. Operators need a stable local clock. This is an application event log, mutable by a database administrator.

## Boundaries

A trusted single-machine reference implementation. The separate [parser worker](isolation.md) applies process resource limits. There is no hosted gateway, background scheduler, identity service, encrypted vault, complete sandbox or multi-host lock. Keep sensitive and untrusted files out of the demo. Use independent process and filesystem controls, change management, revocation tests, retention and restore drills before live use. The SQLite schema and Plan receipt are experimental. Existing A1 archive version 1.0 remains separate.
