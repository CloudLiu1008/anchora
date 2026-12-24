"""Synthetic worker and parent boundary checks. No external services."""

import os
import subprocess
import sys
import traceback
from pathlib import Path
from time import monotonic

import anchora as a
import pytest
from anchora import isolation as worker
from anchora.isolation import parse_isolated

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "tests/fixtures/a1"
MARK = "private-worker-472718"
pytestmark = pytest.mark.skipif(
    sys.platform not in ("win32", "linux"), reason="unsupported worker OS"
)


def inputs(name="single.pdf", limits=None):
    raw = (SAMPLES / name).read_bytes()
    version = a.register(
        scope_id="demo",
        document_id=MARK,
        version_id="v",
        raw=raw,
        format=name.split(".")[-1],
        limits=limits or a.Limits(),
    )
    return {"scope_id": "demo", "version": version, "parse_id": "p", "raw": raw}


@pytest.mark.parametrize(
    "name", ["single.pdf", "mixed.pdf", "body.docx", "gaps.docx", "x2.xlsx", "hidden.xlsx"]
)
def test_same_snapshot(name):
    args = inputs(name)
    assert parse_isolated(**args) == a.parse(**args)


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("formula.xlsx", "FORMULA"),
        ("broken.pdf", "CORRUPT_INPUT"),
        ("revision.docx", "UNRESOLVED_REVISION"),
    ],
)
def test_worker_errors(name, code):
    with pytest.raises(a.AnchoraError, match=code) as caught:
        parse_isolated(**inputs(name))
    assert caught.value.__context__ is caught.value.__cause__ is None


def test_registered_limits():
    args = inputs("mixed.pdf", a.Limits(max_pages=2))
    with pytest.raises(a.AnchoraError, match="LIMIT_RELAXED"):
        parse_isolated(**args, limits=a.Limits())
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as err:
        parse_isolated(**args)
    assert err.value.safe_context == {"limit": "max_pages"}
    assert parse_isolated(**inputs(), limits=a.Limits(max_pages=1)).limits.max_pages == 1


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"scope_id": "other"}, "SCOPE_MISMATCH"),
        ({"raw": b"swapped"}, "DIGEST_MISMATCH"),
        ({"timeout": True}, "INVALID_INPUT"),
        ({"timeout": float("nan")}, "INVALID_INPUT"),
        ({"timeout": 0}, "INVALID_INPUT"),
        ({"memory_mib": 513}, "INVALID_INPUT"),
        ({"max_output_bytes": a.MAX_ARCHIVE_BYTES + 1}, "INVALID_INPUT"),
        ({"parse_id": "bad\nid"}, "INVALID_INPUT"),
    ],
)
def test_no_spawn_on_bad_request(monkeypatch, change, code):
    monkeypatch.setattr(worker, "_run", lambda *a: pytest.fail("worker launched"))
    with pytest.raises(a.AnchoraError, match=code):
        parse_isolated(**{**inputs(), **change})


def launch_probe(monkeypatch, program):
    old = subprocess.Popen
    created = []

    def start(cmd, **options):
        assert "-I" in cmd and not options["shell"] and options["close_fds"]
        assert MARK not in repr(cmd) + repr(options["env"])
        assert options["stderr"] == subprocess.DEVNULL
        if program:
            cmd = [*cmd[: cmd.index("-m")], "-c", program]
        child = old(cmd, **options)
        created.append((child, Path(options["cwd"])))
        return child

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setenv("SAMPLE_PROVIDER_KEY", MARK)
    return created


def cleaned(created):
    ((process, folder),) = created
    assert process.poll() is not None
    assert process.stdin.closed and process.stdout.closed
    assert not folder.exists()


def test_minimal_process(monkeypatch):
    created = launch_probe(
        monkeypatch,
        r"""
import os,sys,tempfile
from pathlib import Path
request=sys.stdin.buffer.read()
assert b'private-worker-472718' not in request
assert 'SAMPLE_PROVIDER_KEY' not in os.environ and 'PATH' not in os.environ
assert sys.flags.isolated and sys.flags.dont_write_bytecode
assert Path.cwd().resolve()==Path(tempfile.gettempdir()).resolve()
assert Path.cwd().resolve()==Path.home().resolve()
assert int(request.split(b'\n',1)[0])==os.getpid()
print("ok",end="")
""",
    )
    args = inputs()
    with pytest.raises(a.AnchoraError, match="PARSER_FAILURE"):
        parse_isolated(**args)
    cleaned(created)
    assert created[0][0].returncode == 0


