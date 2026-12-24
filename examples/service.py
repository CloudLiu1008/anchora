"""Independent field service application. No ledger, credentials or network."""

from io import BytesIO

from anchora import Selection, cite, register, verify
from anchora.extraction import Source, retrieve
from anchora.isolation import parse_isolated
from docx import Document


def manual(version_id, lines):
    doc = Document()
    for text in lines:
        doc.add_paragraph(text)
    out = BytesIO()
    doc.save(out)
    raw = out.getvalue()
    version = register(
        scope_id="service", document_id="handbook", version_id=version_id, raw=raw, format="docx"
    )
    snapshot = parse_isolated(
        scope_id="service", version=version, raw=raw, parse_id="parse-" + version_id
    )
    assert snapshot.status == "complete"
    return Source(raw=raw, version=version, snapshot=snapshot)


if __name__ == "__main__":
    first = manual("v1", ["FX-730 inspect connector", "FX-73 inspect display"])
    second = manual("v2", ["FX-730 inspect housing", "FX-73.2 inspect sensor"])
    (block,) = retrieve(scope_id="service", source=first, query="FX-73", match="identifier")
    assert block.locator.body_index == 2
    selection = Selection(
        version_id="v1", parse_id="parse-v1", block_id=block.block_id, start=0, end=len(block.text)
    )
    ref = cite(
        scope_id="service",
        version=first.version,
        raw=first.raw,
        snapshot=first.snapshot,
        selection=selection,
        evidence_id="a1",
    )
    for src, expected in ((first, "matched"), (second, "mismatch")):
        assert (
            verify(
                scope_id="service",
                version=src.version,
                snapshot=src.snapshot,
                raw=src.raw,
                evidence=ref,
            ).status
            == expected
        )
    assert not retrieve(scope_id="service", source=second, query="FX-73", match="identifier")
    print("Service: FX-73 located, newer manual has no match, stale citation rejected")
