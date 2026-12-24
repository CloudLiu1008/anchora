import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from anchora import AnchoraError
from anchora.runtime import Ledger, fingerprint

D = fingerprint(b"file", b"parser", b"policy")
E = fingerprint(b"artifact")
BASE = {"scope": "a", "subject": "lot", "key": "k1", "inputs": D, "budget": 10}


@pytest.fixture
def ledger(tmp_path):
    now = [100]
    return Ledger(tmp_path / "jobs.db", clock=lambda: now[0]), now


def conflict(code):
    return pytest.raises(AnchoraError, match=code)


def test_crash_recovery_fencing_and_restart(ledger, tmp_path):
    db, now = ledger
    r = db.submit(**BASE)
    t = db.claim("a", r.run_id, ttl=2)
    with conflict("NOT_READY"):
        db.claim("a", r.run_id)
    now[0] += 2
    with conflict("LEASE_LOST"):
        db.finish("a", t, result=E)
    restart = Ledger(tmp_path / "jobs.db", clock=lambda: now[0])
    assert restart.pending("a") == (t,)
    t2 = restart.claim("a", r.run_id)
    with conflict("STALE_RUN"):
        db.finish("a", t, result=E)
    review = db.finish("a", t2, result=E)
    assert review.state == "review"
    with conflict("INVALID_REVIEW"):
        db.review("a", review, actor="x", result=D, accept=True)
    accepted = db.review("a", review, actor="x", result=E, accept=True)
    with conflict("STALE_RUN"):
        db.review("a", review, actor="x", result=E, accept=False)
    assert restart.get("a", r.run_id) == accepted
    assert [e.action for e in db.history("a", r.run_id)] == [
        "submit",
        "claim",
        "claim",
        "finish",
        "review",
    ]
    assert db.history("a", r.run_id)[-1].actor == "x"
    assert not restart.pending("a")


def test_concurrent_submission_and_claim(ledger):
    db, _ = ledger

    def worker(i):
        r = db.submit(**BASE)
        try:
            return r.run_id, db.claim("a", r.run_id).state
        except AnchoraError as e:
            return r.run_id, e.code

    with ThreadPoolExecutor(6) as pool:
        ids, results = zip(*pool.map(worker, range(12)), strict=True)
    assert len(set(ids)) == 1
    assert results.count("running") == 1 and results.count("NOT_READY") == 11
    assert len(db.history("a", ids[0])) == 2


@pytest.mark.parametrize(
    "other", [{"inputs": E}, {"budget": 11}, {"subject": "other"}, {"attempts": 4}]
)
def test_idempotency_key(ledger, other):
    db, _ = ledger
    db.submit(**BASE)
    with conflict("KEY_CONFLICT"):
        db.submit(**(BASE | other))
    assert fingerprint(b"ab", b"c") != fingerprint(b"a", b"bc")


def test_unresolved_receipt_never_automatically_retries(ledger):
    db, now = ledger
    s = db.submit(**BASE)
    t = db.claim("a", s.run_id)
    with conflict("BUDGET_EXCEEDED"):
        db.dispatch("a", t, reserve=11)
    out = db.dispatch("a", t, reserve=8)
    now[0] += 100
    with conflict("LEASE_LOST"):
        db.finish("a", out, result=E, charge=5)
    assert db.pending("a") == (out,)
    with conflict("RECONCILE_REQUIRED"):
        db.claim("a", s.run_id)
    with conflict("RECONCILE_REQUIRED"):
        db.cancel("a", out, actor="q")
    with conflict("RECONCILE_REQUIRED"):
        db.submit(**(BASE | {"key": "k2", "replace": out}))
    done = db.reconcile("a", out, actor="ops", charge=5)
    assert (done.state, done.spent, done.reserved) == ("failed", 5, 0)
    with conflict("STALE_RUN"):
        db.reconcile("a", out, actor="ops", charge=5)
    assert not db.pending("a")


