"""Loopback evidence API experiment. Use only synthetic inputs and a private temporary database."""

import asyncio
import json
import re
import secrets
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import BoundedSemaphore
from typing import Annotated, Literal
from uuid import uuid4

import anchora as sdk
from anchora.isolation import parse_isolated
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_FILE = 5 * 1024 * 1024
MAX_SELECTION = 2048
ID = r"[0-9a-f]{32}"
KEY = r"[A-Za-z0-9._-]{1,80}"
bearer = HTTPBearer(auto_error=False)


class ImportResult(BaseModel):
    version_id: str
    parent_version_id: str | None
    parse_id: str
    status: Literal["complete", "partial", "unreadable"]
    blocks: list[sdk.Block]
    coverage: sdk.Coverage


class CitationResult(BaseModel):
    citation_id: str
    version_id: str
    quote: str
    locator: sdk.XlsxCell


class CheckResult(BaseModel):
    status: Literal["matched", "mismatch", "unavailable"]
    reason: str | None


class Failure(BaseModel):
    detail: str


class Span(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    parse_id: str = Field(pattern=f"^{ID}$")
    block_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,128}$")
    start: int = Field(ge=0, le=499)
    end: int = Field(ge=1, le=500)


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


async def body(request: Request, content_type: str, cap: int) -> bytes:
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower() != content_type
        or "content-encoding" in request.headers
    ):
        raise HTTPException(415, "MEDIA_TYPE")
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch("[0-9]{1,12}", length):
            raise HTTPException(400, "BAD_LENGTH")
        if int(length) > cap:
            raise HTTPException(413, "BODY_LIMIT")
    data = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(chunk) + len(data) > cap:
                    raise HTTPException(413, "BODY_LIMIT")
                data.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "BODY_TIMEOUT") from None
    if not data:
        raise HTTPException(400, "EMPTY_INPUT")
    return bytes(data)


