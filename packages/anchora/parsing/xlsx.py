"""Plain cells only. Pair openpyxl values with their original XML coordinates."""

import re
import warnings
from importlib.metadata import version
from io import BytesIO
from pathlib import PurePosixPath
from typing import Literal
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from defusedxml.ElementTree import fromstring
from openpyxl import load_workbook
from openpyxl.utils.cell import coordinate_to_tuple, range_boundaries
from openpyxl.utils.exceptions import InvalidFileException

from ..contracts import Block, Coverage, Gap, Limits, Producer, Unit, XlsxCell
from ..errors import boundary, check_limit
from .office import preflight, reject

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?")


def _sheet_paths(archive: ZipFile) -> list[tuple[str, str]]:
    workbook = fromstring(archive.read("xl/workbook.xml"))
    rels = fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    mapping = {r.attrib["Id"]: r.attrib["Target"] for r in rels}
    if len(mapping) != len(rels):
        reject("CORRUPT_INPUT")
    paths = []
    for sheet in workbook.iter(_NS + "sheet"):
        if sheet.get("state", "visible") != "visible":
            reject("HIDDEN_SHEET")
        target = mapping[sheet.attrib[_RID]]
        path = target[1:] if target.startswith("/") else "xl/" + target
        if PurePosixPath(path).parent.as_posix() != "xl/worksheets":
            reject("UNSUPPORTED_FORMAT")
        paths.append((sheet.attrib["name"], path))
    if not paths or len({path for _, path in paths}) != len(paths):
        reject("CORRUPT_INPUT")
    return paths


def _check_size(row: int, col: int, limits: Limits) -> None:
    check_limit(row, limits.max_rows, "max_rows")
    check_limit(col, limits.max_columns, "max_columns")


def _inspect(root, limits: Limits, remaining: int):
    """Count physical input nodes, never inferred empty cells in sparse rows."""
    if root.tag != _NS + "worksheet":
        reject("CORRUPT_INPUT")
    if root.find(".//" + _NS + "f") is not None:
        reject("FORMULA")
    dim = root.find(_NS + "dimension")
    if dim is not None:
        _, _, column, row = range_boundaries(dim.attrib["ref"])
        _check_size(row, column, limits)
    nodes = sum(1 for n in root.iter() if n.tag in (_NS + "row", _NS + "c"))
    check_limit(nodes, remaining, "max_nodes")
    rows = cols = 0
    cells = {}
    for row_node in root.iter(_NS + "row"):
        row = int(row_node.attrib["r"])
        if row <= rows:
            reject("CORRUPT_INPUT")
        rows = row
        _check_size(row, 1, limits)
        previous = 0
        for node in row_node.findall(_NS + "c"):
            address = node.attrib["r"]
            actual, col = coordinate_to_tuple(address)
            _check_size(actual, col, limits)
            if actual != row or col <= previous or address in cells:
                reject("CORRUPT_INPUT")
            previous = col
            cols = max(cols, col)
            cells[address] = node
    if len(cells) != sum(1 for _ in root.iter(_NS + "c")):
        reject("CORRUPT_INPUT")
    return nodes, rows, cols, cells


def _conditional_ranges(root):
    """Conservatively exclude every affected cell, without evaluating rules."""
    ranges: list[tuple[int, int, int, int]] = []
    for rule in root.iter():
        if rule.tag.rsplit("}", 1)[-1] != "conditionalFormatting":
            continue
        refs = rule.get("sqref", "").split()
        if not refs or len(ranges) + len(refs) > 256:
            return None
        for ref in refs:
            try:
                x, y, right, bottom = range_boundaries(ref)
            except ValueError:
                return None
            if None in (x, y, right, bottom) or right < x or bottom < y:
                return None
            ranges.append((x, y, right, bottom))
    return ranges


