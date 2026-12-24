"""A01–A04, A09–A13 and A23. All mutations start with synthetic OPC packages."""

import logging
import traceback
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import anchora as a
import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

ROOT = Path(__file__).parent / "fixtures/a1"
W = (ROOT / "single.docx").read_bytes()
X = (ROOT / "x2.xlsx").read_bytes()
MAIN = "word/document.xml"


def parse(raw, fmt="docx", **limits):
    v = a.register(
        scope_id="s",
        document_id="d",
        version_id="v",
        raw=raw,
        format=fmt,
        limits=a.Limits(**limits),
    )
    return a.parse(scope_id="s", version=v, parse_id="p", raw=raw)


def parts(raw, change):
    out = BytesIO()
    with ZipFile(BytesIO(raw)) as z:
        data = {name: z.read(name) for name in z.namelist()}
    change(data)
    with ZipFile(out, "w", compression=ZIP_DEFLATED) as z:
        for name, blob in data.items():
            z.writestr(name, blob)
    return out.getvalue()


def edit(raw, key, transform):
    return parts(raw, lambda d: d.update({key: transform(d[key])}))


def word(doc):
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize(("fmt", "raw"), [("xlsx", X), ("docx", W)])
def test_a01(fmt, raw):
    for bad, code in [
        (W if fmt == "xlsx" else X, "FORMAT_MISMATCH"),
        (raw[:60], "CORRUPT_INPUT"),
        (b"%PDF-1.6", "FORMAT_MISMATCH"),
        (b"", "EMPTY_INPUT"),
        (
            bytes.fromhex("d0cf11e0a1b11ae1")
            + "EncryptionInfo\0EncryptedPackage".encode("utf-16le"),
            "ENCRYPTED",
        ),
    ]:
        with pytest.raises(a.AnchoraError, match=code):
            parse(bad, fmt)
    flags = bytearray(raw)
    flags[flags.index(b"PK\x01\x02") + 8] |= 1
    with pytest.raises(a.AnchoraError, match="ENCRYPTED"):
        parse(bytes(flags), fmt)
    with pytest.raises(a.AnchoraError, match="CORRUPT_INPUT"):
        parse(edit(raw, "_rels/.rels", lambda d: d.replace(b'/officeDocument"', b'/other"')), fmt)


@pytest.mark.parametrize(("fmt", "raw"), [("xlsx", X), ("docx", W)])
@pytest.mark.parametrize(
    "member",
    [
        "../escape",
        "/root",
        r"x\bad",
        "%2e%2e/path",
        "_RELS/.RELS",
        "word/vbaProject.bin",
        "xl/embeddings/demo.bin",
        "word/activeX/a",
        "test.xml",
    ],
)
def test_a03_parts(fmt, raw, member):
    data = b'<!DOCTYPE x [<!ENTITY sample "x">]><x>&sample;</x>' if member == "test.xml" else b""
    with pytest.raises(a.AnchoraError, match="UNSAFE_CONTENT"):
        # Windows zipfile rewrites backslashes at write time. Mutate both headers.
        blob = parts(raw, lambda d: d.update({member.replace("\\", "/"): data}))
        if "\\" in member:
            blob = blob.replace(b"x/bad", member.encode())
        parse(blob, fmt)


@pytest.mark.parametrize(("fmt", "raw"), [("xlsx", X), ("docx", W)])
@pytest.mark.parametrize(
    "relation",
    [
        b'TargetMode="External" Target="other"',
        b'Target="//invalid/x"',
        b'Target="../x"',
        b'Target="https://example.invalid/"',
    ],
)
def test_a03_relationships(fmt, raw, relation):
    with pytest.raises(a.AnchoraError, match="UNSAFE_CONTENT"):
        parse(
            edit(
                raw,
                "_rels/.rels",
                lambda d: d.replace(
                    b"</Relationships>",
                    b'<Relationship Id="extra" Type="link" ' + relation + b"/></Relationships>",
                ),
            ),
            fmt,
        )


