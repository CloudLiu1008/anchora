"""Black-box contract and negative cases. All providers stay local."""

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as Obj

import anchora as a
import pytest
from anchora.extraction import Policy, Source, chat_provider, extract, retrieve

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures/a1"
POLICY = Policy(policy_id="sample", revision="1", fields=("value",))
VALUE = {"field": "value", "value": "32 GB", "block_id": "s1.C2", "start": 0, "end": 5}
OK = {"finish_reason": "stop", "items": [VALUE]}


def load(name="x2.xlsx"):
    path = FIX / "archives" / name
    return Source(
        version=a.load_record((path / "version.json").read_bytes()),
        snapshot=a.load_record((path / "snapshot.json").read_bytes()),
        raw=(FIX / name).read_bytes(),
    )


def search(src, query="gb", limit=5):
    return retrieve(scope_id="demo", source=src, query=query, limit=limit)


def run(provider, policy=POLICY, source=None):
    src = source or load()
    return extract(
        scope_id="demo", source=src, blocks=search(src), policy=policy, provider=provider
    )


def test_doc_example():
    text = (ROOT / "docs/extraction.md").read_text(encoding="utf-8")
    code = text.split("\x60" * 3 + "python\n")[1].split("\x60" * 3)[0]
    assert (
        subprocess.check_output([sys.executable, "-I", "-c", code], cwd=ROOT, text=True)
        == "value 32 GB C2\n"
    )


def test_rank_limits_and_literal_terms():
    src = load("body.docx")
    assert [b.text for b in search(src, "GB 32")] == ["32 GB", "16 GB"]
    assert [b.text for b in search(src, "gb", 1)] == ["16 GB"]
    assert search(src, "notpresent") == ()
    assert search(src, "\uff27\uff22") == search(src, "GB")
    assert search(src, src.snapshot.blocks[0].text)[0] is src.snapshot.blocks[0]
    assert search(load("sparse.xlsx"), "0.08")[0].text == "0.08"
    assert search(load("sparse.xlsx"), "0.8") == ()
    for query, limit in [
        (" ", 1),
        ("a", True),
        ("a", 0),
        ("a", 33),
        ("x" * 257, 1),
        (" ".join(map(str, range(17))), 1),
    ]:
        with pytest.raises(a.AnchoraError):
            search(src, query, limit)


def test_validate_before_provider():
    src = load()
    s = src.snapshot
    v = src.version
    calls = []
    for bad, reason in [
        (replace(src, raw=load("x1.xlsx").raw), "DIGEST_MISMATCH"),
        (replace(src, snapshot=s.model_copy(update={"scope_id": "other"})), "SCOPE_MISMATCH"),
        (replace(src, version=v.model_copy(update={"scope_id": "other"})), "SCOPE_MISMATCH"),
        (replace(src, version=v.model_copy(update={"version_id": "other"})), "VERSION_MISMATCH"),
        (replace(src, snapshot=s.model_copy(update={"sha256": "0" * 64})), "DIGEST_MISMATCH"),
        (replace(src, version=v.model_copy(update={"format": "pdf"})), "FORMAT_MISMATCH"),
        (
            replace(src, version=v.model_copy(update={"limits": a.Limits(max_rows=10)})),
            "LIMIT_RELAXED",
        ),
    ]:
        with pytest.raises(a.AnchoraError, match=reason):
            search(bad)
        with pytest.raises(a.AnchoraError, match=reason):
            extract(
                scope_id="demo", source=bad, blocks=s.blocks, policy=POLICY, provider=calls.append
            )
    for scope, blocks, code in [
        ("other", s.blocks, "SCOPE_MISMATCH"),
        ("demo", (s.blocks[0],) * 2, "DUPLICATE_BLOCK"),
        ("demo", (load("x1.xlsx").snapshot.blocks[0],), "BLOCK_MISMATCH"),
        ("demo", (s.blocks[-1].model_copy(update={"text": "wrong"}),), "BLOCK_MISMATCH"),
        ("demo", s.blocks * 11, "LIMIT_EXCEEDED"),
    ]:
        with pytest.raises(a.AnchoraError, match=code):
            extract(scope_id=scope, source=src, blocks=blocks, policy=POLICY, provider=calls.append)
    none = extract(scope_id="demo", source=src, blocks=(), policy=POLICY, provider=calls.append)
    assert none.status == "failed" and none.usage.calls == 0 and calls == []