def _sheet(ws, root, limits: Limits, unit_id: str, blocks: list[Block], remaining: int):
    nodes, rows, cols, cells = _inspect(root, limits, remaining)
    gaps = []
    # Merged layouts and hidden axes can change the interpretation of every row.
    if root.find(_NS + "mergeCells") is not None or any(
        n.get("hidden", "0") not in ("0", "false")
        or n.get("zeroHeight", "0") not in ("0", "false")
        or any(
            float(n.get(k, "1")) <= 0
            for k in ("ht", "width", "defaultRowHeight", "defaultColWidth")
        )
        for n in root.iter()
        if n.tag in (_NS + "row", _NS + "col", _NS + "sheetFormatPr")
    ):
        return nodes, [Gap(unit_id=unit_id, reason="complex_table")]
    conditional = _conditional_ranges(root)
    if conditional is None or any(
        n.tag == _NS + "col"
        and n.get("style", "0") != "0"
        or n.tag == _NS + "row"
        and n.get("s", "0") != "0"
        for n in root.iter()
    ):
        # Row/column formats can be inherited without an explicit cell style.
        return nodes, [Gap(unit_id=unit_id, reason="unsupported_formatting")]
    if any(
        n.tag in {_NS + "drawing", _NS + "legacyDrawing", _NS + "picture", _NS + "headerFooter"}
        for n in root
    ):
        gaps.append(Gap(unit_id=unit_id, reason="unsupported_part"))
    if not cells:
        return nodes, gaps
    for row in ws.iter_rows(min_row=1, min_col=1, max_row=rows, max_col=cols):
        for cell in row:
            if not hasattr(cell, "coordinate"):
                continue
            address = cell.coordinate
            node = cells.pop(address)
            if cell.data_type == "f":
                reject("FORMULA")
            if cell.value is None:
                if node.findtext(_NS + "v") or node.find(_NS + "is") is not None:
                    gaps.append(Gap(unit_id=unit_id, reason="unit_error", region=address))
                continue
            numeric = cell.data_type == "n"
            text = node.findtext(_NS + "v") if numeric else cell.value
            if (
                cell.number_format not in ("General", "@")
                or not isinstance(text, str)
                or cell.data_type not in ("s", "n")
                or (numeric and not _NUMBER.fullmatch(text))
                or any(
                    x <= cell.column <= right and y <= cell.row <= bottom
                    for x, y, right, bottom in conditional
                )
            ):
                gaps.append(Gap(unit_id=unit_id, reason="unsupported_formatting", region=address))
                continue
            if not text.strip():
                continue
            check_limit(len(text), limits.max_chars, "max_chars")
            check_limit(len(blocks) + 1, limits.max_blocks, "max_blocks")
            loc = XlsxCell(
                sheet=ws.title, address=address, value_kind="number" if numeric else "text"
            )
            blocks.append(
                Block(unit_id=unit_id, block_id=f"{unit_id}.{address}", locator=loc, text=text)
            )
    if cells:
        reject("CORRUPT_INPUT")
    return nodes, gaps


@boundary("xlsx", "PARSER_FAILURE")
def read(raw: bytes, limits: Limits) -> dict:
    blocks: list[Block] = []
    units = []
    gaps = []
    remaining = limits.max_nodes
    try:
        with ZipFile(BytesIO(raw)) as archive, warnings.catch_warnings():
            # openpyxl may interpolate file content into a warning. Fail closed.
            warnings.filterwarnings("error", module=r"openpyxl(\.|$)")
            preflight(archive, limits, "xlsx")
            paths = _sheet_paths(archive)
            book = load_workbook(BytesIO(raw), read_only=True, data_only=False, keep_links=False)
            try:
                if book.sheetnames != [name for name, _ in paths]:
                    reject("CORRUPT_INPUT")
                for i, (name, path) in enumerate(paths, 1):
                    unit_id = f"s{i}"
                    before = len(blocks)
                    nodes, issues = _sheet(
                        book[name],
                        fromstring(archive.read(path)),
                        limits,
                        unit_id,
                        blocks,
                        remaining,
                    )
                    remaining -= nodes
                    gaps.extend(issues)
                    state: Literal["unread", "empty", "partial", "read"]
                    if len(blocks) == before:
                        state = "unread" if issues else "empty"
                    else:
                        state = "partial" if issues else "read"
                    units.append(
                        Unit(unit_id=unit_id, kind="xlsx_sheet", index=i, sheet=name, state=state)
                    )
            finally:
                book.close()
    except (BadZipFile, KeyError, ValueError, IndexError, ParseError, InvalidFileException):
        reject("CORRUPT_INPUT")
    except Warning:
        reject("UNSUPPORTED_FORMAT")
    producer = Producer(
        package_version=version("anchora"),
        adapter="xlsx",
        adapter_version="2",
        dependencies=tuple((k, version(k)) for k in ("defusedxml", "et-xmlfile", "openpyxl")),
        options=(("data_only", "false"), ("read_only", "true")),
    )
    return {
        "blocks": tuple(blocks),
        "coverage": Coverage(units=tuple(units), gaps=tuple(gaps)),
        "producer": producer,
        "status": "unreadable" if not blocks else "partial" if gaps else "complete",
    }
