import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest
from anchora import AnchoraError, Selection, cite, dump_record, load_record
from anchora.access import Registry
from anchora.extraction import Policy, Source, retrieve
from anchora.recovery import recover, snapshot, state
from anchora.runtime import Ledger, fingerprint
from anchora.workflow import Applicability, Plan

FIX = Path(__file__).parent / "fixtures/a1"


def error(code="ACCESS_DENIED"):
    return pytest.raises(AnchoraError, match=code)


def source():
    folder = FIX / "archives/x2.xlsx"
    src = Source(
        version=load_record((folder / "version.json").read_bytes()),
        snapshot=load_record((folder / "snapshot.json").read_bytes()),
        raw=(FIX / "x2.xlsx").read_bytes(),
    )
    return Plan(
        src,
        Policy(policy_id="cell", revision="v1", fields=("memory",), whole_block_fields=("memory",)),
        retrieve(scope_id="demo", source=src, query="GB"),
        "exact",
        Applicability(
            "register1", lambda s, p: s.version.scope_id == "demo" and p.policy_id == "cell"
        ),
    )


def provider(req):
    (block,) = req["blocks"]
    return {
        "finish_reason": "stop",
        "items": [
            {
                "field": "memory",
                "value": block["text"],
                "start": 0,
                "end": len(block["text"]),
                "block_id": block["block_id"],
            }
        ],
    }


@pytest.fixture
def registry(tmp_path):
    admin = Registry(tmp_path / "secure.db")
    for scope in ["demo", "other"]:
        for name, role in [
            ("x", "worker"),
            ("v", "reviewer"),
            ("aud", "reader"),
            ("ops", "operator"),
        ]:
            admin.grant(scope, name, role)
    return admin


def submit(worker, p):
    return worker.submit(scope="demo", subject="lot", inputs=p.digest("demo"), key="first")


def prepared(admin):
    w = admin.session("demo", "x")
    p = source()
    r = submit(w, p)
    ticket, result = p.execute(w, scope="demo", run_id=r.run_id, local=True, provider=provider)
    assert result.status == "complete" and ticket.state == "review"
    return p, ticket


def test_bind_review_to_current_identity_and_receipt(registry):
    p, r = prepared(registry)
    user = registry.session("demo", "v")
    reader = registry.session("demo", "aud")
    body = user.receipt("demo", r)
    assert fingerprint(body) == r.result
    params = {"scope": "demo", "ticket": r, "actor": "v", "accept": True, "payload": body}
    with error():
        p.review(reader, **params)
    with error("PLAN_REQUIRED"):
        user.review("demo", r, actor="v", result=r.result, accept=True)
    with error("ACTOR_MISMATCH"):
        p.review(user, **(params | {"actor": "aud"}))
    with error():
        registry.session("demo", "x").receipt("demo", r)
    with error():
        submit(user, p)
    with error():
        registry.session("other", "v").receipt("demo", r)
    with error("NOT_FOUND"):
        registry.session("other", "v").get("other", r.run_id)
    ok = p.review(user, **params)
    assert ok.state == "accepted" and body == reader.receipt("demo", ok)
    assert [e.actor for e in reader.history("demo", r.run_id)] == ["x", "x", "x", "v"]
    with error("STALE_RUN"):
        reader.receipt("demo", r)


def test_regrant_does_not_revive_tickets(registry):
    p, t = prepared(registry)
    v = registry.session("demo", "v")
    payload = v.receipt("demo", t)
    registry.revoke("demo", "v")
    with error():
        registry.session("demo", "v")
    registry.grant("demo", "v", "reviewer")
    with error():
        v.receipt("demo", t)
    with error():
        p.review(v, scope="demo", ticket=t, actor="v", accept=True, payload=payload)
    assert registry.session("demo", "v").get("demo", t.run_id) == t
    assert "revoke" in [e[2] for e in registry.audit("demo")]


def test_revocation_while_provider_busy_rolls_back_receipt(registry, tmp_path):
    w = registry.session("demo", "x")
    p = source()
    r = submit(w, p)
    gate = Barrier(2, timeout=8)

    def busy(req):
        gate.wait()
        gate.wait()
        return provider(req)

    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(p.execute, w, scope="demo", run_id=r.run_id, provider=busy, local=True)
        gate.wait()
        registry.revoke("demo", "x")
        registry.grant("demo", "x", "worker")
        gate.wait()
        with error():
            task.result()
    fresh = registry.session("demo", "x")
    ticket = fresh.get("demo", r.run_id)
    assert ticket.state == "running"
    with error():
        fresh.finish("demo", ticket, result=fingerprint(b"test"), receipt=b"test")
    with sqlite3.connect(tmp_path / "secure.db") as c:
        assert c.execute("SELECT count(*) FROM anchora_receipts").fetchone() == (0,)
    assert registry.session("demo", "ops").cancel("demo", ticket, actor="ops").state == "cancelled"