def test_provenance_minimal_disclosure():
    src = load()
    seen = []

    def local(request):
        seen.append(request)
        return OK

    result = run(local, source=src)
    assert seen == [{"fields": ["value"], "blocks": [{"block_id": "s1.C2", "text": "32 GB"}]}]
    assert result.status == "complete" and not result.missing_fields
    assert result.usage.calls == 1 and result.usage.input_chars == 5
    (item,) = result.items
    assert item.value == item.evidence.quote == "32 GB" and item.field == "value"
    assert item.evidence.locator.address == "C2"
    assert (
        a.verify(
            scope_id="demo",
            version=src.version,
            snapshot=src.snapshot,
            raw=src.raw,
            evidence=a.load_record(a.dump_record(item.evidence)),
        ).status
        == "matched"
    )
    assert "32 GB" not in repr(result) + repr(src)
    partial = run(local, source=load("sparse.xlsx"))
    assert partial.status == "partial" and partial.reason == "SOURCE_INCOMPLETE"


def test_order_and_missing_fields():
    policy = POLICY.model_copy(update={"fields": ("unit", "value")})
    incomplete = run(lambda _: OK, policy=policy)
    assert incomplete.status == "partial" and incomplete.missing_fields == ("unit",)
    unit = {**VALUE, "field": "unit", "value": "GB", "start": 3}
    result = run(lambda _: {**OK, "items": [VALUE, unit]}, policy=policy)
    assert result.status == "complete" and [i.value for i in result.items] == ["GB", "32 GB"]
    assert len({i.evidence.evidence_id for i in result.items}) == 2
    invalid = run(lambda _: {**OK, "items": [VALUE, {**unit, "value": "kg"}]}, policy=policy)
    assert invalid.status == "failed" and invalid.items == ()


@pytest.mark.parametrize(
    "change",
    [
        {"fields": ()},
        {"fields": ("x", "x")},
        {"fields": ("",)},
        {"fields": ("a",) * 33},
        {"max_blocks": 33},
        {"max_input_chars": True},
        {"max_output_bytes": 65537},
    ],
)
def test_policy(change):
    with pytest.raises(a.AnchoraError):
        POLICY.model_copy(update=change)


@pytest.mark.parametrize(
    "response",
    [
        None,
        {},
        [],
        {**OK, "other": 1},
        {"items": [VALUE]},
        {**OK, "items": []},
        {**OK, "items": [VALUE, VALUE]},
        {**OK, "items": [VALUE] * 33},
        {**OK, "finish_reason": "length"},
        {**OK, "finish_reason": "refusal"},
        {**OK, "finish_reason": "other"},
        {**OK, "finish_reason": True},
        *[
            {**OK, "items": [{**VALUE, **change}]}
            for change in [
                {"start": True},
                {"start": -1},
                {"end": 0},
                {"end": 5.0},
                {"end": 6},
                {"end": 501},
                {"start": 2, "end": 3, "value": " "},
                {"field": "method"},
                {"value": "16 GB"},
                {"block_id": "missing"},
                {"block_id": "s1.A2"},
                {"value": 32},
                {"value": "x" * 501},
                {"source": "other"},
            ]
        ],
    ],
)
def test_bad_responses(response):
    result = run(lambda _: response)
    assert result.status == "failed" and not result.items and result.reason
    assert result.usage.calls == 1 and result.missing_fields == ("value",)


def test_quotas_and_private_errors(caplog):
    calls = []
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED"):
        run(calls.append, POLICY.model_copy(update={"max_input_chars": 4}))
    assert calls == []
    size = run(lambda _: OK).usage.output_bytes
    for n, status in [(size, "complete"), (size - 1, "failed")]:
        assert run(lambda _: OK, POLICY.model_copy(update={"max_output_bytes": n})).status == status

    def bad(request):
        raise a.AnchoraError("private-marker", "private-marker")

    result = run(bad)
    assert result.reason == "PROVIDER_FAILURE" and result.status == "failed"
    assert "private-marker" not in repr(result) + caplog.text


@pytest.mark.parametrize(
    ("name", "query", "quote", "status"),
    [
        ("single.pdf", "battery", "50 Wh", "complete"),
        ("mixed.pdf", "battery", "50 Wh", "partial"),
        ("body.docx", "32", "32 GB", "complete"),
    ],
)
def test_other_formats(name, query, quote, status):
    src = load(name)
    blocks = search(src, query)

    def provider(request):
        (block,) = request["blocks"]
        start = block["text"].index(quote)
        row = {
            "field": "value",
            "block_id": block["block_id"],
            "start": start,
            "end": start + len(quote),
            "value": quote,
        }
        return {"finish_reason": "stop", "items": [row]}

    result = extract(scope_id="demo", source=src, policy=POLICY, blocks=blocks, provider=provider)
    assert result.status == status and result.items[0].value == quote
    assert result.items[0].evidence.locator == blocks[0].locator


def test_mutating_request_does_not_rewrite_source():
    def corrupt(request):
        request["fields"].append("unapproved")
        request["blocks"][0]["text"] = "64 GB"
        return {**OK, "items": [{**VALUE, "value": "64 GB"}]}

    src = load()
    result = run(corrupt, source=src)
    assert result.reason == "QUOTE_MISMATCH" and result.items == ()
    assert src.snapshot.blocks[-1].text == "32 GB" and POLICY.fields == ("value",)


