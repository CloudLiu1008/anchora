import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
from pathlib import Path
from threading import Event

import anchora as sdk
import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

import app

ROOT = Path(__file__).resolve().parents[2] / "tests/fixtures/a1"
X = (ROOT / "x1.xlsx").read_bytes()
Y = (ROOT / "x2.xlsx").read_bytes()


@pytest.fixture
def local(tmp_path):
    path = tmp_path / "lab.db"
    first, second = secrets.token_hex(32), secrets.token_hex(32)
    with TestClient(app.create_app(path, {first: "a", second: "b"})) as client:
        yield client, path, first, second


def head(token, key="one", mime=app.XLSX):
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": key, "Content-Type": mime}


def upload(client, token, data=X, key="one", **extra):
    return client.post("/v1/versions", headers=head(token, key) | extra, content=data)


def cite(client, token, v, **changes):
    block = next(b for b in v["blocks"] if b["locator"]["address"] == "C2")
    data = {
        "block_id": block["block_id"],
        "parse_id": v["parse_id"],
        "start": 0,
        "end": len(block["text"]),
    }
    return client.post(
        f"/v1/versions/{v['version_id']}/citations",
        headers=head(token, "cite", "application/json"),
        json=data | changes,
    )


def test_version_replay_and_scope(local):
    c, path, a, b = local
    v = upload(c, a).json()
    assert upload(c, a).json() == v
    assert upload(c, a, Y).status_code == 409
    assert upload(c, b, Y, "parent", **{"Parent-Version-Id": v["version_id"]}).status_code == 404
    assert cite(c, b, v).status_code == 404
    assert cite(c, a, v, parse_id="0" * 32).status_code == 409
    assert cite(c, a, v, quote="private").status_code == 422
    assert cite(c, a, v, end=True).status_code == 422
    assert cite(c, a, v, end=40).json()["detail"] == "INVALID_SPAN"
    e = cite(c, a, v).json()
    assert cite(c, a, v).json() == e
    assert cite(c, a, v, start=1).status_code == 409
    url = f"/v1/citations/{e['citation_id']}/verification"
    assert c.get(url, headers=head(a)).json()["status"] == "matched"
    assert c.get(url, headers=head(b)).status_code == 404
    assert c.get(url + "?scope=a", headers=head(b)).status_code == 400
    assert c.get(url).status_code == 401
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("select count(*) from citations").fetchone() == (1,)
        db.execute("update versions set original=?", (Y,))
    assert c.get(url, headers=head(a)).json()["reason"] == "DIGEST_MISMATCH"
    assert cite(c, a, v).status_code == 409
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("update versions set original=NULL")
    assert c.get(url, headers=head(a)).json() == {
        "status": "unavailable",
        "reason": "SOURCE_UNAVAILABLE",
    }
    assert upload(c, a).status_code == 409
    assert cite(c, a, v).status_code == 409


def test_unicode_code_points_and_coverage(local):
    c, _, a, _ = local
    book = Workbook()
    book.active["C2"] = "📄32 GB"
    buf = BytesIO()
    book.save(buf)
    v = upload(c, a, buf.getvalue()).json()
    assert cite(c, a, v, start=1, end=6).json()["quote"] == "32 GB"
    partial = upload(c, a, (ROOT / "condition.xlsx").read_bytes(), "partial").json()
    assert partial["status"] == "partial" and partial["coverage"]["gaps"]
    unreadable = upload(c, a, (ROOT / "hidden.xlsx").read_bytes(), "hidden").json()
    assert unreadable["status"] == "unreadable" and not unreadable["blocks"]
    assert (
        upload(c, a, (ROOT / "formula.xlsx").read_bytes(), "formula").json()["detail"] == "FORMULA"
    )