@pytest.mark.parametrize(
    "tag",
    [
        "ins",
        "del",
        "delText",
        "moveFrom",
        "moveTo",
        "rPrChange",
        "pPrChange",
        "tblPrChange",
        "cellIns",
        "cellMerge",
        "sectPrChange",
        "trPrChange",
    ],
)
def test_revision(tag):
    node = f'<alt:{tag} xmlns:alt="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>'.encode()
    with pytest.raises(a.AnchoraError, match="UNRESOLVED_REVISION"):
        parse(edit(W, MAIN, lambda d: d.replace(b"</w:p>", node + b"</w:p>")))


def test_a04_cached():
    raw = edit(
        (ROOT / "formula.xlsx").read_bytes(),
        "xl/worksheets/sheet1.xml",
        lambda d: d.replace(b"<v></v>", b"<v>2</v>"),
    )
    with ZipFile(BytesIO(raw)) as z:
        assert b"</f><v>2</v>" in z.read("xl/worksheets/sheet1.xml")
    with pytest.raises(a.AnchoraError, match="FORMULA"):
        parse(raw, "xlsx")


def test_a09_styles_and_parts():
    doc = Document()
    doc.settings.element.append(OxmlElement("w:trackRevisions"))
    doc.add_heading("H1", 1)
    doc.add_heading("H2", 2)
    doc.add_paragraph("A").add_run("\tB\nC")
    for style in ("paragraph", "character"):
        t = WD_STYLE_TYPE.PARAGRAPH if style == "paragraph" else WD_STYLE_TYPE.CHARACTER
        base = doc.styles.add_style(style, t)
        base.font.hidden = True
        child = doc.styles.add_style(style + "child", t)
        child.base_style = base
        if style == "paragraph":
            doc.add_paragraph("999", child)
        else:
            p = doc.add_paragraph("1")
            p.add_run("999", child)
            p.add_run("2")
    doc.add_heading("Next", 1)
    doc.add_paragraph("OK").add_run().font.hidden = False
    doc.sections[0].header.paragraphs[0].text = "Not in body"
    doc.sections[0].footer.paragraphs[0].text = "Footer"
    s = parse(word(doc))
    assert [b.text for b in s.blocks] == ["H1", "H2", "A\tB\nC", "Next", "OK"]
    assert s.blocks[2].locator.heading_path == ("H1", "H2") and s.blocks[
        -1
    ].locator.heading_path == ("Next",)
    assert [g.reason for g in s.coverage.gaps] == ["unsupported_formatting"] * 2 + [
        "unsupported_part"
    ] * 2
    assert {u.label for u in s.coverage.units if u.kind == "part"} == {
        "word/header1.xml",
        "word/footer1.xml",
    }


@pytest.mark.parametrize("kind", ["vertical", "nested", "row"])
def test_table_visibility(kind):
    doc = Document()
    table = doc.add_table(2, 2)
    table.cell(0, 0).text = "secret"
    if kind == "vertical":
        table.cell(0, 0).merge(table.cell(1, 0))
    elif kind == "nested":
        table.cell(1, 0).add_table(1, 1)
    else:
        table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:hidden"))
    doc.add_paragraph("after")
    s = parse(word(doc))
    assert [b.text for b in s.blocks] == ["after"] and s.blocks[0].locator.body_index == 2
    assert s.coverage.gaps[0].reason == (
        "unsupported_formatting" if kind == "row" else "complex_table"
    )


@pytest.mark.parametrize("kind", [WD_BREAK.PAGE, WD_BREAK.COLUMN])
def test_explicit_break_never_splices_numbers(kind):
    doc = Document()
    p = doc.add_paragraph("1")
    p.add_run().add_break(kind)
    p.add_run("32 GB")
    doc.add_paragraph("visible")
    s = parse(word(doc))
    assert s.status == "partial" and [b.text for b in s.blocks] == ["visible"]
    assert s.coverage.gaps == (a.Gap(unit_id="w1", reason="unsupported_formatting"),)


