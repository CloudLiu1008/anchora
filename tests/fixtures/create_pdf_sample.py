"""Generate synthetic, unencrypted demonstration material. Never overwrite a baseline."""

import sys
from io import BytesIO
from pathlib import Path

import anchora as a
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import RectangleObject
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas


def source():
    buffer = BytesIO()
    c = Canvas(buffer, pagesize=(360, 240), invariant=True)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    for _ in range(4):
        c.setFont("Helvetica", 12)
        c.drawString(60, 160, "Battery 50 Wh")
        c.drawString(60, 125, "Battery 50 Wh")
        c.setFont("STSong-Light", 14)
        c.drawString(60, 85, "设备质检报告")
        c.showPage()
    square = ImageReader(Image.new("RGB", (10, 10), "#3a648a"))
    for mixed in (False, True):
        if mixed:
            c.drawString(60, 160, "Visible text")
        c.drawImage(square, 60, 60, width=80, height=50)
        c.showPage()
    c.save()
    writer = PdfWriter()
    for i, page in enumerate(PdfReader(buffer).pages):
        if i < 4:
            page.cropbox = RectangleObject((30, 20, 310, 210))
            page.rotate(90 * i)
        writer.add_page(page)
    data = BytesIO()
    writer.write(data)
    return data.getvalue()


def create(path: Path):
    path.mkdir(parents=True, exist_ok=False)
    raw = source()
    (path / "sample.pdf").write_bytes(raw)
    version = a.register(
        scope_id="demo", document_id="report", version_id="v1", format="pdf", raw=raw
    )
    snapshot = a.parse(scope_id="demo", version=version, parse_id="p1", raw=raw)
    selection = a.Selection(version_id="v1", parse_id="p1", block_id="p2.l2", start=8, end=13)
    evidence = a.cite(
        scope_id="demo",
        version=version,
        raw=raw,
        snapshot=snapshot,
        selection=selection,
        evidence_id="e1",
    )
    assert evidence.quote == "50 Wh" and evidence.locator.page == 2
    for name, item in (("version", version), ("snapshot", snapshot), ("evidence", evidence)):
        (path / f"{name}.json").write_bytes(a.dump_record(item))


if __name__ == "__main__":
    create(Path(sys.argv[1]))
