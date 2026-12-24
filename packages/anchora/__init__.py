"""Anchora's public Python API."""

from .archive import MAX_ARCHIVE_BYTES, dump_record, load_record
from .contracts import (
    Block,
    Coverage,
    DocxCell,
    DocxParagraph,
    ExtractedEvidence,
    FileVersion,
    Gap,
    Limits,
    ManualEvidence,
    ParseSnapshot,
    PdfLine,
    Producer,
    Record,
    Selection,
    Unit,
    Verification,
    XlsxCell,
)
from .errors import AnchoraError
from .evidence import cite, record_manual, verify
from .parsing import parse
from .versions import register

__all__ = [
    "MAX_ARCHIVE_BYTES",
    "AnchoraError",
    "Block",
    "Coverage",
    "DocxCell",
    "DocxParagraph",
    "ExtractedEvidence",
    "FileVersion",
    "Gap",
    "Limits",
    "ManualEvidence",
    "ParseSnapshot",
    "PdfLine",
    "Producer",
    "Record",
    "Selection",
    "Unit",
    "Verification",
    "XlsxCell",
    "cite",
    "dump_record",
    "load_record",
    "parse",
    "record_manual",
    "register",
    "verify",
]
