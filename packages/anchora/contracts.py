"""Immutable 1.0 archive records. All coordinates belong to one parse snapshot."""

import re
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from .errors import AnchoraError, boundary

Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,128}$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, StringConstraints(pattern=r"\S")]
Format = Literal["pdf", "docx", "xlsx"]
Pairs = tuple[tuple[Text, Text], ...]
ShortText = Annotated[Text, Field(max_length=500)]


class Value(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
        revalidate_instances="always",
    )

    @boundary("validate")
    def __init__(self, **values):
        super().__init__(**values)

    @boundary("validate")
    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        # Pydantic normally trusts model_copy(update=...). Recheck linkage even for local edits.
        if update is not None:
            return type(self)(**{**self.model_dump(), **update})
        return super().model_copy(deep=deep)


class Limits(Value):
    max_bytes: PositiveInt = Field(default=5242880, le=5242880)
    max_pages: PositiveInt = Field(default=60, le=60)
    max_parts: PositiveInt = Field(default=500, le=500)
    max_expanded_bytes: PositiveInt = Field(default=25165824, le=25165824)
    max_rows: PositiveInt = Field(default=1500, le=1500)
    max_columns: PositiveInt = Field(default=40, le=40)
    max_blocks: PositiveInt = Field(default=1500, le=1500)
    max_chars: PositiveInt = Field(default=500, le=500)
    max_nodes: PositiveInt = Field(default=60000, le=60000)

    def within(self, ceiling: Self) -> bool:
        return all(getattr(self, k) <= getattr(ceiling, k) for k in Limits.model_fields)


class Archive(Value):
    schema_version: Literal["1.0"] = "1.0"
    scope_id: Id


class FileVersion(Archive):
    record_type: Literal["file_version"] = "file_version"
    document_id: Id
    version_id: Id
    parent_version_id: Id | None = None
    format: Format
    sha256: Digest
    size_bytes: PositiveInt
    limits: Limits

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.version_id == self.parent_version_id or self.size_bytes > self.limits.max_bytes:
            raise ValueError
        return self


class Producer(Value):
    package_version: Text
    adapter: Text
    adapter_version: Text
    dependencies: Pairs
    options: Pairs

    @field_validator("dependencies", "options")
    @classmethod
    def sorted_unique(cls, value: Pairs) -> Pairs:
        keys = [key for key, _ in value]
        if keys != sorted(set(keys)):
            raise ValueError
        return value


class PdfLine(Value):
    kind: Literal["pdf_line"] = "pdf_line"
    page: PositiveInt
    line: PositiveInt
    bbox: tuple[float, float, float, float]
    page_width: float
    page_height: float

    @model_validator(mode="after")
    def bounds(self) -> Self:
        x0, y0, x1, y1 = self.bbox
        if not (0 <= x0 < x1 <= self.page_width and 0 <= y0 < y1 <= self.page_height):
            raise ValueError
        return self


class DocxParagraph(Value):
    kind: Literal["docx_paragraph"] = "docx_paragraph"
    body_index: PositiveInt
    heading_path: tuple[Text, ...]


class DocxCell(Value):
    kind: Literal["docx_cell"] = "docx_cell"
    body_index: PositiveInt
    row: PositiveInt
    column: PositiveInt
    paragraph: PositiveInt
    heading_path: tuple[Text, ...]


class XlsxCell(Value):
    kind: Literal["xlsx_cell"] = "xlsx_cell"
    sheet: Text
    address: Annotated[str, StringConstraints(pattern=r"^[A-Z]{1,2}[1-9][0-9]{0,3}$")]
    value_kind: Literal["number", "text"]

    def coordinates(self) -> tuple[int, int]:
        letters = self.address.rstrip("0123456789")
        col = 0
        for char in letters:
            col = col * 26 + ord(char) - 64
        return int(self.address[len(letters) :]), col

    @model_validator(mode="after")
    def in_range(self) -> Self:
        row, col = self.coordinates()
        if row > 1500 or col > 40:
            raise ValueError
        return self


Locator = Annotated[PdfLine | DocxParagraph | DocxCell | XlsxCell, Field(discriminator="kind")]


def locator_format(locator: Locator) -> str:
    return locator.kind.split("_")[0]


class Block(Value):
    block_id: Id
    unit_id: Id
    locator: Locator
    text: ShortText


class Unit(Value):
    unit_id: Id
    kind: Literal["pdf_page", "docx_body", "xlsx_sheet", "part", "unknown"]
    index: PositiveInt
    sheet: Text | None = None
    label: Text | None = None
    state: Literal["read", "empty", "partial", "unread"]

    @model_validator(mode="after")
    def valid(self) -> Self:
        if (self.sheet is not None) != (self.kind == "xlsx_sheet"):
            raise ValueError
        if self.kind in ("part", "unknown") and self.state != "unread":
            raise ValueError
        return self


class Gap(Value):
    unit_id: Id
    reason: Literal[
        "no_text",
        "image_region",
        "unsupported_part",
        "complex_table",
        "ambiguous_layout",
        "unsupported_formatting",
        "unit_error",
        "unknown_extent",
    ]
    region: Text | None = None


