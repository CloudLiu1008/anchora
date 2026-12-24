"""Read only preflighted Word XML. Never resolve package links or expand merged cells."""

from importlib.metadata import version
from io import BytesIO
from typing import Literal
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from docx.oxml import parse_xml
from lxml.etree import XMLSyntaxError

from ..contracts import Block, Coverage, DocxCell, DocxParagraph, Gap, Limits, Producer, Unit
from ..errors import boundary, check_limit
from .office import W, preflight, reject

_HIDE = {W + n for n in ("vanish", "webHidden", "specVanish", "hidden")}
_STYLE = {W + n for n in ("rStyle", "pStyle", "tblStyle")}
_IMAGE = {W + n for n in ("drawing", "pict")}
_RUN = {W + n for n in ("rPr", "t", "tab", "br", "cr", "noBreakHyphen", "lastRenderedPageBreak")}
_PARA = {W + n for n in ("pPr", "r", "hyperlink", "bookmarkStart", "bookmarkEnd", "proofErr")}


def _hidden(node):
    return any(
        n.tag in _HIDE and n.get(W + "val", "1") not in ("0", "false", "off") for n in node.iter()
    )


def _value(node, name):
    item = node.find(W + name)
    return item.get(W + "val") if item is not None else None


def _outline(node):
    value = _value(node, "pPr/" + W + "outlineLvl")
    return int(value) if value is not None else None


class Styles:
    def __init__(self, archive):
        self.rules: dict[str, tuple[bool, int | None, str | None]] = {}
        self.defaults = set()
        self.hide_all = False
        if "word/styles.xml" not in archive.namelist():
            return
        root = parse_xml(archive.read("word/styles.xml"))
        if root.tag != W + "styles":
            reject("CORRUPT_INPUT")
        self.hide_all = any(_hidden(n) for n in root.findall(W + "docDefaults"))
        for style in root.findall(W + "style"):
            key = style.get(W + "styleId")
            if not key or key in self.rules:
                reject("CORRUPT_INPUT")
            self.rules[key] = (_hidden(style), _outline(style), _value(style, "basedOn"))
            if style.get(W + "default") in ("1", "true", "on"):
                self.defaults.add(key)

    def resolve(self, key):
        visited: set[str] = set()
        level = None
        while key:
            if key in visited or len(visited) >= 64:
                return True, None
            visited.add(key)
            hidden, outline, key = self.rules.get(key, (False, None, None))
            if hidden:
                return True, None
            if level is None:
                level = outline
        return False, level

    def hidden(self, node):
        keys = {n.get(W + "val") for n in node.iter() if n.tag in _STYLE}
        return (
            self.hide_all
            or _hidden(node)
            or any(self.resolve(key)[0] for key in keys | self.defaults)
        )

    def level(self, p):
        outline = _outline(p)
        if outline is None:
            outline = self.resolve(_value(p, "pPr/" + W + "pStyle"))[1]
        return outline if outline is not None and 0 <= outline <= 8 else None


def _simple_rows(table):
    if any(
        n.tag in {W + "vMerge", W + "hMerge", W + "gridBefore", W + "gridAfter"}
        or n.tag == W + "gridSpan"
        and n.get(W + "val") != "1"
        for n in table.iter()
    ):
        return None
    if any(n.tag not in {W + "tblPr", W + "tblGrid", W + "tr"} for n in table):
        return None
    rows = table.findall(W + "tr")
    width = len(table.findall(W + "tblGrid/" + W + "gridCol"))
    grid = []
    for tr in rows:
        cells = tr.findall(W + "tc")
        width = width or len(cells)
        if (
            not cells
            or len(cells) != width
            or any(n.tag not in {W + "trPr", W + "tc", W + "tblPrEx"} for n in tr)
        ):
            return None
        if any(
            tc.find(W + "p") is None or any(n.tag not in {W + "tcPr", W + "p"} for n in tc)
            for tc in cells
        ):
            return None
        grid.append(cells)
    return grid or None