def init(path: Path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS versions (
                scope TEXT, id TEXT, request_key TEXT NOT NULL, input_hash TEXT NOT NULL,
                original BLOB, version BLOB NOT NULL, snapshot BLOB NOT NULL,
                PRIMARY KEY (scope,id), UNIQUE (scope,request_key));
            CREATE TABLE IF NOT EXISTS citations (
                scope TEXT, id TEXT, request_key TEXT NOT NULL, input_hash TEXT NOT NULL,
                version_id TEXT NOT NULL, evidence BLOB NOT NULL,
                PRIMARY KEY (scope,id), UNIQUE (scope,request_key),
                FOREIGN KEY(scope,version_id) REFERENCES versions(scope,id));
        """)


def version(db, scope, vid):
    row = db.execute(
        "SELECT original,version,snapshot FROM versions WHERE scope=? AND id=?", (scope, vid)
    ).fetchone()
    if not row:
        raise HTTPException(404, "NOT_FOUND")
    raw, v, s = row[0], sdk.load_record(row[1]), sdk.load_record(row[2])
    if not (
        isinstance(v, sdk.FileVersion)
        and isinstance(s, sdk.ParseSnapshot)
        and v.scope_id == s.scope_id == scope
        and v.version_id == s.version_id == vid
        and v.sha256 == s.sha256
        and v.format == s.format == "xlsx"
    ):
        raise HTTPException(500, "ARCHIVE_ERROR")
    return raw, v, s


def evidence(db, scope, eid):
    row = db.execute(
        "SELECT version_id,evidence FROM citations WHERE scope=? AND id=?", (scope, eid)
    ).fetchone()
    if not row:
        raise HTTPException(404, "NOT_FOUND")
    e = sdk.load_record(row[1])
    if not (
        isinstance(e, sdk.ExtractedEvidence)
        and e.scope_id == scope
        and e.evidence_id == eid
        and e.version_id == row[0]
    ):
        raise HTTPException(500, "ARCHIVE_ERROR")
    return e


def replay(db, table, scope, key, digest):
    row = db.execute(
        f"SELECT id,input_hash FROM {table} WHERE scope=? AND request_key=?", (scope, key)
    ).fetchone()
    if row and row[1] != digest:
        raise HTTPException(409, "IDEMPOTENCY_CONFLICT")
    return row[0] if row else None


def save_version(db, scope, key, parent, raw):
    digest = sha256((parent or "-").encode() + b"\0" + raw).hexdigest()
    vid = replay(db, "versions", scope, key, digest)
    if vid:
        original, v, s = version(db, scope, vid)
        if original != raw:
            raise HTTPException(409, "SOURCE_CHANGED")
    else:
        prior = version(db, scope, parent)[1] if parent else None
        v = sdk.register(
            scope_id=scope,
            document_id=prior.document_id if prior else uuid4().hex,
            version_id=uuid4().hex,
            parent=prior,
            format="xlsx",
            raw=raw,
        )
        s = parse_isolated(scope_id=scope, raw=raw, version=v, parse_id=uuid4().hex)
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO versions VALUES(?,?,?,?,?,?,?)",
            (scope, v.version_id, key, digest, raw, sdk.dump_record(v), sdk.dump_record(s)),
        )
    return {
        "version_id": v.version_id,
        "parent_version_id": v.parent_version_id,
        "parse_id": s.parse_id,
        "status": s.status,
        "blocks": list(s.blocks),
        "coverage": s.coverage,
    }


def save_citation(db, scope, key, vid, span):
    digest = sha256(vid.encode() + span.model_dump_json().encode()).hexdigest()
    eid = replay(db, "citations", scope, key, digest)
    raw, v, s = version(db, scope, vid)
    if raw is None:
        raise HTTPException(409, "SOURCE_UNAVAILABLE")
    if eid:
        e = evidence(db, scope, eid)
        check = sdk.verify(scope_id=scope, version=v, raw=raw, snapshot=s, evidence=e)
        if check.status != "matched":
            raise HTTPException(409, "SOURCE_CHANGED")
    else:
        e = sdk.cite(
            scope_id=scope,
            version=v,
            raw=raw,
            snapshot=s,
            selection=sdk.Selection(version_id=vid, **span.model_dump()),
            evidence_id=uuid4().hex,
        )
        db.execute(
            "INSERT INTO citations VALUES(?,?,?,?,?,?)",
            (scope, e.evidence_id, key, digest, vid, sdk.dump_record(e)),
        )
    return {
        "citation_id": e.evidence_id,
        "version_id": e.version_id,
        "quote": e.quote,
        "locator": e.locator,
    }


def verify(db, scope, eid, against):
    e = evidence(db, scope, eid)
    raw, v, s = version(db, scope, against if against is not None else e.version_id)
    check = sdk.verify(scope_id=scope, version=v, raw=raw, snapshot=s, evidence=e)
    return check.model_dump(mode="json")


def transact(path, fn, *args):
    try:
        with closing(sqlite3.connect(path, timeout=2)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            if fn is not save_version:
                db.execute("BEGIN" if fn is verify else "BEGIN IMMEDIATE")
            return fn(db, *args)
    except sqlite3.Error:
        raise HTTPException(503, "STORE_UNAVAILABLE") from None
    except sdk.AnchoraError as exc:
        if exc.stage in {"load", "dump"}:
            raise HTTPException(500, "ARCHIVE_ERROR") from None
        status = {
            "PARSER_TIMEOUT": 504,
            "PARSER_FAILURE": 503,
            "ISOLATION_UNAVAILABLE": 503,
            "WORKER_MISMATCH": 503,
            "ADAPTER_MISSING": 503,
            "LIMIT_EXCEEDED": 413,
            "PARSE_MISMATCH": 409,
        }.get(exc.code, 422)
        raise HTTPException(status, exc.code) from None


def create_app(path: Path, tokens: dict[str, str]) -> FastAPI:
    if not tokens or any(
        not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", k) or not re.fullmatch(KEY, v)
        for k, v in tokens.items()
    ):
        raise ValueError("Invalid test identities")
    init(path)
    app = FastAPI(
        title="Anchora evidence API · loopback probe",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        responses={
            n: {"model": Failure} for n in [400, 401, 404, 408, 409, 413, 415, 422, 500, 503, 504]
        },
    )
    # This prototype deliberately accepts only one in-flight write, including upload.
    slot = BoundedSemaphore(1)

    def authenticate(
        request: Request, auth: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
    ):
        if (
            auth
            and auth.credentials.isascii()
            and len(request.headers.getlist("authorization")) == 1
        ):
            for token, scope in tokens.items():
                if secrets.compare_digest(auth.credentials, token):
                    return scope
        raise HTTPException(401, "UNAUTHORIZED", headers={"WWW-Authenticate": "Bearer"})

    async def writer(
        request: Request,
        scope: Annotated[str, Depends(authenticate)],
        key: Annotated[str, Header(alias="Idempotency-Key")],
    ):
        if request.query_params:
            raise HTTPException(400, "INVALID_REQUEST")
        if (
            not key
            or not re.fullmatch(KEY, key)
            or len(request.headers.getlist("idempotency-key")) != 1
        ):
            raise HTTPException(400, "BAD_KEY")
        if not slot.acquire(blocking=False):
            raise HTTPException(503, "BUSY", headers={"Retry-After": "1"})
        try:
            yield scope, key
        finally:
            slot.release()

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "INVALID_REQUEST"}, status_code=422)

    @app.middleware("http")
    async def private(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post(
        "/v1/versions",
        response_model=ImportResult,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {XLSX: {"schema": {"type": "string", "format": "binary"}}},
            }
        },
    )
    async def upload(
        request: Request,
        access: Annotated[tuple[str, str], Depends(writer)],
        parent: Annotated[str | None, Header(alias="Parent-Version-Id")] = None,
    ):
        if parent is not None and (
            not re.fullmatch(ID, parent) or len(request.headers.getlist("parent-version-id")) != 1
        ):
            raise HTTPException(400, "BAD_PARENT")
        data = await body(request, XLSX, MAX_FILE)
        return await run_in_threadpool(transact, path, save_version, *access, parent, data)

    @app.post(
        "/v1/versions/{version_id}/citations",
        response_model=CitationResult,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": Span.model_json_schema()}},
            }
        },
    )
    async def select(
        version_id: str, request: Request, access: Annotated[tuple[str, str], Depends(writer)]
    ):
        data = await body(request, "application/json", MAX_SELECTION)
        try:
            span = Span.model_validate(json.loads(data.decode("utf-8"), object_pairs_hook=unique))
        except (ValueError, RecursionError):
            raise HTTPException(422, "INVALID_SELECTION") from None
        return await run_in_threadpool(transact, path, save_citation, *access, version_id, span)

    @app.get("/v1/citations/{citation_id}/verification", response_model=CheckResult)
    def check(
        citation_id: str,
        request: Request,
        scope: Annotated[str, Depends(authenticate)],
        version_id: str | None = None,
    ):
        if (
            set(request.query_params) - {"version_id"}
            or len(request.query_params.getlist("version_id")) > 1
        ):
            raise HTTPException(400, "INVALID_REQUEST")
        return transact(path, verify, scope, citation_id, version_id)

    return app
