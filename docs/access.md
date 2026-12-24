# Local, revocable review access

**0.2.0a2 · opt-in**. Use a separate local SQLite file for each managed deployment. The [lab example](../examples/lab.py) exercises a complete run and denies a revoked reviewer. Keep the [ordinary Ledger](runtime.md) for trusted, single-user applications that store their own receipts.

## Trust boundary

A trusted host authenticates people and service principals, authorizes input documents and derives opaque principal and scope identifiers. A scope is one authorization unit. Use distinct scopes if a reviewer should only see part of a collection. No HTTP header, arbitrary scope or user-submitted actor name proves identity. Do not give clients Python execution, Registry access, DB files, storage paths or an older version of the library.

The administrative object `Registry(path)` initializes a new file or opens a previously managed one. It refuses migration over an ordinary database containing runs. Keep the administrative API private. Audit the authenticated administrator in the host. Use `grant(scope, principal, role)`, `revoke(scope, principal)`, and `session(scope, principal)`. Issuing a grant always rotates the session generation. Do not reuse a historical session after renewing a grant.

| Role | Permitted work within the scope |
| --- | --- |
| reader | Inspect run metadata, history and current reviewable or decided receipts |
| reviewer | Reader rights plus a decision through Plan.review with an exact actor match |
| worker | Read run metadata, submit, replace and claim work. Dispatch, complete, cancel or reconcile its own lease. No stored receipt download or human approval. |
| operator | Inspect metadata, cancel outstanding work and reconcile a confirmed charge. No receipt download or approval. |

For a managed workflow, give `Plan` an `applicability=Applicability(revision, allows)` rule. The trusted callback receives the source and the field policy. Consult the application's current register for the exact version, intended purpose and status. Deny ambiguous, withdrawn or stale material. Only the literal boolean True passes. Omitting the check, returning unknown or raising an exception blocks acceptance. The revision is part of the plan digest. Change it when changing rule semantics. The host is responsible for the implementation and its authoritative data.

The workflow checks before execution, before publishing a complete result, and before accepting a human decision. Rejection remains available for stale material. External register reads and SQLite writes are independent. Serialize host version changes where necessary and recheck immediately before any downstream action. The library cannot infer document validity from a substring. See [the measured counterexamples](evaluation.md).

1. Construct a plan with a trusted source and policy as in [the execution guide](runtime.md). Invoke `submit` on a worker session. Pass this session to `plan.execute` and omit the store callback. Only use local mode for non-billable, side-effect-free callbacks.
2. The receipt, digest, run revision and event commit in one transaction. A session checks its grant and scope in each transaction. A worker also needs its current lease. Grants cannot resurrect old sessions or transfer an active claim. The single writer transaction serializes a concurrent revocation with the write. It cannot recall a document, model request or result already handed to a process.
3. Use a reviewer session to fetch the current ticket and `receipt(scope, ticket)`. Display the evidence and surrounding text to the reviewer. Pass the ticket, the exact receipt, current authenticated actor and decision to `plan.review`. The plan rechecks original bytes and the ledger checks the grant, ticket and stored receipt in the final transaction. Public low-level digest-only review is disabled for managed sessions. Approval confirms only what the application explicitly asked the reviewer to decide.
4. An external export or action needs a fresh authorization and current accepted ticket. Raw inputs and the model endpoint still require independent host controls. Session checks govern this ledger, not general access to files, networks or Python code.

## Recovery and retirement

- `backup(scope, run_id)` returns the verified receipt bytes for one current run. They contain document excerpts. Encrypt, retain and delete copies under host policy. `restore(scope, run_id, payload)` requires a surviving current run and exact digest. It cannot create a run, rewind an approval, revive membership or replace an original. This is a receipt repair drill, not whole-database disaster recovery.
- `retire(scope)` is an irreversible local administrative operation. Resolve in-flight metered dispatches first. It removes that scope's local receipts, sessions, runs, holds, grants and event history and keeps the opaque retired scope ID to prevent reuse. Other scopes remain available. Preserve legally required audit material before retirement, under an approved policy.
- The local access log records grant and revocation targets, receipt reads, backups and restores. The execution history records the principal that changed a run. The database administrator can modify this data. There is no encryption at rest, immutable audit log or guaranteed physical erasure of WAL, storage media, backups or exported copies.
- Never downgrade a managed database to a release without access checks. Use the [offline recovery procedure](recovery.md) with an independent current witness and explicit re-authorization. Opening a raw historical database can revive revoked access.
