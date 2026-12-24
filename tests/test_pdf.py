"""A1.2 PDF integration. Expected coordinates come from the drawing instructions."""

import logging
import subprocess
import sys
import traceback
from io import BytesIO
from pathlib import Path

import anchora as a
import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, NumberObject, RectangleObject
from reportlab.pdfgen.canvas import Canvas

SAMPLE = Path(__file__).parent / "fixtures/pdf-v1"
RAW = (SAMPLE / "sample.pdf").read_bytes()


def make_pdf(count=1, draw=None):
    result = BytesIO()
    canvas = Canvas(result, pagesize=(360, 240), invariant=True)
    for n in range(count):
        if draw:
            draw(canvas, n)
        else:
            canvas.drawString(60, 160, "Battery 50 Wh")
        canvas.showPage()
    canvas.save()
    return result.getvalue()


def rewrite(raw, edit):
    writer = PdfWriter()
    for page in PdfReader(BytesIO(raw)).pages:
        writer.add_page(page)
    edit(writer)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def register(raw, **options):
    return a.register(
        scope_id="demo", document_id="report", version_id="v1", format="pdf", raw=raw, **options
    )


def parse(raw, limits=None):
    return a.parse(scope_id="demo", version=register(raw), raw=raw, parse_id="p1", limits=limits)


def reload(record):
    return a.load_record(a.dump_record(record))


@pytest.mark.parametrize(
    ("page", "size", "first_box", "chinese_box"),
    [
        (1, (280, 190), (30, 40, 106, 52), (30, 115, 114, 129)),
        (2, (190, 280), (138, 30, 150, 106), (61, 30, 75, 114)),
        (3, (280, 190), (174, 138, 250, 150), (166, 61, 250, 75)),
        (4, (190, 280), (40, 174, 52, 250), (115, 166, 129, 250)),
    ],
)
def test_crop_and_rotation(page, size, first_box, chinese_box):
    result = parse(RAW)
    rows = [b for b in result.blocks if b.locator.page == page]
    assert [b.text for b in rows] == ["Battery 50 Wh", "Battery 50 Wh", "设备质检报告"]
    assert [b.locator.line for b in rows] == [1, 2, 3]
    assert all((b.locator.page_width, b.locator.page_height) == size for b in rows)
    assert rows[0].locator.bbox == pytest.approx(first_box, abs=1)
    assert rows[2].locator.bbox == pytest.approx(chinese_box, abs=1)
    assert rows[1].locator.bbox != rows[0].locator.bbox


def test_media_intersection_and_user_unit():
    def edit(writer):
        page = writer.pages[0]
        page.mediabox = RectangleObject((20, 10, 310, 220))
        page.cropbox = RectangleObject((-15, 30, 350, 210))
        page[NameObject("/UserUnit")] = NumberObject(2)

    result = parse(rewrite(make_pdf(), edit))
    box = result.blocks[0].locator
    assert (box.page_width, box.page_height) == (580, 360)
    assert box.bbox == pytest.approx((80, 81, 232, 105), abs=1)


def test_partial_crop_never_returns_a_shorter_number():
    def draw(c, _):
        c.drawString(10, 180, "132 GB")
        c.drawString(60, 130, "ok")
        c.drawString(60, 10, "not in crop")

    raw = rewrite(
        make_pdf(draw=draw),
        lambda w: setattr(w.pages[0], "cropbox", RectangleObject((17, 30, 300, 210))),
    )
    result = parse(raw)
    assert [b.text for b in result.blocks] == ["ok"]
    assert result.status == "partial"
    assert result.coverage.gaps[0].reason == "ambiguous_layout"


