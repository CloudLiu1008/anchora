"""Text-layer PDF reader. No rasterization, OCR, password handling or file access."""

import logging
from contextlib import contextmanager
from dataclasses import dataclass, replace
from importlib.metadata import version
from io import BytesIO
from threading import get_ident
from zlib import error as ZlibError

from pdfminer.layout import LTChar
from pdfminer.pdfdevice import PDFTextDevice
from pdfminer.pdfdocument import PDFDocument, PDFEncryptionError
from pdfminer.pdffont import PDFUnicodeNotDefined
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser
from pdfminer.pdftypes import PDFStream, resolve1
from pdfminer.psexceptions import PSException
from pdfminer.psparser import literal_name
from pdfminer.utils import MATRIX_IDENTITY, Rect, apply_matrix_rect, mult_matrix

from ..contracts import Block, Coverage, Gap, Limits, Producer, Unit
from ..errors import AnchoraError, boundary, check_limit
from .pdf_layout import PageText, View

_INPUT_ERRORS = (
    PSException,
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    ArithmeticError,
    ZlibError,
    EOFError,
)


@contextmanager
def _private_diagnostics():
    # pdfminer debug/warning arguments may contain raw strings or object reprs.
    # Filter only this parsing thread and restore each logger, including on error.
    owner = get_ident()
    warnings: list[bool] = []

    def private(record: logging.LogRecord) -> bool:
        if get_ident() != owner:
            return True
        if record.levelno >= logging.WARNING:
            warnings[:] = [True]
        return False

    loggers = [
        logging.getLogger("pdfminer." + name)
        for name in (
            "cmapdb",
            "converter",
            "encodingdb",
            "layout",
            "lzw",
            "pdfdevice",
            "pdfdocument",
            "pdffont",
            "pdfinterp",
            "pdfpage",
            "pdfparser",
            "pdftypes",
            "psparser",
        )
    ]
    for logger in loggers:
        logger.addFilter(private)
    try:
        yield warnings
    finally:
        for logger in loggers:
            logger.removeFilter(private)


@dataclass
class _Budget:
    limits: Limits
    nodes: int = 0
    decoded: int = 0

    def count(self, amount: int = 1) -> None:
        self.nodes += amount
        check_limit(self.nodes, self.limits.max_nodes, "max_nodes")


@dataclass(frozen=True)
class _Visibility:
    """State not handled by PDFGraphicState. None disables all uncertain text."""

    clip: Rect | None
    fill: bool = True
    stroke: bool = True
    mask: bool = False
    blend: bool = False

    def intersect(self, matrix, box: Rect) -> "_Visibility":
        a, b, c, d, _, _ = matrix
        if self.clip is None or not ((a == d == 0) or (b == c == 0)):
            return replace(self, clip=None)
        x0, y0, x1, y1 = apply_matrix_rect(matrix, box)
        left, top, right, bottom = self.clip
        area = (max(x0, left), max(y0, top), min(x1, right), min(y1, bottom))
        return replace(self, clip=area if area[0] < area[2] and area[1] < area[3] else None)

    def with_params(self, params) -> "_Visibility":
        if not isinstance(params, dict) or "Font" in params:
            return replace(self, clip=None)
        return replace(
            self,
            fill=resolve1(params["ca"]) == 1 if "ca" in params else self.fill,
            stroke=resolve1(params["CA"]) == 1 if "CA" in params else self.stroke,
            mask=literal_name(resolve1(params["SMask"])) != "None"
            if "SMask" in params
            else self.mask,
            blend=literal_name(resolve1(params["BM"])) not in ("Normal", "Compatible")
            if "BM" in params
            else self.blend,
        )

    def visible(self, mode: int) -> bool:
        if self.clip is None or self.mask or self.blend:
            return False
        return {0: self.fill, 1: self.stroke, 2: self.fill and self.stroke}.get(mode, False)


