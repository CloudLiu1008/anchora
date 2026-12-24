"""Restore drills with independent authority and new destination files only."""

import sqlite3
from pathlib import Path

import pytest
from anchora import AnchoraError
from anchora.access import Registry
from anchora.recovery import State, recover, snapshot, state
from anchora.runtime import fingerprint


@pytest.fixture
def live(tmp_path):
    admin = Registry(tmp_path / "live.db")
    admin.grant("a", "exec", "worker")
    admin.grant("a", "reader", "reader")
    return admin


def add(admin, key):
    worker = admin.session("a", "exec")
    return worker.submit(
        scope="a", subject=key, key=key, inputs=fingerprint(key.encode()), budget=10
    )


def restore(path, raw, admin):
    return recover(path, raw, expected=fingerprint(raw), current=lambda: state(admin))


def fails(code):
    return pytest.raises(AnchoraError, match=code)


def test_revoke_rotate_and_fence_holders(live, tmp_path):
    w = live.session("a", "exec")
    task = w.claim("a", add(live, "id").run_id)
    raw = snapshot(live)
    with sqlite3.connect(tmp_path / "live.db") as db:
        for (epoch,) in db.execute("SELECT epoch FROM anchora_grants"):
            assert epoch.encode() not in raw
    live.revoke("a", "reader")
    live.grant("a", "exec", "worker")
    restored = restore(tmp_path / "safe.db", raw, live)
    for user in ("reader", "exec"):
        with fails("ACCESS_DENIED"):
            restored.session("a", user)
    restored.grant("a", "exec", "worker")
    worker = restored.session("a", "exec")
    assert worker.pending("a") == ()
    assert worker.get("a", task.run_id).state == "cancelled"
    with fails("STALE_RUN"):
        worker.dispatch("a", task, reserve=4)


def test_dispatch_requires_reconciliation_even_across_two_restores(live, tmp_path):
    w = live.session("a", "exec")
    queued = add(live, "queue")
    d = w.dispatch("a", w.claim("a", add(live, "paid").run_id), reserve=9)
    admin = live
    for i in range(2):
        admin = restore(tmp_path / f"copy{i}.db", snapshot(admin), admin)
        admin.grant("a", "exec", "worker")
        w = admin.session("a", "exec")
        with fails("RECONCILE_REQUIRED"):
            w.claim("a", d.run_id)
        with fails("RECONCILE_REQUIRED"):
            admin.retire("a")
        after = w.get("a", d.run_id)
        assert after.reserved == 9 and after.state == "dispatched"
        with fails("ACCESS_DENIED"):
            w.reconcile("a", after, actor="exec", charge=1)
    admin.grant("a", "ops", "operator")
    t = admin.session("a", "ops").reconcile("a", after, actor="ops", charge=8)
    assert t.spent == 8 and t.state == "failed"
    assert w.claim("a", queued.run_id).generation == 1


@pytest.mark.parametrize("case", ["new_run", "dispatch", "replace", "cancel"])
def test_witness_rejects_rollback(live, tmp_path, case):
    first = add(live, "one")
    raw = snapshot(live)
    w = live.session("a", "exec")
    if case == "new_run":
        add(live, "two")
    elif case == "dispatch":
        w.dispatch("a", w.claim("a", first.run_id), reserve=1)
    elif case == "replace":
        w.submit(scope="a", subject="one", key="second", inputs=first.fingerprint, replace=first)
    else:
        live.grant("a", "ops", "operator")
        live.session("a", "ops").cancel("a", first, actor="ops")
    dest = tmp_path / "copy.db"
    with fails("STALE_SNAPSHOT"):
        restore(dest, raw, live)
    assert not dest.exists()


@pytest.mark.parametrize("suffix", ["", "-journal", "-wal", "-shm"])
def test_no_clobber_or_sidecar(live, tmp_path, suffix):
    path = tmp_path / "target.db"
    sentinel = Path(str(path) + suffix)
    sentinel.write_bytes(b"keep")
    with fails("DESTINATION_EXISTS"):
        restore(path, snapshot(live), live)
    assert sentinel.read_bytes() == b"keep"
    if suffix:
        assert not path.exists()


def test_authority_changes_or_fails(live, tmp_path):
    raw = snapshot(live)
    path = tmp_path / "new.db"
    initial = state(live)
    live.retire("a")
    versions = iter([initial, state(live)])

    def offline():
        raise RuntimeError("private")

    for current, code in [
        (lambda: next(versions), "STATE_CHANGED"),
        (lambda: None, "STATE_REQUIRED"),
        (offline, "RECOVERY_FAILED"),
    ]:
        with fails(code) as exc:
            recover(path, raw, expected=fingerprint(raw), current=current)
        assert not path.exists() and "private" not in str(exc.value)
    now = snapshot(live)
    with fails("RETIREMENT_CONFLICT"):
        recover(path, now, expected=fingerprint(now), current=lambda: initial)
    with fails("IMAGE_MISMATCH"):
        recover(path, raw + b" ", expected=fingerprint(raw), current=lambda: state(live))
    assert not path.exists()


def test_independent_witness_survives_loss_of_source(live, tmp_path):
    task = add(live, "one")
    live.retire("gone")
    raw = snapshot(live)
    witness = state(live).model_dump_json()
    digest = fingerprint(raw)
    (tmp_path / "live.db").rename(tmp_path / "offline.db")
    admin = recover(
        tmp_path / "rebuilt.db",
        raw,
        expected=digest,
        current=lambda: State.model_validate_json(witness),
    )
    with fails("SCOPE_RETIRED"):
        admin.grant("gone", "new", "reader")
    admin.grant("a", "next", "reader")
    assert admin.session("a", "next").get("a", task.run_id).revision == task.revision + 1
