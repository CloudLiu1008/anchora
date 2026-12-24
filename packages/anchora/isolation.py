"""Single-use, resource-limited A1 parser worker. This is not a security sandbox."""

import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager, suppress
from time import monotonic, sleep
from typing import BinaryIO

from .archive import MAX_ARCHIVE_BYTES, dump_record, load_record
from .contracts import FileVersion, Limits, ParseSnapshot
from .errors import AnchoraError, boundary, check_limit
from .parsing import parse
from .versions import check_scope, original_matches

__all__ = ["parse_isolated"]
_MIB = 1024 * 1024
_ERRORS = frozenset(
    {
        "ADAPTER_MISSING",
        "CORRUPT_INPUT",
        "DIGEST_MISMATCH",
        "ENCRYPTED",
        "FORMAT_MISMATCH",
        "FORMULA",
        "HIDDEN_SHEET",
        "INVALID_INPUT",
        "ISOLATION_UNAVAILABLE",
        "LIMIT_EXCEEDED",
        "LIMIT_RELAXED",
        "PARSER_FAILURE",
        "SCOPE_MISMATCH",
        "UNRESOLVED_REVISION",
        "UNSAFE_CONTENT",
        "UNSUPPORTED_FORMAT",
    }
)
_LIMITS = frozenset(Limits.model_fields) | {"archive_bytes", "form_depth"}
_ID = re.compile(r"[a-zA-Z0-9._-]{1,128}")


def _windows_job(pid: int, memory: int):
    """Assign before releasing stdin. Closing the last job handle kills its members."""
    if sys.platform != "win32":
        raise OSError
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", c.c_int64),
            ("PerJobUserTimeLimit", c.c_int64),
            ("LimitFlags", w.DWORD),
            ("MinimumWorkingSetSize", c.c_size_t),
            ("MaximumWorkingSetSize", c.c_size_t),
            ("ActiveProcessLimit", w.DWORD),
            ("Affinity", c.c_size_t),
            ("PriorityClass", w.DWORD),
            ("SchedulingClass", w.DWORD),
        ]

    class Extended(c.Structure):
        _fields_ = [
            ("BasicLimitInformation", Basic),
            ("IoInfo", c.c_uint64 * 6),
            ("ProcessMemoryLimit", c.c_size_t),
            ("JobMemoryLimit", c.c_size_t),
            ("PeakProcessMemoryUsed", c.c_size_t),
            ("PeakJobMemoryUsed", c.c_size_t),
        ]

    kernel = c.WinDLL("kernel32", use_last_error=True)

    def api(name, types, result=w.BOOL):
        fn = getattr(kernel, name)
        fn.argtypes = types
        fn.restype = result
        return fn

    create = api("CreateJobObjectW", [c.c_void_p, w.LPCWSTR], w.HANDLE)
    configure = api("SetInformationJobObject", [w.HANDLE, c.c_int, c.c_void_p, w.DWORD])
    assign = api("AssignProcessToJobObject", [w.HANDLE, w.HANDLE])
    open_process = api("OpenProcess", [w.DWORD, w.BOOL, w.DWORD], w.HANDLE)
    close = api("CloseHandle", [w.HANDLE])
    config = Extended()
    # ACTIVE_PROCESS | PROCESS_MEMORY | KILL_ON_JOB_CLOSE
    config.BasicLimitInformation.LimitFlags = 0x8 | 0x100 | 0x2000
    config.BasicLimitInformation.ActiveProcessLimit = 1
    config.ProcessMemoryLimit = memory
    job = create(None, None)
    if not job:
        raise OSError
    try:
        if not configure(job, 9, c.byref(config), c.sizeof(config)):
            raise OSError
        process = open_process(0x0100 | 0x0001, False, pid)  # SET_QUOTA | TERMINATE
        if not process:
            raise OSError
        try:
            if not assign(job, process):
                raise OSError
        finally:
            close(process)
    except BaseException:
        close(job)
        raise

    def release():
        close(job)

    return release


