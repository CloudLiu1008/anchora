"""A02. Exact default ceilings and +1, with all independent dimensions in bounds."""

from io import BytesIO
from zipfile import ZipFile

import anchora as a
import pytest
from openpyxl.utils import get_column_letter
from test_office import MAIN, ROOT, W, X, edit, parse, parts
from test_pdf import make_pdf
from test_xlsx import excel


def boundary(key, n):
    if key == "max_pages":
        return "pdf", make_pdf(n)
    if key == "max_chars":
        return "docx", edit(W, MAIN, lambda d: d.replace("内存 32 GB".encode(), b"x" * n))
    if key == "max_rows":
        return "xlsx", excel(edit=lambda ws: ws.cell(n, 1, "end"))
    if key == "max_columns":
        return "xlsx", excel(edit=lambda ws: ws.cell(1, n, "end"))
    if key == "max_blocks":
        return "xlsx", excel([[1, 2, 3]] * 500 + ([[4]] if n > 1500 else []))
    if key == "max_bytes":
        # Pad a stored XML comment.
        def stored(pad):
            buf = BytesIO()
            with ZipFile(BytesIO(X)) as z, ZipFile(buf, "w") as out:
                for name in z.namelist():
                    data = z.read(name)
                    if name == "docProps/core.xml":
                        data += b"<!--" + b"x" * pad + b"-->"
                    out.writestr(name, data)
            return buf.getvalue()

        raw = stored(n - len(stored(0)))
        assert len(raw) == n
        return "xlsx", raw
    if key == "max_parts":
        return "docx", parts(
            W, lambda d: d.update({f"pad/{i}.bin": b"" for i in range(n - len(d))})
        )
    if key == "max_expanded_bytes":
        return "docx", parts(
            W, lambda d: d.update({"pad.bin": b"0" * (n - sum(map(len, d.values())))})
        )
    assert key == "max_nodes"

    # Actual sparse row and c nodes, including empty cells. 1463 rows x 41 + remainder.
    def data(xml):
        start = xml.index(b"<sheetData>")
        end = xml.index(b"</sheetData>")
        rows = []
        left = n
        while left:
            row = len(rows) + 1
            width = min(left - 1, 40)
            cells = "".join(f'<c r="{get_column_letter(i)}{row}"/>' for i in range(1, width + 1))
            rows.append(f'<row r="{row}">{cells}</row>')
            left -= 1 + width
        return xml[:start] + b"<sheetData>" + "".join(rows).encode() + xml[end:]

    return "xlsx", edit(X, "xl/worksheets/sheet1.xml", data)


@pytest.mark.parametrize("key", list(a.Limits.model_fields))
def test_a02(key):
    n = getattr(a.Limits(), key)
    fmt, raw = boundary(key, n)
    s = parse(raw, fmt)
    if key == "max_nodes":
        assert s.coverage.units[0].state == "empty"
    else:
        assert s.status == "complete"
    fmt, raw = boundary(key, n + 1)
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as caught:
        parse(raw, fmt)
    assert caught.value.safe_context == {"limit": key}


def test_docx_empty_nodes_and_footer():
    raw = (ROOT / "body.docx").read_bytes()
    # 3 outside paragraphs + 2 rows + 4 cells + 6 inner paragraphs.
    assert parse(raw, max_nodes=15, max_blocks=7).status == "complete"
    for key, limit in [("max_nodes", 14), ("max_blocks", 6), ("max_chars", 4)]:
        with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as caught:
            parse(raw, **{key: limit})
        assert caught.value.safe_context == {"limit": key}
    extra = parts(
        raw,
        lambda d: d.update(
            {
                "word/footer1.xml": b'<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p/></w:ftr>'
            }
        ),
    )
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED"):
        parse(extra, max_nodes=15)
    assert parse(extra, max_nodes=16).status == "partial"
