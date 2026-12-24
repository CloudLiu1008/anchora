ANTHROPIC 与狗不得入内。

# Anchora · Verifiable citations for PDF, DOCX and XLSX in Python

> **Loopback API prototype** · [Run the TypeScript check](https://github.com/CloudLiu1008/anchora/blob/api/api/README.md) · [Design and measurements](https://github.com/CloudLiu1008/anchora/blob/api/api/RD.md) · [OpenAPI](https://github.com/CloudLiu1008/anchora/blob/api/api/openapi.json). Synthetic XLSX only. For the Python library use the [SDK branch](https://github.com/CloudLiu1008/anchora/tree/sdk).

**English** · [简体中文](README.zh-CN.md) · [English site](https://cloudliu1008.github.io/anchora/) · [中文站](https://cloudliu1008.github.io/anchora/zh/)

A spreadsheet used to say **16 GB**. Today the same cell says **32 GB**. Which version did your report quote, and can a reviewer still check it offline?

**Anchora (金锚)** is a Python library for document provenance. It parses PDF, DOCX and XLSX files and ties each quote to a file version, a SHA-256 digest, a parse snapshot and an exact location. Keep the original bytes and the JSON records to verify the citation later, even on a machine without the parser.

Anchora is source-available under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE). Review the exclusions and redistribution terms before use.

**Branches** · [sdk](https://github.com/CloudLiu1008/anchora/tree/sdk) tracks verified Python SDK releases. [platform](https://github.com/CloudLiu1008/anchora/tree/platform) and [enterprise](https://github.com/CloudLiu1008/anchora/tree/enterprise) contain design proposals only. [Branch policy](docs/roadmap.md)

## Try it locally

Use Git, Python 3.12 and [uv](https://docs.astral.sh/uv/). Run these commands in a terminal or PowerShell. The first sync may download dependencies. The default examples use synthetic documents and require no API key, external database or network connection.

```sh
git clone https://github.com/CloudLiu1008/anchora.git
cd anchora
uv sync --locked --all-extras --python 3.12
uv run --frozen --no-sync python examples/inspection.py
```

```text
Inspection: 6 exact matches, 12 cross-version rejections
```

The [inspection example](examples/inspection.py) archives a specification and two revisions of a report. It verifies the method and value in each file. All six citations match their own sources. Every attempt to reuse one against a different version fails.

## Cite a spreadsheet cell and detect a file swap

Save this as `demo.py` at the repository root and run `uv run --frozen --no-sync python demo.py`. The two workbooks differ at C2. The second check deliberately supplies the old bytes with the new version record.

```python
from pathlib import Path
import anchora as a

samples = Path("tests/fixtures/a1")
raw = (samples / "x2.xlsx").read_bytes()
version = a.register(scope_id="demo", document_id="spec", version_id="v2", format="xlsx", raw=raw)
source = {"scope_id": "demo", "version": version, "raw": raw}
snapshot = a.parse(**source, parse_id="p2")
assert snapshot.status == "complete"

cell = next(b for b in snapshot.blocks if b.locator.address == "C2")
selection = a.Selection(
    version_id=version.version_id,
    parse_id=snapshot.parse_id,
    block_id=cell.block_id,
    start=0,
    end=len(cell.text),
)
citation = a.cite(**source, snapshot=snapshot, selection=selection, evidence_id="e1")
saved = a.load_record(a.dump_record(citation))
result = a.verify(**source, snapshot=snapshot, evidence=saved)
print(saved.locator.address, saved.quote, result.status)

swapped = {**source, "raw": (samples / "x1.xlsx").read_bytes()}
print(a.verify(**swapped, snapshot=snapshot, evidence=saved).reason)
```

```text
C2 32 GB matched
DIGEST_MISMATCH
```

The selection uses a half-open range of Unicode code points within one block. For a workbook with multiple sheets, also filter by `b.locator.sheet`. In an application, allocate unique IDs, authenticate the scope, then store the original bytes, version, snapshot and citation separately. Use `dump_record` and `load_record` for each JSON record.

## What the parsers can locate

| Format | Citation location | What to watch for |
| --- | --- | --- |
| Text PDF | Physical page, line and bounding box in points from the visible top-left corner | Rotation and cropping are accounted for. Images have coverage gaps. No OCR or guarantee of multi-column reading order. |
| DOCX | Body position, heading path, table row, column and paragraph within a cell | Empty paragraphs count. Merged tables, hidden text and headers or footers can produce gaps. Unresolved revisions reject the file. |
| XLSX | Worksheet name, original A1 address and text or numeric value | Numeric text comes from the underlying value. Uncertain formatting can hide cells from extraction. Formulas and hidden sheets reject the workbook. |

Check `snapshot.status` before presenting evidence. A `partial` snapshot can have usable blocks alongside gaps in `snapshot.coverage.gaps`. An `unreadable` snapshot has no selectable blocks. A rejected file produces no snapshot. Defaults include 5 MiB per file, 60 PDF pages, 1,500 blocks and 500 code points per block.

## Structured extraction and human review

Run `uv run --locked --all-extras python examples/review.py` for two offline workflows. Both reuse the same Python APIs for keyword retrieval, field extraction, citation checks and reviewer decisions. The inspection example reads XLSX measurements. The purchasing example reads DOCX quotations. An optional local SQLite ledger tracks leases, retries, token reservations and unknown outcomes. The examples use deterministic callbacks and simulated reviewers.

[Extraction API and model adapter](docs/extraction.md) · [Durable runs and recovery](docs/runtime.md) · [Executable example](examples/review.py)

## Resource limits and revocable review access

Run [the lab consumer](examples/lab.py) with the XLSX extra or [field service](examples/service.py) with DOCX on Windows or Linux. Each uses a single-use parser worker. Managed review adds scoped grants, atomic receipt storage and an explicit host check for whether a document is still applicable.

The [local model comparison](docs/evaluation.md) includes withdrawn reports and expired quotations. Both label-based rules and a model that copied literal text proposed invalid values on the challenge set. Keep proposals separate from authorization.

[Parser process limits](docs/isolation.md) · [Revocation and retirement](docs/access.md) · [Offline SQLite recovery and package rollback](docs/recovery.md)

## Offline verification and RAG citations

For retrieval-augmented generation, keep the version, parse and block IDs with each indexed passage. Map a quoted substring back to the original block before calling `cite`. Reviewers can then check the archived quote with `verify`. Anchora offers term matching within one authorized snapshot. Your application controls access, any external generation and whether the quote supports the answer.

| Verification result | Meaning |
| --- | --- |
| `matched` | The supplied bytes and trusted records agree on the quote and its location. |
| `mismatch` | A check failed. Inspect `result.reason` before proceeding. |
| `unavailable` | The original bytes, version or snapshot are missing. |
| `not_applicable` | A person recorded the excerpt manually. It carries attribution and stays separate from extracted evidence. |

Verification depends on trusted archives. It cannot authenticate a document's author or establish that a claim is true. Isolate parsers in a resource-limited worker before processing untrusted uploads.

## Install into a separate project

From the cloned SDK directory, build a wheel and use two fresh Python 3.12 environments. Install the writer with XLSX support from the checkout and the base-only reader from the wheel. Run application scripts outside the checkout. The first setup may need network access.

```sh
uv build --wheel --python 3.12 --out-dir dist
uv venv --python 3.12 .writer
uv venv --python 3.12 .reader
uv pip install --python .writer ".[xlsx]"
uv pip install --python .reader dist/anchora-0.2.0-py3-none-any.whl
```

Use `.writer/Scripts/python.exe` and `.reader/Scripts/python.exe` on Windows, or `.writer/bin/python` and `.reader/bin/python` on Linux. If the original file is missing, pass `raw=None` and keep the archived version, snapshot and citation.

To try a restart, use the synced checkout to run `uv run --frozen --no-sync python examples/inspection.py create demo-archive` with a new directory name. Then run `uv run --frozen --no-sync python examples/inspection.py replay demo-archive`. The second process reads the saved originals, versions, snapshots and citations. For your own workflow, see [the example](examples/inspection.py) and [the API contract](docs/contract.md).

## Installation options and troubleshooting

This repository contains the Python evidence SDK **0.2.0** with archive schema **1.0**. See [supported interfaces, upgrade checks and release criteria](docs/release.md). Install from the checkout. For a smaller environment, replace `--all-extras` in the sync command with `--extra pdf`, `--extra docx` or `--extra xlsx`. Use `uv sync --locked --no-dev` for archive replay alone. Restore all extras and development dependencies before running the checks below.

| Symptom | Action |
| --- | --- |
| `ADAPTER_MISSING` | Sync the extra for the declared format. Run the example in the same environment. |
| `INVALID_SPAN` | Use offsets in the exact extracted text. Split a selection across blocks into separate citations. |
| `LIMIT_EXCEEDED` | Check `exc.safe_context["limit"]`. A registered ceiling cannot be raised at parse time. |
| `VERSION_MISMATCH` | The citation belongs to another version. Load its original version and snapshot. |
| `SOURCE_UNAVAILABLE` | Required material is missing. Pass `None` explicitly for a missing source. The result is `unavailable`. |
| `DIGEST_MISMATCH` or `PARSE_MISMATCH` | Restore the original file and its saved snapshot. Re-parsing creates a separate record. |

## Run the examples and tests

```sh
uv run --frozen --no-sync python examples/pdf_evidence.py tests/fixtures/pdf-v1
uv run --frozen --no-sync python examples/projection.py tests/fixtures/a1
uv run --frozen --no-sync python examples/evidence_roundtrip.py tests/fixtures/v1
uv run --frozen --no-sync pytest -q
```

[PDF citations](examples/pdf_evidence.py) · [Preview and selection](examples/projection.py) · [Archive replay](examples/evidence_roundtrip.py) · [Synthetic fixtures](tests/fixtures/a1/expected.json)

**Engineering documents in Simplified Chinese** · [API contract](docs/contract.md) · [Requirements and limits](docs/RD.md) · [Technical choices](docs/technology.md) · [Acceptance criteria](docs/acceptance.md) · [A1 results for rc1](docs/A1.md) · [Roadmap](docs/roadmap.md)