def test_image_only_mixed_and_physical_pages():
    result = reload(parse(RAW))
    assert result.status == "partial"
    assert [(u.index, u.state) for u in result.coverage.units] == [
        (1, "read"),
        (2, "read"),
        (3, "read"),
        (4, "read"),
        (5, "unread"),
        (6, "partial"),
    ]
    assert [(g.unit_id, g.reason) for g in result.coverage.gaps] == [
        ("p5", "image_region"),
        ("p5", "no_text"),
        ("p6", "image_region"),
    ]
    assert result.coverage.gaps[0].region == "pt [60.000, 130.000, 140.000, 180.000]"
    assert result.blocks[-1].text == "Visible text"
    assert all(b.locator.page != 5 for b in result.blocks)
    with pytest.raises(a.AnchoraError, match="BLOCK_MISSING"):
        a.cite(
            scope_id="demo",
            raw=RAW,
            version=register(RAW),
            snapshot=result,
            evidence_id="e",
            selection=a.Selection(version_id="v1", parse_id="p1", block_id="p5.l1", start=0, end=1),
        )


def test_inline_image_and_empty_page():
    def draw(c, n):
        if n == 0:
            c.drawInlineImage(Image.new("RGB", (5, 5), "red"), 30, 40, 40, 50)

    result = parse(make_pdf(2, draw))
    assert result.status == "unreadable" and result.blocks == ()
    assert [u.state for u in result.coverage.units] == ["unread", "unread"]
    assert {g.reason for g in result.coverage.gaps} == {"no_text", "image_region"}


def test_hidden_skewed_and_vector_content():
    def draw(c, _):
        c.drawString(60, 150, "visible")
        c.saveState()
        t = c.beginText(60, 110)
        t.setTextRenderMode(3)
        t.textOut("hidden")
        c.drawText(t)
        c.restoreState()
        c.rect(35, 20, 50, 20)
        c.translate(50, 70)
        c.rotate(20)
        c.drawString(0, 0, "oblique")

    snap = parse(make_pdf(draw=draw))
    assert [b.text for b in snap.blocks] == ["visible"]
    assert snap.status == "partial"
    assert {g.reason for g in snap.coverage.gaps} == {"ambiguous_layout", "unsupported_part"}


def test_same_text_cannot_move_between_rows_pages_or_versions():
    version = reload(register(RAW))
    snapshot = reload(parse(RAW))
    args = {"scope_id": "demo", "raw": RAW, "version": version, "snapshot": snapshot}
    chosen = snapshot.blocks[1]
    selection = a.Selection(
        version_id="v1", parse_id="p1", block_id=chosen.block_id, start=8, end=13
    )
    evidence = reload(a.cite(**args, evidence_id="e", selection=selection))
    assert evidence.quote == "50 Wh" and evidence.locator.line == 2
    assert a.verify(**args, evidence=evidence).status == "matched"
    for index in (0, 3):
        other = snapshot.blocks[index]
        assert other.text == chosen.text
        altered = evidence.model_copy(update={"block_id": other.block_id})
        assert a.verify(**args, evidence=altered).reason == "LOCATOR_MISMATCH"
    new_raw = make_pdf(2)
    v2 = a.register(
        scope_id="demo",
        document_id="report",
        version_id="v2",
        format="pdf",
        raw=new_raw,
        parent=version,
    )
    newer = a.parse(scope_id="demo", raw=new_raw, version=v2, parse_id="p2")
    assert (
        a.verify(scope_id="demo", raw=new_raw, version=v2, snapshot=newer, evidence=evidence).reason
        == "VERSION_MISMATCH"
    )
    assert a.verify(**{**args, "raw": new_raw}, evidence=evidence).reason == "DIGEST_MISMATCH"


def test_conflicting_page_sizes_not_loadable():
    data = parse(RAW).model_dump()
    data["blocks"][1]["locator"]["page_width"] += 1
    with pytest.raises(a.AnchoraError, match="INVALID_INPUT"):
        a.ParseSnapshot(**data)


