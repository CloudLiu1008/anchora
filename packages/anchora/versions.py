from hashlib import sha256

from .contracts import Archive, FileVersion, Format, Limits
from .errors import AnchoraError, boundary, check_limit

_DEFAULT_LIMITS = Limits()


def check_scope(scope_id: str, *records: Archive | None) -> None:
    if any(r is not None and r.scope_id != scope_id for r in records):
        raise AnchoraError("SCOPE_MISMATCH", "scope")


def digest(raw: bytes) -> str:
    if not isinstance(raw, bytes):
        raise TypeError
    return sha256(raw).hexdigest()


def original_matches(version: FileVersion, raw: bytes) -> bool:
    return len(raw) == version.size_bytes and digest(raw) == version.sha256


@boundary("register")
def register(
    *,
    scope_id: str,
    document_id: str,
    version_id: str,
    format: Format,
    raw: bytes,
    parent: FileVersion | None = None,
    limits: Limits = _DEFAULT_LIMITS,
) -> FileVersion:
    check_scope(scope_id, parent)
    if parent is not None and (
        not isinstance(parent, FileVersion)
        or parent.document_id != document_id
        or parent.version_id == version_id
    ):
        raise AnchoraError("INVALID_PARENT", "register")
    limits = Limits.model_validate(limits)
    if not isinstance(raw, bytes):
        raise TypeError
    if not raw:
        raise AnchoraError("EMPTY_INPUT", "register")
    check_limit(len(raw), limits.max_bytes, "max_bytes")
    if format not in ("pdf", "xlsx", "docx"):
        raise AnchoraError("UNSUPPORTED_FORMAT", "register")
    if (
        format != "pdf"
        and raw.startswith(bytes.fromhex("d0cf11e0a1b11ae1"))
        and all(name.encode("utf-16le") in raw for name in ("EncryptionInfo", "EncryptedPackage"))
    ):
        raise AnchoraError("ENCRYPTED", "register")
    if not raw.startswith(b"%PDF-" if format == "pdf" else b"PK\x03\x04"):
        raise AnchoraError("FORMAT_MISMATCH", "register")
    return FileVersion(
        scope_id=scope_id,
        document_id=document_id,
        version_id=version_id,
        parent_version_id=parent.version_id if parent else None,
        format=format,
        sha256=digest(raw),
        size_bytes=len(raw),
        limits=limits,
    )