def test_timeout_and_cleanup(monkeypatch):
    created = launch_probe(monkeypatch, "import time;time.sleep(20)")
    start = monotonic()
    with pytest.raises(a.AnchoraError, match="PARSER_TIMEOUT"):
        parse_isolated(**inputs("body.docx"), timeout=0.15)
    assert monotonic() - start < 6
    cleaned(created)


def test_transient_directory_lock(monkeypatch):
    cleanup = worker.tempfile.TemporaryDirectory.cleanup
    attempts = []

    def delayed(directory):
        if not attempts:
            attempts.append(1)
            error = PermissionError()
            error.winerror = 32
            raise error
        cleanup(directory)

    monkeypatch.setattr(worker.tempfile.TemporaryDirectory, "cleanup", delayed)
    with worker._workspace() as directory:
        path = Path(directory)
        assert path.is_dir()
    assert attempts and not path.exists()


def test_output_boundary():
    args = inputs("single.pdf")
    snapshot = a.parse(**args)
    size = len(a.dump_record(snapshot))
    assert parse_isolated(**args, max_output_bytes=size) == snapshot
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as exc:
        parse_isolated(**args, max_output_bytes=size - 1)
    assert exc.value.safe_context == {"limit": "max_output_bytes"}


def test_output_cap_and_cleanup(monkeypatch):
    created = launch_probe(
        monkeypatch,
        "import sys,time;sys.stdout.buffer.write(b'z'*131072);sys.stdout.flush();time.sleep(20)",
    )
    with pytest.raises(a.AnchoraError, match="LIMIT_EXCEEDED") as caught:
        parse_isolated(**inputs("body.docx"), max_output_bytes=128, timeout=6)
    assert caught.value.safe_context == {"limit": "max_output_bytes"}
    cleaned(created)


@pytest.mark.parametrize("status", [0, 7])
def test_unknown_message_or_crash_is_private(status, monkeypatch, caplog, capfd):
    created = launch_probe(
        monkeypatch,
        f"import sys;print('{MARK}',file=sys.stderr);print('!{MARK}:{MARK}');sys.exit({status})",
    )
    with pytest.raises(a.AnchoraError, match="PARSER_FAILURE") as caught:
        parse_isolated(**inputs())
    cleaned(created)
    exc = caught.value
    assert exc.__context__ is exc.__cause__ is None
    assert MARK not in repr(vars(exc)) + caplog.text + "".join(
        traceback.format_exception(exc)
    ) + "".join(capfd.readouterr())


@pytest.mark.parametrize(
    "changes",
    [
        {"scope_id": "other"},
        {"version_id": "other"},
        {"parse_id": "other"},
        {"sha256": "0" * 64},
        {"limits": a.Limits(max_pages=4)},
    ],
)
def test_parent_rechecks(changes, monkeypatch):
    args = inputs()
    fake = a.dump_record(a.parse(**args).model_copy(update=changes))
    monkeypatch.setattr(worker, "_run", lambda *args: fake)
    with pytest.raises(a.AnchoraError, match="WORKER_MISMATCH"):
        parse_isolated(**args)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object")
def test_no_fallback_when_job_setup_fails(monkeypatch):
    created = launch_probe(monkeypatch, None)

    def fail(*args):
        raise OSError(MARK)

    monkeypatch.setattr(worker, "_windows_job", fail)
    with pytest.raises(a.AnchoraError, match="ISOLATION_UNAVAILABLE"):
        parse_isolated(**inputs())
    cleaned(created)


def test_actual_worker_resource_limits(monkeypatch):
    created = launch_probe(
        monkeypatch,
        r"""
import os,sys,subprocess
from anchora.isolation import _linux_limits
if sys.platform=="linux":
    _linux_limits(128*1024*1024)
    import resource
    assert resource.getrlimit(resource.RLIMIT_AS)==(128*1024*1024,)*2
    assert resource.getrlimit(resource.RLIMIT_NPROC)==(0,0)
assert int(sys.stdin.buffer.readline())==os.getpid()
try:
    data=bytearray(160*1024*1024)
except MemoryError:
    print("memory-limited")
else:
    raise AssertionError
if sys.platform=="win32":
    try:
        child=subprocess.run([sys._base_executable,"-I","-c","print(42)"],capture_output=True,timeout=3)
    except OSError:
        pass
    else:
        assert child.returncode!=0 and b"42" not in child.stdout
    print("one-process")
""",
    )
    result = worker._run(b"", b"", 8, 128, 1024)
    assert result.splitlines() == (
        [b"memory-limited", b"one-process"] if os.name == "nt" else [b"memory-limited"]
    )
    cleaned(created)
