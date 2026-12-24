"""Format dispatch is lazy so archive consumers need no format dependencies."""

from ..contracts import FileVersion, Limits, ParseSnapshot
from ..errors import AnchoraError, boundary, check_limit
from ..versions import check_scope, original_matches


@boundary("parse")
def parse(
    *, scope_id: str, version: FileVersion, parse_id: str, raw: bytes, limits: Limits | None = None
) -> ParseSnapshot:
    check_scope(scope_id, version)
    version = FileVersion.model_validate(version)
    effective = version.limits if limits is None else Limits.model_validate(limits)
    if not effective.within(version.limits):
        raise AnchoraError("LIMIT_RELAXED", "parse")
    check_limit(len(raw), effective.max_bytes, "max_bytes")
    if not original_matches(version, raw):
        raise AnchoraError("DIGEST_MISMATCH", "parse")
    try:
        if version.format == "pdf":
            from .pdf import read
        elif version.format == "docx":
            from .docx import read
        elif version.format == "xlsx":
            from .xlsx import read
        else:
            raise AnchoraError("ADAPTER_MISSING", "parse")
    except ImportError:
        raise AnchoraError("ADAPTER_MISSING", "parse") from None
    return ParseSnapshot(
        scope_id=scope_id,
        version_id=version.version_id,
        sha256=version.sha256,
        format=version.format,
        parse_id=parse_id,
        limits=effective,
        **read(raw, effective),
    )
