"""Read frozen archives using only the base wheel. Pass the archive directory."""

import sys
from pathlib import Path

from anchora import (
    ExtractedEvidence,
    FileVersion,
    ManualEvidence,
    ParseSnapshot,
    dump_record,
    load_record,
    verify,
)


def replay(directory: Path) -> None:
    def read(name):
        data = (directory / f"{name}.json").read_bytes()
        record = load_record(data)
        assert dump_record(record) == data
        return record

    version = read("version")
    snapshot = read("snapshot")
    evidence = read("evidence")
    manual = read("manual")
    assert isinstance(version, FileVersion)
    assert isinstance(snapshot, ParseSnapshot)
    assert isinstance(evidence, ExtractedEvidence)
    assert isinstance(manual, ManualEvidence)
    assert evidence.quote == "16 GB" and evidence.locator.address == "C2"
    assert manual.recorded_at == "2026-12-24T03:00:00Z"
    assert version.limits.max_rows == 10
    raw = (directory / "report.xlsx").read_bytes()
    for item in (evidence, manual):
        result = verify(scope_id="demo", version=version, raw=raw, snapshot=snapshot, evidence=item)
        assert result.status == ("matched" if item is evidence else "not_applicable")
        print(item.kind, result.status)
    print("four archives round-tripped")


if __name__ == "__main__":
    replay(Path(sys.argv[1]))
