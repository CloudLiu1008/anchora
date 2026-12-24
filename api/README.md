# Anchora evidence API · local experiment

[中文需求与架构评审](RD.md) · [OpenAPI 3.1](openapi.json) · [TypeScript client](client.ts)

This branch tests whether a non-Python client can cite a specific Excel cell, keep two revisions apart and verify archived evidence across a process restart. Only the Python service needs the SDK. Use synthetic workbooks only. **This is a disposable loopback experiment. Do not deploy it or supply customer data.**

## Reproduce

Use Python 3.12, uv and Node.js 24. Start from the repository root on the api branch. The first dependency installation may need internet access. The probe needs no API key, cloud account, database server or frontend.

```sh
git clone --branch api --single-branch https://github.com/CloudLiu1008/anchora.git
cd anchora/api
uv sync --locked --python 3.12
uv run --frozen --no-sync python -m pytest -q
uv run --frozen --no-sync python probe.py
```

The probe asks the same isolated SDK parser to process the two synthetic fixtures, creates random test credentials and starts Uvicorn on a random 127.0.0.1 port. The Node process uses built-ins only. It asserts the old and new C2 values, wrong-version and wrong-scope handling, idempotent retries, restart behavior and missing originals. The server stops and the temporary files are removed after the run. The JSON output contains durations and a SQLite size, without documents, identifiers or credentials. Client requests have a 25-second timeout. Run the probe with assertions enabled.

Use `uv run --frozen --no-sync python probe.py schema` to inspect the contract offline. The probe does not expose a public documentation endpoint. The tests compare that contract with the checked-in schema.

## Limits

One local process, one write at a time, trusted test identities, temporary plaintext storage, XLSX only. Inputs are bounded and the parser runs under resource limits. These controls do not provide egress isolation, tenant administration or a production retention policy. The application owns permission, document applicability, approval and any external actions.

SDK 0.2.0 is installed as a non-editable dependency from the inherited root sources. Keep shared code identical to the verified SDK baseline. Use the [sdk branch](https://github.com/CloudLiu1008/anchora/tree/sdk) for Python library releases.
