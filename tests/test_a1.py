"""End-to-end acceptance scenarios across all three adapters."""

import subprocess
import sys

import anchora as a
import pytest
from docx import Document
from test_office import ROOT, word


def source(raw, fmt, version="v1", parent=None):
    v = a.register(
        scope_id="demo", document_id="doc", version_id=version, parent=parent, format=fmt, raw=raw
    )
    return {
        "scope_id": "demo",
        "version": v,
        "raw": raw,
        "snapshot": a.parse(scope_id="demo", version=v, parse_id="p." + version, raw=raw),
    }


def select(args, block, start, end):
    sel = a.Selection(
        version_id=args["version"].version_id,
        parse_id=args["snapshot"].parse_id,
        block_id=block,
        start=start,
        end=end,
    )
    return a.cite(**args, selection=sel, evidence_id="e")


def test_fixed_consumer(tmp_path):
    rebuilt = tmp_path / "regenerated"
    subprocess.run(
        [sys.executable, "-I", str(ROOT.parent / "create_a1.py"), str(rebuilt)],
        cwd=tmp_path,
        check=True,
    )
    for path in ROOT.iterdir():
        if path.is_file():
            assert (rebuilt / path.name).read_bytes() == path.read_bytes()
    subprocess.run(
        [
            sys.executable,
            "-I",
            str(ROOT.parents[1] / "packaging/consumer.py"),
            str(ROOT),
            "pdf,xlsx,docx",
        ],
        cwd=tmp_path,
        check=True,
    )


def test_a05():
    old = source((ROOT / "x1.xlsx").read_bytes(), "xlsx")
    original = a.dump_record(old["version"])
    raw = (ROOT / "x2.xlsx").read_bytes()
    new = source(raw, "xlsx", "v2", old["version"])
    again = source(raw, "xlsx", "v3", new["version"])
    branch = source(raw, "xlsx", "branch", old["version"])
    v1, v2, v3, other = [r["version"] for r in (old, new, again, branch)]
    assert v1.sha256 != v2.sha256 == v3.sha256
    assert v2.version_id != v3.version_id
    assert other.parent_version_id == v2.parent_version_id == "v1"
    assert v3.parent_version_id == "v2" and original == a.dump_record(old["version"])
    assert a.verify(**again, evidence=select(new, "s1.C2", 0, 5)).reason == "VERSION_MISMATCH"


def test_a11_a12_a18():
    args = source((ROOT / "mixed.pdf").read_bytes(), "pdf")
    assert select(args, "p1.l1", 8, 13).quote == "50 Wh"
    with pytest.raises(a.AnchoraError, match="BLOCK_MISSING"):
        select(args, "p2.l1", 0, 1)
    snapshot = args["snapshot"]
    before = a.dump_record(snapshot)
    for version in (args["version"], None):
        m = a.record_manual(
            scope_id="demo",
            evidence_id="m",
            source_label="sample",
            location_text="page 2",
            actor_id="user",
            recorded_at="2026-12-24T00:00:00Z",
            version=version,
            quote="50 Wh",
        )
        assert m.kind == "manual" and a.verify(**args, evidence=m).status == "not_applicable"
        for k in ("actor_id", "recorded_at", "location_text", "source_label"):
            data = m.model_dump()
            del data[k]
            with pytest.raises(a.AnchoraError, match="INVALID_INPUT"):
                a.ManualEvidence(**data)
        with pytest.raises(a.AnchoraError, match="INVALID_INPUT"):
            m.model_copy(update={"parse_id": "fake"})
    assert a.dump_record(snapshot) == before and snapshot.status == "partial"
    u = a.Unit(unit_id="unknown", kind="unknown", index=1, state="unread")
    complete = source((ROOT / "single.pdf").read_bytes(), "pdf")["snapshot"]
    coverage = a.Coverage(
        units=(*complete.coverage.units, u),
        gaps=(a.Gap(unit_id="unknown", reason="unknown_extent"),),
    )
    with pytest.raises(a.AnchoraError, match="INVALID_INPUT"):
        complete.model_copy(update={"coverage": coverage})


def test_a14_a15():
    doc = Document()
    for text in ("内存 32 GB", "📄32 GB", "32 GB  32 GB"):
        doc.add_paragraph(text)
    args = source(word(doc), "docx")
    for block, start, end in [("w1.p", 3, 8), ("w2.p", 1, 6), ("w3.p", 7, 12)]:
        e = select(args, block, start, end)
        assert (e.quote, e.start, e.end) == ("32 GB", start, end)
        assert a.verify(**args, evidence=e).status == "matched"
    for start, end in [(-1, 1), (2, 2), (3, 1), (8, 9), (2, 3), (1, 501)]:
        with pytest.raises(a.AnchoraError, match="INVALID_SPAN"):
            select(args, "w1.p", start, end)
    with pytest.raises(a.AnchoraError, match="INVALID_INPUT"):
        select(args, ["w1.p", "w2.p"], 0, 2)


def test_a19(saved):
    earlier = saved["snapshot"]
    assert earlier.producer.adapter_version == "1"
    args = {k: saved[k] for k in ("version", "scope_id", "raw")}
    fresh = [a.parse(**args, parse_id=p) for p in ("p2", "p3")]
    assert len({s.parse_id for s in (earlier, *fresh)}) == 3
    assert fresh[0].producer == fresh[1].producer and fresh[0].producer.adapter_version == "2"
    for s in fresh:
        assert (s.blocks, s.coverage, s.limits) == (
            earlier.blocks,
            earlier.coverage,
            earlier.limits,
        )
        assert a.verify(**args, snapshot=s, evidence=saved["evidence"]).reason == "PARSE_MISMATCH"
    assert (
        a.verify(**{**saved, "snapshot": a.load_record(a.dump_record(earlier))}).status == "matched"
    )
