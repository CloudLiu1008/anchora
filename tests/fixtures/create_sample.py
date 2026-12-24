"""Create a NEW baseline in an empty directory, never overwrite a historical fixture."""

import sys
from pathlib import Path

from anchora import Limits, Selection, cite, dump_record, parse, record_manual, register
from openpyxl import Workbook

if __name__ == "__main__":
    output = Path(sys.argv[1])
    output.mkdir(parents=True, exist_ok=False)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "配置"
    sheet.append(["对象", "字段", "值"])
    sheet.append(["教师机", "内存", "16 GB"])
    workbook.save(output / "report.xlsx")
    raw = (output / "report.xlsx").read_bytes()
    version = register(
        scope_id="demo",
        document_id="attachment",
        version_id="v1",
        format="xlsx",
        raw=raw,
        limits=Limits(max_rows=10),
    )
    snapshot = parse(scope_id="demo", version=version, raw=raw, parse_id="p1")
    evidence = cite(
        scope_id="demo",
        version=version,
        raw=raw,
        snapshot=snapshot,
        evidence_id="e1",
        selection=Selection(version_id="v1", parse_id="p1", block_id="s1.C2", start=0, end=5),
    )
    manual = record_manual(
        scope_id="demo",
        evidence_id="m1",
        source_label="合成样件",
        location_text="配置 C2",
        actor_id="reviewer",
        quote="16 GB",
        recorded_at="2026-12-24T11:00:00+08:00",
    )
    for name, record in (
        ("version", version),
        ("snapshot", snapshot),
        ("evidence", evidence),
        ("manual", manual),
    ):
        (output / f"{name}.json").write_bytes(dump_record(record))
