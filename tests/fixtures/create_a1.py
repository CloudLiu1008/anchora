"""Synthetic sources and ground truth from authoring instructions. No package under test."""

import hashlib
import json
import re
import sys
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from docx import Document
from docx.oxml import OxmlElement
from openpyxl import Workbook
from openpyxl.formatting.rule import Rule
from openpyxl.styles.differential import DifferentialStyle
from openpyxl.styles.numbers import NumberFormat
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas


def office(doc):
    buf, out = BytesIO(), BytesIO()
    doc.save(buf)
    with ZipFile(buf) as source, ZipFile(out, "w") as target:
        for name in sorted(source.namelist()):
            data = source.read(name)
            if name == "docProps/core.xml":
                data = re.sub(rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", b"2026-01-01T00:00:00Z", data)
            info = ZipInfo(name)
            # Keep the original fixture's ZIP creator byte on Unix as well as Windows.
            info.create_system = 0
            target.writestr(info, data, compress_type=ZIP_DEFLATED)
    return out.getvalue()


def create(root):
    root.mkdir(parents=True, exist_ok=False)
    cases = {}

    def add(name, data, states=(), blocks=(), gaps=(), error=None):
        (root / name).write_bytes(data)
        cases[name] = {
            "sha256": hashlib.sha256(data).hexdigest(),
            "states": states,
            "blocks": blocks,
            "gaps": gaps,
            "error": error,
        }

    doc = Document()
    doc.add_heading("配置", 1)
    doc.add_paragraph()
    table = doc.add_table(2, 2)
    table.cell(0, 0).text = "项目"
    table.cell(0, 1).text = "参数"
    table.cell(1, 0).text = "内存"
    table.cell(1, 1).text = "16 GB"
    table.cell(1, 1).add_paragraph()
    table.cell(1, 1).add_paragraph("32 GB")
    doc.add_paragraph("末段")
    body = [
        [1, "配置"],
        [3, 1, 1, 1, "项目"],
        [3, 1, 2, 1, "参数"],
        [3, 2, 1, 1, "内存"],
        [3, 2, 2, 1, "16 GB"],
        [3, 2, 2, 3, "32 GB"],
        [4, "末段"],
    ]
    add("body.docx", office(doc), ["read", "empty", "read", "read"], body)
    table.cell(0, 0).merge(table.cell(0, 1))
    footer = doc.sections[0].footer.paragraphs[0]
    footer.text = "页脚"
    doc.add_paragraph().add_run("隐藏").font.hidden = True
    add(
        "gaps.docx",
        office(doc),
        ["read", "empty", "unread", "read", "unread", "unread"],
        [body[0], body[-1]],
        [[3, "complex_table"], [5, "unsupported_formatting"], [6, "unsupported_part"]],
    )
    footer._p.append(OxmlElement("w:ins"))
    add("revision.docx", office(doc), error="UNRESOLVED_REVISION")
    doc = Document()
    doc.add_paragraph("内存 32 GB")
    add("single.docx", office(doc), ["read"], [[1, "内存 32 GB"]])
    book = Workbook()
    ws = book.active
    ws.title = "配置"
    ws.append([])
    ws.append(["教师机", "内存", "16 GB"])
    for i, value in enumerate(["16 GB", "32 GB"], 1):
        ws["C2"] = value
        add(f"x{i}.xlsx", office(book), ["read"], [["A2", "教师机"], ["B2", "内存"], ["C2", value]])
    ws["B2"] = None
    ws["D2"] = 0.08
    ws["E2"] = 132
    ws["E2"].number_format = ";;;"
    add(
        "sparse.xlsx",
        office(book),
        ["partial"],
        [["A2", "教师机"], ["C2", "32 GB"], ["D2", "0.08"]],
        [[1, "unsupported_formatting", "E2"]],
    )
    ws["C2"] = "=1+1"
    add("formula.xlsx", office(book), error="FORMULA")
    book = Workbook()
    ws = book.active
    ws.title = "配置"
    ws["A1"] = "label"
    ws["C2"] = 132
    ws.sheet_format.zeroHeight = True
    add("hidden.xlsx", office(book), ["unread"], [], [[1, "complex_table"]])
    ws.sheet_format.zeroHeight = False
    ws.conditional_formatting.add(
        "C2",
        Rule(
            type="cellIs",
            operator="greaterThan",
            formula=["0"],
            dxf=DifferentialStyle(numFmt=NumberFormat(numFmtId=166, formatCode=";;;")),
        ),
    )
    add(
        "condition.xlsx",
        office(book),
        ["partial"],
        [["A1", "label"]],
        [[1, "unsupported_formatting", "C2"]],
    )
    for mixed in (False, True):
        out = BytesIO()
        c = Canvas(out, pagesize=(360, 240), invariant=True)
        c.drawString(60, 160, "Battery 50 Wh")
        c.showPage()
        rows = [[1, 1, "Battery 50 Wh"]]
        if mixed:
            image = ImageReader(Image.new("RGB", (8, 8), "navy"))
            for page in (2, 3):
                if page == 3:
                    c.drawString(60, 160, "Visible")
                    rows.append([3, 1, "Visible"])
                c.drawImage(image, 60, 60, 80, 50)
                c.showPage()
        c.save()
        if mixed:
            add(
                "mixed.pdf",
                out.getvalue(),
                ["read", "unread", "partial"],
                rows,
                [[2, "image_region"], [2, "no_text"], [3, "image_region"]],
            )
        else:
            add("single.pdf", out.getvalue(), ["read"], rows)
            add("broken.pdf", b"%PDF-1.7\n", error="CORRUPT_INPUT")
    (root / "expected.json").write_text(
        json.dumps(cases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


if __name__ == "__main__":
    create(Path(sys.argv[1]))
