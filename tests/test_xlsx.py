"""K1a/K1b, X01. The source files are synthetic in-memory workbooks."""

import subprocess
import sys
from datetime import date
from io import BytesIO
from zipfile import ZipFile

import anchora as a
import pytest
from openpyxl import Workbook


def excel(rows=(), edit=None):
    book = Workbook()
    ws = book.active
    ws.title = "配置"
    for row in rows:
        ws.append(row)
    if edit:
        edit(ws)
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def version(raw, limits=None, name="v1", parent=None):
    return a.register(
        scope_id="demo",
        document_id="attachment",
        version_id=name,
        format="xlsx",
        raw=raw,
        limits=limits or a.Limits(),
        parent=parent,
    )


def read(raw, limits=None, registered=None):
    return a.parse(
        scope_id="demo", version=registered or version(raw), raw=raw, parse_id="p", limits=limits
    )


def test_k1a_after_read():
    raw = excel([["t"]] * 11)
    v = a.load_record(a.dump_record(version(raw, a.Limits(max_rows=10))))
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as exc:
        read(raw, registered=v)
    assert exc.value.safe_context == {"limit": "max_rows"}
    with pytest.raises(a.AnchoraError, match="LIMIT_RELAXED"):
        read(raw, a.Limits(max_rows=11), v)
    with pytest.raises(a.AnchoraError, match="DIGEST_MISMATCH"):
        read(raw + b"x", registered=v)
    smaller = excel([["t"]] * 8)
    v = version(smaller, a.Limits(max_rows=10))
    assert read(smaller, a.Limits(max_rows=8), v).limits.max_rows == 8
    assert read(smaller, v.limits, v).limits == v.limits
    with pytest.raises(a.AnchoraError):
        a.Limits(max_rows=1501)
    with pytest.raises(a.AnchoraError):
        a.Limits(max_pages=True)


def test_pdf_policy_checked_before_adapter():
    raw = b"%PDF-1.7"
    v = a.register(
        scope_id="demo",
        document_id="d",
        version_id="v",
        format="pdf",
        raw=raw,
        limits=a.Limits(max_pages=10),
    )
    v = a.load_record(a.dump_record(v))
    assert v.limits.max_pages == 10
    with pytest.raises(a.AnchoraError, match="LIMIT_RELAXED"):
        read(raw, a.Limits(), v)
    with pytest.raises(a.AnchoraError, match="CORRUPT_INPUT"):
        read(raw, registered=v)


def test_k1a_real_process_limit(tmp_path):
    raw = excel([["sample"]] * 11)
    (tmp_path / "input.xlsx").write_bytes(raw)
    (tmp_path / "version.json").write_bytes(a.dump_record(version(raw, a.Limits(max_rows=10))))
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            """
from pathlib import Path
import anchora as a
v=a.load_record(Path("version.json").read_bytes())
raw=Path("input.xlsx").read_bytes()
for limits,code in [(None,"LIMIT_EXCEEDED"),(a.Limits(),"LIMIT_RELAXED")]:
    try:
        a.parse(scope_id="demo",version=v,raw=raw,parse_id="next",limits=limits)
    except a.AnchoraError as error:
        assert error.code==code
    else:
        raise AssertionError(code)
""",
        ],
        cwd=tmp_path,
        check=True,
    )


def rewrite_xml(raw, member, fn):
    output = BytesIO()
    with ZipFile(BytesIO(raw)) as src, ZipFile(output, "w") as dest:
        for path in src.namelist():
            data = src.read(path)
            dest.writestr(path, fn(data) if path == member else data)
    return output.getvalue()


def test_lexical_values():
    raw = excel([[1, 2]])
    raw = rewrite_xml(
        raw,
        "xl/worksheets/sheet1.xml",
        lambda data: data.replace(b"<v>1</v>", b"<v>1.00</v>").replace(b"<v>2</v>", b"<v>2e-4</v>"),
    )
    snap = read(raw)
    assert snap.blocks[0].text == "1.00" and snap.blocks[0].locator.value_kind == "number"
    assert snap.status == "partial" and snap.coverage.gaps[0].region == "B1"


@pytest.mark.parametrize(
    ("part", "transform", "code"),
    [
        (
            "[Content_Types].xml",
            lambda d: d.replace(b"spreadsheetml.sheet.main", b"spreadsheetml.template.main"),
            "FORMAT_MISMATCH",
        ),
        (
            "[Content_Types].xml",
            lambda d: d.replace(b"spreadsheetml.sheet.main", b"ms-excel.sheet.macroEnabled.main"),
            "UNSAFE_CONTENT",
        ),
        ("xl/worksheets/sheet1.xml", lambda d: b"<!DOCTYPE worksheet>" + d, "UNSAFE_CONTENT"),
        (
            "xl/worksheets/sheet1.xml",
            lambda d: d.replace(b'<c r="A1"', b'<c r="C1"'),
            "LIMIT_EXCEEDED",
        ),
    ],
)
def test_preflight(part, transform, code):
    raw = rewrite_xml(excel([[1]]), part, transform)
    with pytest.raises(a.AnchoraError, match=code):
        read(raw, a.Limits(max_columns=1))


def test_safe_parser_error(monkeypatch):
    import anchora.parsing.xlsx as adapter

    def broken(*args, **kwargs):
        raise RuntimeError("sensitive-marker")

    monkeypatch.setattr(adapter, "load_workbook", broken)
    with pytest.raises(a.AnchoraError, match="PARSER_FAILURE") as err:
        read(excel([[1]]))
    assert err.value.__context__ is None
    assert "sensitive-marker" not in repr(vars(err.value))


