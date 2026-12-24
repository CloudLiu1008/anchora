"""Run the public consumers as an independent process without source imports."""

import json
import subprocess
import sys
from pathlib import Path

import pytest


def test_shared_review_example(tmp_path):
    script = Path(__file__).resolve().parents[1] / "examples" / "review.py"
    result = subprocess.check_output([sys.executable, "-I", script], cwd=tmp_path, text=True)
    scores = json.loads(result)
    assert scores["cases"] == scores["verified_receipts"] == scores["decisions"] == 8
    assert scores["positions"] == scores["exact_fields"] == 16
    assert scores["bad_accepts"] == scores["unrelated_blocks"] == 0


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="parser worker support")
@pytest.mark.parametrize("name", ["lab", "service"])
def test_independent_apps(tmp_path, name):
    app = Path(__file__).resolve().parents[1] / "examples" / (name + ".py")
    subprocess.run([sys.executable, "-I", app], cwd=tmp_path, check=True, timeout=55)


def test_synthetic_baseline(tmp_path):
    script = Path(__file__).resolve().parents[1] / "examples" / "benchmark.py"
    output = json.loads(
        subprocess.check_output([sys.executable, "-I", script], cwd=tmp_path, text=True)
    )
    assert set(output["summary"]) == {"rules"}
    assert output["summary"]["rules"]["exact"] == 8
    assert output["summary"]["rules"]["withheld"] == 4
    assert len(output["records"]) == 12