def test_fields_images_and_unknown():
    doc = Document()
    for op in ("begin", "separate", "end"):
        field = OxmlElement("w:fldChar")
        field.set(qn("w:fldCharType"), op)
        doc.add_paragraph().add_run()._r.append(field)
        doc.add_paragraph("result" if op != "end" else "visible")
    doc.add_paragraph("X").add_run()._r.append(OxmlElement("w:drawing"))
    doc.add_paragraph()._p.append(OxmlElement("w:sdt"))
    s = parse(word(doc))
    assert [b.text for b in s.blocks] == ["visible"]
    assert [g.reason for g in s.coverage.gaps] == ["unsupported_part"] * 5 + [
        "image_region",
        "unsupported_part",
    ]
    doc = Document()
    s = parse(word(doc))
    assert s.status == "unreadable" and s.coverage.gaps[0].reason == "unknown_extent"
    doc.add_paragraph()
    assert parse(word(doc)).coverage.units[0].state == "empty"
    assert parse(word(doc)).status == "unreadable"


def test_textbox_and_footnote_parts():
    doc = Document()
    doc.add_paragraph("body")
    drawing = OxmlElement("w:pict")
    drawing.append(OxmlElement("w:txbxContent"))
    doc.add_paragraph("1").add_run()._r.append(drawing)
    extra = parts(
        word(doc),
        lambda d: d.update(
            {
                "word/footnotes.xml": b'<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p/></w:footnotes>'
            }
        ),
    )
    s = parse(extra)
    assert [b.text for b in s.blocks] == ["body"]
    assert [g.reason for g in s.coverage.gaps] == ["unsupported_part"] * 2
    assert s.coverage.units[-1].label == "word/footnotes.xml"


def test_a13_unit_rollback(monkeypatch):
    import anchora.parsing.docx as adapter

    original = adapter.Reader.body_unit

    def fail(self, node, index):
        original(self, node, index)
        if index == 3:
            raise ValueError("private")

    monkeypatch.setattr(adapter.Reader, "body_unit", fail)
    s = parse((ROOT / "body.docx").read_bytes())
    assert [b.text for b in s.blocks] == ["配置", "末段"]
    assert s.coverage.gaps == (a.Gap(unit_id="w3", reason="unit_error"),)


def test_a23(caplog, monkeypatch):
    import anchora.parsing.docx as adapter

    caplog.set_level(logging.DEBUG)
    token = "private-marker-722"
    label = token + ".docx"
    doc = Document()
    doc.add_paragraph(token)
    raw = parts(word(doc), lambda d: d.update({label: b"test"}))
    assert parse(raw).blocks[0].text == token
    sheet = edit(X, "xl/workbook.xml", lambda d: d.replace("配置".encode(), token.encode()))
    assert parse(sheet, "xlsx").blocks[0].locator.sheet == token

    def fail(*args):
        raise RuntimeError(label)

    monkeypatch.setattr(adapter, "parse_xml", fail)
    for action, code in [
        (lambda: parse(raw), "PARSER_FAILURE"),
        (lambda: parse(sheet, "xlsx", max_blocks=1), "LIMIT_EXCEEDED"),
        (
            lambda: a.record_manual(
                scope_id="s",
                evidence_id="m",
                source_label=label,
                location_text=token,
                quote=token,
                actor_id="",
                recorded_at=token,
            ),
            "INVALID_INPUT",
        ),
    ]:
        with pytest.raises(a.AnchoraError, match=code) as caught:
            action()
        exc = caught.value
        assert exc.__context__ is exc.__cause__ is None
        assert token not in caplog.text + repr(vars(exc)) + "".join(traceback.format_exception(exc))
