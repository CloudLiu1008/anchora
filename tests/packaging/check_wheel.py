"""A19–A26. Fresh environments and isolated interpreters for every consumer."""

import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
FULL = "pdf,xlsx,docx"


def check(wheel):
    with ZipFile(wheel) as z:
        assert "anchora/py.typed" in z.namelist()
        assert all(name.startswith("anchora/") or ".dist-info/" in name for name in z.namelist())
    scratch = ROOT / ".local"
    scratch.mkdir(exist_ok=True)
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    with TemporaryDirectory(dir=scratch) as directory:
        shared = Path(directory)
        pins = shared / "constraints.txt"
        pins.write_text(
            "".join(
                f"{p['name']}=={p['version']}\n"
                for p in locked["package"]
                if p["name"] != "anchora"
            )
        )
        for group in ("xlsx", "base", "pdf", "docx", FULL):
            work = shared / group.replace(",", "-")
            work.mkdir()
            python = work / "env" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            spec = str(wheel) if group == "base" else f"anchora[{group}] @ {wheel.as_uri()}"
            for cmd in (
                ("venv", "--python", sys.executable, "env"),
                ("pip", "install", "--python", python, "--constraint", pins, spec),
                ("pip", "check", "--python", python),
            ):
                subprocess.run(["uv", *cmd], cwd=work, check=True)
            for path in [
                *(ROOT / "examples").glob("*.py"),
                ROOT / "tests/packaging/consumer.py",
                ROOT / "tests/packaging/offline.py",
            ]:
                shutil.copyfile(path, work / path.name)
            shutil.copytree(
                ROOT / "tests/fixtures",
                work / "samples",
                ignore=shutil.ignore_patterns("*.py", "__pycache__"),
            )
            env = {
                key: os.environ[key]
                for key in ("SYSTEMROOT", "WINDIR", "LANG", "LC_ALL")
                if key in os.environ
            }
            env.update(TEMP=str(work), TMP=str(work), HOME=str(work), USERPROFILE=str(work))

            def run(*args, python=python, group=group, work=work, env=env):
                subprocess.run(
                    [python, "-I", "-X", "utf8", "offline.py", group, *args],
                    cwd=work,
                    env=env,
                    check=True,
                )

            run("consumer.py", "samples/a1", group)
            run("evidence_roundtrip.py", "samples/v1")
            run(
                "pdf_evidence.py", "samples/pdf-v1", *([] if "pdf" in group else ["--archive-only"])
            )
            if "xlsx" in group:
                run("inspection.py", "create", "lab")
                run("inspection.py", "replay", "lab")
                if group == "xlsx":
                    shutil.copytree(work / "lab", shared / "archive")
            if group == "base":
                shutil.copytree(shared / "archive", work / "lab")
                run("inspection.py", "replay", "lab")
            if group == FULL:
                run("projection.py", "samples/a1")
                # The optional ledger intentionally uses SQLite. Keep the original
                # no-database audit intact for the evidence APIs.
                subprocess.run(
                    [python, "-I", "-X", "utf8", "review.py"], cwd=work, env=env, check=True
                )
            if group in ("xlsx", "docx") and sys.platform in ("win32", "linux"):
                script = "lab.py" if group == "xlsx" else "service.py"
                # Isolate each new consumer from sibling code, archived samples and the checkout.
                standalone = work / "independent"
                standalone.mkdir()
                shutil.copyfile(work / script, standalone / script)
                subprocess.run(
                    [python, "-I", "-X", "utf8", script], cwd=standalone, env=env, check=True
                )
            print(f"{group} wheel check passed", flush=True)


if __name__ == "__main__":
    check(Path(sys.argv[1]).resolve(strict=True))
