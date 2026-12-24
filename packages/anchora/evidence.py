from .contracts import (
    ExtractedEvidence,
    FileVersion,
    ManualEvidence,
    ParseSnapshot,
    Selection,
    Verification,
    locator_format,
)
from .errors import AnchoraError, boundary
from .versions import check_scope, original_matches


def _binding_error(
    version: FileVersion, raw: bytes, snapshot: ParseSnapshot, selection: Selection
) -> str | None:
    if not version.version_id == snapshot.version_id == selection.version_id:
        return "VERSION_MISMATCH"
    evidence = selection if isinstance(selection, ExtractedEvidence) else None
    if (
        snapshot.sha256 != version.sha256
        or (evidence and evidence.sha256 != version.sha256)
        or not original_matches(version, raw)
    ):
        return "DIGEST_MISMATCH"
    if version.format != snapshot.format or (
        evidence and locator_format(evidence.locator) != version.format
    ):
        return "FORMAT_MISMATCH"
    if not snapshot.limits.within(version.limits):
        return "LIMIT_RELAXED"
    if len(raw) > snapshot.limits.max_bytes:
        return "LIMIT_EXCEEDED"
    if selection.parse_id != snapshot.parse_id:
        return "PARSE_MISMATCH"
    return None


def _slice(version: FileVersion, raw: bytes, snapshot: ParseSnapshot, selection: Selection):
    reason = _binding_error(version, raw, snapshot, selection)
    if reason:
        raise AnchoraError(reason, "binding")
    block = next((b for b in snapshot.blocks if b.block_id == selection.block_id), None)
    if block is None:
        raise AnchoraError("BLOCK_MISSING", "binding")
    quote = block.text[selection.start : selection.end]
    if not 0 <= selection.start < selection.end <= len(block.text) or not quote.strip():
        raise AnchoraError("INVALID_SPAN", "binding")
    return block.locator, quote


@boundary("cite")
def cite(
    *,
    scope_id: str,
    version: FileVersion,
    raw: bytes,
    snapshot: ParseSnapshot,
    selection: Selection,
    evidence_id: str,
) -> ExtractedEvidence:
    if type(selection) is not Selection:
        raise ValueError
    check_scope(scope_id, version, snapshot)
    locator, quote = _slice(version, raw, snapshot, selection)
    return ExtractedEvidence(
        scope_id=scope_id,
        evidence_id=evidence_id,
        sha256=version.sha256,
        locator=locator,
        quote=quote,
        **selection.model_dump(),
    )


@boundary("manual")
def record_manual(
    *,
    scope_id: str,
    evidence_id: str,
    source_label: str,
    location_text: str,
    quote: str,
    actor_id: str,
    recorded_at: str,
    version: FileVersion | None = None,
) -> ManualEvidence:
    check_scope(scope_id, version)
    if version is not None and not isinstance(version, FileVersion):
        raise ValueError
    return ManualEvidence(
        scope_id=scope_id,
        evidence_id=evidence_id,
        source_label=source_label,
        location_text=location_text,
        quote=quote,
        actor_id=actor_id,
        recorded_at=recorded_at,
        version_id=version.version_id if version else None,
    )


@boundary("verify")
def verify(
    *,
    scope_id: str,
    version: FileVersion | None,
    raw: bytes | None,
    snapshot: ParseSnapshot | None,
    evidence: ExtractedEvidence | ManualEvidence,
) -> Verification:
    check_scope(scope_id, version, snapshot, evidence)
    if isinstance(evidence, ManualEvidence):
        return Verification(status="not_applicable", reason="MANUAL")
    if not isinstance(evidence, ExtractedEvidence):
        raise TypeError
    if version is None or raw is None or snapshot is None:
        return Verification(status="unavailable", reason="SOURCE_UNAVAILABLE")
    try:
        locator, quote = _slice(version, raw, snapshot, evidence)
    except AnchoraError as error:
        return Verification(status="mismatch", reason=error.code)
    if evidence.locator != locator:
        return Verification(status="mismatch", reason="LOCATOR_MISMATCH")
    if evidence.quote != quote:
        return Verification(status="mismatch", reason="QUOTE_MISMATCH")
    return Verification(status="matched")
