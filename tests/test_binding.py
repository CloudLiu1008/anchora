"""K3b: versions, exact selections and verification precedence."""

import anchora as a
import pytest


def edited(item, **changes):
    return type(item)(**{**item.model_dump(), **changes})


def test_versions(saved):
    old = saved["version"]
    args = {
        "raw": saved["raw"],
        "scope_id": "demo",
        "parent": old,
        "format": "xlsx",
        "version_id": "v2",
        "document_id": "attachment",
    }
    new = a.register(**args)
    branch = a.register(**{**args, "version_id": "v3", "raw": saved["raw"] + b"x"})
    assert old.sha256 == new.sha256 != branch.sha256
    assert new.parent_version_id == branch.parent_version_id == "v1"
    assert old.parent_version_id is None
    assert a.verify(**{**saved, "version": new}).reason == "VERSION_MISMATCH"
    for change, code in [
        ({"scope_id": "other"}, "SCOPE_MISMATCH"),
        ({"document_id": "other"}, "INVALID_PARENT"),
        ({"version_id": "v1"}, "INVALID_PARENT"),
        ({"raw": b""}, "EMPTY_INPUT"),
        ({"raw": b"bad"}, "FORMAT_MISMATCH"),
        ({"format": "xls"}, "UNSUPPORTED_FORMAT"),
    ]:
        with pytest.raises(a.AnchoraError, match=code):
            a.register(**{**args, **change})


@pytest.mark.parametrize("key", ["version", "snapshot", "evidence"])
def test_scope_before_missing_and_manual(saved, manual, key):
    mixed = {**saved, "raw": None, key: edited(saved[key], scope_id="other")}
    with pytest.raises(a.AnchoraError, match="SCOPE_MISMATCH"):
        a.verify(**mixed)
    mixed["evidence"] = edited(manual, scope_id="other") if key == "evidence" else manual
    with pytest.raises(a.AnchoraError, match="SCOPE_MISMATCH"):
        a.verify(**mixed)
    assert a.verify(**{**saved, "evidence": manual, "raw": None}).status == "not_applicable"


@pytest.mark.parametrize("key", ["raw", "version", "snapshot"])
def test_missing(saved, key):
    result = a.verify(**{**saved, key: None})
    assert result.status == "unavailable" and result.reason == "SOURCE_UNAVAILABLE"


@pytest.mark.parametrize(
    ("key", "changes", "reason"),
    [
        ("snapshot", {"parse_id": "new"}, "PARSE_MISMATCH"),
        ("snapshot", {"version_id": "new", "sha256": "0" * 64}, "VERSION_MISMATCH"),
        ("snapshot", {"sha256": "0" * 64}, "DIGEST_MISMATCH"),
        ("snapshot", {"limits": a.Limits()}, "LIMIT_RELAXED"),
        ("version", {"format": "pdf"}, "FORMAT_MISMATCH"),
        ("evidence", {"block_id": "not-there"}, "BLOCK_MISSING"),
        ("evidence", {"start": 1, "end": 6}, "INVALID_SPAN"),
        ("evidence", {"sha256": "0" * 64}, "DIGEST_MISMATCH"),
        (
            "evidence",
            {"locator": a.XlsxCell(sheet="B", address="C2", value_kind="text")},
            "LOCATOR_MISMATCH",
        ),
        ("evidence", {"quote": "32 GB"}, "QUOTE_MISMATCH"),
    ],
)
def test_conflicting_archives(saved, key, changes, reason):
    result = a.verify(**{**saved, key: edited(saved[key], **changes)})
    assert (result.status, result.reason) == ("mismatch", reason)
    assert a.verify(**saved).status == "matched"


def test_precise_selection(saved):
    saved.pop("evidence")
    snap = saved["snapshot"]
    line = "  📄32 GB · 32 GB "
    block = edited(snap.blocks[-1], text=line)
    saved["snapshot"] = edited(snap, blocks=(block,))
    args = {"version_id": "v1", "parse_id": "p1", "block_id": block.block_id}
    selection = a.Selection(**args, start=11, end=16)
    evidence = a.cite(**saved, selection=selection, evidence_id="new")
    assert evidence.quote == "32 GB" and evidence.start == line.rindex("32 GB")
    assert a.verify(**saved, evidence=evidence).status == "matched"
    assert a.verify(**{**saved, "raw": b"tampered"}, evidence=evidence).reason == "DIGEST_MISMATCH"
    for start, end in ((0, 2), (15, 20)):
        with pytest.raises(a.AnchoraError, match="INVALID_SPAN"):
            a.cite(**saved, selection=a.Selection(**args, start=start, end=end), evidence_id="one")
    for start, end in ((0, 0), (-1, 2), (3, 1)):
        with pytest.raises(a.AnchoraError):
            a.Selection(**args, start=start, end=end)
    with pytest.raises(a.AnchoraError, match="PARSE_MISMATCH"):
        a.cite(**saved, selection=edited(selection, parse_id="new"), evidence_id="other")


def test_manual(saved):
    kwargs = {
        "scope_id": "demo",
        "evidence_id": "m",
        "source_label": "纸件",
        "location_text": "表一",
        "quote": " 16 GB ",
        "actor_id": "a",
        "recorded_at": "2026-05-20T02:00:00+08:00",
    }
    m = a.record_manual(**kwargs, version=saved["version"])
    assert m.recorded_at == "2026-05-19T18:00:00Z"
    assert m.quote == " 16 GB " and m.version_id == "v1"
    for field in kwargs:
        with pytest.raises(a.AnchoraError):
            a.record_manual(**{**kwargs, field: " "})
    with pytest.raises(a.AnchoraError, match="SCOPE_MISMATCH"):
        a.record_manual(**kwargs, version=edited(saved["version"], scope_id="other"))
