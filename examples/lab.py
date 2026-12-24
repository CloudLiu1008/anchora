"""Independent QA application. All data is synthetic and vanishes on exit."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from anchora import AnchoraError, register
from anchora.access import Registry
from anchora.extraction import Policy, Source, retrieve
from anchora.isolation import parse_isolated
from anchora.workflow import Applicability, Plan
from openpyxl import Workbook


def local(request):
    (block,) = request["blocks"]
    return {
        "finish_reason": "stop",
        "items": [
            {
                "field": "reading",
                "value": block["text"],
                "start": 0,
                "end": len(block["text"]),
                "block_id": block["block_id"],
            }
        ],
    }


def main(folder):
    book = Workbook()
    book.active.append(["Part X", "Reading"])
    book.active.append(["Batch 203", "0.07 mm"])
    buf = BytesIO()
    book.save(buf)
    raw = buf.getvalue()
    scope = "lab"
    version = register(
        scope_id=scope, document_id="specimen", version_id="report3", format="xlsx", raw=raw
    )
    snap = parse_isolated(scope_id=scope, version=version, raw=raw, parse_id="lab3")
    src = Source(version=version, snapshot=snap, raw=raw)
    hits = retrieve(scope_id=scope, source=src, query="mm")
    assert len(hits) == 1 and hits[0].locator.address == "B2"
    policy = Policy(
        policy_id="qa", revision="1", fields=("reading",), whole_block_fields=("reading",)
    )
    # In a real host, read the approved revision and purpose from a trusted register.
    register_entry = ("lab", "report3", "qa", "published")

    def eligible(source, rule):
        return (
            source.version.scope_id,
            source.version.version_id,
            rule.policy_id,
            "published",
        ) == register_entry

    plan = Plan(src, policy, hits, "deterministic-v1", Applicability("register-v1", eligible))
    db = folder / "review.db"
    admin = Registry(db)
    admin.grant(scope, "extractor", "worker")
    admin.grant(scope, "sam", "reviewer")
    worker = admin.session(scope, "extractor")
    task = worker.submit(scope=scope, subject="sample", key="r3", inputs=plan.digest(scope))
    ticket, result = plan.execute(
        worker, scope=scope, run_id=task.run_id, local=True, provider=local
    )
    assert result.items[0].value == "0.07 mm" and ticket.state == "review"
    sam = Registry(db).session(scope, "sam")
    payload = sam.receipt(scope, ticket)
    admin.revoke(scope, "sam")
    try:
        plan.review(sam, scope=scope, ticket=ticket, actor="sam", payload=payload, accept=True)
    except AnchoraError as error:
        assert error.code == "ACCESS_DENIED"
    else:
        raise AssertionError("revoked approval")
    admin.grant(scope, "alex", "reviewer")
    alex = admin.session(scope, "alex")
    # Simulate a reviewer approving the located reading, not product compliance.
    accepted = plan.review(
        alex,
        scope=scope,
        ticket=ticket,
        payload=alex.receipt(scope, ticket),
        actor="alex",
        accept=True,
    )
    assert accepted.state == "accepted"
    assert alex.history(scope, ticket.run_id)[-1].actor == "alex"
    print("Lab: B2 verified, revoked decision blocked, new reviewer recorded")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        main(Path(tmp))