def test_real_11_pages_after_registered_limit_in_fresh_process(tmp_path):
    raw = make_pdf(11)
    assert len(parse(raw).coverage.units) == 11
    (tmp_path / "file.pdf").write_bytes(raw)
    (tmp_path / "v.json").write_bytes(a.dump_record(register(raw, limits=a.Limits(max_pages=10))))
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            """
from pathlib import Path
import anchora as a
v=a.load_record(Path("v.json").read_bytes())
assert v.limits.max_pages==10
for limit,code in [(None,"LIMIT_EXCEEDED"),(10,"LIMIT_EXCEEDED"),(8,"LIMIT_EXCEEDED"),(11,"LIMIT_RELAXED"),(60,"LIMIT_RELAXED")]:
    try:
        a.parse(scope_id="demo",raw=Path("file.pdf").read_bytes(),version=v,parse_id="p",limits=a.Limits(max_pages=limit) if limit else None)
    except a.AnchoraError as err:
        assert err.code==code
        if code=="LIMIT_EXCEEDED":
            assert err.safe_context=={"limit":"max_pages"}
    else:
        raise AssertionError(code)
""",
        ],
        cwd=tmp_path,
        check=True,
    )


@pytest.mark.parametrize(("count", "limit"), [(8, 8), (10, 10), (60, 60)])
def test_page_boundaries(count, limit):
    raw = make_pdf(count)
    assert len(parse(raw, a.Limits(max_pages=limit)).blocks) == count
    assert parse(raw).status == "complete"


@pytest.mark.parametrize(
    ("limit", "value"),
    [
        ("max_blocks", 1),
        ("max_chars", 12),
        ("max_nodes", 8),
        ("max_expanded_bytes", 20),
        ("max_pages", 1),
    ],
)
def test_whole_document_rejection(limit, value):
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as err:
        parse(make_pdf(2), a.Limits(**{limit: value}))
    assert err.value.safe_context == {"limit": limit}


def test_page_count_mismatch():
    raw = make_pdf(3)
    assert b"/Count 3" in raw
    for count in (b"2", b"4"):
        wrong = raw.replace(b"/Count 3", b"/Count " + count)
        with pytest.raises(a.AnchoraError, match="CORRUPT_INPUT"):
            parse(wrong)


@pytest.mark.parametrize("raw", [b"%PDF-1.7\nbroken\n%%EOF", RAW[:-12], b"%PDF-1.7\n"])
def test_corrupt(raw):
    with pytest.raises(a.AnchoraError, match="CORRUPT_INPUT"):
        parse(raw)


@pytest.mark.parametrize("password", ["", "demo"])
def test_encrypted_never_accepted(password):
    raw = rewrite(
        make_pdf(), lambda w: w.encrypt(password, owner_password="owner", algorithm="AES-256")
    )
    with pytest.raises(a.AnchoraError, match="ENCRYPTED"):
        parse(raw)


def test_reject_embedded_file():
    raw = rewrite(make_pdf(), lambda w: w.add_attachment("sample.txt", b"synthetic"))
    with pytest.raises(a.AnchoraError, match="UNSAFE_CONTENT"):
        parse(raw)


def test_failed_page_is_present():
    def edit(w):
        w.pages[1][NameObject("/Rotate")] = NumberObject(45)

    snap = parse(rewrite(make_pdf(3), edit))
    assert snap.status == "partial" and [u.state for u in snap.coverage.units] == [
        "read",
        "unread",
        "read",
    ]
    assert [(g.unit_id, g.reason) for g in snap.coverage.gaps] == [("p2", "unit_error")]
    assert [b.locator.page for b in snap.blocks] == [1, 3]


def test_private_diagnostics_and_fatal_errors(caplog, monkeypatch):
    from anchora.parsing import pdf

    marker = "private-marker-6498"
    log = logging.getLogger("pdfminer.pdfinterp")
    filters = list(log.filters)
    caplog.set_level(logging.DEBUG, logger="pdfminer")
    raw = make_pdf(draw=lambda c, n: c.drawString(30, 40, marker))
    assert parse(raw).blocks[0].text == marker

    def fail(*args):
        log.warning(marker)
        raise RuntimeError(marker)

    monkeypatch.setattr(pdf, "_page", fail)
    with pytest.raises(a.AnchoraError, match="PARSER_FAILURE") as caught:
        parse(raw)
    assert log.filters == filters
    assert caught.value.__context__ is None
    assert marker not in caplog.text + repr(vars(caught.value)) + "".join(
        traceback.format_exception(caught.value)
    )