class _Device(PDFTextDevice):
    def __init__(self, manager: PDFResourceManager, output: PageText, budget: _Budget):
        super().__init__(manager)
        self.output = output
        self.budget = budget
        self.hidden = False
        self.visibility = _Visibility(output.clip)

    def render_string(self, textstate, seq, ncs, graphicstate):
        self.hidden = not self.visibility.visible(textstate.render)
        if self.visibility.clip is not None and self.visibility.clip != self.output.clip:
            self.output.flush()
            self.output.clip = self.visibility.clip
        if self.hidden:
            self.output.flush()
            self.output.gap("unsupported_part")
        super().render_string(textstate, seq, ncs, graphicstate)

    def render_char(self, matrix, font, fontsize, scaling, rise, cid, ncs, graphicstate):
        self.budget.count()
        width = font.char_width(cid)
        if self.hidden:
            return width * fontsize * scaling
        try:
            text = font.to_unichr(cid)
        except PDFUnicodeNotDefined:
            text = "\ufffd"
        if not text or font.is_vertical():
            text = "\ufffd"
        glyph = LTChar(
            matrix,
            font,
            fontsize,
            scaling,
            rise,
            text,
            width,
            font.char_disp(cid),
            ncs,
            graphicstate,
        )
        self.output.add(glyph)
        return glyph.adv

    def render_image(self, name, stream):
        self.budget.count()
        self.output.flush()
        if self.ctm is None:
            raise ValueError
        visible = self.output.view.clip(apply_matrix_rect(self.ctm, (0, 0, 1, 1)))
        if visible:
            self.output.gap("image_region", visible)

    def paint_path(self, graphicstate, stroke, fill, evenodd, path):
        self.budget.count(len(path))
        if stroke or fill:
            self.output.gap("unsupported_part")


class _Interpreter(PDFPageInterpreter):
    device: _Device

    def __init__(self, manager, device):
        super().__init__(manager, device)
        self.visibility = _Visibility((0, 0, device.output.view.width, device.output.view.height))
        self.saved: list[_Visibility] = []
        self.rectangle = None
        self.tags: list[bool] = []

    def do_q(self):
        self.saved.append(self.visibility)
        super().do_q()

    def do_Q(self):
        if not self.saved:
            raise ValueError
        self.visibility = self.saved.pop()
        super().do_Q()

    def do_re(self, x, y, w, h):
        # Remember the transform at path construction, not the later clip operator.
        simple = not self.curpath
        super().do_re(x, y, w, h)
        self.rectangle = (self.curpath, self.ctm, (x, y, x + w, y + h)) if simple else None

    def do_BDC(self, tag, props):
        self.tags.append(literal_name(tag) == "OC")
        super().do_BDC(tag, props)

    def do_BMC(self, tag):
        self.tags.append(literal_name(tag) == "OC")
        super().do_BMC(tag)

    def do_EMC(self):
        self.tags.pop()
        super().do_EMC()

    def subinterp(self):
        interp = super().subinterp()
        if isinstance(interp, _Interpreter):
            interp.visibility = self.visibility
        return interp

    def execute(self, streams):
        budget = self.device.budget
        check_limit(len(self.parent_stream_ids), 32, "form_depth")
        for obj in streams:
            stream = resolve1(obj)
            if not isinstance(stream, PDFStream):
                raise TypeError
            budget.count()
            # This counter limits work after decoding, not allocation inside the decoder.
            budget.decoded += len(stream.get_data())
            check_limit(budget.decoded, budget.limits.max_expanded_bytes, "max_expanded_bytes")
        super().execute(streams)

    def do_Do(self, xobjid_arg):
        key = literal_name(xobjid_arg)
        obj = resolve1(self.xobjmap.get(key))
        if not isinstance(obj, PDFStream):
            raise TypeError
        kind = literal_name(obj.get("Subtype"))
        parent = self.visibility
        if kind == "Form":
            self.device.output.flush()
            if (
                "BBox" not in obj
                or "Group" in obj
                or "OC" in obj
                or any(self.tags)
                or self.textstate.render != 0
            ):
                self.device.output.gap("unsupported_part")
                return
            matrix = mult_matrix(tuple(resolve1(obj.get("Matrix", MATRIX_IDENTITY))), self.ctm)
            self.visibility = parent.intersect(matrix, resolve1(obj["BBox"]))
        elif kind != "Image" or "Width" not in obj or "Height" not in obj:
            self.device.output.gap("unsupported_part")
            return
        try:
            super().do_Do(xobjid_arg)
        finally:
            self.visibility = parent
            if kind == "Form":
                self.device.output.flush()
            self.device.set_ctm(self.ctm)

    def do_Tf(self, fontid, fontsize):
        if literal_name(fontid) not in self.fontmap:
            raise ValueError
        super().do_Tf(fontid, fontsize)

    def do_TJ(self, seq):
        if self.textstate.font is None:
            raise ValueError
        if self.textstate.render >= 4:
            self.visibility = replace(self.visibility, clip=None)
        self.device.visibility = (
            replace(self.visibility, clip=None) if any(self.tags) else self.visibility
        )
        super().do_TJ(seq)

    def do_W(self):
        if self.rectangle and self.curpath is self.rectangle[0] and len(self.curpath) == 5:
            _, matrix, box = self.rectangle
            self.visibility = self.visibility.intersect(matrix, box)
        else:
            self.visibility = replace(self.visibility, clip=None)
            self.device.output.gap("unsupported_part")
        self.rectangle = None

    def do_W_a(self):
        self.do_W()

    def do_sh(self, name):
        self.device.output.gap("unsupported_part")

    def do_gs(self, name):
        states = resolve1(self.resources.get("ExtGState", {}))
        params = resolve1(states.get(literal_name(name)))
        self.visibility = self.visibility.with_params(params)


