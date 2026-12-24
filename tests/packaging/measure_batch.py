"""Synthetic, single-process timing. Do not use as a production throughput estimate."""

from io import BytesIO
from statistics import median
from time import perf_counter
from zipfile import ZIP_STORED, ZipFile

import anchora as a
from openpyxl import Workbook


def sample():
    # Pad an XML comment, not cell text. The valid package is exactly 5 MiB.
    book = Workbook()
    for n in range(200):
        book.active.append([f"sample {n}"])
    buf = BytesIO()
    book.save(buf)
    with ZipFile(buf) as source:
        parts = {name: source.read(name) for name in source.namelist()}

    def build():
        out = BytesIO()
        with ZipFile(out, "w", compression=ZIP_STORED) as z:
            for name, content in parts.items():
                z.writestr(name, content)
        return out.getvalue()

    parts["docProps/core.xml"] += (
        b"<!--" + b" " * (a.Limits().max_bytes - len(build()) - 7) + b"-->"
    )
    raw = build()
    assert len(raw) == a.Limits().max_bytes
    return raw


def benchmark():
    raw = sample()
    version = a.register(scope_id="demo", document_id="d", version_id="v", format="xlsx", raw=raw)
    snapshot = a.parse(scope_id="demo", version=version, raw=raw, parse_id="p")
    args = {"scope_id": "demo", "version": version, "raw": raw, "snapshot": snapshot}
    evidence = [
        a.cite(
            **args,
            evidence_id=f"e{i}",
            selection=a.Selection(
                version_id="v", parse_id="p", block_id=b.block_id, start=0, end=len(b.text)
            ),
        )
        for i, b in enumerate(snapshot.blocks)
    ]
    assert len(evidence) == 200
    for count in (1, 20, 200):
        batches = []
        for _ in range(5):
            start = perf_counter()
            for item in evidence[:count]:
                result = a.verify(**args, evidence=item)
                assert result.status == "matched"
            batches.append(1000 * (perf_counter() - start))
        print(f"{count} verifications, 5 MiB, median of 5 batches: {median(batches):.2f} ms")


if __name__ == "__main__":
    benchmark()