def _linux_limits(memory: int) -> None:
    if sys.platform != "linux":
        raise OSError
    import resource

    for key, target in (
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_AS, memory),
        (resource.RLIMIT_NPROC, 0),
        (resource.RLIMIT_NOFILE, 64),
    ):
        soft, hard = resource.getrlimit(key)
        bound = min(n for n in (target, soft, hard) if n != resource.RLIM_INFINITY)
        resource.setrlimit(key, (bound, bound))


def _worker() -> bytes:
    if sys.platform == "linux":
        try:
            _linux_limits(int(sys.argv[1]) * _MIB)
        except (OSError, ValueError):
            raise AnchoraError("ISOLATION_UNAVAILABLE", "worker") from None
    stream = sys.stdin.buffer
    if stream.readline(32) != f"{os.getpid()}\n".encode("ascii"):
        raise AnchoraError("ISOLATION_UNAVAILABLE", "worker")
    parse_id = stream.readline(130).decode("ascii").removesuffix("\n")
    version = load_record(stream.readline(4096))
    if not isinstance(version, FileVersion) or not _ID.fullmatch(parse_id):
        raise ValueError
    raw = stream.read(version.size_bytes + 1)
    snapshot = parse(scope_id=version.scope_id, version=version, raw=raw, parse_id=parse_id)
    return dump_record(snapshot)


def _main() -> None:
    try:
        output = _worker()
    except AnchoraError as exc:
        code = exc.code if exc.code in _ERRORS else "PARSER_FAILURE"
        dim = exc.safe_context.get("limit")
        output = f"!{code}:{dim if dim in _LIMITS else ''}".encode("ascii")
    except Exception:  # noqa: BLE001 - do not send raw worker errors
        output = b"!PARSER_FAILURE:"
    sys.stdout.buffer.write(output)


def _environment(directory: str) -> dict[str, str]:
    env = dict.fromkeys(("TMP", "TEMP", "TMPDIR", "HOME", "USERPROFILE"), directory)
    if sys.platform == "win32":
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        env["WINDIR"] = env["SYSTEMROOT"]
    return env


def _send(stream: BinaryIO, header: bytes, raw: bytes) -> None:
    with suppress(OSError), stream:
        stream.write(header)
        stream.write(raw)


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    # After wait() the numeric PID is reusable. Signal a group only while we own it.
    if proc.returncode is not None:
        return
    if sys.platform == "linux":
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.poll() is None:
        proc.kill()
    proc.wait()


@contextmanager
def _workspace():
    directory = tempfile.TemporaryDirectory(prefix="anchora-")
    try:
        yield directory.name
    finally:
        # Windows can briefly retain the worker's current-directory handle
        # after the process has exited. Never ignore a persistent cleanup error.
        for delay in (0.01, 0.03, 0.1, 0.25, 0.5):
            try:
                directory.cleanup()
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) != 32:
                    raise
                sleep(delay)
        else:
            directory.cleanup()


