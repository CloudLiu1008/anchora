# Local retrieval and grounded extraction

Import `Source`, `Policy`, `retrieve`, `extract` and `chat_provider` from `anchora.extraction`. This module uses the existing A1 version, snapshot and original bytes. Your application authorizes the scope and selects **one trusted snapshot**. No index, credentials or external client are created by Anchora.

## Provider contract

`provider(request)` is a synchronous callable. The request is a fresh plain dictionary with exactly these two keys. Each block contains only its ID and original text. The provider receives no file, locator, query, scope, source IDs or unselected blocks.

```json
{"fields":["value","method"],"blocks":[{"block_id":"b1","text":"M1 0.08 mm"}]}
```

Return a plain dictionary of this shape. Field names are unique. Every value must equal the original block slice at zero-based Unicode code point offsets, start inclusive and end exclusive. Omit missing fields. The only successful finish reason is `stop`.

```json
{"finish_reason":"stop","items":[{"field":"value","block_id":"b1","start":3,"end":10,"value":"0.08 mm"},{"field":"method","block_id":"b1","start":0,"end":2,"value":"M1"}]}
```

## Runnable offline example

Run from a checkout with the base package installed. The synthetic workbook was already parsed. Reuse block objects returned by retrieval or taken directly from the source snapshot.

```python
from pathlib import Path

import anchora as a
from anchora.extraction import Policy, Source, extract, retrieve

root = Path("tests/fixtures/a1")
archive = root / "archives/x2.xlsx"
src = Source(
    version=a.load_record((archive / "version.json").read_bytes()),
    snapshot=a.load_record((archive / "snapshot.json").read_bytes()),
    raw=(root / "x2.xlsx").read_bytes(),
)
policy = Policy(policy_id="spec", revision="1", fields=("value",))
blocks = retrieve(scope_id="demo", source=src, query="GB", limit=5)


def local(request):
    (block,) = request["blocks"]
    return {
        "finish_reason": "stop",
        "items": [
            {
                "field": "value",
                "value": block["text"],
                "block_id": block["block_id"],
                "start": 0,
                "end": len(block["text"]),
            }
        ],
    }


result = extract(scope_id="demo", source=src, policy=policy, blocks=blocks, provider=local)
assert result.status == "complete"
(item,) = result.items
print(item.field, item.value, item.evidence.locator.address)
# value 32 GB C2
```

## Results and failure semantics

`result.status` is `complete`, `partial` or `failed`. Results include `policy_id`, `revision`, `items` in policy order, `missing_fields`, `reason` and `usage`. Each item has `field`, `value` and A1 `evidence`. Completeness requires every requested field, a clean stop and complete source coverage. It says nothing about the correctness of the field assignment. A partial result retains only verified items. Empty, invalid, refused or truncated responses fail closed. Invalid call arguments, scope, source binding or block selection raise a safe `AnchoraError` before invocation.

| Condition | Outcome |
| --- | --- |
| Empty retrieval | Empty tuple. Extracting an empty tuple returns `failed / NO_BLOCKS` with zero calls. |
| Verified nonempty subset | `partial / MISSING_FIELDS` with missing names in policy order. |
| All fields on a partially parsed document | `partial / SOURCE_INCOMPLETE`. Preserve the original coverage gaps. |
| No items or a failed call | `failed / EMPTY_RESULT` or `failed / PROVIDER_FAILURE`. No raw exception escapes. |
| Length stop, refusal, filter or exceeded output budget | `failed` with `TRUNCATED`, `REFUSED` or `OUTPUT_LIMIT`. |
| Unknown or duplicate field, invalid span, wrong block or changed quote | `failed` with a stable reason. The whole response is discarded. |

Keep the policy ID, revision, selected block IDs, coverage, result status and usage with the host's run record. Each accepted item gets a new evidence ID. Persist the evidence using A1 `dump_record`. Invoking the provider again is a new operation. The host owns retry and deduplication.

## Selection and budgets

- Retrieval accepts 1–32 results (default 5), a query up to 256 code points and at most 16 distinct terms. It applies NFKC and case folding to matching only. Word characters and internal dots form terms. Use spaces between separate search terms. Literal substring matches rank by distinct terms hit, with ties in snapshot order. This is local keyword search without embeddings or language-specific segmentation. A substring can also match a longer identifier.
- For bounded alphanumeric identifiers use `match="identifier"` with one code. This mode accepts ASCII letters, digits, underscores and internal dots, slashes, colons or hyphens after normalization. It matches the entire normalized code, so E17 skips E170 and E17-2. Results retain document order. When identifiers are case-sensitive or require a different alphabet, use a host-specific exact filter. Always select the authorized manual and firmware version before lookup.
- Pass a tuple of original block objects from the same in-memory snapshot. A1 block IDs and coordinates can recur in another version. After reloading a snapshot, resolve stored block IDs against that snapshot again. Reconstructed lookalikes and duplicate blocks are rejected before any provider call.
- Policy fields are a tuple of 1–32 unique ASCII identifiers (up to 64 characters, starting with a letter or underscore, then letters, digits, underscore, dot or hyphen). Defaults and ceilings are `max_blocks=32`, `max_input_chars=16000` and `max_output_bytes=65536`. Use smaller positive integers to restrict a run.
- `usage.calls` is zero or one. `input_chars` counts selected text code points only. `output_bytes` measures compact UTF-8 JSON for local results or raw UTF-8 message content for chat. Early rejections may leave it zero. `total_tokens` is the client-reported count when available. These counters are diagnostic and cannot prove billing or enforce a provider's allocation limits.

## Inject a chat client

The following function accepts a synchronous client with a chat completions interface. Calling it with a remote client transfers the selected text. Obtain authorization and configure transport, credentials, timeouts and retry policy outside Anchora. No client dependency or network call is needed for the offline example and tests.

```python
def extract_with_client(client, model, scope_id, source, policy, blocks):
    from anchora.extraction import chat_provider, extract

    adapter = chat_provider(
        create=client.chat.completions.create,
        model=model,
        max_tokens=1024,
        max_total_tokens=8192,
        timeout=30,
    )
    return extract(scope_id=scope_id, source=source, policy=policy, blocks=blocks, provider=adapter)
```

The adapter requests one non-streaming JSON object containing only `items`. It reads the stop reason from the client response. It rejects duplicate JSON keys, tool calls and refusals. The completion limit defaults to 1,024 tokens (maximum 4,096). The total token check defaults to 32,768 (maximum 32,768) and applies after a client reports usage. The adapter passes a timeout of 30 seconds by default (maximum 120). A compatible client must honor `max_completion_tokens` and `timeout`. A host requiring a strict pre-spend limit must budget prompt tokens and enforce transport limits itself.

Treat documents and model output as untrusted data. Prompt instructions cannot guarantee a correct field assignment. A callback runs in the host process and must be trusted code. The host must protect the original, version and snapshot from coordinated replacement. Verification checks consistency with those records. It cannot prove the author or validate a business decision.

## Whole-block fields

For a literal value spanning one entire cell or paragraph, set `whole_block_fields=("value",)` on the policy. The field must be declared in `fields`. The optional check rejects a correctly located substring such as "2 GB" from "32 GB" with `INCOMPLETE_BLOCK`. Use domain checks for numeric ranges, qualifiers and units in longer prose. See [workflow integration](runtime.md) for review and metering.
