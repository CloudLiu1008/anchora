"""Offline a2 -> a3 -> a2 installation and data round trip using two local wheels."""

import ast
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tomllib
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from runpy import run_path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
OLD = "0.2.0a2"
NEW = "0.2.0a3"


def denied(registry, principal, scope="lab"):
    from anchora import AnchoraError

    try:
        registry.session(scope, principal)
    except AnchoraError as exc:
        assert exc.code == "ACCESS_DENIED"
    else:
        raise AssertionError("unexpected access")


def check_data(phase):
    from anchora import AnchoraError
    from anchora.access import Registry
    from anchora.runtime import fingerprint

    path = Path("review.db")
    if phase == "before":
        run_path("lab.py")["main"](Path.cwd())
    assert path.is_file()
    admin = Registry(path)
    with closing(sqlite3.connect(path)) as conn:
        (key,) = conn.execute("SELECT run_id FROM anchora_runs WHERE subject='sample'").fetchone()
    denied(admin, "sam")
    raw = admin.backup("lab", key)
    if phase == "before":
        Path("expected").write_text(fingerprint(raw))
        admin.grant("retiring", "former", "reader")
        return
    assert fingerprint(raw) == Path("expected").read_text()
    if phase == "upgrade":
        from anchora.recovery import recover, snapshot, state

        assert admin.session("lab", "alex").get("lab", key).state == "accepted"
        w = admin.session("lab", "extractor")
        r = w.submit(scope="lab", subject="paid", key="new", inputs=fingerprint(b"paid"), budget=8)
        w.dispatch("lab", w.claim("lab", r.run_id), reserve=7)
        image = snapshot(admin)
        admin.revoke("lab", "alex")
        admin.retire("retiring")
        safe = recover(
            Path("rebuilt.db"), image, expected=fingerprint(image), current=lambda: state(admin)
        )
        denied(safe, "extractor")
        safe.grant("lab", "operator", "operator")
    assert Path("rebuilt.db").is_file()
    for db in (admin, Registry(Path("rebuilt.db"))):
        denied(db, "alex")
        denied(db, "former", "retiring")
        try:
            db.grant("retiring", "former", "reader")
        except AnchoraError as e:
            assert e.code == "SCOPE_RETIRED"
        else:
            raise AssertionError("retirement lost")
        assert db.backup("lab", key) == raw
        session = db.session("lab", "extractor" if db is admin else "operator")
        assert session.get("lab", key).state == "accepted"
        assert session.history("lab", key)[-1].action == ("review" if db is admin else "recover")
        (paid,) = session.pending("lab")
        assert paid.state == "dispatched" and paid.reserved == 7
        if phase == "rollback" and db is not admin:
            assert session.reconcile("lab", paid, actor="operator", charge=5).spent == 5


def plain(group):
    # Only the core lookup. No process limits, citations, state, audit or access checks.
    from io import BytesIO

    buf = BytesIO()
    if group == "xlsx":
        from openpyxl import Workbook, load_workbook

        w = Workbook()
        w.active.append(["Part X", "Reading"])
        w.active.append(["Batch 203", "0.07 mm"])
        w.save(buf)
        assert load_workbook(buf).active["B2"].value == "0.07 mm"
    else:
        import re

        from docx import Document

        for lines, expected in [
            (["FX-730 inspect connector", "FX-73 inspect display"], [2]),
            (["FX-730 inspect housing", "FX-73.2 inspect sensor"], []),
        ]:
            buf = BytesIO()
            doc = Document()
            for line in lines:
                doc.add_paragraph(line)
            doc.save(buf)
            hits = [
                n
                for n, p in enumerate(Document(buf).paragraphs, 1)
                if re.match(r"^FX-73\s", p.text)
            ]
            assert hits == expected


def sample(python, folder, script, group, old, new, pins):
    def call(*args):
        start = perf_counter()
        subprocess.run(args, cwd=folder, check=True, stdout=subprocess.DEVNULL)
        return round(1000 * (perf_counter() - start), 1)

    def child(*args):
        return call(python, "-I", "-B", "-X", "utf8", *args)

    call("uv", "venv", "--python", sys.executable, "env")
    rows = []
    for phase, wheel, expected in [
        ("before", old, OLD),
        ("upgrade", new, NEW),
        ("rollback", old, OLD),
    ]:
        ms = call(
            "uv",
            "pip",
            "install",
            "--python",
            python,
            "--constraint",
            pins,
            f"anchora[{group}] @ {wheel.as_uri()}",
        )
        call("uv", "pip", "check", "--python", python)
        child("check.py", "verify", expected, group, phase)
        child("check.py", "host", script)
        times = [child("check.py", "host", script) for _ in range(5)]
        rows.append(
            {
                "phase": phase,
                "version": expected,
                "install_ms": ms,
                "host_ms": times,
                "median_ms": median(times),
            }
        )
        if phase == "upgrade":
            child("check.py", "plain", group)
            direct = [child("check.py", "plain", group) for _ in range(5)]
            rows[-1].update(lookup_ms=direct, lookup_median_ms=median(direct))
    source = (folder / script).read_text(encoding="utf-8")
    imports = {
        a.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("anchora")
        for a in node.names
    }
    return {
        "extra": group,
        "script": script,
        "lines": sum(
            bool(s.strip()) and not s.strip().startswith("#") for s in source.splitlines()
        ),
        "imports": sorted(imports),
        "runs": rows,
    }


def main(old, new):
    assert sys.flags.optimize == 0
    assert sys.platform in ("win32", "linux")
    os.environ.update(UV_OFFLINE="1", UV_LINK_MODE="copy", UV_QUIET="1")
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    work = ROOT / ".local"
    work.mkdir(exist_ok=True)
    results = []
    with TemporaryDirectory(dir=work) as temp:
        pins = Path(temp) / "pins.txt"
        pins.write_text(
            "".join(
                f"{p['name']}=={p['version']}\n"
                for p in locked["package"]
                if p["name"] != "anchora"
            )
        )
        for group, script in (("xlsx", "lab.py"), ("docx", "service.py")):
            folder = Path(temp) / group
            folder.mkdir()
            shutil.copyfile(ROOT / "examples" / script, folder / script)
            shutil.copyfile(__file__, folder / "check.py")
            python = folder / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            results.append(sample(python, folder, script, group, old, new, pins))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    if sys.argv[1] == "verify":
        assert version("anchora") == sys.argv[2]
        if sys.argv[3] == "xlsx":
            check_data(sys.argv[4])
    elif sys.argv[1] == "host":
        run_path(sys.argv[2], run_name="__main__")
    elif sys.argv[1] == "plain":
        plain(sys.argv[2])
    else:
        main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
