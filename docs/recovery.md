# Recover a local SQLite review registry

Anchora 0.2.0a3 adds offline logical recovery for a small [managed Registry](access.md). Use [receipt repair](access.md#recovery-and-retirement) for a missing receipt in a surviving registry. A plain Ledger has no managed recovery path.

**Never serve an old SQLite file directly.** A file copied before a revocation still contains the original grants. An old file may also reintroduce deleted data, turn a decided run back into an open review, or permit a second external call. Opening it with Registry does not detect time travel.

## What to protect separately

- Under a host maintenance lock, stop all writers, workers and downstream actions. Keep old processes fenced through cutover. Call `snapshot(admin)` to export the tasks, histories, receipts, retirement markers and access log at that point. Store the bytes encrypted under host policy. They contain plaintext excerpts, IDs and audit history. Live grants and worker lease holders are excluded. Original inputs, external payments and application state require separate protection.
- Record `anchora.runtime.fingerprint(payload)` in an independent trusted catalog tied to the deployment and approved backup. Do not calculate the expected value from incoming bytes during recovery. A digest by itself does not authenticate the backup or its origin.
- Persist `state(admin).model_dump_json()` in a separate, current authority. It contains sorted per-scope digests of all run records and the retired scope IDs. Keep it current after every run transition and retirement, including recovery. Use an external journal or a write fence with a durable pending marker. If a write may have completed without a witness refresh, block recovery until reconciled. The SDK cannot atomically update an external store. An old witness supplied alongside an old image can silently roll back decisions and retirements.
- Grants are never inferred from the access log. Preserve a separate current identity directory, external audit trail and retention register. Reconcile access log gaps after the snapshot. An older backup still contains retired material until the host destroys or expires it.

## Restore into a new file

The host supplies a private local directory, authenticated bytes, an independently approved fingerprint and a reader of the latest witness. The following function assumes the maintenance lock is held and external writes are stopped.

```python
from anchora.recovery import State, recover, state


def rebuild(new_path, payload, approved_digest, read_current, persist_current):
    db = recover(
        new_path,
        payload,
        expected=approved_digest,
        current=lambda: State.model_validate_json(read_current()),
    )
    persist_current(state(db).model_dump_json())
    return db
```

The current reader is called twice. A changed or unavailable witness stops publication. The host must keep the lock through both reads, publication, recording the new state and switching traffic. A directory containing the target or its SQLite sidecars is refused. The temporary database is committed before publication via a non-replacing hard link. Use a private local filesystem with hard links and sufficient free space. Inspect and quarantine any artifacts after a crash or publication error. Never treat file existence alone as successful recovery.

| Condition | Outcome |
| --- | --- |
| Newly retired scope | Omit its runs, events, receipts and access log. Keep the retirement marker. A missing prior marker stops recovery. |
| Any surviving run missing, added or changed since the snapshot | Stop with `STALE_SNAPSHOT`. Find an up-to-date backup or reconcile externally. No automatic merge. |
| Current run | Increment revision and record a recovery event. Discard old tickets and obtain fresh ones. |
| Running, no recorded dispatch | Cancel. Check the application before resubmitting. |
| Dispatched | Keep the reservation and require an operator to reconcile against the external record. Never auto-retry. |
| Queued, review or decided | Preserve state. Check original material, authority, status and downstream idempotency before further work. |
| Any former principal | No login grant. Re-authorize individuals explicitly against today's directory. |

The image and source database each have a 32 MiB ceiling. Serialization and validation require additional memory. This is a trusted local, stop-the-world exercise. It does not provide replication, continuous point-in-time recovery, at-rest encryption, or automatic fencing of old services.

## Verify upgrade and rollback

Run the tests with Python 3.12 on Windows or Linux. Supply both verified wheels and a warmed uv cache with the current locked dependencies.

```sh
python -m pytest tests/test_recovery.py tests/test_access.py -q
python tests/packaging/check_upgrade.py dist/anchora-0.2.0a2-py3-none-any.whl dist/anchora-0.2.0a3-py3-none-any.whl
```

The second command creates fresh XLSX and DOCX environments, installs a2, upgrades to a3 and returns to a2. It verifies the installed version in fresh isolated interpreters. The XLSX drill opens both the updated original and the recovered database after the package rollback. It checks the receipt, decision, revoked user, retired scope and pending dispatch. Only the SDK version changes. Never roll data back with the code. Disable a3-only imports before reverting, and keep a3 available for logical recovery. Versions before a2 lack managed access checks.

The JSON output reports one cached installation time per step and five process launches after a warm-up per script. A simple lookup using the underlying format library is timed separately. It covers only reading a known cell or matching a code. It omits worker isolation, evidence checks and review. Script sizes count nonblank, non-comment lines, including synthetic fixture creation and assertions. These measurements describe these scripts on one machine. They do not estimate developer hours, service throughput or production costs.