@pytest.mark.parametrize("amount,expected", [(8, "review"), (9, "over_budget")])
def test_settlement(ledger, amount, expected):
    db, _ = ledger
    r = db.submit(**BASE)
    t = db.dispatch("a", db.claim("a", r.run_id), reserve=8)
    with conflict("INVALID_CHARGE"):
        db.finish("a", t, result=E, charge=-1)
    result = db.finish("a", t, result=E, charge=amount)
    assert (result.state, result.spent, result.reserved) == (expected, amount, 0)
    if amount > 8:
        with conflict("INVALID_REVIEW"):
            db.review("a", result, actor="owner", result=E, accept=True)
    else:
        assert db.review("a", result, actor="owner", result=E, accept=False).state == "rejected"


def test_scope_and_new_revision(ledger):
    db, _ = ledger
    s = db.submit(**BASE)
    t = db.claim("a", s.run_id)
    r = db.finish("a", t, result=E)
    old = db.review("a", r, actor="owner", result=E, accept=True)
    assert db.submit(**BASE) == old
    assert not db.pending("b")
    for op in (db.get, db.history, db.claim):
        with conflict("NOT_FOUND"):
            op("b", old.run_id)
    with conflict("NOT_FOUND"):
        db.cancel("b", old, actor="q")
    with conflict("STALE_RUN"):
        db.submit(**(BASE | {"key": "k2", "replace": r}))
    args = BASE | {"key": "k2", "inputs": E, "replace": old}
    fresh = db.submit(**args)
    assert db.submit(**args) == fresh
    assert not db.get("a", old.run_id).current
    assert db.get("a", old.run_id).state == "accepted"
    assert fresh.state == "queued" and fresh.result is None
    assert db.submit(**(BASE | {"scope": "b"})).scope == "b"
    assert [x.scope for x in db.pending("b")] == ["b"]


def test_cancel_and_retry_cap(ledger):
    db, now = ledger
    t = db.claim("a", db.submit(**BASE).run_id)
    with conflict("INVALID_ACTOR"):
        db.cancel("a", t, actor="private content!")
    assert db.cancel("a", t, actor="q").state == "cancelled"
    with conflict("STALE_RUN"):
        db.finish("a", t, result=E)
    x = db.submit(**(BASE | {"key": "new", "subject": "next", "attempts": 1}))
    db.claim("a", x.run_id, ttl=2)
    now[0] += 3
    assert db.claim("a", x.run_id).state == "failed"


def test_digests_only(ledger, tmp_path):
    db, _ = ledger
    secret = b"confidential document body"
    r = db.submit(**(BASE | {"inputs": fingerprint(secret)}))
    t = db.claim("a", r.run_id)
    with conflict("INVALID_INPUT") as error:
        db.finish("a", t, result=secret.decode())
    assert error.value.__context__ is None
    db.finish("a", t, result=fingerprint(secret))
    assert secret not in (tmp_path / "jobs.db").read_bytes()


def test_process_dies_before_and_after_dispatch(tmp_path):
    path = tmp_path / "crash.db"
    db = Ledger(path, clock=lambda: 100)
    for metered in (0, 1):
        k = f"job-{metered}"
        r = db.submit(**(BASE | {"key": k, "subject": k}))
        script = """
import os,sys
from pathlib import Path
from anchora.runtime import Ledger
db=Ledger(Path(sys.argv[1]),clock=lambda:80)
r=db.claim('a',sys.argv[2],ttl=5)
if sys.argv[3]=='1':
    db.dispatch('a',r,reserve=5)
os._exit(77)
"""
        child = subprocess.run(
            [sys.executable, "-I", "-c", script, str(path), r.run_id, str(metered)], check=False
        )
        assert child.returncode == 77
        if metered:
            with conflict("RECONCILE_REQUIRED"):
                db.claim("a", r.run_id)
        else:
            assert db.claim("a", r.run_id).generation == 2