def test_chat_total_budget():
    data = json.dumps({"items": [VALUE]})

    def create(**kwargs):
        msg = Obj(content=data)
        return Obj(
            choices=[Obj(finish_reason="stop", message=msg)],
            usage=Obj(total_tokens=150, completion_tokens=70),
        )

    for cap, expected in [(149, "failed"), (150, "complete")]:
        provider = chat_provider(create=create, model="local", max_total_tokens=cap)
        result = run(provider, POLICY.model_copy(update={"max_output_bytes": len(data.encode())}))
        assert result.status == expected and result.usage.total_tokens == 150
    for config in ({"timeout": 0}, {"max_tokens": 4097}, {"max_total_tokens": True}):
        with pytest.raises(a.AnchoraError, match="INVALID_INPUT"):
            chat_provider(create=create, model="local", **config)


def chat(content, finish="stop", refusal=None, generated=20, tools=None):
    def create(**kwargs):
        assert kwargs["max_completion_tokens"] == 100 and kwargs["timeout"] == 10
        assert kwargs["stream"] is False and kwargs["n"] == 1
        request = json.loads(kwargs["messages"][1]["content"])
        assert request == {"fields": ["value"], "blocks": [{"block_id": "s1.C2", "text": "32 GB"}]}
        msg = Obj(content=content, refusal=refusal, tool_calls=tools)
        return Obj(
            choices=[Obj(finish_reason=finish, message=msg)],
            usage=Obj(total_tokens=generated + 100, completion_tokens=generated),
        )

    return chat_provider(create=create, model="local", timeout=10, max_tokens=100)


def test_chat():
    data = json.dumps({"items": [VALUE]})
    result = run(chat(data))
    assert result.status == "complete" and result.usage.total_tokens == 120
    for provider, error in [
        (chat(data, finish="length"), "TRUNCATED"),
        (chat(data, refusal="private"), "REFUSED"),
        (chat(data, finish="content_filter"), "REFUSED"),
        (chat(data, tools=[{}]), "INVALID_RESPONSE"),
        (chat(data, generated=101), "OUTPUT_LIMIT"),
        (chat("x" * 65537), "OUTPUT_LIMIT"),
        (chat(data.replace('"start":', '"start": 1, "start":')), "INVALID_RESPONSE"),
        (chat(data + " trailing"), "INVALID_RESPONSE"),
        (chat("[]"), "INVALID_RESPONSE"),
        (chat(json.dumps(OK)), "INVALID_RESPONSE"),
    ]:
        bad = run(provider)
        assert bad.status == "failed" and bad.reason == error and not bad.items
        assert bad.usage.total_tokens in (120, 201)


def test_full_cell_policy_prevents_valid_substring_becoming_whole_value():
    policy = Policy(
        policy_id="cell", revision="1", fields=("value",), whole_block_fields=("value",)
    )
    assert run(lambda _: OK, policy).status == "complete"
    for part, start, end in (("2 GB", 1, 5), ("32", 0, 2)):
        row = {**VALUE, "start": start, "end": end, "value": part}
        result = run(lambda _, row=row: {"finish_reason": "stop", "items": [row]}, policy)
        assert result.reason == "INCOMPLETE_BLOCK" and not result.items
    with pytest.raises(a.AnchoraError):
        Policy(policy_id="test", revision="1", fields=("value",), whole_block_fields=("other",))


def test_manual_identifier_does_not_select_prefix_or_another_version():
    from io import BytesIO

    from reportlab.pdfgen.canvas import Canvas

    def manual(version, lines):
        data = BytesIO()
        c = Canvas(data)
        for n, line in enumerate(lines):
            c.drawString(55, 700 - 30 * n, line)
        c.save()
        raw = data.getvalue()
        v = a.register(
            scope_id="service", document_id="device", version_id=version, format="pdf", raw=raw
        )
        s = a.parse(scope_id="service", version=v, parse_id="p" + version, raw=raw)
        assert s.status == "complete"
        return Source(raw=raw, version=v, snapshot=s)

    old = manual("v1", ["E170 inspect port", "E17-2 check sensor", "E17 inspect cable"])
    new = manual("v2", ["E170 inspect port", "XE17 reset", "E17.1 inspect switch"])

    def lookup(source, code):
        return retrieve(scope_id="service", source=source, query=code, match="identifier", limit=1)

    for code in ("E17", "e17", "Ｅ１７"):
        (hit,) = lookup(old, code)
        assert hit.text == "E17 inspect cable" and hit.locator.line == 3
        assert not lookup(new, code)
    assert lookup(new, "E17.1")[0].text == "E17.1 inspect switch"
    assert lookup(old, "E17-2")[0].text == "E17-2 check sensor"
    assert not lookup(old, "E1")
    with pytest.raises(a.AnchoraError):
        lookup(new, "E17 OR E170")
