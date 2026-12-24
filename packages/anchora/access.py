"""Optional SQLite authorization and managed receipts for a trusted, authenticated host."""

import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from .errors import AnchoraError, boundary
from .runtime import Ledger, Run, _require, fingerprint

Role = Literal["reader", "worker", "reviewer", "operator"]
_ACTIONS = {
    "reader": {"read", "receipt"},
    "reviewer": {"read", "receipt", "review"},
    "worker": {"read", "submit", "claim", "dispatch", "finish", "cancel", "reconcile"},
    "operator": {"read", "cancel", "reconcile"},
}


def _id(value: str) -> None:
    _require(
        type(value) is str and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", value) is not None,
        "INVALID_IDENTIFIER",
    )


def _artifact(db: sqlite3.Connection, run: Run) -> bytes:
    _require(run.current and run.state in ("review", "accepted", "rejected"), "NOT_AVAILABLE")
    row = db.execute("SELECT body FROM anchora_receipts WHERE run_id=?", (run.run_id,)).fetchone()
    if not row or fingerprint(row[0]) != run.result:
        raise AnchoraError("RECEIPT_UNAVAILABLE", "access")
    return row[0]


class Registry:
    """Administrative interface. Keep this object and the DB path out of request handlers."""

    def __init__(self, path: Path):
        self._db = Ledger(path)
        with self._db._write() as db:
            protected = db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='anchora_grants'"
            ).fetchone()
            if not protected and db.execute("SELECT 1 FROM anchora_runs LIMIT 1").fetchone():
                raise AnchoraError("SEPARATE_DATABASE_REQUIRED", "access")
            db.execute("""CREATE TABLE IF NOT EXISTS anchora_grants(
                scope TEXT, principal TEXT, role TEXT, epoch TEXT, PRIMARY KEY(scope,principal))""")
            db.execute("""CREATE TABLE IF NOT EXISTS anchora_holders(
                run_id TEXT PRIMARY KEY, epoch TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS anchora_receipts(
                run_id TEXT PRIMARY KEY, body BLOB NOT NULL)""")
            db.execute("CREATE TABLE IF NOT EXISTS anchora_retired(scope TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS anchora_access_log(
                id INTEGER PRIMARY KEY, at INTEGER DEFAULT (unixepoch()), scope TEXT NOT NULL,
                subject TEXT NOT NULL, action TEXT NOT NULL)""")

    @boundary("access")
    def grant(self, scope: str, principal: str, role: Role) -> None:
        _id(scope)
        _id(principal)
        _require(role in _ACTIONS, "INVALID_ROLE")
        with self._db._write() as db:
            if db.execute("SELECT 1 FROM anchora_retired WHERE scope=?", (scope,)).fetchone():
                raise AnchoraError("SCOPE_RETIRED", "access")
            db.execute(
                "INSERT OR REPLACE INTO anchora_grants VALUES(?,?,?,?)",
                (scope, principal, role, uuid4().hex),
            )
            db.execute(
                "INSERT INTO anchora_access_log(scope,subject,action) VALUES(?,?,?)",
                (scope, principal, "grant." + role),
            )

    @boundary("access")
    def revoke(self, scope: str, principal: str) -> None:
        _id(scope)
        _id(principal)
        with self._db._write() as db:
            db.execute(
                "DELETE FROM anchora_grants WHERE scope=? AND principal=?", (scope, principal)
            )
            db.execute(
                "INSERT INTO anchora_access_log(scope,subject,action) VALUES(?,?,'revoke')",
                (scope, principal),
            )

    @boundary("access")
    def session(self, scope: str, principal: str) -> "Session":
        _id(scope)
        _id(principal)
        with self._db._write() as db:
            row = db.execute(
                "SELECT role,epoch FROM anchora_grants WHERE scope=? AND principal=?",
                (scope, principal),
            ).fetchone()
            if row is None:
                raise AnchoraError("ACCESS_DENIED", "access")
            return Session(self._db, scope, principal, row[0], row[1])

    @boundary("access")
    def backup(self, scope: str, run_id: str) -> bytes:
        """Return only one current verified receipt. The host controls the backup medium."""
        with self._db._write() as db:
            payload = _artifact(db, self._db._get(db, scope, run_id))
            db.execute(
                "INSERT INTO anchora_access_log(scope,subject,action) VALUES(?,?,'backup')",
                (scope, run_id),
            )
            return payload

    @boundary("access")
    def restore(self, scope: str, run_id: str, payload: bytes) -> None:
        """Repair an artifact against a surviving authoritative run. Never restore a grant."""
        with self._db._write() as db:
            r = self._db._get(db, scope, run_id)
            _require(
                r.current
                and r.state in ("review", "accepted", "rejected")
                and fingerprint(payload) == r.result,
                "RECEIPT_MISMATCH",
            )
            db.execute("INSERT OR REPLACE INTO anchora_receipts VALUES(?,?)", (run_id, payload))
            db.execute(
                "INSERT INTO anchora_access_log(scope,subject,action) VALUES(?,?,'restore')",
                (scope, run_id),
            )

    @boundary("access")
    def retire(self, scope: str) -> None:
        """Remove a scope's local data after reconciliation. Retain a tombstone only."""
        _id(scope)
        with self._db._write() as db:
            db.execute("PRAGMA secure_delete=ON")
            rows = db.execute("SELECT data FROM anchora_runs WHERE scope=?", (scope,))
            for row in rows:
                _require(
                    Run.model_validate_json(row[0]).state != "dispatched", "RECONCILE_REQUIRED"
                )
            for table in ("anchora_receipts", "anchora_holders", "anchora_events"):
                db.execute(
                    f"DELETE FROM {table} WHERE run_id IN (SELECT run_id FROM anchora_runs WHERE scope=?)",
                    (scope,),
                )
            for table in ("anchora_runs", "anchora_grants", "anchora_access_log"):
                db.execute(f"DELETE FROM {table} WHERE scope=?", (scope,))
            db.execute("INSERT OR IGNORE INTO anchora_retired VALUES(?)", (scope,))

    @boundary("access")
    def audit(self, scope: str) -> tuple[tuple[int, str, str], ...]:
        with self._db._write() as db:
            return tuple(
                db.execute(
                    "SELECT at,subject,action FROM anchora_access_log WHERE scope=? ORDER BY id",
                    (scope,),
                )
            )


