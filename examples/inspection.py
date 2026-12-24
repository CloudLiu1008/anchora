"""Synthetic inspection consumer. Create archives with [xlsx], replay with base only."""

import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import anchora as a

SAMPLES = (("spec", "M1", "≤ 0.10 mm"), ("report", "M1", "0.08 mm"), ("report", "M2", "0.8 mm"))


def create(root):
    from openpyxl import Workbook

    parent = None
    root.mkdir(parents=True, exist_ok=False)
    for i, (doc, method, value) in enumerate(SAMPLES):
        directory = root / str(i)
        directory.mkdir()
        book = Workbook()
        sheet = book.active
        sheet.title = "检验"
        sheet.append(["项目", "方法", "规格" if not i else "实测值"])
        sheet.append(["厚度", method, value])
        buf = BytesIO()
        book.save(buf)
        raw = buf.getvalue()
        version = a.register(
            scope_id="lab",
            document_id=doc,
            version_id=f"v{i}",
            format="xlsx",
            raw=raw,
            parent=parent,
        )
        if i:
            parent = version
        snapshot = a.parse(scope_id="lab", version=version, raw=raw, parse_id=f"p{i}")
        (directory / "source.xlsx").write_bytes(raw)
        for name, record in [("version", version), ("snapshot", snapshot)]:
            (directory / f"{name}.json").write_bytes(a.dump_record(record))
        for address in ("B2", "C2"):
            b = next(b for b in snapshot.blocks if b.locator.address == address)
            sel = a.Selection(
                version_id=version.version_id,
                parse_id=snapshot.parse_id,
                block_id=b.block_id,
                start=0,
                end=len(b.text),
            )
            item = a.cite(
                scope_id="lab",
                version=version,
                raw=raw,
                snapshot=snapshot,
                selection=sel,
                evidence_id=f"e{i}.{address}",
            )
            (directory / f"{address}.json").write_bytes(a.dump_record(item))


def replay(root):
    records = []
    for i, (doc, method, value) in enumerate(SAMPLES):
        directory = root / str(i)
        v, s, m, e = [
            a.load_record((directory / f"{k}.json").read_bytes())
            for k in ("version", "snapshot", "B2", "C2")
        ]
        assert v.document_id == doc and v.parent_version_id == ("v1" if i == 2 else None)
        assert (m.quote, e.quote) == (method, value)
        assert (m.locator.address, e.locator.address) == ("B2", "C2")
        records.append(
            (
                {
                    "scope_id": "lab",
                    "version": v,
                    "raw": (directory / "source.xlsx").read_bytes(),
                    "snapshot": s,
                },
                (m, e),
            )
        )
    for i, (_, items) in enumerate(records):
        for j, (args, _) in enumerate(records):
            for item in items:
                result = a.verify(**args, evidence=item)
                if i == j:
                    assert result.status == "matched"
                else:
                    assert (result.status, result.reason) == ("mismatch", "VERSION_MISMATCH")
    print("Inspection: 6 exact matches, 12 cross-version rejections")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "lab"
            create(root)
            replay(root)
    else:
        {"create": create, "replay": replay}[sys.argv[1]](Path(sys.argv[2]))
