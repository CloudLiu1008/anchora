"""Regression for clipped and transparent text that is present only in the PDF stream."""

from io import BytesIO

import anchora as a
import pytest
from reportlab.pdfgen.canvas import Canvas


def draw(draw_objects):
    buf = BytesIO()
    c = Canvas(buf, pagesize=(360, 240), invariant=True)
    draw_objects(c)
    c.drawString(70, 100, "Visible 8 GB")
    c.save()
    return buf.getvalue()


def counterexample(c):
    c.saveState()
    p = c.beginPath()
    p.rect(200, 0, 150, 240)
    c.clipPath(p, stroke=0, fill=0)
    c.drawString(70, 160, "Clipped 128 GB")
    c.restoreState()
    c.saveState()
    c.setFillAlpha(0)
    c.drawString(70, 130, "Transparent 64 GB")
    c.restoreState()


def check(raw, expected):
    v = a.register(scope_id="demo", document_id="d", version_id="v", format="pdf", raw=raw)
    snap = a.parse(scope_id="demo", version=v, parse_id="p", raw=raw)
    assert [b.text for b in snap.blocks] == [*expected, "Visible 8 GB"]
    assert snap.status == "partial"
    assert snap.coverage.units[0].state == "partial" and snap.coverage.gaps
    block = snap.blocks[-1]
    args = {"scope_id": "demo", "raw": raw, "version": v, "snapshot": snap}
    ref = a.cite(
        **args,
        evidence_id="e",
        selection=a.Selection(
            version_id="v", parse_id="p", block_id=block.block_id, start=8, end=12
        ),
    )
    assert ref.quote == "8 GB"
    assert a.verify(**args, evidence=ref).status == "matched"
    assert not any(t in a.dump_record(snap) for t in (b"128 GB", b"64 GB"))


def test_review_counterexample():
    check(draw(counterexample), [])


@pytest.mark.parametrize("mode", [0, 1])
def test_nested_clip_and_partial_number(mode):
    def draw_objects(c):
        c.saveState()
        path = c.beginPath()
        path.rect(76, 0, 200, 240)
        c.clipPath(path, stroke=0, fill=0, fillMode=mode)
        c.drawString(70, 160, "128 GB")
        c.drawString(90, 140, "Inside")
        c.saveState()
        c.setFillAlpha(0)
        c.drawString(90, 120, "Transparent 64 GB")
        c.restoreState()
        c.drawString(70, 130, "128 GB")
        c.restoreState()

    check(draw(draw_objects), ["Inside"])


def test_unknown_clip_and_alpha_reset():
    def draw_objects(c):
        c.saveState()
        p = c.beginPath()
        p.circle(270, 180, 20)
        c.clipPath(p, stroke=0, fill=0)
        c.drawString(70, 160, "128 GB")
        c.restoreState()
        c.setFillAlpha(0.3)
        c.drawString(70, 130, "64 GB")
        c.setFillAlpha(1)
        c.drawString(70, 60, "Opaque")

    check(draw(draw_objects), ["Opaque"])


def test_stroke_alpha_only_applies_to_stroked_text():
    def draw_objects(c):
        c.saveState()
        c.setStrokeAlpha(0)
        t = c.beginText(70, 160)
        t.setTextRenderMode(1)
        t.textOut("128 GB")
        c.drawText(t)
        c.restoreState()
        c.setStrokeAlpha(0)
        c.drawString(70, 50, "Ordinary fill")

    check(draw(draw_objects), ["Ordinary fill"])


def test_form_bbox_and_inherited_alpha():
    def draw_objects(c):
        c.beginForm("Note", 0, 0, 170, 200)
        c.drawString(70, 160, "In form")
        c.drawString(200, 160, "128 GB")
        c.endForm()
        c.doForm("Note")
        c.saveState()
        c.setFillAlpha(0)
        c.doForm("Note")
        c.restoreState()

    check(draw(draw_objects), ["In form"])