def test_managed_store_cannot_switch_to_callback(registry):
    w = registry.session("demo", "x")
    p = source()
    r = submit(w, p)
    with error("STORE_MISMATCH"):
        p.execute(
            w, scope="demo", run_id=r.run_id, local=True, provider=provider, store=lambda *_: None
        )
    assert w.get("demo", r.run_id).state == "queued"


def test_backup_and_retire(registry, tmp_path):
    p, t = prepared(registry)
    old = registry.session("demo", "v")
    backup = registry.backup("demo", t.run_id)
    with sqlite3.connect(tmp_path / "secure.db") as c:
        c.execute("UPDATE anchora_receipts SET body=?", (b"tampered",))
    with error("RECEIPT_UNAVAILABLE"):
        p.review(old, scope="demo", ticket=t, accept=True, actor="v", payload=backup)
    registry.revoke("demo", "v")
    with error("RECEIPT_MISMATCH"):
        registry.restore("demo", t.run_id, b"bad")
    registry.restore("demo", t.run_id, backup)
    assert registry.session("demo", "aud").receipt("demo", t) == backup
    with error():
        old.receipt("demo", t)
    registry.retire("demo")
    with error("SCOPE_RETIRED"):
        registry.grant("demo", "v", "reviewer")
    with error("NOT_FOUND"):
        registry.restore("demo", t.run_id, backup)
    assert not registry.audit("demo")
    with sqlite3.connect(tmp_path / "secure.db") as c:
        for name in ("events", "holders", "runs", "receipts"):
            assert c.execute(f"SELECT count(*) FROM anchora_{name}").fetchone() == (0,)
    assert registry.session("other", "v").pending("other") == ()


def test_uncertain_charge_blocks_retirement(registry):
    w = registry.session("demo", "x")
    r = w.submit(scope="demo", key="pay", subject="doc", inputs=fingerprint(b"test"), budget=10)
    out = w.dispatch("demo", w.claim("demo", r.run_id), reserve=10)
    with error("RECONCILE_REQUIRED"):
        registry.retire("demo")
    registry.revoke("demo", "x")
    with error():
        w.reconcile("demo", out, actor="worker", charge=1)
    op = registry.session("demo", "ops")
    assert op.reconcile("demo", out, actor="ops", charge=7).spent == 7
    registry.retire("demo")


def test_ordinary_handle_cannot_operate_protected_file(tmp_path):
    path = tmp_path / "protected.db"
    before = Ledger(path)
    Registry(path)
    with error():
        before.pending("demo")
    with error():
        Ledger(path).submit(scope="demo", key="test", subject="id", inputs=fingerprint(b"id"))
    path = tmp_path / "plain.db"
    Ledger(path).submit(scope="demo", key="test", subject="id", inputs=fingerprint(b"id"))
    with error("SEPARATE_DATABASE_REQUIRED"):
        Registry(path)


@pytest.mark.parametrize("reason", ["withdrawn", "limit_only", "expired", "example", "unknown"])
def test_host_eligibility_blocks_before_call(registry, reason):
    w = registry.session("demo", "x")
    p = replace(source(), applicability=Applicability("v2", lambda s, r: reason == "published"))
    t = submit(w, p)
    with error("NOT_APPLICABLE"):
        p.execute(w, scope="demo", run_id=t.run_id, local=True, provider=lambda _: pytest.fail())
    assert w.get("demo", t.run_id).state == "queued"


def test_no_downgrade_and_approval_rechecks_status(registry):
    p, t = prepared(registry)
    v = registry.session("demo", "v")
    args = {
        "scope": "demo",
        "ticket": t,
        "payload": v.receipt("demo", t),
        "actor": "v",
        "accept": True,
    }
    with error("PLAN_MISMATCH"):
        replace(p, applicability=None).review(v, **args)
    with error("PLAN_MISMATCH"):
        replace(p, applicability=Applicability("register2", lambda *_: True)).review(v, **args)

    def unavailable(*_):
        raise RuntimeError("confidential")

    stale = replace(p, applicability=Applicability("register1", unavailable))
    with error("NOT_APPLICABLE"):
        stale.review(v, **args)
    assert stale.review(v, **(args | {"accept": False})).state == "rejected"


def test_no_implicit_guard(registry):
    p = replace(source(), applicability=None)
    w = registry.session("demo", "x")
    t = submit(w, p)
    with error("GUARD_REQUIRED"):
        p.execute(w, scope="demo", run_id=t.run_id, local=True, provider=provider)


def test_status_change_during_extraction(registry):
    approval = [True]
    p = replace(source(), applicability=Applicability("current", lambda *_: approval[0]))
    w = registry.session("demo", "x")
    t = submit(w, p)

    def withdraw(req):
        approval[0] = False
        return provider(req)

    with error("NOT_APPLICABLE"):
        p.execute(w, scope="demo", run_id=t.run_id, local=True, provider=withdraw)
    assert w.get("demo", t.run_id).state == "cancelled"


