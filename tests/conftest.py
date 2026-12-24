from pathlib import Path

import anchora as a
import pytest

SAMPLES = Path(__file__).parent / "fixtures" / "v1"


@pytest.fixture
def saved():
    return {
        "scope_id": "demo",
        "raw": (SAMPLES / "report.xlsx").read_bytes(),
        **{
            key: a.load_record((SAMPLES / f"{key}.json").read_bytes())
            for key in ("version", "snapshot", "evidence")
        },
    }


@pytest.fixture
def manual():
    return a.load_record((SAMPLES / "manual.json").read_bytes())
