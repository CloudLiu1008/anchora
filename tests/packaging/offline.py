"""Run a consumer in isolated mode under a deny-by-default audit of external I/O."""

import os
import runpy
import sys
from importlib.util import find_spec
from pathlib import Path

group, script = sys.argv[1:3]
sys.argv = sys.argv[2:]
root = Path.cwd().resolve()
allowed = (root, Path(sys.base_prefix).resolve())
attempts = []


def audit(event, args):
    denied = event.startswith(("socket.", "sqlite3.", "subprocess.")) or event == "os.system"
    if event == "open" and isinstance(args[0], (str, bytes)):
        path = Path(os.fsdecode(args[0])).resolve()
        denied = not any(path.is_relative_to(base) for base in allowed)
    if denied:
        attempts.append(event)
        raise RuntimeError("offline policy")


sys.addaudithook(audit)
import anchora

assert Path(anchora.__file__).resolve().is_relative_to(sys.prefix)
assert all(name not in sys.modules for name in ("docx", "openpyxl", "pdfminer"))
assert all(
    find_spec(k) is None
    for k in ("reportlab", "pypdf", "pytest", "sqlalchemy", "fastapi", "django", "flask")
)
for name, installed in (
    ("docx", "docx" in group),
    ("openpyxl", "xlsx" in group),
    ("pdfminer", "pdf" in group),
    ("defusedxml", "docx" in group or "xlsx" in group),
):
    assert bool(find_spec(name)) == installed, name
runpy.run_path(script, run_name="__main__")
assert not attempts, attempts