def _open(raw: bytes, limits: Limits) -> list[PDFPage]:
    if not raw.rstrip().endswith(b"%%EOF"):
        raise AnchoraError("CORRUPT_INPUT", "pdf")
    try:
        doc = PDFDocument(PDFParser(BytesIO(raw)), fallback=False)
        if doc.encryption is not None:
            raise AnchoraError("ENCRYPTED", "pdf")
        action = resolve1(doc.catalog.get("OpenAction"))
        if "AA" in doc.catalog or (action is not None and not isinstance(action, list)):
            raise AnchoraError("UNSAFE_CONTENT", "pdf")
        names = resolve1(doc.catalog.get("Names", {}))
        if "JavaScript" in names or "EmbeddedFiles" in names:
            raise AnchoraError("UNSAFE_CONTENT", "pdf")
        count = resolve1(resolve1(doc.catalog["Pages"])["Count"])
        if type(count) is not int or count < 1:
            raise ValueError
        check_limit(count, limits.max_pages, "max_pages")
        pages: list[PDFPage] = []
        for page in PDFPage.create_pages(doc):
            check_limit(len(pages) + 1, limits.max_pages, "max_pages")
            if "AA" in page.attrs:
                raise AnchoraError("UNSAFE_CONTENT", "pdf")
            pages.append(page)
        if len(pages) != count:
            raise ValueError
        return pages
    except PDFEncryptionError:
        raise AnchoraError("ENCRYPTED", "pdf") from None
    except _INPUT_ERRORS:
        raise AnchoraError("CORRUPT_INPUT", "pdf") from None


def _page(page: PDFPage, index: int, budget: _Budget, remaining: int) -> PageText:
    view = View.from_page(page)
    output = PageText(index, view, budget.limits, remaining)
    if resolve1(page.annots) or "OCProperties" in page.doc.catalog:
        output.gap("unsupported_part")
    manager = PDFResourceManager(caching=False)
    device = _Device(manager, output, budget)
    _Interpreter(manager, device).render_contents(page.resources, page.contents, ctm=view.matrix)
    output.flush()
    if not output.blocks:
        output.gap("no_text")
    return output


@boundary("pdf", "PARSER_FAILURE")
def read(raw: bytes, limits: Limits) -> dict:
    blocks: list[Block] = []
    units = []
    gaps = []
    budget = _Budget(limits)
    with _private_diagnostics() as warned:
        pages = _open(raw, limits)
        tree_warning = bool(warned)
        for index, page in enumerate(pages, 1):
            uid = f"p{index}"
            warned.clear()
            try:
                output = _page(page, index, budget, limits.max_blocks - len(blocks))
                if warned or tree_warning:
                    output.gap("unit_error")
                page_blocks, issues = output.blocks, output.gaps
            except _INPUT_ERRORS:
                page_blocks, issues = [], [Gap(unit_id=uid, reason="unit_error")]
            blocks.extend(page_blocks)
            gaps.extend(issues)
            units.append(
                Unit(
                    unit_id=uid,
                    kind="pdf_page",
                    index=index,
                    state="unread" if not page_blocks else "partial" if issues else "read",
                )
            )
    producer = Producer(
        package_version=version("anchora"),
        adapter="pdf",
        adapter_version="1",
        dependencies=(("pdfminer.six", version("pdfminer.six")),),
        options=(("coordinates", "visible-top-left-pt"), ("order", "content-stream")),
    )
    return {
        "blocks": tuple(blocks),
        "coverage": Coverage(units=tuple(units), gaps=tuple(gaps)),
        "producer": producer,
        "status": "unreadable" if not blocks else "partial" if gaps else "complete",
    }
