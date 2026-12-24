"""Windows process peak working set and elapsed parse time, including cold adapter import."""

import ctypes
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path
from time import perf_counter

import anchora as a


def peak_mib():
    if os.name != "nt":
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return rss / (1024**2 if sys.platform == "darwin" else 1024)

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32),
            ("faults", ctypes.c_uint32),
            ("peak", ctypes.c_size_t),
            ("remaining", ctypes.c_size_t * 7),
        ]

    data = Counters()
    data.cb = ctypes.sizeof(data)
    if not ctypes.windll.psapi.GetProcessMemoryInfo(
        ctypes.c_void_p(-1), ctypes.byref(data), data.cb
    ):
        raise ctypes.WinError()
    return data.peak / 1024**2


def once(path):
    raw = path.read_bytes()
    start = perf_counter()
    v = a.register(
        scope_id="demo", document_id="d", version_id="v", format=path.suffix[1:], raw=raw
    )
    s = a.parse(scope_id="demo", version=v, parse_id="p", raw=raw)
    elapsed = (perf_counter() - start) * 1000
    print(json.dumps([len(raw), len(s.coverage.units), len(s.blocks), elapsed, peak_mib()]))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        once(Path(sys.argv[1]))
    else:
        root = Path(__file__).resolve().parents[1] / "fixtures"
        for source in (
            "pdf-v1/sample.pdf",
            "a1/body.docx",
            "a1/gaps.docx",
            "a1/x2.xlsx",
            "a1/condition.xlsx",
            "a1/mixed.pdf",
        ):
            values = [
                json.loads(subprocess.check_output([sys.executable, "-I", __file__, root / source]))
                for _ in range(5)
            ]
            print(
                source,
                *values[0][:3],
                round(statistics.median(v[3] for v in values), 2),
                round(max(v[4] for v in values), 2),
            )
