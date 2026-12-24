"""Run the public consumers as an independent process without source imports."""

import json
import subprocess
import sys
from pathlib import Path


def test_shared_review_example(tmp_path):
    script = Path(__file__).resolve().parents[1] / "examples" / "review.py"
    result = subprocess.check_output([sys.executable, "-I", script], cwd=tmp_path, text=True)
    scores = json.loads(result)
    assert scores["cases"] == scores["verified_receipts"] == scores["decisions"] == 8
    assert scores["positions"] == scores["exact_fields"] == 16
    assert scores["bad_accepts"] == scores["unrelated_blocks"] == 0
