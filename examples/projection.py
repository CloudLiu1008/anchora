"""A sample host's preview and selection policy. Run with all three extras."""

import sys
from io import BytesIO
from pathlib import Path

import anchora as a
from openpyxl import Workbook


def project(s):
    if s.status != "complete":
        raise ValueError("preview needs coverage display")
    rows = {}
    for b in s.blocks:
        loc = b.locator
        if isinstance(loc, a.DocxParagraph):
            rows[f"段落 {loc.body_index}"] = {1: b.text}
        elif isinstance(loc, a.PdfLine):
            rows[f"第 {loc.page} 页 · 行 {loc.line}"] = {1: b.text}
        elif isinstance(loc, a.XlsxCell):
            r, c = loc.coordinates()
            rows.setdefault(f"{loc.sheet} · 行 {r}", {})[c] = b.text
        else:
            raise TypeError("unsupported preview")
    return [
        (k, " ｜ ".join(line.get(i, "") for i in range(1, max(line) + 1)))
        for k, line in rows.items()
    ]


def parse(raw, fmt):
    v = a.register(scope_id="example", version_id=fmt, document_id=fmt, format=fmt, raw=raw)
    s = a.parse(scope_id="example", version=v, raw=raw, parse_id=f"parse.{fmt}")
    return {"scope_id": "example", "version": v, "raw": raw, "snapshot": s}


def can_select(rows):
    return len(rows) <= 200


def check(root):
    w = parse((root / "single.docx").read_bytes(), "docx")
    assert project(w["snapshot"]) == [("段落 1", "内存 32 GB")]
    p = parse((root / "single.pdf").read_bytes(), "pdf")
    assert project(p["snapshot"]) == [("第 1 页 · 行 1", "Battery 50 Wh")]
    try:
        project(parse((root / "mixed.pdf").read_bytes(), "pdf")["snapshot"])
    except ValueError:
        pass
    else:
        raise AssertionError("preview silently lost coverage")
    args = parse((root / "x2.xlsx").read_bytes(), "xlsx")
    s = args["snapshot"]
    [(label, row)] = project(s)
    assert label == "配置 · 行 2" and row == "教师机 ｜ 内存 ｜ 32 GB"
    sel = a.Selection(version_id="xlsx", parse_id=s.parse_id, block_id="s1.C2", start=0, end=5)
    e = a.cite(**args, selection=sel, evidence_id="e")
    assert (
        e.quote == "32 GB"
        and e.locator.address == "C2"
        and a.verify(**args, evidence=e).status == "matched"
    )
    for fake, code in [(row, "INVALID_SPAN"), ("64 GB", "QUOTE_MISMATCH")]:
        bad = e.model_copy(update={"quote": fake, "end": len(fake)})
        assert a.verify(**args, evidence=bad).reason == code
    for count, width in [(201, 1), (501, 3)]:
        book = Workbook()
        for _ in range(count):
            book.active.append(["x"] * width)
        buf = BytesIO()
        book.save(buf)
        if width == 1:
            preview = project(parse(buf.getvalue(), "xlsx")["snapshot"])
            assert len(preview) == 201 and can_select(preview[:200]) and not can_select(preview)
        else:
            try:
                parse(buf.getvalue(), "xlsx")
            except a.AnchoraError as exc:
                assert exc.code == "LIMIT_EXCEEDED" and exc.safe_context == {"limit": "max_blocks"}
            else:
                raise AssertionError("accepted 1503 cells")
    print("Preview: labels, C2, invalid quotes, coverage and selection limits passed")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
