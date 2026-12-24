"""K2a, K2b and K3a. Exercise the consumer boundary, including malformed combinations."""

import json
import subprocess
import sys
import traceback
from pathlib import Path

import anchora as a
import pytest

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "private-needle-839"


def rejected(data, expected="INVALID_INPUT"):
    with pytest.raises(a.AnchoraError) as caught:
        a.load_record(data)
    err = caught.value
    assert err.code == expected and err.stage == "load" and not err.retryable
    assert err.__context__ is None and err.__cause__ is None
    assert TOKEN not in (str(err) + repr(vars(err)) + "".join(traceback.format_exception(err)))


def change(record, **updates):
    return json.dumps({**json.loads(a.dump_record(record)), **updates}).encode()


def test_fixed_archives_in_another_process(tmp_path):
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(ROOT / "examples/evidence_roundtrip.py"),
            str(ROOT / "tests/fixtures/v1"),
        ],
        cwd=tmp_path,
        check=True,
    )


@pytest.mark.parametrize(
    "invalid",
    [
        b"",
        b"[]",
        b"{}",
        b"\xff",
        b"\xef\xbb\xbf{}",
        b'{"x":"\\ud800"}',
        b'{"x":NaN}',
        b'{"x":-Infinity}',
        b'{"x":1e999}',
        b'{"x":1,"x":2}',
        b'{"x":{"a":true,"\\u0061":false}}',
        b"[" * 1200 + b"]" * 1200,
    ],
)
def test_invalid_wire(invalid):
    rejected(invalid)


def test_size_boundary(manual):
    data = a.dump_record(manual)
    padded = data.ljust(a.MAX_ARCHIVE_BYTES, b" ")
    assert a.load_record(padded) == manual
    rejected(padded + b" ", "LIMIT_EXCEEDED")


def test_envelope_and_limits(saved, manual):
    rejected(change(manual, schema_version="2.0"), "UNSUPPORTED_SCHEMA")
    rejected(change(manual, record_type=TOKEN))
    rejected(change(manual, kind="extracted"))
    rejected(change(manual, block_id="a"))
    rejected(change(manual, quote="\ud800"))
    rejected(change(saved["version"], limits={"max_bytes": 4}))
    rejected(change(saved["evidence"], end=True))
    raw = a.dump_record(manual)
    rejected(raw.replace(b'"scope_id":', b'"scope_id":"other","scope_id":'))
    rejected(raw.replace(b'"kind":"manual",', b""))
    rejected(a.dump_record(saved["snapshot"]).replace(b'"index":1', b'"index":2,"index":1'))
    without = raw.replace(b',"version_id":null', b"")
    assert a.dump_record(a.load_record(without)) == raw


@pytest.mark.parametrize(
    "time",
    [
        "2026-01-01",
        "2026-01-01T10:00:00",
        "2025-02-29T12:00:00Z",
        "2026-01-01T10:00:00+01:60",
        "2026-01-01T10:00:00.1234567Z",
    ],
)
def test_time(manual, time):
    rejected(change(manual, recorded_at=time))


def test_no_sensitive_details(saved, caplog):
    item = json.loads(a.dump_record(saved["snapshot"]))
    item["blocks"][0]["locator"][TOKEN] = TOKEN
    rejected(json.dumps(item).encode())
    with pytest.raises(a.AnchoraError) as caught:
        a.record_manual(
            scope_id="s",
            source_label=" ",
            location_text=TOKEN,
            quote=TOKEN,
            actor_id="actor",
            recorded_at="bad",
            evidence_id="e",
        )
    assert TOKEN not in "".join(traceback.format_exception(caught.value))
    assert TOKEN not in caplog.text
    assert not hasattr(caught.value, "errors")


def test_frozen_and_ordered(saved):
    s = saved["snapshot"]
    assert isinstance(s.blocks, tuple) and isinstance(s.producer.dependencies[0], tuple)
    with pytest.raises(ValueError):
        s.blocks[0].locator.address = "B3"
    with pytest.raises(TypeError):
        s.producer.dependencies[0][0] = "z"
    for pairs in ((("b", "1"), ("a", "1")), (("a", "1"), ("a", "2"))):
        rejected(change(s, producer={**s.producer.model_dump(), "options": pairs}))
    with pytest.raises(a.AnchoraError):
        s.model_copy(update={"status": "partial"})
    with pytest.raises(a.AnchoraError, match="INVALID_INPUT"):
        a.dump_record(object())


