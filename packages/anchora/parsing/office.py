"""Inspect OPC parts in memory before handing bytes to an Office adapter."""

from pathlib import PurePosixPath
from urllib.parse import unquote
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from ..contracts import Limits
from ..errors import AnchoraError, check_limit

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_MAIN = {
    "xlsx": ("xl/workbook.xml", "spreadsheetml.sheet"),
    "docx": ("word/document.xml", "wordprocessingml.document"),
}
_REVISION = {
    "ins",
    "del",
    "delText",
    "delInstrText",
    "cellIns",
    "cellDel",
    "cellMerge",
    "numberingChange",
    "moveFrom",
    "moveTo",
    "moveFromRangeStart",
    "moveFromRangeEnd",
    "moveToRangeStart",
    "moveToRangeEnd",
    "conflictIns",
    "conflictDel",
    "tblGridChange",
    "tblPrExChange",
}


def reject(code: str = "UNSAFE_CONTENT") -> None:
    raise AnchoraError(code, "preflight")


def _relationship(path, rel):
    target = unquote(rel.get("Target", ""))
    kind = rel.get("Type", "").rsplit("/", 1)[-1]
    if (
        rel.tag != _REL + "Relationship"
        or not target
        or target != target.strip()
        or rel.get("TargetMode", "Internal") != "Internal"
        or "\\" in target
        or ":" in target
        or target.startswith("//")
        or kind.lower()
        in {
            "oleobject",
            "package",
            "vbaproject",
            "attachedtemplate",
            "externallink",
            "control",
            "afchunk",
        }
    ):
        reject()
    base = [] if target.startswith("/") else list(PurePosixPath(path).parent.parent.parts)
    for part in target.split("/"):
        if part == "..":
            if not base:
                reject()
            base.pop()
        elif part not in ("", "."):
            base.append(part)
    return kind, "/".join(base)


def preflight(archive: ZipFile, limits: Limits, fmt: str) -> list[str]:
    """Return additional Word stories (never follow external relationships)."""
    parts = archive.infolist()
    check_limit(len(parts), limits.max_parts, "max_parts")
    check_limit(sum(p.file_size for p in parts), limits.max_expanded_bytes, "max_expanded_bytes")
    seen: set[str] = set()
    total = nodes = 0
    main, subtype = _MAIN[fmt]
    if main not in archive.namelist():
        if any(path in archive.namelist() for path, _ in _MAIN.values()):
            reject("FORMAT_MISMATCH")
        reject("CORRUPT_INPUT")
    roots = []
    stories: dict[str, None] = {}
    contents = {}
    for part in parts:
        name = unquote(part.filename).casefold()
        if part.flag_bits & 1:
            reject("ENCRYPTED")
        if (
            part.orig_filename != part.filename
            or name in seen
            or part.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
            or set(name.rstrip("/").split("/")) & {".", "..", ""}
            or any(
                s in name
                for s in (
                    "\\",
                    ":",
                    "vba",
                    "embeddings/",
                    "externallinks/",
                    "activex/",
                    "connections.xml",
                )
            )
        ):
            reject()
        seen.add(name)
        data = archive.read(part)
        if len(data) != part.file_size:
            reject("CORRUPT_INPUT")
        total += len(data)
        check_limit(total, limits.max_expanded_bytes, "max_expanded_bytes")
        if not name.endswith((".xml", ".rels", ".vml")):
            continue
        try:
            root = fromstring(data, forbid_dtd=True)
        except DefusedXmlException:
            reject()
        if name.endswith(".rels"):
            if root.tag != _REL + "Relationships" or len({r.get("Id") for r in root}) != len(root):
                reject("CORRUPT_INPUT")
            for rel in root:
                kind, target = _relationship(name, rel)
                if name == "_rels/.rels" and kind == "officeDocument":
                    roots.append(target)
                if fmt == "docx" and kind in {
                    "header",
                    "footer",
                    "footnotes",
                    "endnotes",
                    "comments",
                    "glossaryDocument",
                }:
                    stories[target] = None
                if kind == "styles" and fmt == "docx" and target != "word/styles.xml":
                    reject("UNSUPPORTED_FORMAT")
        elif name == "[content_types].xml":
            for node in root:
                content = node.get("ContentType", "").lower()
                if any(
                    x in content for x in ("macroenabled", "vbaproject", "oleobject", "activex")
                ):
                    reject()
                path = node.get("PartName")
                if path:
                    if path in contents:
                        reject()
                    contents[path] = content
        elif fmt == "docx":
            if root.tag in {W + "hdr", W + "ftr", W + "comments", W + "footnotes", W + "endnotes"}:
                stories[part.filename] = None
            for element in root.iter():
                tag = element.tag
                local = tag.rsplit("}", 1)[-1]
                if tag in {W + "p", W + "tr", W + "tc"}:
                    nodes += 1
                    check_limit(nodes, limits.max_nodes, "max_nodes")
                if (tag.startswith(W) or "/word/" in tag or "wordprocessingml" in tag) and (
                    local in _REVISION
                    or local.endswith("PrChange")
                    or local.startswith("customXml")
                    and "Range" in local
                ):
                    reject("UNRESOLVED_REVISION")
                if tag in {W + "object", W + "altChunk"}:
                    reject()
    if "/" + main not in contents:
        reject("CORRUPT_INPUT")
    if (
        contents.get("/" + main)
        != f"application/vnd.openxmlformats-officedocument.{subtype}.main+xml"
    ):
        reject("FORMAT_MISMATCH")
    if roots != [main]:
        reject("CORRUPT_INPUT")
    return list(stories)
