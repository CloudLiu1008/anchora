import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from anchora import AnchoraError, load_record
from anchora.extraction import Policy, Source, chat_provider, retrieve
from anchora.runtime import Ledger
from anchora.workflow import Plan

ROOT = Path(__file__).parent / "fixtures/a1"


def plan(name="x2.xlsx", query="GB"):
    base = ROOT / "archives" / name
    src = Source(
        version=load_record((base / "version.json").read_bytes()),
        snapshot=load_record((base / "snapshot.json").read_bytes()),
        raw=(ROOT / name).read_bytes(),
    )
    return Plan(
        src,
        Policy(policy_id="terms", revision="1", fields=("value",)),
        retrieve(scope_id="demo", source=src, query=query),
        "v1",
    )


def answer(req):
    b = req["blocks"][0]
    return {
        "finish_reason": "stop",
        "items": [
            {
                "field": "value",
                "value": b["text"],
                "block_id": b["block_id"],
                "start": 0,
                "end": len(b["text"]),
            }
        ],
    }


def start(tmp_path, p):
    db = Ledger(tmp_path / "run.db")
    t = db.submit(scope="demo", subject="report", key="test", inputs=p.digest("demo"), budget=100)
    return db, t


def test_real_receipt(tmp_path):
    p = plan()
    db, t = start(tmp_path, p)
    artifacts = {}
    r, answer1 = p.execute(
        db, scope="demo", run_id=t.run_id, provider=answer, local=True, store=artifacts.__setitem__
    )
    assert r.state == "review" and answer1.items[0].value == "32 GB"
    args = {
        "scope": "demo",
        "ticket": r,
        "payload": artifacts[r.result],
        "actor": "owner",
        "accept": True,
    }
    with pytest.raises(AnchoraError, match="RECEIPT_MISMATCH"):
        p.review(db, **(args | {"payload": args["payload"] + b" "}))
    with pytest.raises(AnchoraError, match="PLAN_MISMATCH"):
        plan("x1.xlsx").review(db, **args)
    with pytest.raises(AnchoraError, match="UNVERIFIED"):
        replace(p, source=replace(p.source, raw=b"modified")).review(db, **args)
    reopened = Ledger(tmp_path / "run.db")
    assert plan().review(reopened, **args).state == "accepted"
    with pytest.raises(AnchoraError, match="STALE_RUN"):
        p.review(db, **args)


def test_incomplete_source_never_reviewable(tmp_path):
    p = plan("mixed.pdf", "Battery")
    db, t = start(tmp_path, p)
    r, a = p.execute(
        db,
        scope="demo",
        run_id=t.run_id,
        provider=answer,
        local=True,
        store=lambda *_: pytest.fail("partial receipt"),
    )
    assert a.status == "partial" and r.state == "cancelled"


@pytest.mark.parametrize(
    "charge,state", [(85, "review"), (95, "over_budget"), (None, "dispatched")]
)
def test_metered_adapter(tmp_path, charge, state):
    p = plan()
    db, t = start(tmp_path, p)
    artifacts = {}

    def client(**kwargs):
        assert db.get("demo", t.run_id).reserved == 90
        req = json.loads(kwargs["messages"][-1]["content"])
        msg = SimpleNamespace(content=json.dumps({"items": answer(req)["items"]}))
        usage = (
            None if charge is None else SimpleNamespace(total_tokens=charge, completion_tokens=45)
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=usage
        )

    provider = chat_provider(create=client, model="mock")
    for cost in (0, 101, None):
        with pytest.raises(AnchoraError, match="BUDGET_REQUIRED"):
            p.execute(
                db,
                scope="demo",
                run_id=t.run_id,
                provider=provider,
                store=artifacts.__setitem__,
                reserve_tokens=cost,
            )
    r, _ = p.execute(
        db,
        scope="demo",
        run_id=t.run_id,
        provider=provider,
        store=artifacts.__setitem__,
        reserve_tokens=90,
    )
    assert r.state == state and r.spent == (charge or 0)
    if state == "over_budget":
        assert not artifacts and r.result is None
    if charge is None:
        assert not artifacts and r.reserved == 90


def test_provider_timeout_cannot_duplicate_charge(tmp_path):
    p = plan()
    db, t = start(tmp_path, p)

    def timeout(_):
        raise TimeoutError("confidential")

    r, answer1 = p.execute(
        db,
        scope="demo",
        run_id=t.run_id,
        provider=timeout,
        reserve_tokens=50,
        store=lambda *_: pytest.fail(),
    )
    assert r.state == "dispatched" and answer1.status == "failed"
    with pytest.raises(AnchoraError, match="RECONCILE_REQUIRED"):
        p.execute(
            db,
            scope="demo",
            run_id=t.run_id,
            provider=timeout,
            reserve_tokens=50,
            store=lambda *_: pytest.fail(),
        )


def test_no_replay_after_adapter_change(tmp_path):
    p = plan()
    db, t = start(tmp_path, p)
    with pytest.raises(AnchoraError, match="PLAN_MISMATCH"):
        replace(p, adapter_revision="other").execute(
            db,
            scope="demo",
            run_id=t.run_id,
            provider=answer,
            local=True,
            store=lambda *_: pytest.fail(),
        )
    assert db.get("demo", t.run_id).state == "queued"


def test_host_storage_failure_does_not_leak_or_approve(tmp_path):
    p = plan()
    db, t = start(tmp_path, p)

    def broken(*_):
        raise AnchoraError("secret", "private")

    with pytest.raises(AnchoraError, match="STORAGE_FAILED") as err:
        p.execute(db, scope="demo", run_id=t.run_id, provider=answer, local=True, store=broken)
    assert err.value.__context__ is None and "secret" not in str(err.value)
    assert db.get("demo", t.run_id).state == "running"


@pytest.mark.parametrize(
    ("finish", "body", "total", "reason"),
    [
        ("length", None, 71, "TRUNCATED"),
        ("content_filter", None, 91, "REFUSED"),
        ("stop", None, 70, "INVALID_RESPONSE"),
        ("stop", "{}", 0, "INVALID_RESPONSE"),
        ("stop", None, None, "INVALID_RESPONSE"),
        ("stop", None, True, "INVALID_RESPONSE"),
    ],
)
def test_failed_chat_accounts_for_valid_usage(tmp_path, finish, body, total, reason):
    p = plan()
    db, t = start(tmp_path, p)

    def client(**kwargs):
        usage = None if total is None else SimpleNamespace(total_tokens=total, completion_tokens=0)
        choice = SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=body))
        return SimpleNamespace(choices=[choice], usage=usage)

    r, a = p.execute(
        db,
        scope="demo",
        run_id=t.run_id,
        provider=chat_provider(create=client, model="mock"),
        reserve_tokens=90,
        store=lambda *_: pytest.fail("no failed receipt"),
    )
    assert a.reason == reason and not a.items
    if type(total) is int:
        assert a.usage.total_tokens == total
        assert r.state == ("over_budget" if total > 90 else "failed")
        assert r.spent == total and not r.reserved
    else:
        assert r.state == "dispatched" and r.reserved == 90 and a.usage.total_tokens is None
