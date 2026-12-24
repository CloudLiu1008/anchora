# Running a parser in a restricted process

`anchora.isolation.parse_isolated(*, scope_id, version, raw, parse_id, timeout=15, limits=None, memory_mib=384, max_output_bytes=16777216)` returns the same A1 `ParseSnapshot` as `anchora.parse`. It starts one fresh Python 3.12 interpreter per call. Install the relevant parser extra in the same environment. The package must be importable with `python -I` outside the checkout.

```python
from pathlib import Path

from anchora import register
from anchora.isolation import parse_isolated

raw = Path("tests/fixtures/a1/single.pdf").read_bytes()
version = register(scope_id="demo", document_id="d", version_id="v", format="pdf", raw=raw)
snapshot = parse_isolated(scope_id="demo", version=version, raw=raw, parse_id="p", timeout=15)
assert snapshot.status == "complete"
print(snapshot.blocks[0].text)
```

The host remains responsible for authorization, trusted storage and admission control. This is a process and resource boundary. It does **not** provide a complete sandbox, filesystem access control, network denial, credential isolation from the operating system or protection from malicious installed Python packages. Use a restricted account and OS-level filesystem and egress controls for untrusted material.

## Execution contract

1. The caller checks scope, version and raw SHA-256 before spawning. An optional A1 `Limits` must preserve or tighten every registered ceiling. The default is the registered policy.
2. The child starts without a shell, using `-I -B -X utf8`, closed unrelated descriptors and a new temporary working directory. Home and temporary environment variables refer to that directory. Windows additionally needs its system directory and, for virtual environments, a launcher hint. No inherited PATH, proxy, application credential or Python path variables are passed.
3. Binary stdin carries a PID check, parse ID, an A1 version record with the effective limits, and exactly one original. The document ID is replaced with a fixed placeholder and ancestry is removed. The input stays off the command line. The wrapper creates no document files. The worker invokes the regular parser with the same scope, version ID and original bytes.
4. The parent drains stdout concurrently with input, reads at most the configured byte ceiling plus one sentinel byte, and discards stderr. A successful worker must exit normally and return one strict A1 snapshot archive. The parent validates its scope, version ID, parse ID, digest, format, adapter and exact effective limits. A malicious worker could still fabricate internally consistent content. Treat the interpreter and installed dependencies as trusted.

## Resource limits

| Control | Range and behavior |
| --- | --- |
| `timeout` | Positive seconds up to 300, default 15. One monotonic deadline covers launch, pipe transfer and worker exit. Launch itself may block in the OS. Cleanup and parent validation may take additional time. |
| `memory_mib` | Integer 64–512, default 384. Applies to the worker. Parent buffers, JSON validation, concurrent calls and storage require separate budgets. |
| `max_output_bytes` | Integer 1–16,777,216. The default is the A1 archive cap. Applies to worker output, including error frames. The child can allocate the archive before the parent enforces a lower transport ceiling. |
| Windows | Job Object with a committed memory ceiling, one active process and kill-on-close. Assignment precedes stdin writes. CPython's Windows virtual-environment redirector normally starts a second process, so the wrapper starts the base executable directly with the virtual environment hint and checks the actual PID in the child. |
| Linux | The child lowers soft and hard `RLIMIT_AS`, `RLIMIT_NPROC`, `RLIMIT_CORE` and `RLIMIT_NOFILE` before reading the document. Targets are the requested address-space ceiling, zero, zero and 64 respectively. Stricter inherited limits are preserved. Process limits are UID-based and may be bypassed by privileged users. On timeout the parent signals the process group and reaps the worker. |

Both systems start a trusted interpreter before all limits are active. No data is parsed until the limits are applied. Neither system sets a CPU quota, a disk quota or a system-wide concurrency cap. The host must control these independently. A timeout cannot guarantee deletion after a parent crash, power loss or uninterruptible kernel operation.

## Errors and verification

All failures raise `AnchoraError` without returning a partial transport result. Expected A1 rejections preserve allowlisted codes and limit names. `LIMIT_EXCEEDED` with `max_output_bytes` indicates output overflow. `PARSER_TIMEOUT` means the deadline expired. `WORKER_MISMATCH` means a returned record failed binding checks. A crash, malformed reply or unclassified resource failure yields `PARSER_FAILURE`. Failed setup or unsupported systems yield `ISOLATION_UNAVAILABLE`. There is no fallback to in-process parsing. A normal A1 snapshot may still report partial or unreadable coverage.

Run `uv run --locked --all-extras pytest -q tests/test_isolation.py` on a supported OS. The suite uses synthetic fixtures, swapped inputs, malformed worker output, a blocked worker, over-budget output and process cleanup checks.

Windows x64 with Python 3.12 was tested end to end for PDF, DOCX and XLSX. A worker with a 128 MiB ceiling rejected a 160 MiB allocation and could not run a second interpreter. A separate unprivileged Ubuntu WSL probe with Python 3.14 exercised only the resource function. It confirmed the four limit values, a denied 160 MiB allocation and a denied fork. A separate non-root Python 3.12 Linux container with networking disabled, read-only mounts, limited temporary storage and a read-only root filesystem ran the PDF, DOCX and XLSX worker tests. Those container controls are deployment settings, not imposed by the SDK.
