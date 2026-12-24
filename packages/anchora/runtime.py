"""A single-machine, durable run ledger. No documents, prompts or provider replies in SQLite."""

import hashlib
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .contracts import Digest, Id
from .errors import AnchoraError, boundary

State = Literal[
    "queued",
    "running",
    "dispatched",
    "review",
    "accepted",
    "rejected",
    "cancelled",
    "failed",
    "over_budget",
]


class Run(BaseModel):
    """Stable identifiers only. Host supplies opaque IDs and authenticates every operation."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", hide_input_in_errors=True)
    scope: Id
    subject: Id
    key: Id
    fingerprint: Digest
    budget: int = Field(ge=0, le=10**12)
    attempts: int = Field(ge=1, le=10)
    run_id: Id
    previous: Digest | None = None
    revision: int = 1
    state: State = "queued"
    current: bool = True
    generation: int = 0
    expires: int = 0
    reserved: int = 0
    spent: int = 0
    result: Digest | None = None


class Event(BaseModel):
    model_config = ConfigDict(frozen=True)
    revision: int
    at: int
    action: str
    actor: str
    state: State
    generation: int
    reserved: int
    spent: int


def fingerprint(*records: bytes) -> str:
    """Bind a run to the precise inputs, policy, code/model revision and pricing selected."""
    if not records or any(type(r) is not bytes or not r for r in records):
        raise AnchoraError("INVALID_INPUT", "runtime")
    h = hashlib.sha256()
    for record in records:
        h.update(len(record).to_bytes(8, "big"))
        h.update(record)
    return h.hexdigest()


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise AnchoraError(code, "runtime")


class Ledger:
    """Local SQLite reference adapter. Use one persistent file on one host, no network FS."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time):
        self._path = path.resolve()
        self._clock = clock
        with self._write() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS anchora_runs (
                scope TEXT NOT NULL, subject TEXT NOT NULL, run_id TEXT PRIMARY KEY,
                request_key TEXT NOT NULL, active INTEGER NOT NULL, data TEXT NOT NULL,
                UNIQUE(scope, request_key))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS anchora_active
                        ON anchora_runs(scope, subject) WHERE active=1""")
            db.execute("""CREATE TABLE IF NOT EXISTS anchora_events (
                run_id TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(run_id,revision))""")

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    managed_receipts = False

    @contextmanager
    def _operation(self, scope: str, action: str) -> Iterator[sqlite3.Connection]:
        with self._write() as db:
            # Even handles opened before a file was protected must not bypass grants.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='anchora_grants'").fetchone():
                raise AnchoraError("ACCESS_DENIED", "runtime")
            yield db

    def _attach(self, db: sqlite3.Connection, run: Run, digest: str, receipt: bytes | None) -> None:
        _require(receipt is None, "UNEXPECTED_RECEIPT")

    @staticmethod
    def _get(db: sqlite3.Connection, scope: str, run_id: str) -> Run:
        row = db.execute(
            "SELECT data FROM anchora_runs WHERE scope=? AND run_id=?", (scope, run_id)
        ).fetchone()
        if not row:
            raise AnchoraError("NOT_FOUND", "runtime")
        run = Run.model_validate_json(row[0])
        _require(run.scope == scope and run.run_id == run_id, "BAD_RECORD")
        return run

    @boundary("runtime")
    def get(self, scope: str, run_id: str) -> Run:
        with self._operation(scope, "read") as db:
            return self._get(db, scope, run_id)

    @boundary("runtime")
    def history(self, scope: str, run_id: str) -> tuple[Event, ...]:
        with self._operation(scope, "read") as db:
            self._get(db, scope, run_id)
            return tuple(
                Event.model_validate_json(row[0])
                for row in db.execute(
                    "SELECT data FROM anchora_events WHERE run_id=? ORDER BY revision", (run_id,)
                )
            )

    def _save(
        self, db: sqlite3.Connection, run: Run, action: str, actor: str, **changes: object
    ) -> Run:
        _require(
            type(actor) is str
            and 0 < len(actor) <= 128
            and actor.isascii()
            and all(x.isalnum() or x in "._-" for x in actor),
            "INVALID_ACTOR",
        )
        if changes:
            run = Run.model_validate({**run.model_dump(), **changes, "revision": run.revision + 1})
        db.execute(
            """INSERT INTO anchora_runs VALUES (?,?,?,?,?,?)
                     ON CONFLICT(run_id) DO UPDATE SET active=excluded.active,data=excluded.data""",
            (run.scope, run.subject, run.run_id, run.key, run.current, run.model_dump_json()),
        )
        event = Event(
            revision=run.revision,
            at=int(self._clock()),
            action=action,
            actor=actor,
            state=run.state,
            generation=run.generation,
            reserved=run.reserved,
            spent=run.spent,
        )
        db.execute(
            "INSERT INTO anchora_events VALUES (?,?,?)",
            (run.run_id, run.revision, event.model_dump_json()),
        )
        return run

    @boundary("runtime")
    def submit(
        self,
        *,
        scope: str,
        subject: str,
        key: str,
        inputs: str,
        budget: int = 0,
        attempts: int = 3,
        replace: Run | None = None,
    ) -> Run:
        """Retry returns the same run. A fresh request must explicitly supersede its predecessor."""
        new = Run(
            scope=scope,
            subject=subject,
            key=key,
            fingerprint=inputs,
            budget=budget,
            attempts=attempts,
            run_id=uuid4().hex,
            previous=fingerprint(replace.model_dump_json().encode()) if replace else None,
        )
        with self._operation(scope, "submit") as db:
            found = db.execute(
                "SELECT data FROM anchora_runs WHERE scope=? AND request_key=?", (scope, key)
            ).fetchone()
            if found:
                old = Run.model_validate_json(found[0])
                _require(
                    (old.subject, old.fingerprint, old.budget, old.attempts, old.previous)
                    == (subject, inputs, budget, attempts, new.previous),
                    "KEY_CONFLICT",
                )
                return old
            active = db.execute(
                "SELECT run_id FROM anchora_runs WHERE scope=? AND subject=? AND active=1",
                (scope, subject),
            ).fetchone()
            if active:
                prior = self._get(db, scope, active[0])
                _require(replace == prior, "STALE_RUN")
                _require(prior.state != "dispatched", "RECONCILE_REQUIRED")
                self._save(db, prior, "supersede", "system", current=False, expires=0)
            else:
                _require(replace is None, "STALE_RUN")
            return self._save(db, new, "submit", "system")

    @staticmethod
    def _current(db: sqlite3.Connection, scope: str, ticket: Run) -> Run:
        actual = Ledger._get(db, scope, ticket.run_id)
        _require(actual.current and actual == ticket, "STALE_RUN")
        return actual

    @boundary("runtime")
    def claim(self, scope: str, run_id: str, *, ttl: int = 60) -> Run:
        with self._operation(scope, "claim") as db:
            run = self._get(db, scope, run_id)
            now = int(self._clock())
            _require(type(ttl) is int and 1 <= ttl <= 86400, "INVALID_LEASE")
            _require(run.current, "STALE_RUN")
            _require(run.state != "dispatched", "RECONCILE_REQUIRED")
            _require(
                run.state == "queued" or (run.state == "running" and run.expires <= now),
                "NOT_READY",
            )
            if run.generation >= run.attempts:
                return self._save(db, run, "exhausted", "system", state="failed", expires=0)
            return self._save(
                db,
                run,
                "claim",
                "system",
                state="running",
                generation=run.generation + 1,
                expires=now + ttl,
            )

    @boundary("runtime")
    def dispatch(self, scope: str, ticket: Run, *, reserve: int) -> Run:
        """Call BEFORE crossing an external boundary. Never auto-retry an unknown receipt."""
        with self._operation(scope, "dispatch") as db:
            run = self._current(db, scope, ticket)
            _require(run.state == "running" and run.expires > int(self._clock()), "LEASE_LOST")
            _require(
                type(reserve) is int and 0 <= reserve <= run.budget - run.spent, "BUDGET_EXCEEDED"
            )
            return self._save(db, run, "dispatch", "worker", state="dispatched", reserved=reserve)

    @boundary("runtime")
    def finish(
        self, scope: str, ticket: Run, *, result: str, charge: int = 0, receipt: bytes | None = None
    ) -> Run:
        """Commit a digest. A managed ledger also requires the corresponding receipt."""
        with self._operation(scope, "finish") as db:
            run = self._current(db, scope, ticket)
            _require(
                run.state in ("running", "dispatched") and run.expires > int(self._clock()),
                "LEASE_LOST",
            )
            _require(
                type(charge) is int and charge >= 0 and (run.state == "dispatched" or charge == 0),
                "INVALID_CHARGE",
            )
            _require(type(result) is str, "INVALID_RESULT")
            state = "over_budget" if charge > run.reserved else "review"
            if state == "review":
                self._attach(db, run, result, receipt)
            return self._save(
                db,
                run,
                "finish",
                "worker",
                state=state,
                result=result,
                expires=0,
                spent=run.spent + charge,
                reserved=0,
            )

    @boundary("runtime")
    def reconcile(self, scope: str, ticket: Run, *, actor: str, charge: int) -> Run:
        """Close an unresolved dispatch after external reconciliation. No implicit rerun."""
        with self._operation(scope, "reconcile") as db:
            run = self._current(db, scope, ticket)
            _require(run.state == "dispatched", "NOT_DISPATCHED")
            _require(type(charge) is int and charge >= 0, "INVALID_CHARGE")
            return self._save(
                db,
                run,
                "reconcile",
                actor,
                state="over_budget" if charge > run.reserved else "failed",
                spent=run.spent + charge,
                reserved=0,
                expires=0,
            )

    @boundary("runtime")
    def cancel(self, scope: str, ticket: Run, *, actor: str) -> Run:
        with self._operation(scope, "cancel") as db:
            run = self._current(db, scope, ticket)
            _require(run.state != "dispatched", "RECONCILE_REQUIRED")
            _require(run.state in ("queued", "running", "review"), "NOT_READY")
            return self._save(db, run, "cancel", actor, state="cancelled", expires=0)

    @boundary("runtime")
    def review(self, scope: str, ticket: Run, *, actor: str, result: str, accept: bool) -> Run:
        _require(not self.managed_receipts, "PLAN_REQUIRED")
        return self._review_verified(scope, ticket, actor=actor, result=result, accept=accept)

    def _review_verified(
        self, scope: str, ticket: Run, *, actor: str, result: str, accept: bool
    ) -> Run:
        with self._operation(scope, "review") as db:
            run = self._current(db, scope, ticket)
            _require(
                run.state == "review" and result == run.result and type(accept) is bool,
                "INVALID_REVIEW",
            )
            return self._save(db, run, "review", actor, state="accepted" if accept else "rejected")

    @boundary("runtime")
    def pending(self, scope: str) -> tuple[Run, ...]:
        """Return candidates for claim, reconciliation or review. Recheck revisions on use."""
        with self._operation(scope, "read") as db:
            rows = db.execute(
                "SELECT data FROM anchora_runs WHERE scope=? AND active=1 ORDER BY rowid", (scope,)
            )
            return tuple(
                r
                for r in (Run.model_validate_json(row[0]) for row in rows)
                if r.state in ("queued", "running", "dispatched", "review")
            )
