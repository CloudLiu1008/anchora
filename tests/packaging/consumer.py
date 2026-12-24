"""Black-box checks using the wheel and Python standard library only."""

import hashlib
import json
import sys
from pathlib import Path

import anchora as a


def position(block):
    loc = block.locator
    if isinstance(loc, a.PdfLine):
        box = (60, 70, 136 if loc.page == 1 else 95, 82)
        assert all(abs(x - y) <= 2 for x, y in zip(loc.bbox, box, strict=True))
        return [loc.page, loc.line, block.text]
    if isinstance(loc, a.XlsxCell):
        assert loc.sheet == "配置"
        assert loc.value_kind == ("number" if loc.address == "D2" else "text")
        return [loc.address, block.text]
    assert not hasattr(loc, "page")
    assert loc.heading_path == (() if block.text == "内存 32 GB" else ("配置",))
    if isinstance(loc, a.DocxCell):
        return [loc.body_index, loc.row, loc.column, loc.paragraph, block.text]
    return [loc.body_index, block.text]


def compare(snapshot, expected):
    units = snapshot.coverage.units
    assert [u.state for u in units] == expected["states"]
    assert [position(b) for b in snapshot.blocks] == expected["blocks"]
    indices = {u.unit_id: i for i, u in enumerate(units, 1)}
    assert [
        [indices[g.unit_id], g.reason]
        + ([g.region] if snapshot.format == "xlsx" and g.region else [])
        for g in snapshot.coverage.gaps
    ] == expected["gaps"]
    assert snapshot.status == (
        "unreadable" if not expected["blocks"] else "partial" if expected["gaps"] else "complete"
    )


def check(root, group, export=None):
    if "xlsx" in group:
        old = root.parent / "v1"
        version, snapshot, evidence = [
            a.load_record((old / f"{k}.json").read_bytes())
            for k in ("version", "snapshot", "evidence")
        ]
        args = {"scope_id": "demo", "raw": (old / "report.xlsx").read_bytes(), "version": version}
        new = a.parse(**args, parse_id="upgrade")
        assert (
            new.limits.max_rows == 10
            and new.blocks == snapshot.blocks
            and new.coverage == snapshot.coverage
        )
        assert (snapshot.producer.adapter_version, new.producer.adapter_version) == ("1", "2")
        assert a.verify(**args, snapshot=new, evidence=evidence).reason == "PARSE_MISMATCH"
        assert a.verify(**args, snapshot=snapshot, evidence=evidence).status == "matched"
    cases = json.loads((root / "expected.json").read_text(encoding="utf-8"))
    if export:
        export.mkdir(parents=True, exist_ok=False)
    assert len(cases) == 13
    for name, expected in cases.items():
        path = root / name
        raw = path.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == expected["sha256"]
        fmt = path.suffix[1:]
        key = path.name
        v = a.register(scope_id="demo", document_id=key, version_id=key, format=fmt, raw=raw)
        args = {"scope_id": "demo", "version": v, "raw": raw}
        if group == "base" and name == "single.docx":
            manual = a.record_manual(
                scope_id="demo",
                version=v,
                evidence_id="m",
                source_label="sample",
                location_text="paragraph 1",
                quote="32 GB",
                actor_id="user",
                recorded_at="2026-01-01T00:00:00Z",
            )
            assert a.verify(**args, snapshot=None, evidence=manual).status == "not_applicable"
        folder = (export or root / "archives") / key
        if not expected["error"] and not export:

            def read(label, folder=folder):
                data = (folder / f"{label}.json").read_bytes()
                record = a.load_record(data)
                assert a.dump_record(record) == data
                return record

            assert read("version") == v
            saved = read("snapshot")
            compare(saved, expected)
            for i, b in enumerate(saved.blocks, 1):
                e = read(f"e{i}")
                assert e.quote == b.text and e.locator == b.locator
                assert a.verify(**args, snapshot=saved, evidence=e).status == "matched"
                assert (
                    a.verify(
                        **args,
                        snapshot=saved,
                        evidence=e.model_copy(update={"quote": "?" * len(e.quote)}),
                    ).reason
                    == "QUOTE_MISMATCH"
                )
        error = expected["error"] if fmt in group else "ADAPTER_MISSING"
        try:
            s = a.parse(**args, parse_id="first" if export else "replay")
        except a.AnchoraError as exc:
            assert exc.code == error, (name, exc.code, error)
            print(name, error)
            continue
        assert not error
        compare(s, expected)
        if export:
            folder.mkdir()
            (folder / "version.json").write_bytes(a.dump_record(v))
            (folder / "snapshot.json").write_bytes(a.dump_record(s))
        else:
            assert s.blocks == saved.blocks and s.coverage == saved.coverage
        for i, b in enumerate(s.blocks, 1):
            e = a.cite(
                **args,
                snapshot=s,
                evidence_id=f"{key}.{i}",
                selection=a.Selection(
                    version_id=key,
                    parse_id=s.parse_id,
                    block_id=b.block_id,
                    start=0,
                    end=len(b.text),
                ),
            )
            assert a.verify(**args, snapshot=s, evidence=e).status == "matched"
            if export:
                (folder / f"e{i}.json").write_bytes(a.dump_record(e))
        print(name, s.status, len(s.blocks), len(s.coverage.gaps))


if __name__ == "__main__":
    check(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]) if len(sys.argv) > 3 else None)