def test_k1b():
    raw = excel([["one", None, "two"], ["four"]])
    with ZipFile(BytesIO(raw)) as z:
        parts = z.infolist()
        expanded = sum(len(z.read(p)) for p in parts)
    for field, maximum in [
        ("max_nodes", 5),
        ("max_parts", len(parts)),
        ("max_expanded_bytes", expanded),
        ("max_chars", 4),
        ("max_rows", 2),
        ("max_columns", 3),
        ("max_blocks", 3),
        ("max_bytes", len(raw)),
    ]:
        assert read(raw, a.Limits(**{field: maximum})).status == "complete"
        with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as err:
            read(raw, a.Limits(**{field: maximum - 1}))
        assert err.value.safe_context == {"limit": field}


def test_sparse_empty_nodes():
    def edit(ws):
        ws["C2"].number_format = "0.00"
        ws.parent.create_sheet("B")["A1"] = "x"

    raw = excel(edit=edit)
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED"):
        read(raw, a.Limits(max_nodes=3))
    snapshot = read(raw, a.Limits(max_nodes=4))
    assert [u.state for u in snapshot.coverage.units] == ["empty", "read"]


def test_x01_versioned(saved):
    raw = excel([[None], ["教师机", None, "32 GB"]])
    v = version(raw, name="v2", parent=saved["version"])
    args = {"scope_id": "demo", "version": v, "raw": raw, "snapshot": read(raw, registered=v)}
    snapshot = args["snapshot"]
    assert [b.locator.address for b in snapshot.blocks] == ["A2", "C2"]
    assert snapshot.blocks[-1].text == "32 GB"
    assert a.verify(**args, evidence=saved["evidence"]).reason == "VERSION_MISMATCH"
    selected = a.Selection(
        version_id="v2", parse_id="p", block_id=snapshot.blocks[-1].block_id, start=0, end=5
    )
    evidence = a.cite(**args, selection=selected, evidence_id="e2")
    assert evidence.quote == "32 GB"
    assert a.verify(**args, evidence=a.load_record(a.dump_record(evidence))).status == "matched"
    assert a.verify(**saved).status == "matched"
    other = a.parse(scope_id="demo", version=v, raw=raw, parse_id="new")
    assert other.blocks == snapshot.blocks and other.coverage == snapshot.coverage
    assert a.verify(**{**args, "snapshot": other}, evidence=evidence).reason == "PARSE_MISMATCH"


def test_numbers_and_display():
    def edit(ws):
        ws["D1"].number_format = "0%"
        ws["E1"].number_format = "0.00E+00"
        ws["F1"].number_format = "0.00"

    raw = excel([["00123", "1.00", date(2026, 1, 2), 0.35, 0.02, 1, 0.08, 0.8]], edit)
    snap = read(raw)
    assert snap.status == "partial"
    assert [(b.locator.value_kind, b.text) for b in snap.blocks] == [
        ("text", "00123"),
        ("text", "1.00"),
        ("number", "0.08"),
        ("number", "0.8"),
    ]
    assert [g.region for g in snap.coverage.gaps] == ["C1", "D1", "E1", "F1"]
    assert all(g.reason == "unsupported_formatting" for g in snap.coverage.gaps)


@pytest.mark.parametrize(
    "edit",
    [
        lambda ws: ws.merge_cells("A1:B1"),
        lambda ws: setattr(ws.row_dimensions[1], "hidden", True),
        lambda ws: setattr(ws.column_dimensions["A"], "hidden", True),
    ],
)
def test_complex_sheet(edit):
    result = read(excel([["something"]], edit))
    assert result.status == "unreadable" and not result.blocks
    assert result.coverage.gaps[0].reason == "complex_table"


@pytest.mark.parametrize("axis", ["row", "column"])
def test_inherited_formats(axis):
    def hide(ws):
        target = ws.row_dimensions[1] if axis == "row" else ws.column_dimensions["A"]
        target.number_format = ";;;"

    result = read(excel([[132]], hide))
    assert result.status == "unreadable" and not result.blocks
    assert result.coverage.gaps[0].reason == "unsupported_formatting"


def test_hidden_formula_external():
    with pytest.raises(a.AnchoraError, match="HIDDEN_SHEET"):
        read(excel(edit=lambda ws: setattr(ws.parent.create_sheet(), "sheet_state", "veryHidden")))
    with pytest.raises(a.AnchoraError, match="FORMULA"):
        read(excel([["ok"], ["=2+2"]]))
    with pytest.raises(a.AnchoraError, match="UNSAFE_CONTENT"):
        read(excel(edit=lambda ws: setattr(ws["A1"], "hyperlink", "https://example.invalid/")))
    with pytest.raises(a.AnchoraError, match="CORRUPT_INPUT"):
        read(b"PK\x03\x04broken")


def test_other_sheets_same_address():
    raw = excel([["first"]], edit=lambda ws: ws.parent.create_sheet("two").append(["second"]))
    snap = read(raw)
    assert [(b.locator.sheet, b.locator.address, b.text) for b in snap.blocks] == [
        ("配置", "A1", "first"),
        ("two", "A1", "second"),
    ]


def test_a25():
    assert len(read(excel([["a", "b", "c"]] * 500)).blocks) == 1500
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as err:
        read(excel([["a", "b", "c"]] * 501))
    assert err.value.safe_context == {"limit": "max_blocks"}