class Coverage(Value):
    units: Annotated[tuple[Unit, ...], Field(min_length=1)]
    gaps: tuple[Gap, ...]

    @model_validator(mode="after")
    def check_units(self) -> Self:
        ids = set()
        sheets = set()
        indices: Counter[str] = Counter()
        for unit in self.units:
            indices[unit.kind] += 1
            if unit.unit_id in ids or unit.index != indices[unit.kind]:
                raise ValueError
            ids.add(unit.unit_id)
            if unit.sheet:
                if unit.sheet.casefold() in sheets:
                    raise ValueError
                sheets.add(unit.sheet.casefold())
        gap_ids = {g.unit_id for g in self.gaps}
        if gap_ids != {u.unit_id for u in self.units if u.state in ("unread", "partial")}:
            raise ValueError
        return self


class ParseSnapshot(Archive):
    record_type: Literal["parse_snapshot"] = "parse_snapshot"
    parse_id: Id
    version_id: Id
    sha256: Digest
    format: Format
    producer: Producer
    limits: Limits
    blocks: tuple[Block, ...]
    coverage: Coverage
    status: Literal["complete", "partial", "unreadable"]

    @model_validator(mode="after")
    def linkage(self) -> Self:
        expected = (
            "unreadable" if not self.blocks else "partial" if self.coverage.gaps else "complete"
        )
        if self.status != expected or len(self.blocks) > self.limits.max_blocks:
            raise ValueError
        kind = {"pdf": "pdf_page", "docx": "docx_body", "xlsx": "xlsx_sheet"}[self.format]
        units = {u.unit_id: u for u in self.coverage.units}
        for unit in units.values():
            if unit.kind not in (kind, "part", "unknown"):
                raise ValueError
            if unit.kind == "pdf_page" and unit.index > self.limits.max_pages:
                raise ValueError
        seen = set()
        positions: set[tuple] = set()
        position: tuple
        pdf_sizes: dict[int, tuple[float, float]] = {}
        used: dict[str, str] = {}
        for block in self.blocks:
            loc = block.locator
            if (
                block.block_id in seen
                or len(block.text) > self.limits.max_chars
                or locator_format(loc) != self.format
                or block.unit_id not in units
            ):
                raise ValueError
            seen.add(block.block_id)
            unit = units[block.unit_id]
            if unit.kind != kind or used.setdefault(unit.unit_id, loc.kind) != loc.kind:
                raise ValueError
            if isinstance(loc, XlsxCell):
                row, col = loc.coordinates()
                if (
                    loc.sheet != unit.sheet
                    or row > self.limits.max_rows
                    or col > self.limits.max_columns
                ):
                    raise ValueError
                position = (unit.unit_id, loc.address)
            elif isinstance(loc, PdfLine):
                size = (loc.page_width, loc.page_height)
                if loc.page != unit.index or pdf_sizes.setdefault(loc.page, size) != size:
                    raise ValueError
                position = (unit.unit_id, loc.line)
            else:
                if loc.body_index != unit.index:
                    raise ValueError
                position = (unit.unit_id,)
                if isinstance(loc, DocxCell):
                    position += (loc.row, loc.column, loc.paragraph)
            if position in positions:
                raise ValueError
            positions.add(position)
        if set(used) != {u.unit_id for u in units.values() if u.state in ("read", "partial")}:
            raise ValueError
        return self


class Selection(Value):
    version_id: Id
    parse_id: Id
    block_id: Id
    start: Annotated[int, Field(ge=0)]
    end: PositiveInt

    @model_validator(mode="before")
    @classmethod
    def check_selection(cls, data: Any) -> Any:
        # Invalid persisted evidence still follows the archive INVALID_INPUT contract.
        if cls is Selection and isinstance(data, dict):
            start, end = data.get("start"), data.get("end")
            if type(start) is int and type(end) is int and not 0 <= start < end <= 500:
                raise AnchoraError("INVALID_SPAN", "validate")
        return data

    @model_validator(mode="after")
    def span(self) -> Self:
        if self.end <= self.start or self.end > 500:
            raise ValueError
        return self


class ExtractedEvidence(Archive, Selection):
    record_type: Literal["extracted"] = "extracted"
    kind: Literal["extracted"] = "extracted"
    evidence_id: Id
    sha256: Digest
    locator: Locator
    quote: ShortText

    @model_validator(mode="after")
    def length(self) -> Self:
        if self.end - self.start != len(self.quote):
            raise ValueError
        return self


class ManualEvidence(Archive):
    record_type: Literal["manual"] = "manual"
    kind: Literal["manual"] = "manual"
    evidence_id: Id
    version_id: Id | None = None
    source_label: Text
    location_text: Text
    quote: ShortText
    actor_id: Id
    recorded_at: str

    @field_validator("recorded_at")
    @classmethod
    def utc(cls, value: str) -> str:
        if not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
            value,
        ):
            raise ValueError
        return datetime.fromisoformat(value).astimezone(UTC).isoformat().replace("+00:00", "Z")


class Verification(Value):
    status: Literal["matched", "mismatch", "unavailable", "not_applicable"]
    reason: Text | None = None

    @model_validator(mode="after")
    def reason_present(self) -> Self:
        if (self.status == "matched") != (self.reason is None):
            raise ValueError
        return self


Record = FileVersion | ParseSnapshot | ExtractedEvidence | ManualEvidence
