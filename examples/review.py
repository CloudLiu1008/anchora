"""Two synthetic consumers of the same wheel. No credentials or external services."""

import json
import re
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from anchora import parse, register
from anchora.extraction import Policy, Source, retrieve
from anchora.runtime import Ledger
from anchora.workflow import Plan


def inspection(method, value):
    from openpyxl import Workbook

    buf = BytesIO()
    book = Workbook()
    book.active.append(["Synthetic measurement", "Not selected"])
    book.active.append([f"method: {method}", f"width: {value}"])
    book.save(buf)
    return buf.getvalue()


def quotation(pack, price):
    from docx import Document

    buf = BytesIO()
    doc = Document()
    doc.add_paragraph("Unrelated terms")
    doc.add_paragraph(f"pack: {pack}")
    doc.add_paragraph(f"price: {price}")
    doc.save(buf)
    return buf.getvalue()


def local(request):
    """Conservative baseline for labelled cells or paragraphs. Omit ambiguous fields."""
    rows = []
    for field in request["fields"]:
        prefix = field + ": "
        hits = [b for b in request["blocks"] if b["text"].startswith(prefix)]
        if len(hits) == 1:
            b = hits[0]
            rows.append(
                {
                    "field": field,
                    "block_id": b["block_id"],
                    "start": len(prefix),
                    "end": len(b["text"]),
                    "value": b["text"][len(prefix) :],
                }
            )
    return {"finish_reason": "stop", "items": rows}


def inspect_width(values):
    # Consumer-owned method and tolerance. No unit conversion.
    if values["method"] != "M1" or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)? mm", values["width"]):
        return "hold"
    return "within_limit" if Decimal(values["width"][:-3]) <= Decimal("0.10") else "over_limit"


def price_for_pack(values):
    # Consumer-owned pack and tax basis. A gift or a different pack needs manual review.
    if values["pack"] != "50 ml" or not re.fullmatch(
        r"[0-9]+\.[0-9]{2} CNY incl tax", values["price"]
    ):
        return "hold"
    return "comparable"


def evaluate(root: Path):
    # Inputs, expected literal outputs and expected routing are fixed independently of extraction.
    cases = [
        ("qa", "M1", "0.08 mm", "within_limit"),
        ("qa", "M1", "0.8 mm", "over_limit"),
        ("qa", "M2", "0.08 mm", "hold"),
        ("qa", "M1", "0.10 mm", "within_limit"),
        ("buy", "50 ml", "32.00 CNY incl tax", "comparable"),
        ("buy", "50 ml + gift", "32.00 CNY incl tax", "hold"),
        ("buy", "50 ml", "32.00 CNY excl tax", "hold"),
        ("buy", "150 ml", "32.00 CNY incl tax", "hold"),
    ]
    db = Ledger(root / "runs.db")
    receipt_dir = root / "receipts"
    receipt_dir.mkdir()

    def store(digest, body):
        (receipt_dir / digest).write_bytes(body)

    scores = {
        "cases": 0,
        "exact_fields": 0,
        "positions": 0,
        "decisions": 0,
        "unrelated_blocks": 0,
        "bad_accepts": 0,
        "verified_receipts": 0,
        "provider_calls": 0,
    }
    for index, (scope, first, second, expected) in enumerate(cases):
        if scope == "qa":
            fmt, make, fields, judge = "xlsx", inspection, ("method", "width"), inspect_width
        else:
            fmt, make, fields, judge = "docx", quotation, ("pack", "price"), price_for_pack
        raw = make(first, second)
        key = f"input-{index}"
        version = register(scope_id=scope, document_id=key, version_id=key, format=fmt, raw=raw)
        snapshot = parse(scope_id=scope, version=version, raw=raw, parse_id=f"parse-{index}")
        source = Source(version=version, snapshot=snapshot, raw=raw)
        blocks = retrieve(scope_id=scope, source=source, query=" ".join(fields))
        scores["unrelated_blocks"] += sum(
            not b.text.startswith(tuple(f + ": " for f in fields)) for b in blocks
        )
        policy = Policy(policy_id=scope, revision="1", fields=fields)
        plan = Plan(source, policy, blocks, "local-labelled-v1")
        run = db.submit(scope=scope, subject=key, key=key, inputs=plan.digest(scope))
        ticket, result = plan.execute(
            db, scope=scope, run_id=run.run_id, provider=local, local=True, store=store
        )
        scores["cases"] += 1
        scores["provider_calls"] += result.usage.calls
        if ticket.state != "review":
            continue
        gold = dict(zip(fields, (first, second), strict=True))
        values = {i.field: i.value for i in result.items}
        scores["exact_fields"] += sum(gold.get(k) == v for k, v in values.items())
        for i, item in enumerate(result.items):
            loc = item.evidence.locator
            scores["positions"] += int(
                loc.address == ("A2", "B2")[i] if fmt == "xlsx" else loc.body_index == i + 2
            )
        route = judge(values)
        scores["decisions"] += int(route == expected)
        # Fixed synthetic reviewer decisions. Real applications request a human decision.
        fresh = Ledger(root / "runs.db")
        decision = plan.review(
            fresh,
            scope=scope,
            ticket=ticket,
            payload=(receipt_dir / ticket.result).read_bytes(),
            actor="simulated-reviewer",
            accept=route in ("within_limit", "comparable"),
        )
        scores["verified_receipts"] += 1
        scores["bad_accepts"] += int(
            decision.state == "accepted" and expected not in ("within_limit", "comparable")
        )
    return scores


if __name__ == "__main__":
    with TemporaryDirectory() as work:
        scores = evaluate(Path(work))
        print(json.dumps(scores, sort_keys=True))
        if scores != {
            "cases": 8,
            "exact_fields": 16,
            "positions": 16,
            "decisions": 8,
            "unrelated_blocks": 0,
            "bad_accepts": 0,
            "verified_receipts": 8,
            "provider_calls": 8,
        }:
            raise SystemExit(1)
