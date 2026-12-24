"""Start a private loopback service twice and run a Node-only client against it."""

import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path
from time import monotonic, perf_counter, sleep

import uvicorn

from app import create_app

HERE = Path(__file__).resolve().parent


def serve():
    app = create_app(
        Path("demo.db"), {os.environ.pop("DEMO_A"): "a", os.environ.pop("DEMO_B"): "b"}
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=0,
                access_log=False,
                proxy_headers=False,
                log_level="error",
                limit_concurrency=16,
            )
        )
        Path("port.tmp").write_text(str(sock.getsockname()[1]))
        Path("port.tmp").replace("port")
        server.run(sockets=[sock])


@contextmanager
def live(folder, env):
    ready = folder / "port"
    ready.unlink(missing_ok=True)
    with subprocess.Popen([sys.executable, __file__, "serve"], cwd=folder, env=env) as service:
        try:
            deadline = monotonic() + 15
            while not ready.exists():
                if service.poll() is not None or monotonic() > deadline:
                    raise RuntimeError("API failed to start")
                sleep(0.02)
            yield ready.read_text()
        finally:
            service.terminate()
            try:
                service.wait(timeout=5)
            except subprocess.TimeoutExpired:
                service.kill()


def baseline(client):
    """Same bytes and isolated parser. Exclude DB, HTTP, client startup and fixture I/O."""
    from anchora import Selection, cite, register, verify
    from anchora.isolation import parse_isolated

    elapsed = {}
    rows = []
    parent = None
    for n in [1, 2]:
        raw = (client / f"x{n}.xlsx").read_bytes()
        ts = perf_counter()
        v = register(
            scope_id="a",
            document_id="config",
            version_id=f"v{n}",
            format="xlsx",
            raw=raw,
            parent=parent,
        )
        snap = parse_isolated(scope_id="a", version=v, raw=raw, parse_id=f"p{n}")
        elapsed[f"import{n}"] = round((perf_counter() - ts) * 1000, 1)
        (b,) = [b for b in snap.blocks if b.locator.sheet == "配置" and b.locator.address == "C2"]
        args = {"scope_id": "a", "version": v, "snapshot": snap, "raw": raw}
        ts = perf_counter()
        e = cite(
            **args,
            evidence_id=f"e{n}",
            selection=Selection(
                version_id=v.version_id,
                parse_id=snap.parse_id,
                block_id=b.block_id,
                start=0,
                end=len(b.text),
            ),
        )
        elapsed[f"cite{n}"] = round((perf_counter() - ts) * 1000, 3)
        assert e.quote == ("16 GB" if n == 1 else "32 GB")
        assert verify(**args, evidence=e).status == "matched"
        rows.append((args, e))
        parent = v
    args, e = rows[0]
    assert verify(**rows[1][0], evidence=e).reason == "VERSION_MISMATCH"
    assert verify(**(args | {"raw": None}), evidence=e).reason == "SOURCE_UNAVAILABLE"
    return elapsed


def main():
    node = shutil.which("node")
    if node is None:
        raise RuntimeError("Install Node.js 24")
    env = {
        k: os.environ[k]
        for k in ("SystemRoot", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL")
        if k in os.environ
    }
    env.update(DEMO_A=secrets.token_hex(32), DEMO_B=secrets.token_hex(32), PATH="")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        client = root / "client"
        client.mkdir()
        shutil.copyfile(HERE / "client.ts", client / "client.ts")
        for name in ["x1.xlsx", "x2.xlsx"]:
            shutil.copyfile(HERE.parent / "tests/fixtures/a1" / name, client / name)

        def run(port, phase):
            out = subprocess.check_output(
                [node, "client.ts", phase, port], cwd=client, env=env, timeout=70
            )
            return json.loads(out)

        direct = baseline(client)
        with live(root, env) as port:
            first = run(port, "create")
        dbpath = root / "demo.db"
        size = dbpath.stat().st_size
        with live(root, env) as port:
            second = run(port, "restart")
            with closing(sqlite3.connect(dbpath)) as db, db:
                assert db.execute("SELECT count(*) FROM versions").fetchone() == (2,)
                assert db.execute("SELECT count(*) FROM citations").fetchone() == (2,)
                assert (
                    db.execute("UPDATE versions SET original=NULL WHERE request_key='v1'").rowcount
                    == 1
                )
            last = run(port, "missing")
        print(
            json.dumps(
                {"direct_ms": direct, "sqlite_bytes": size, "checks": [first, second, last]},
                indent=2,
            )
        )


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        serve()
    elif sys.argv[1:] == ["schema"]:
        with tempfile.TemporaryDirectory() as temp:
            app = create_app(Path(temp) / "test.db", {secrets.token_hex(32): "test"})
            print(json.dumps(app.openapi(), indent=2, ensure_ascii=False))
    else:
        main()