class Reader:
    def __init__(self, styles, limits: Limits):
        self.styles = styles
        self.limits = limits
        self.blocks: list[Block] = []
        self.gaps: list[Gap] = []
        self.units: list[Unit] = []
        self.headings: dict[int, str] = {}
        self.field_depth = 0

    def paragraph(self, p, index, cell=None):
        unit = f"w{index}"
        region = ".".join(map(str, cell)) if cell else None
        level = self.styles.level(p) if not cell else None
        if level is not None:
            self.headings = {k: v for k, v in self.headings.items() if k < level}
        field = bool(self.field_depth)
        for mark in p.iter(W + "fldChar"):
            field = True
            op = mark.get(W + "fldCharType")
            if op == "begin":
                self.field_depth += 1
            elif op == "end":
                self.field_depth = max(0, self.field_depth - 1)
        reason: Literal["unsupported_formatting", "image_region", "unsupported_part"] | None = None
        # CT_P.text silently drops explicit page and column breaks.
        if self.styles.hidden(p) or any(
            n.get(W + "type", "textWrapping") != "textWrapping" for n in p.iter(W + "br")
        ):
            reason = "unsupported_formatting"
        elif any(n.tag == W + "txbxContent" for n in p.iter()):
            reason = "unsupported_part"
        elif any(n.tag in _IMAGE for n in p.iter()):
            reason = "image_region"
        elif (
            field
            or any(n.tag not in _PARA for n in p)
            or any(n.tag != W + "r" for link in p.findall(W + "hyperlink") for n in link)
            or any(n.tag not in _RUN for run in p.iter(W + "r") for n in run)
        ):
            reason = "unsupported_part"
        if reason:
            self.gaps.append(Gap(unit_id=unit, reason=reason, region=region))
            return
        text = p.text
        if not text.strip():
            return
        check_limit(len(text), self.limits.max_chars, "max_chars")
        check_limit(len(self.blocks) + 1, self.limits.max_blocks, "max_blocks")
        if level is not None:
            self.headings[level] = text
        path = tuple(self.headings.values())
        loc: DocxCell | DocxParagraph
        if cell:
            row, col, para = cell
            loc = DocxCell(body_index=index, row=row, column=col, paragraph=para, heading_path=path)
        else:
            loc = DocxParagraph(body_index=index, heading_path=path)
        self.blocks.append(
            Block(unit_id=unit, block_id=f"{unit}.{region or 'p'}", locator=loc, text=text)
        )

    def body_unit(self, node, index):
        unit = f"w{index}"
        if node.tag == W + "p":
            self.paragraph(node, index)
            return
        grid = _simple_rows(node)
        if grid is None:
            self.gaps.append(Gap(unit_id=unit, reason="complex_table"))
            return
        # Row and table visibility can depend on a conditional table style.
        if any(
            self.styles.hidden(n)
            for n in node.iter()
            if n.tag in {W + "tblPr", W + "trPr", W + "tcPr", W + "tblPrEx"}
        ):
            self.gaps.append(Gap(unit_id=unit, reason="unsupported_formatting"))
            return
        for row, cells in enumerate(grid, 1):
            for col, tc in enumerate(cells, 1):
                for para, p in enumerate(tc.findall(W + "p"), 1):
                    self.paragraph(p, index, (row, col, para))

    def document(self, body, stories):
        index = 0
        for node in body:
            if node.tag == W + "sectPr" or not isinstance(node.tag, str):
                continue
            if node.tag not in (W + "p", W + "tbl"):
                stories.append("body-extension")
                continue
            index += 1
            unit = f"w{index}"
            before, issues = len(self.blocks), len(self.gaps)
            try:
                self.body_unit(node, index)
            except (ValueError, KeyError, IndexError):
                del self.blocks[before:]
                del self.gaps[issues:]
                self.headings.clear()
                self.gaps.append(Gap(unit_id=unit, reason="unit_error"))
            state: Literal["read", "partial", "empty", "unread"] = (
                ("read" if issues == len(self.gaps) else "partial")
                if before < len(self.blocks)
                else ("empty" if issues == len(self.gaps) else "unread")
            )
            self.units.append(Unit(unit_id=unit, kind="docx_body", index=index, state=state))
        for i, story in enumerate(stories, 1):
            uid = f"part{i}"
            self.units.append(Unit(unit_id=uid, kind="part", index=i, label=story, state="unread"))
            self.gaps.append(Gap(unit_id=uid, reason="unsupported_part"))
        if not self.units:
            self.units.append(Unit(unit_id="unknown", kind="unknown", index=1, state="unread"))
            self.gaps.append(Gap(unit_id="unknown", reason="unknown_extent"))


@boundary("docx", "PARSER_FAILURE")
def read(raw: bytes, limits: Limits) -> dict:
    try:
        with ZipFile(BytesIO(raw)) as archive:
            stories = preflight(archive, limits, "docx")
            root = parse_xml(archive.read("word/document.xml"))
            if root.tag != W + "document" or len(root.findall(W + "body")) != 1:
                reject("CORRUPT_INPUT")
            reader = Reader(Styles(archive), limits)
            reader.document(root.find(W + "body"), stories)
    except (BadZipFile, ParseError, XMLSyntaxError, KeyError, ValueError):
        reject("CORRUPT_INPUT")
    return {
        "blocks": tuple(reader.blocks),
        "coverage": Coverage(units=tuple(reader.units), gaps=tuple(reader.gaps)),
        "status": "unreadable" if not reader.blocks else "partial" if reader.gaps else "complete",
        "producer": Producer(
            package_version=version("anchora"),
            adapter="docx",
            adapter_version="1",
            dependencies=tuple(
                (key, version(key)) for key in ("defusedxml", "lxml", "python-docx")
            ),
            options=(("merged", "skip-table"), ("order", "body")),
        ),
    }