@boundary("worker", "ISOLATION_UNAVAILABLE")
def _run(header: bytes, raw: bytes, timeout: float, memory_mib: int, cap: int) -> bytes:
    if sys.platform not in ("linux", "win32"):
        raise AnchoraError("ISOLATION_UNAVAILABLE", "worker")
    deadline = monotonic() + timeout
    with _workspace() as directory:
        env = _environment(directory)
        executable = sys.executable
        if sys.platform == "win32" and sys.base_prefix != sys.prefix:
            # The Windows venv redirector creates a second process. Start the base
            # interpreter directly, with the same venv hint the redirector would set.
            base = getattr(sys, "_base_executable", None)
            if not isinstance(base, str) or not os.path.isabs(base):
                raise OSError
            executable = base
            env["__PYVENV_LAUNCHER__"] = sys.executable
        cmd = [executable, "-I", "-B", "-X", "utf8", "-m", "anchora.isolation", str(memory_mib)]
        proc = subprocess.Popen(
            cmd,
            cwd=directory,
            env=env,
            shell=False,
            close_fds=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=sys.platform == "linux",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        release = None
        threads: list[threading.Thread] = []
        done = threading.Event()
        response: list[bytes] = []

        def receive(stream: BinaryIO):
            try:
                with stream:
                    response.append(stream.read(cap + 1))
            except OSError:
                pass
            finally:
                done.set()

        try:
            if sys.platform == "win32":
                release = _windows_job(proc.pid, memory_mib * _MIB)
            header = f"{proc.pid}\n".encode("ascii") + header
            # Read and write independently: a worker may reject before consuming a large input.
            for target, args in ((_send, (proc.stdin, header, raw)), (receive, (proc.stdout,))):
                thread = threading.Thread(target=target, args=args, daemon=True)
                thread.start()
                threads.append(thread)
            if not done.wait(max(0, deadline - monotonic())):
                raise AnchoraError("PARSER_TIMEOUT", "worker")
            if not response:
                raise AnchoraError("PARSER_FAILURE", "worker")
            check_limit(len(response[0]), cap, "max_output_bytes")
            try:
                status = proc.wait(timeout=max(0, deadline - monotonic()))
            except subprocess.TimeoutExpired:
                raise AnchoraError("PARSER_TIMEOUT", "worker") from None
            if status != 0 or not response[0]:
                raise AnchoraError("PARSER_FAILURE", "worker")
            return response[0]
        finally:
            if release is not None:
                release()
            _terminate(proc)
            for thread in threads:
                thread.join(timeout=1)
            if len(threads) < 1 and proc.stdin:
                proc.stdin.close()
            if len(threads) < 2 and proc.stdout:
                proc.stdout.close()


def _decode(data: bytes, version: FileVersion, parse_id: str) -> ParseSnapshot:
    if data.startswith(b"!") and len(data) <= 96:
        code, separator, limit = data[1:].partition(b":")
        name = code.decode("ascii")
        dim = limit.decode("ascii")
        if (
            separator
            and name in _ERRORS
            and (not dim or (name == "LIMIT_EXCEEDED" and dim in _LIMITS))
        ):
            raise AnchoraError(name, "worker", limit=dim or None)
        raise ValueError
    try:
        snapshot = load_record(data)
    except AnchoraError:
        raise ValueError from None
    if (
        not isinstance(snapshot, ParseSnapshot)
        or snapshot.scope_id != version.scope_id
        or snapshot.version_id != version.version_id
        or snapshot.sha256 != version.sha256
        or snapshot.format != version.format
        or snapshot.parse_id != parse_id
        or snapshot.limits != version.limits
        or snapshot.producer.adapter != version.format
    ):
        raise AnchoraError("WORKER_MISMATCH", "worker")
    return snapshot


@boundary("parse_isolated", "PARSER_FAILURE")
def parse_isolated(
    *,
    scope_id: str,
    version: FileVersion,
    raw: bytes,
    parse_id: str,
    timeout: float = 15,
    limits: Limits | None = None,
    memory_mib: int = 384,
    max_output_bytes: int = MAX_ARCHIVE_BYTES,
) -> ParseSnapshot:
    """Validate locally, run one bounded worker, and recheck the returned A1 archive."""
    if (
        type(scope_id) is not str
        or type(version) is not FileVersion
        or type(raw) is not bytes
        or type(parse_id) is not str
        or not _ID.fullmatch(parse_id)
        or type(timeout) not in (int, float)
        or not 0 < timeout <= 300
        or type(memory_mib) is not int
        or not 64 <= memory_mib <= 512
        or type(max_output_bytes) is not int
        or not 1 <= max_output_bytes <= MAX_ARCHIVE_BYTES
        or limits is not None
        and type(limits) is not Limits
    ):
        raise AnchoraError("INVALID_INPUT", "worker")
    check_scope(scope_id, version)
    version = FileVersion.model_validate(version)
    effective = version.limits if limits is None else Limits.model_validate(limits)
    if not effective.within(version.limits):
        raise AnchoraError("LIMIT_RELAXED", "worker")
    check_limit(len(raw), effective.max_bytes, "max_bytes")
    if not original_matches(version, raw):
        raise AnchoraError("DIGEST_MISMATCH", "worker")
    # Document identity and ancestry are not part of the parse result.
    request = version.model_copy(
        update={"parent_version_id": None, "document_id": "worker", "limits": effective}
    )
    header = parse_id.encode("ascii") + b"\n" + dump_record(request) + b"\n"
    data = _run(header, raw, timeout, memory_mib, max_output_bytes)
    return _decode(data, request, parse_id)


if __name__ == "__main__":
    _main()
