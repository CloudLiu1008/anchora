"""Reproduce a PDF quote or replay the same archive without a PDF dependency."""

import argparse
from pathlib import Path

import anchora as a


def replay(root: Path, *, archive_only: bool = False):
    raw = (root / "sample.pdf").read_bytes()
    version = a.load_record((root / "version.json").read_bytes())
    snapshot = a.load_record((root / "snapshot.json").read_bytes())
    evidence = a.load_record((root / "evidence.json").read_bytes())
    assert isinstance(version, a.FileVersion)
    assert isinstance(snapshot, a.ParseSnapshot)
    assert isinstance(evidence, a.ExtractedEvidence)
    args = {"scope_id": "demo", "version": version, "raw": raw}
    assert a.verify(**args, snapshot=snapshot, evidence=evidence).status == "matched"
    assert (evidence.locator.page, evidence.locator.line, evidence.quote) == (2, 2, "50 Wh")
    print("archived page 2 / line 2:", evidence.quote, evidence.locator.bbox)
    if archive_only:
        return
    fresh = a.parse(**args, parse_id="p2")
    assert fresh.blocks == snapshot.blocks and fresh.coverage == snapshot.coverage
    assert a.verify(**args, snapshot=fresh, evidence=evidence).reason == "PARSE_MISMATCH"
    block = next(b for b in fresh.blocks if b.locator.page == 2 and b.locator.line == 2)
    selection = a.Selection(
        version_id=version.version_id,
        parse_id=fresh.parse_id,
        block_id=block.block_id,
        start=8,
        end=13,
    )
    quote = a.cite(**args, snapshot=fresh, selection=selection, evidence_id="e2")
    result = a.verify(
        **args,
        snapshot=a.load_record(a.dump_record(fresh)),
        evidence=a.load_record(a.dump_record(quote)),
    )
    assert result.status == "matched" and quote.quote == "50 Wh"
    print("new parse:", result.status, [unit.state for unit in fresh.coverage.units])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--archive-only", action="store_true")
    options = parser.parse_args()
    replay(options.directory, archive_only=options.archive_only)
