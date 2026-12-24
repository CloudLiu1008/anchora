"""Map PDF user space directly to the visible, top-left, physical-point canvas."""

from dataclasses import dataclass
from math import hypot, isfinite
from typing import Literal

from pdfminer.layout import LTChar
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import resolve1
from pdfminer.utils import Matrix, Rect

from ..contracts import Block, Gap, Limits, PdfLine
from ..errors import check_limit


def _rect(value) -> Rect:
    x0, y0, x1, y1 = (float(resolve1(n)) for n in resolve1(value))
    if not all(map(isfinite, (x0, y0, x1, y1))):
        raise ValueError
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


@dataclass(frozen=True)
class View:
    width: float
    height: float
    matrix: Matrix

    @classmethod
    def from_page(cls, page: PDFPage) -> "View":
        # Validate the actual boxes; never use pdfminer's fallback US Letter for a broken page.
        media = _rect(page.attrs["MediaBox"])
        crop = _rect(page.attrs.get("CropBox", media))
        x0, y0 = max(media[0], crop[0]), max(media[1], crop[1])
        x1, y1 = min(media[2], crop[2]), min(media[3], crop[3])
        scale = float(resolve1(page.attrs.get("UserUnit", 1)))
        angle = resolve1(page.attrs.get("Rotate", 0))
        if (
            not isinstance(angle, int)
            or angle % 90
            or x1 <= x0
            or y1 <= y0
            or not 0 < scale <= 75000
        ):
            raise ValueError
        # The matrix is used once, for glyphs, images and forms alike. Do not call
        # process_page(), which would rotate around the MediaBox a second time.
        matrix = {
            0: (scale, 0, 0, -scale, -scale * x0, scale * y1),
            90: (0, scale, scale, 0, -scale * y0, -scale * x0),
            180: (-scale, 0, 0, scale, scale * x1, -scale * y0),
            270: (0, -scale, -scale, 0, scale * y1, scale * x1),
        }[angle % 360]
        w, h = (x1 - x0) * scale, (y1 - y0) * scale
        if not all(map(isfinite, (*matrix, w, h))):
            raise ValueError
        return cls(h, w, matrix) if angle % 180 else cls(w, h, matrix)

    def clip(self, box: Rect) -> Rect | None:
        if not all(map(isfinite, box)):
            raise ValueError
        x0, y0, x1, y1 = box
        result = max(0.0, x0), max(0.0, y0), min(self.width, x1), min(self.height, y1)
        return result if result[0] < result[2] and result[1] < result[3] else None


@dataclass
class Run:
    direction: tuple[float, float]
    next_origin: tuple[float, float]
    em: float
    bbox: Rect
    text: str

    @classmethod
    def glyph(cls, item: LTChar) -> "Run":
        a, b, c, d, x, y = item.matrix
        baseline = hypot(a, b)
        if (
            not baseline
            or min(abs(a), abs(b)) > baseline * 1e-6
            or abs(a * c + b * d) > baseline * hypot(c, d) * 1e-6
            or item.adv <= 0
            or item.width <= 0
            or item.height <= 0
        ):
            raise ValueError
        return cls(
            (a / baseline, b / baseline),
            (x + item.adv * a, y + item.adv * b),
            item.height if abs(a) > abs(b) else item.width,
            item.bbox,
            item.get_text(),
        )

    def append(self, char: LTChar, other: "Run") -> bool:
        # Only concatenate neighboring glyphs along the same baseline. Never
        # invent separators or bridge a column gap, including after rotation.
        if any(abs(a - b) > 1e-6 for a, b in zip(self.direction, other.direction, strict=True)):
            return False
        x, y = self.direction
        dx = char.matrix[4] - self.next_origin[0]
        dy = char.matrix[5] - self.next_origin[1]
        em = min(self.em, other.em)
        if abs(dx * y - dy * x) > 0.12 * em or not -0.12 * em <= dx * x + dy * y <= 0.18 * em:
            return False
        left, top, right, bottom = self.bbox
        self.bbox = min(left, char.x0), min(top, char.y0), max(right, char.x1), max(bottom, char.y1)
        self.next_origin = other.next_origin
        self.em = other.em
        self.text += other.text
        return True


class PageText:
    def __init__(self, page: int, view: View, limits: Limits, remaining: int):
        self.page = page
        self.unit_id = f"p{page}"
        self.view = view
        self.limits = limits
        self.remaining = remaining
        self.pending: Run | None = None
        self.clip: Rect = (0, 0, view.width, view.height)
        self.blocks: list[Block] = []
        self.gaps: list[Gap] = []
        self._flags: set[tuple[str, str | None]] = set()

    def gap(
        self,
        reason: Literal[
            "image_region", "ambiguous_layout", "unsupported_part", "no_text", "unit_error"
        ],
        box: Rect | None = None,
    ) -> None:
        region = None if box is None else "pt [" + ", ".join(f"{n:.3f}" for n in box) + "]"
        if (reason, region) not in self._flags:
            self._flags.add((reason, region))
            self.gaps.append(Gap(unit_id=self.unit_id, reason=reason, region=region))

    def add(self, item: LTChar) -> None:
        try:
            glyph = Run.glyph(item)
        except ValueError:
            self.flush()
            self.gap("ambiguous_layout", self.view.clip(item.bbox))
            return
        if self.pending is None or not self.pending.append(item, glyph):
            self.flush()
            self.pending = glyph
        check_limit(len(self.pending.text), self.limits.max_chars, "max_chars")

    def flush(self) -> None:
        line, self.pending = self.pending, None
        if not line or not line.text.strip():
            return
        visible = self.view.clip(line.bbox)
        if visible is None:
            return
        # A clipped prefix can change the value (132 -> 32). No partial quote.
        x0, y0, x1, y1 = self.clip
        inside = (
            x0 <= line.bbox[0] and y0 <= line.bbox[1] and x1 >= line.bbox[2] and y1 >= line.bbox[3]
        )
        if (
            not inside
            or visible != line.bbox
            or not line.text.isprintable()
            or "\ufffd" in line.text
        ):
            self.gap("ambiguous_layout", visible)
            return
        number = len(self.blocks) + 1
        check_limit(number, self.remaining, "max_blocks")
        locator = PdfLine(
            page=self.page,
            line=number,
            bbox=visible,
            page_width=self.view.width,
            page_height=self.view.height,
        )
        self.blocks.append(
            Block(
                unit_id=self.unit_id,
                block_id=f"{self.unit_id}.l{number}",
                text=line.text,
                locator=locator,
            )
        )