def test_minimal_input_and_errors(local):
    c, path, a, _ = local
    assert c.post("/v1/versions", content=X).status_code == 401
    assert (
        c.post("/v1/versions", headers={"Authorization": "Bearer " + a}, content=X).status_code
        == 422
    )
    assert upload(c, a, b"secret-marker", **{"Content-Type": "text/plain"}).status_code == 415
    assert upload(c, a, b"").status_code == 400
    assert upload(c, a, b"x" * (app.MAX_FILE + 1)).status_code == 413
    assert upload(c, a, iter([b"x" * app.MAX_FILE, b"x"])).status_code == 413
    bad = upload(c, a, b"secret-marker")
    assert bad.status_code == 422 and "secret-marker" not in bad.text
    assert bad.headers["cache-control"] == "no-store"
    url = "/v1/versions/unknown/citations"
    for body in [b'{"start":1,"start":0}', b"[]", b"null", b"\xff", b'{"quote":"secret-marker"}']:
        bad = c.post(url, headers=head(a, "id", "application/json"), content=body)
        assert bad.status_code == 422 and "secret-marker" not in bad.text
    assert (
        c.post(url, headers=head(a, "id", "application/json"), content=b"x" * 2049).status_code
        == 413
    )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("select count(*) from versions").fetchone() == (0,)


def test_busy_and_parser_failure(local, monkeypatch):
    c, path, a, _ = local
    inside, release = Event(), Event()

    def stalled(**kw):
        inside.set()
        assert release.wait(10)
        raise sdk.AnchoraError("PARSER_TIMEOUT", "worker")

    monkeypatch.setattr(app, "parse_isolated", stalled)
    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(upload, c, a)
        try:
            assert inside.wait(10)
            other = upload(c, a)
            assert other.status_code == 503 and other.json()["detail"] == "BUSY"
        finally:
            release.set()
        assert work.result().status_code == 504
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("select count(*) from versions").fetchone() == (0,)


def test_write_rollback_and_retry(local):
    c, path, a, _ = local
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""CREATE TRIGGER fail AFTER INSERT ON versions
                     BEGIN SELECT RAISE(ABORT,'hidden-storage-detail'); END""")
    response = upload(c, a)
    assert response.status_code == 503 and "hidden" not in response.text
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("select count(*) from versions").fetchone() == (0,)
        db.execute("DROP TRIGGER fail")
    assert upload(c, a).status_code == 200


def test_offline_removal_and_credential_rotation(tmp_path):
    path = tmp_path / "archive.db"
    a, b = secrets.token_hex(32), secrets.token_hex(32)
    with TestClient(app.create_app(path, {a: "a", b: "b"})) as client:
        first = upload(client, a).json()
        second = upload(client, b).json()
        assert first["version_id"] != second["version_id"]
        old = cite(client, a, first).json()["citation_id"]
        kept = cite(client, b, second).json()["citation_id"]
    # Simulate an offline administrator after all writers have stopped.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("DELETE FROM citations WHERE scope=?", ("a",))
        db.execute("DELETE FROM versions WHERE scope=?", ("a",))
    with TestClient(app.create_app(path, {b: "b"})) as c:
        link = f"/v1/citations/{old}/verification"
        assert c.get(link, headers=head(a)).status_code == 401
        assert c.get(link, headers=head(b)).status_code == 404
        assert (
            c.get(f"/v1/citations/{kept}/verification", headers=head(b)).json()["status"]
            == "matched"
        )


def test_no_client_supplied_authority(local):
    c, path, a, _ = local
    assert c.post("/v1/versions?scope=b", headers=head(a), content=X).status_code == 400
    assert (
        c.post(
            "/v1/versions", headers=[*head(a).items(), ("Authorization", "Bearer bogus")], content=X
        ).status_code
        == 401
    )
    assert c.get("/openapi.json").status_code == 404
    spec = c.app.openapi()
    assert len(spec["paths"]) == 3
    assert all(op["security"] for item in spec["paths"].values() for op in item.values())
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("select count(*) from versions").fetchone() == (0,)


def test_schema_matches_export(tmp_path):
    import json

    schema = app.create_app(tmp_path / "schema.db", {secrets.token_hex(32): "a"}).openapi()
    published = json.loads((Path(__file__).resolve().parents[1] / "openapi.json").read_bytes())
    assert schema == published

    def visit(obj):
        if isinstance(obj, dict):
            if "$ref" in obj:
                assert obj["$ref"].startswith("#/components/schemas/")
                assert obj["$ref"].split("/")[-1] in schema["components"]["schemas"]
            for item in obj.values():
                visit(item)
        elif isinstance(obj, list):
            for item in obj:
                visit(item)

    visit(published)