def test_recovery_receipt_and_decision(registry, tmp_path):
    p, r = prepared(registry)
    v = registry.session("demo", "v")
    payload = v.receipt("demo", r)
    stale = snapshot(registry)
    accepted = p.review(v, scope="demo", ticket=r, actor="v", payload=payload, accept=True)
    path = tmp_path / "recovered.db"
    with error("STALE_SNAPSHOT"):
        recover(path, stale, expected=fingerprint(stale), current=lambda: state(registry))
    assert not path.exists()
    good = snapshot(registry)
    registry.revoke("demo", "v")
    recovery = recover(path, good, expected=fingerprint(good), current=lambda: state(registry))
    with error():
        recovery.session("demo", "v")
    recovery.grant("demo", "aud", "reader")
    reader = recovery.session("demo", "aud")
    with error("STALE_RUN"):
        reader.receipt("demo", accepted)
    ticket = reader.get("demo", r.run_id)
    assert ticket.state == "accepted" and reader.receipt("demo", ticket) == payload
    assert [e.action for e in reader.history("demo", r.run_id)][-2:] == ["review", "recover"]
    assert recovery.backup("demo", r.run_id) == payload
    assert state(recovery) != state(registry)


def test_recovery_excludes_retired_receipt_and_audit(registry, tmp_path):
    _, t = prepared(registry)
    before = snapshot(registry)
    registry.retire("demo")
    recovery = recover(
        tmp_path / "clean.db", before, expected=fingerprint(before), current=lambda: state(registry)
    )
    with error("SCOPE_RETIRED"):
        recovery.grant("demo", "v", "reader")
    assert recovery.audit("demo") == ()
    assert recovery.audit("other") == registry.audit("other")
    with sqlite3.connect(tmp_path / "clean.db") as db:
        for table in ("runs", "events", "receipts", "grants", "holders"):
            assert db.execute(f"SELECT count(*) FROM anchora_{table}").fetchone() == (0,)
    with error("NOT_FOUND"):
        recovery.backup("demo", t.run_id)


def test_corrupt_receipt_stops_snapshot(registry, tmp_path):
    prepared(registry)
    with sqlite3.connect(tmp_path / "secure.db") as db:
        db.execute("UPDATE anchora_receipts SET body=X'00'")
    with error("INVALID_REGISTRY"):
        snapshot(registry)


def test_cancelled_review_remains_unavailable_after_recovery(registry, tmp_path):
    _, ticket = prepared(registry)
    ops = registry.session("demo", "ops")
    ops.cancel("demo", ticket, actor="ops")
    raw = snapshot(registry)
    admin = recover(
        tmp_path / "recovered.db", raw, expected=fingerprint(raw), current=lambda: state(registry)
    )
    admin.grant("demo", "v", "reviewer")
    reviewer = admin.session("demo", "v")
    closed = reviewer.get("demo", ticket.run_id)
    assert closed.state == "cancelled"
    with error("NOT_AVAILABLE"):
        reviewer.receipt("demo", closed)


@pytest.mark.parametrize("case", ["substring", "duplicate", "unexpected"])
def test_review_rechecks_whole_cell_and_receipt_shape(registry, case):
    # A custom worker uses the public low-level writer. The human decision must
    # independently validate a well-hashed but nonconforming receipt.
    p = source()
    worker = registry.session("demo", "x")
    r = worker.claim("demo", submit(worker, p).run_id)
    (block,) = p.blocks
    evidence = cite(
        scope_id="demo",
        version=p.source.version,
        raw=p.source.raw,
        snapshot=p.source.snapshot,
        selection=Selection(
            version_id=p.source.version.version_id,
            parse_id=p.source.snapshot.parse_id,
            block_id=block.block_id,
            start=1 if case == "substring" else 0,
            end=len(block.text),
        ),
        evidence_id="e",
    )
    encoded = dump_record(evidence).decode()
    data = {"plan": r.fingerprint, "fields": {"memory": encoded}}
    if case == "unexpected":
        data["note"] = "ignored"
    body = json.dumps(data)
    if case == "duplicate":
        body = body.replace('"memory":', '"memory":"other", "memory":')
    raw = body.encode()
    ticket = worker.finish("demo", r, result=fingerprint(raw), receipt=raw)
    v = registry.session("demo", "v")
    with error("INCOMPLETE_BLOCK" if case == "substring" else "INVALID_RECEIPT"):
        p.review(
            v,
            scope="demo",
            ticket=ticket,
            payload=v.receipt("demo", ticket),
            actor="v",
            accept=True,
        )
    assert v.get("demo", ticket.run_id) == ticket
