"""Offline recovery of a small managed registry into a fresh, unprivileged database."""

import hashlib
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from .access import Registry
from .contracts import Digest, Id
from .errors import boundary
from .runtime import Event, Run, _require, fingerprint

_LIMIT = 32 * 1024 * 1024


class _Record(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
        ser_json_bytes="base64",
        val_json_bytes="base64",
    )


class State(_Record):
    """Keep this witness current outside the database's rollback domain."""

    heads: tuple[tuple[Id, Digest], ...]
    retired: tuple[Id, ...]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        names = [name for name, _ in self.heads] + list(self.retired)
        if len(names) != len(set(names)):
            raise ValueError("ambiguous recovery state")
        return self


class _Entry(_Record):
    run: Run
    events: tuple[Event, ...]
    receipt: bytes | None

    @model_validator(mode="after")
    def _validate(self) -> Self:
        r = self.run
        if (
            not self.events
            or len(self.events) != r.revision
            or any(e.revision != i for i, e in enumerate(self.events, 1))
            or self.events[-1].state != r.state
        ):
            raise ValueError("invalid history")
        if r.state in ("review", "accepted", "rejected") or (
            r.state == "cancelled" and r.result is not None
        ):
            if not self.receipt or fingerprint(self.receipt) != r.result:
                raise ValueError("invalid receipt")
        elif self.receipt is not None:
            raise ValueError("unexpected receipt")
        return self


class _Image(_Record):
    version: int
    entries: tuple[_Entry, ...]
    retired: tuple[Id, ...]
    audit: tuple[tuple[int, Id, Id, str], ...]


def _state(db: sqlite3.Connection) -> State:
    heads: list[tuple[str, str]] = []
    rows = db.execute("SELECT scope,data FROM anchora_runs ORDER BY scope,run_id")
    previous = None
    digest = hashlib.sha256()
    for scope, data in rows:
        if previous != scope:
            if previous is not None:
                heads.append((previous, digest.hexdigest()))
            previous = scope
            digest = hashlib.sha256()
        digest.update(fingerprint(data.encode()).encode())
    if previous is not None:
        heads.append((previous, digest.hexdigest()))
    retired = db.execute("SELECT scope FROM anchora_retired ORDER BY scope")
    return State(heads=tuple(heads), retired=tuple(r[0] for r in retired))


@boundary("recovery", "INVALID_REGISTRY")
def state(registry: Registry) -> State:
    """Capture task watermarks and retirement markers, never credentials or grants."""
    with registry._db._write() as db:
        return _state(db)


@boundary("recovery", "INVALID_REGISTRY")
def snapshot(registry: Registry) -> bytes:
    """Create a logical image under a single SQLite transaction. Contains private excerpts."""
    with registry._db._write() as db:
        size = (
            db.execute("PRAGMA page_count").fetchone()[0]
            * db.execute("PRAGMA page_size").fetchone()[0]
        )
        _require(size <= _LIMIT, "IMAGE_TOO_LARGE")
        current = _state(db)
        entries = []
        rows = db.execute(
            """SELECT r.scope,r.subject,r.run_id,r.request_key,r.active,r.data,c.body
               FROM anchora_runs r LEFT JOIN anchora_receipts c USING(run_id)
               ORDER BY r.rowid"""
        )
        for scope, subject, key, req, active, data, body in rows:
            run = Run.model_validate_json(data)
            _require(
                (run.scope, run.subject, run.run_id, run.key, int(run.current))
                == (scope, subject, key, req, active)
                and data == run.model_dump_json(),
                "INVALID_REGISTRY",
            )
            events = db.execute(
                "SELECT data FROM anchora_events WHERE run_id=? ORDER BY revision", (key,)
            )
            entries.append(
                _Entry(
                    run=run,
                    events=tuple(Event.model_validate_json(e[0]) for e in events),
                    receipt=body,
                )
            )
        audit = db.execute("SELECT at,scope,subject,action FROM anchora_access_log ORDER BY id")
        image = _Image(
            version=1, entries=tuple(entries), retired=current.retired, audit=tuple(audit)
        )
        raw = image.model_dump_json().encode()
        _require(len(raw) <= _LIMIT, "IMAGE_TOO_LARGE")
        return raw


def _restore(admin: Registry, image: _Image, latest: State) -> None:
    _require(set(image.retired) <= set(latest.retired), "RETIREMENT_CONFLICT")
    retired = set(latest.retired)
    with admin._db._write() as db:
        db.executemany("INSERT INTO anchora_retired VALUES(?)", [(s,) for s in latest.retired])
        db.executemany(
            "INSERT INTO anchora_access_log(at,scope,subject,action) VALUES(?,?,?,?)",
            [row for row in image.audit if row[1] not in retired],
        )
        for entry in image.entries:
            r = entry.run
            if r.scope in retired:
                continue
            db.execute(
                "INSERT INTO anchora_runs VALUES(?,?,?,?,?,?)",
                (r.scope, r.subject, r.run_id, r.key, int(r.current), r.model_dump_json()),
            )
            db.executemany(
                "INSERT INTO anchora_events VALUES(?,?,?)",
                [(r.run_id, e.revision, e.model_dump_json()) for e in entry.events],
            )
            if entry.receipt is not None:
                db.execute("INSERT INTO anchora_receipts VALUES(?,?)", (r.run_id, entry.receipt))
        _require(_state(db) == latest, "STALE_SNAPSHOT")
        # Invalidate all pre-restore tickets. Never replay an external dispatch.
        for entry in image.entries:
            r = entry.run
            if r.current and r.scope not in retired:
                admin._db._save(
                    db,
                    r,
                    "recover",
                    "system",
                    state="cancelled" if r.state == "running" else r.state,
                    expires=0,
                )


@boundary("recovery", "RECOVERY_FAILED")
def recover(path: Path, payload: bytes, *, expected: str, current: Callable[[], State]) -> Registry:
    """Call only under a host write fence, with an independently approved digest and witness."""
    _require(type(payload) is bytes and len(payload) <= _LIMIT, "INVALID_IMAGE")
    _require(fingerprint(payload) == expected, "IMAGE_MISMATCH")
    image = _Image.model_validate_json(payload)
    _require(image.version == 1, "UNSUPPORTED_IMAGE")
    latest = current()
    _require(type(latest) is State, "STATE_REQUIRED")
    target = path.absolute()
    with TemporaryDirectory(dir=target.parent) as folder:
        staging = Path(folder) / "staging.db"
        _restore(Registry(staging), image, latest)
        final = current()
        _require(type(final) is State and final == latest, "STATE_CHANGED")
        for suffix in ("", "-wal", "-shm", "-journal"):
            _require(not os.path.lexists(str(target) + suffix), "DESTINATION_EXISTS")
        # Local hard link publishes the committed file without replacing an existing path.
        os.link(staging, target)
    return Registry(target)