class Session(Ledger):
    """Request-scoped interface issued by Registry after the host authenticates a principal."""

    managed_receipts = True

    def __init__(self, ledger: Ledger, scope: str, principal: str, role: Role, epoch: str):
        self._path = ledger._path
        self._clock = ledger._clock
        self._scope = scope
        self._principal = principal
        self._role = role
        self._epoch = epoch

    @contextmanager
    def _operation(self, scope: str, action: str) -> Iterator[sqlite3.Connection]:
        with self._write() as db:
            ok = db.execute(
                """SELECT 1 FROM anchora_grants WHERE scope=? AND principal=?
                       AND role=? AND epoch=?""",
                (scope, self._principal, self._role, self._epoch),
            ).fetchone()
            _require(
                scope == self._scope and ok is not None and action in _ACTIONS[self._role],
                "ACCESS_DENIED",
            )
            yield db

    def _save(
        self, db: sqlite3.Connection, run: Run, action: str, actor: str, **changes: object
    ) -> Run:
        if self._role == "worker":
            if action == "claim":
                db.execute(
                    "INSERT OR REPLACE INTO anchora_holders VALUES(?,?)", (run.run_id, self._epoch)
                )
            elif action in ("finish", "dispatch", "cancel", "reconcile"):
                ok = db.execute(
                    "SELECT 1 FROM anchora_holders WHERE run_id=? AND epoch=?",
                    (run.run_id, self._epoch),
                ).fetchone()
                _require(ok is not None, "ACCESS_DENIED")
        else:
            _require(actor == self._principal, "ACTOR_MISMATCH")
        if action == "review":
            _artifact(db, run)
        return super()._save(db, run, action, self._principal, **changes)

    def _attach(self, db: sqlite3.Connection, run: Run, digest: str, receipt: bytes | None) -> None:
        _require(
            type(receipt) is bytes
            and len(receipt) <= 2 * 1024 * 1024
            and fingerprint(receipt) == digest,
            "RECEIPT_MISMATCH",
        )
        db.execute("INSERT INTO anchora_receipts VALUES(?,?)", (run.run_id, receipt))

    @boundary("access")
    def receipt(self, scope: str, ticket: Run) -> bytes:
        with self._operation(scope, "receipt") as db:
            body = _artifact(db, self._current(db, scope, ticket))
            db.execute(
                "INSERT INTO anchora_access_log(scope,subject,action) VALUES(?,?,'receipt')",
                (scope, self._principal),
            )
            return body