@pytest.mark.parametrize(
    "issue",
    [
        "wrong_sheet",
        "duplicate_unit",
        "missing_sheet",
        "wrong_index",
        "empty_with_blocks",
        "unread_with_blocks",
        "orphan_gap",
        "orphan_block",
        "fake_complete",
        "wrong_format",
        "read_no_blocks",
        "partial_without_gap",
        "duplicate_id",
        "duplicate_position",
        "unread_without_gap",
        "empty_with_gap",
        "bad_label",
        "bad_enum",
        "too_many_blocks",
    ],
)
def test_snapshot_integrity(saved, issue):
    data = saved["snapshot"].model_dump()
    unit = data["coverage"]["units"][0]
    block = data["blocks"][0]
    gap = {"unit_id": unit["unit_id"], "reason": "unit_error"}
    match issue:
        case "wrong_sheet":
            data["coverage"]["units"] += (
                {**unit, "index": 2, "sheet": "B", "unit_id": "s2", "state": "empty"},
            )
            block["locator"]["sheet"] = "B"
        case "duplicate_unit":
            data["coverage"]["units"] += ({**unit, "index": 2, "sheet": "B"},)
        case "missing_sheet":
            del unit["sheet"]
        case "wrong_index":
            unit["index"] = 2
        case "empty_with_blocks":
            unit["state"] = "empty"
        case "unread_with_blocks":
            unit["state"] = "unread"
            data["coverage"]["gaps"] = (gap,)
            data["status"] = "partial"
        case "orphan_gap":
            data["coverage"]["gaps"] = ({**gap, "unit_id": "unknown"},)
        case "orphan_block":
            block["unit_id"] = "missing"
        case "fake_complete":
            unit["state"] = "partial"
            data["coverage"]["gaps"] = (gap,)
        case "wrong_format":
            data["format"] = "pdf"
        case "read_no_blocks" | "unread_without_gap" | "empty_with_gap":
            data["blocks"] = ()
            data["status"] = "unreadable"
            if issue == "unread_without_gap":
                unit["state"] = "unread"
            if issue == "empty_with_gap":
                unit["state"] = "empty"
                data["coverage"]["gaps"] = (gap,)
        case "partial_without_gap":
            unit["state"] = "partial"
        case "duplicate_id":
            block["block_id"] = data["blocks"][1]["block_id"]
        case "duplicate_position":
            block["locator"] = data["blocks"][1]["locator"]
        case "bad_label":
            unit["sheet"] = None
            unit["label"] = "配置"
        case "bad_enum":
            unit["state"] = "good"
        case "too_many_blocks":
            data["limits"]["max_blocks"] = 1
    with pytest.raises(a.AnchoraError):
        a.ParseSnapshot(**data)
    rejected(json.dumps(data).encode())


@pytest.mark.parametrize(
    ("fmt", "kind", "locator", "index"),
    [
        (
            "pdf",
            "pdf_page",
            a.PdfLine(page=1, line=1, bbox=(1, 2, 3, 4), page_width=10, page_height=10),
            "page",
        ),
        (
            "docx",
            "docx_body",
            a.DocxCell(body_index=1, row=1, column=1, paragraph=1, heading_path=()),
            "body_index",
        ),
        ("docx", "docx_body", a.DocxParagraph(body_index=1, heading_path=()), "body_index"),
    ],
)
def test_non_xlsx_linkage(saved, fmt, kind, locator, index):
    data = saved["snapshot"].model_dump()
    data["format"] = fmt
    data["coverage"]["units"][0].update(kind=kind, sheet=None)
    data["blocks"] = data["blocks"][:1]
    block = data["blocks"][0]
    block["locator"] = locator.model_dump()
    valid = a.ParseSnapshot(**data)
    assert a.load_record(a.dump_record(valid)) == valid
    block["locator"][index] = 2
    rejected(json.dumps(data).encode())
    if fmt == "pdf":
        block["locator"][index] = 1
        block["locator"]["page_width"] = float("inf")
        rejected(json.dumps(data).encode())
        block["locator"]["page_width"] = 2
        rejected(json.dumps(data).encode())
