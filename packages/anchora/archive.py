"""The only supported persistence boundary for Anchora records."""

import json
import math
from typing import Any

from .contracts import ExtractedEvidence, FileVersion, Limits, ManualEvidence, ParseSnapshot, Record
from .errors import AnchoraError, boundary, check_limit

MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
_TYPES: dict[str, type[Record]] = {
    "file_version": FileVersion,
    "parse_snapshot": ParseSnapshot,
    "extracted": ExtractedEvidence,
    "manual": ManualEvidence,
}


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _strict(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_strict(item) for item in value)
    if isinstance(value, dict):
        return {_strict(k): _strict(v) for k, v in value.items()}
    if isinstance(value, str):
        value.encode("utf-8")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError
    return value


@boundary("load")
def load_record(data: bytes) -> Record:
    if not isinstance(data, bytes):
        raise TypeError
    check_limit(len(data), MAX_ARCHIVE_BYTES, "archive_bytes")
    obj = _strict(json.loads(data.decode("utf-8"), object_pairs_hook=_unique))
    if not isinstance(obj, dict) or not isinstance(obj.get("schema_version"), str):
        raise TypeError
    if obj["schema_version"] != "1.0":
        raise AnchoraError("UNSUPPORTED_SCHEMA", "load")
    cls = _TYPES[obj["record_type"]]
    if "limits" in obj and set(obj["limits"]) != set(Limits.model_fields):
        raise ValueError
    if cls in (ExtractedEvidence, ManualEvidence) and "kind" not in obj:
        raise ValueError
    return cls(**obj)


@boundary("dump")
def dump_record(record: Record) -> bytes:
    if type(record) not in _TYPES.values():
        raise ValueError
    checked = type(record).model_validate(record)
    result = json.dumps(
        checked.model_dump(mode="json"),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    check_limit(len(result), MAX_ARCHIVE_BYTES, "archive_bytes")
    return result
