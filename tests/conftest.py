from __future__ import annotations

import functools
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# The real system temp, captured before TEMP is redirected below; inherited by pytest subprocesses.
_SYSTEM_TEMP = Path(os.environ.setdefault("ETF_COCKPIT_TEST_SYSTEM_TEMP", tempfile.gettempdir()))
_repo_pytest_temp = ROOT / "logs" / "pytest_system_tmp"
if os.name == "nt" and len(str(_repo_pytest_temp)) > 90:
    # Linked worktrees can exceed Windows' legacy path limit before the test
    # payload is created. Keep the same deterministic case layout in the
    # system temp directory when the repository path itself is too long.
    PYTEST_TEMP = Path(tempfile.gettempdir()) / "etf_ai_cockpit_pytest"
else:
    PYTEST_TEMP = _repo_pytest_temp
PYTEST_TEMP.mkdir(parents=True, exist_ok=True)
os.environ["TEMP"] = str(PYTEST_TEMP)
os.environ["TMP"] = str(PYTEST_TEMP)
os.environ["TMPDIR"] = str(PYTEST_TEMP)
tempfile.tempdir = str(PYTEST_TEMP)

_XDIST_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")
if _XDIST_WORKER:
    # Each worker is one of many CPU-bound processes: nested BLAS/OpenMP pools only oversubscribe.
    for _thread_variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(_thread_variable, "1")

# --- Per-process project root ---------------------------------------------------------------
# Product code resolves every mutable path (data/, logs/, exports/, backups/, artifacts/) from the
# project root.  Tests used to share the checkout's real root, so parallel workers raced on the same
# SQLite store, parquet files and file guards, and serial runs mutated local developer data.  Every
# pytest process now gets a private root before etf_cockpit is imported: mutable directories hold
# fresh copies of their tracked files only (the state of a clean CI checkout) and every other
# top-level entry is linked to the checkout.  Writes through those links are rejected by
# _repo_write_guard below.
# Outside the checkout: roots contain links back into it, and nothing that walks or cleans the
# checkout (e.g. the local_storage budget over data/ and logs/) may ever traverse those links.
ISOLATED_ROOTS = _SYSTEM_TEMP / "etf_ai_cockpit_roots"
_PRIVATE_DIRECTORIES = ("configs", "data", "artifacts", "logs", "exports", "backups")
_UNLINKED_ENTRIES = {".hypothesis", ".pytest_cache", "__pycache__", ".mypy_cache", ".ruff_cache"}
# A root whose heartbeat (touched after every test) is older than this belongs to a finished or
# killed session: a failing run's roots stay inspectable for this long, then the next session prunes them.
_STALE_ROOT_SECONDS = 30 * 60
_HEARTBEAT = ".pytest-heartbeat"


def _is_link(path: Path) -> bool:
    return path.is_symlink() or os.path.isjunction(path)


def _remove_isolated_root(root: Path) -> None:
    """Delete an isolated root without ever following a link into the checkout."""

    root = Path(os.path.abspath(root))
    if root.parent != Path(os.path.abspath(ISOLATED_ROOTS)):
        raise RuntimeError(f"refusing to remove a path outside {ISOLATED_ROOTS}: {root}")
    if _is_link(root) or not root.is_dir():
        return
    for entry in root.iterdir():
        if _is_link(entry):
            # Removes the link itself: rmdir for a junction, unlink for a symlink.
            if os.path.isjunction(entry):
                os.rmdir(entry)
            else:
                os.unlink(entry)
    shutil.rmtree(root)


def _pid_alive(pid: int) -> bool:
    """True when a process with this id exists (never signals or terminates it)."""

    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _owner_alive(heartbeat: Path) -> bool:
    try:
        return _pid_alive(int(heartbeat.read_text(encoding="ascii").strip() or 0))
    except (OSError, ValueError):
        return False


def _prune_stale_isolated_roots() -> None:
    if not ISOLATED_ROOTS.is_dir():
        return
    cutoff = time.time() - _STALE_ROOT_SECONDS
    for candidate in ISOLATED_ROOTS.iterdir():
        try:
            heartbeat = candidate / _HEARTBEAT
            if heartbeat.exists() and _owner_alive(heartbeat):
                continue  # a live session (any clock skew or long test) still owns this root
            if (heartbeat if heartbeat.exists() else candidate).stat().st_mtime < cutoff:
                _remove_isolated_root(candidate)
        except OSError:
            continue  # still in use, or removed by a concurrent session


def _tracked_files(directories: tuple[str, ...]) -> list[str] | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z", "--", *directories],
            capture_output=True,
            check=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return [item for item in completed.stdout.decode("utf-8").split("\0") if item]


def _link(source: Path, destination: Path) -> None:
    if source.is_dir():
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(source), str(destination))
        else:
            destination.symlink_to(source, target_is_directory=True)
    else:
        # A copy, not a hard link: a write through a hard link would silently reach the checkout.
        shutil.copy2(source, destination)


def _create_isolated_root() -> Path:
    ISOLATED_ROOTS.mkdir(parents=True, exist_ok=True)
    root = ISOLATED_ROOTS / f"{_XDIST_WORKER or 'main'}-{uuid.uuid4().hex[:8]}"
    root.mkdir()
    for entry in ROOT.iterdir():
        if entry.name not in _PRIVATE_DIRECTORIES and entry.name not in _UNLINKED_ENTRIES:
            _link(entry, root / entry.name)
    tracked = _tracked_files(_PRIVATE_DIRECTORIES)
    if tracked is None:
        # No git metadata (e.g. an extracted source distribution): copy configuration only.
        tracked = [path.relative_to(ROOT).as_posix() for path in (ROOT / "configs").rglob("*") if path.is_file()]
    for relative in tracked:
        source = ROOT / relative
        if source.is_file():
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
    for name in _PRIVATE_DIRECTORIES:
        (root / name).mkdir(exist_ok=True)
    (root / _HEARTBEAT).write_text(str(os.getpid()), encoding="ascii")
    return root


_prune_stale_isolated_roots()
ISOLATED_ROOT = _create_isolated_root()
os.environ["ETF_COCKPIT_ROOT"] = str(ISOLATED_ROOT)

# --- Seeded project data ----------------------------------------------------------------------
# The first build_snapshot() in an empty data/ generates the sample dataset (~45 s).  Serially that
# cost is paid once and every later test sees the populated data; with one root per worker it
# would be paid by every worker.  So the dataset is built once per source state (keyed by a hash of
# src/, configs/ and tracked data) and copied into each root before collection: the same state a
# serial run reaches after its first snapshot.  If the seed cannot be built, data/ stays empty.
DATA_SEEDS = _SYSTEM_TEMP / "etf_ai_cockpit_data_seeds"
_SEED_BUILD_TIMEOUT_SECONDS = 300  # equal to the stale-lock age: no second builder can start while one runs
# A build takes ~45-90 s; a lock older than this belongs to a killed session.  Waiting sessions give
# up after the same time and run unseeded (slower, never wrong) instead of stalling.
_SEED_LOCK_STALE_SECONDS = 300
_SEED_KEEP = 4  # shared by all worktrees on the machine
_SYNTHETIC_OFF = "allow_synthetic_sample_data: false"
_SYNTHETIC_ON = "allow_synthetic_sample_data: true"


def _opt_in_synthetic_sample_data(root: Path) -> bool:
    """Flip the committed opt-in default for ONE isolated root (never the checkout); True if changed.

    Fails loudly if the setting is absent: a silent no-op would leave the demo path disabled and surface
    later as confusing empty-price failures.  Already opted in (nested fixtures) is a no-op returning False.
    """

    settings = root / "configs" / "settings.yaml"
    if not settings.is_file():
        raise RuntimeError(f"cannot opt in to synthetic sample data: {settings} does not exist")
    text = settings.read_bytes().decode("utf-8")
    if _SYNTHETIC_ON in text:
        return False
    if _SYNTHETIC_OFF not in text:
        raise RuntimeError(f"cannot opt in to synthetic sample data: no `allow_synthetic_sample_data` key in {settings}")
    settings.write_bytes(text.replace(_SYNTHETIC_OFF, _SYNTHETIC_ON).encode("utf-8"))
    return True


def _seed_key() -> str:
    import hashlib

    from etf_cockpit.core.code_digest import code_digest

    digest = hashlib.sha256(sys.version.encode("utf-8"))
    digest.update(b"seed-built-with-synthetic-sample-opt-in")  # the seed is the explicit demo dataset
    # The seed is build_snapshot() output: only its import closure of src/ code counts (an edit elsewhere keeps the seed).
    digest.update(code_digest(ROOT / "src" / "etf_cockpit", "etf_cockpit.application.snapshot_builder").encode("ascii"))
    tracked_data = _tracked_files(("data",)) or []
    sources = sorted(
        [
            # Every packaged resource under src/ (yaml, json, csv, ...) can change the generated dataset.
            *(
                path
                for path in (ROOT / "src").rglob("*")
                if path.is_file() and path.suffix != ".py" and "__pycache__" not in path.parts
            ),
            *(path for path in (ROOT / "configs").rglob("*") if path.is_file()),
        ]
        + [ROOT / relative for relative in tracked_data]
    )
    for path in sources:
        if path.is_file():
            digest.update(path.relative_to(ROOT).as_posix().encode("utf-8"))
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def _build_data_seed(seed: Path) -> None:
    lock = DATA_SEEDS / f"{seed.name}.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        if time.time() - lock.stat().st_mtime > _SEED_LOCK_STALE_SECONDS:
            lock.unlink(missing_ok=True)  # abandoned by a killed session
        return
    os.close(descriptor)
    builder = _create_isolated_root()
    try:
        # The seed is the demo dataset: the product default (synthetic sample data off) must not empty it.
        _opt_in_synthetic_sample_data(builder)
        environment = {**os.environ, "ETF_COCKPIT_ROOT": str(builder), "ETF_COCKPIT_OFFLINE": "1"}
        environment["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT / "src"), environment.get("PYTHONPATH")]))
        completed = subprocess.run(
            [sys.executable, "-c", "from etf_cockpit.application.snapshot_builder import build_snapshot; build_snapshot()"],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            timeout=_SEED_BUILD_TIMEOUT_SECONDS,
        )
        if completed.returncode != 0:
            print(f"warning: data seed build failed; tests start from empty data/\n{completed.stderr[-2000:]}", file=sys.stderr)
            return
        staging = DATA_SEEDS / f"{seed.name}.staging-{uuid.uuid4().hex[:8]}"
        shutil.copytree(builder / "data", staging / "data")
        os.replace(staging, seed)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"warning: data seed build failed ({exc}); tests start from empty data/", file=sys.stderr)
    finally:
        lock.unlink(missing_ok=True)
        _remove_isolated_root(builder)


def _seed_isolated_data() -> None:
    DATA_SEEDS.mkdir(parents=True, exist_ok=True)
    seed = DATA_SEEDS / _seed_key()
    deadline = time.monotonic() + _SEED_LOCK_STALE_SECONDS
    while not seed.is_dir() and time.monotonic() < deadline:
        _build_data_seed(seed)
        if not seed.is_dir():
            if not (DATA_SEEDS / f"{seed.name}.lock").exists():
                break  # the build failed; do not retry in every process
            time.sleep(0.5)  # another process is building it
    if seed.is_dir():
        shutil.copytree(seed / "data", ISOLATED_ROOT / "data", dirs_exist_ok=True)
    for stale in sorted(
        (path for path in DATA_SEEDS.iterdir() if path.is_dir() and "." not in path.name),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )[_SEED_KEEP:]:
        shutil.rmtree(stale, ignore_errors=True)


def pytest_configure(config: pytest.Config) -> None:
    xdist_controller = bool(getattr(config.option, "numprocesses", None)) and not hasattr(config, "workerinput")
    if not xdist_controller:
        os.environ.pop(_SHARD_ENV, None)
    if config.option.collectonly:
        return  # collection never reads project data
    try:
        _seed_isolated_data()
    except OSError as exc:
        print(f"warning: could not seed isolated data ({exc}); tests start from empty data/", file=sys.stderr)


# --- Checkout write guard -------------------------------------------------------------------
# Any write that resolves into the real checkout (outside pytest's own temp tree and caches)
# fails the test that made it.  This keeps the isolation above from regressing silently.
_REAL_ROOT = os.path.normcase(os.path.realpath(ROOT))
_GUARD_EXEMPT = tuple(
    os.path.normcase(os.path.realpath(path)) + os.sep
    for path in (PYTEST_TEMP, ROOT / ".hypothesis", ROOT / "logs" / "runtime_tmp")
)
# flet_app._startup_log appends to <cwd>/logs/startup.log by design (launcher diagnostics).
_GUARD_EXEMPT_FILES = {os.path.normcase(os.path.realpath(ROOT / "logs" / "startup.log"))}
_WRITE_EVENTS = {"os.remove", "os.rename", "os.replace", "os.rmdir", "shutil.rmtree", "shutil.move", "shutil.copyfile", "os.truncate"}
_guard_state: dict[str, object] = {"active": False, "violations": []}


def _checkout_write(path: object, dir_fd: object = None) -> str | None:
    if isinstance(path, int) or path is None:
        return None
    try:
        name = os.fsdecode(path)
        if isinstance(dir_fd, int) and dir_fd >= 0 and not os.path.isabs(name):
            # fd-relative call (e.g. Linux shutil.rmtree): resolve against that directory, not cwd.
            try:
                name = os.path.join(os.readlink(f"/proc/self/fd/{dir_fd}"), name)
            except OSError:
                return None  # directory unknown on this platform: cannot attribute the write
        resolved = os.path.normcase(os.path.realpath(name))
    except (TypeError, ValueError, OSError):
        return None
    if resolved != _REAL_ROOT and not resolved.startswith(_REAL_ROOT + os.sep):
        return None
    if resolved.startswith(_GUARD_EXEMPT) or resolved in _GUARD_EXEMPT_FILES or f"{os.sep}__pycache__" in resolved:
        return None
    return resolved


def _write_guard_hook(event: str, args: tuple[object, ...]) -> None:
    if not _guard_state["active"]:
        return
    if event == "open":
        mode, flags = args[1], args[2]
        writing = (isinstance(mode, str) and any(flag in mode for flag in "wax+")) or (
            mode is None and isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        )
        paths = (args[0],) if writing else ()
    elif event == "os.mkdir":
        directory_fd = args[2] if len(args) > 2 else None
        exists = isinstance(directory_fd, int) and directory_fd >= 0 or os.path.isdir(os.fsdecode(args[0]))
        paths = () if exists else ((args[0], directory_fd),)
    elif event == "sqlite3.connect":
        database = os.fsdecode(args[0]) if isinstance(args[0], (str, bytes, os.PathLike)) else ""
        if database.startswith("file:"):
            location, _, query = database[len("file:") :].partition("?")
            read_only = "mode=ro" in query.split("&") or "immutable=1" in query.split("&")
            paths = () if read_only or location in ("", ":memory:") else (location,)
        else:
            paths = () if database in ("", ":memory:") else (database,)
    elif event in _WRITE_EVENTS:
        if event == "shutil.copyfile":
            paths = (args[1],)  # the source is only read
        elif event in ("os.rename", "os.replace"):
            # (src, dst, src_dir_fd, dst_dir_fd): the source disappears, the destination is written
            paths = ((args[0], args[2] if len(args) > 2 else None), (args[1], args[3] if len(args) > 3 else None))
        elif event == "shutil.move":
            paths = args[:2]
        else:
            paths = ((args[0], args[1] if len(args) > 1 else None),)  # (path, dir_fd)
    else:
        return
    for entry in paths:
        path, directory_fd = entry if isinstance(entry, tuple) else (entry, None)
        resolved = _checkout_write(path, directory_fd)
        if resolved is not None:
            _guard_state["violations"].append(f"{event}: {resolved}")  # type: ignore[union-attr]


sys.addaudithook(_write_guard_hook)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    _guard_state["violations"] = []
    _guard_state["active"] = True
    try:
        yield
    finally:
        _guard_state["active"] = False


@pytest.fixture(autouse=True)
def _repo_write_guard() -> Iterator[None]:
    yield
    try:
        os.utime(ISOLATED_ROOT / _HEARTBEAT)
    except OSError:
        pass
    violations = sorted(set(_guard_state["violations"]))  # type: ignore[arg-type]
    if violations:
        pytest.fail(
            "test wrote into the real checkout instead of its isolated project root or tmp_path:\n  "
            + "\n  ".join(violations[:20]),
            pytrace=False,
        )


@pytest.fixture(autouse=True, scope="session")
def _no_external_network() -> Iterator[None]:
    """The suite is offline: a Python-level lookup of, or connect to, another machine fails at once. yfinance sends its
    requests through libcurl (curl_cffi), which opens its own sockets: its session is checked by URL host instead."""

    import ipaddress
    from urllib.parse import urlsplit

    from curl_cffi.requests import Session as CurlSession

    real_connect, real_connect_ex, real_getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo
    local_names = {"", "localhost", socket.gethostname().lower()}

    def check(host: object) -> None:
        if isinstance(host, bytes):
            host = host.decode("ascii", "replace")
        if not isinstance(host, str) or host.lower() in local_names:
            return
        try:
            address = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            raise OSError(f"external network is blocked in tests: {host}") from None
        if not (address.is_loopback or address.is_unspecified):
            raise OSError(f"external network is blocked in tests: {host}")

    def connect(self: socket.socket, address: object) -> None:
        check(address[0] if isinstance(address, tuple) else None)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: object) -> int:
        check(address[0] if isinstance(address, tuple) else None)
        return real_connect_ex(self, address)

    def getaddrinfo(host: object, *args: object, **kwargs: object) -> object:
        check(host)
        return real_getaddrinfo(host, *args, **kwargs)

    real_curl_request = CurlSession.request

    def curl_request(self: CurlSession, method: str, url: str, *args: object, **kwargs: object) -> object:
        check(urlsplit(str(url)).hostname or "")
        return real_curl_request(self, method, url, *args, **kwargs)

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo  # type: ignore[method-assign,assignment]
    CurlSession.request = curl_request  # type: ignore[method-assign]
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = real_connect, real_connect_ex, real_getaddrinfo  # type: ignore[method-assign]
        CurlSession.request = real_curl_request  # type: ignore[method-assign]


@pytest.fixture
def readiness_pass(monkeypatch: pytest.MonkeyPatch):
    """Opt downstream paper-bot tests into a recorded readiness evaluation double."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from etf_cockpit.application import data_readiness

    evaluation = Mock(
        name="readiness_pass_test_fixture",
        return_value=SimpleNamespace(
            passed=True, status="pass", source="test_fixture", execution_allowed=False,
        ),
    )
    monkeypatch.setattr(data_readiness, "evaluate_readiness", evaluation)
    return evaluation


@pytest.fixture
def tmp_path(request: pytest.FixtureRequest) -> Path:
    path = PYTEST_TEMP / "cases" / f"case_{uuid.uuid4().hex}"
    path.mkdir(parents=True, exist_ok=False)
    request.addfinalizer(lambda: shutil.rmtree(path, ignore_errors=True))
    return path


def _synthetic_sample_opt_in_scope() -> Iterator[None]:
    settings = ISOLATED_ROOT / "configs" / "settings.yaml"
    original = settings.read_bytes() if settings.is_file() else None
    _opt_in_synthetic_sample_data(ISOLATED_ROOT)
    try:
        yield
    finally:
        if original is not None:
            settings.write_bytes(original)


@pytest.fixture
def synthetic_sample_opt_in() -> Iterator[None]:
    """Explicit opt-in for tests that exercise the demo/sample path (product default stays off).

    Sets ``data.allow_synthetic_sample_data`` in this process' isolated settings file for one test and
    restores the committed value afterwards.
    """

    yield from _synthetic_sample_opt_in_scope()


@pytest.fixture(scope="module")
def synthetic_sample_opt_in_module() -> Iterator[None]:
    """Module-scoped variant for module fixtures that build a demo snapshot once."""

    yield from _synthetic_sample_opt_in_scope()


@pytest.fixture
def isolated_runtime_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Opt-in isolation for mutable application state used by integration tests."""

    runtime_root = tmp_path / "runtime"
    for name in ("cache", "logs", "artifacts", "data"):
        path = runtime_root / name
        path.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(f"ETF_COCKPIT_{name.upper()}_DIR", str(path))
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setenv("ETF_COCKPIT_OFFLINE", "1")
    monkeypatch.delenv("YAHOO_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return runtime_root


@pytest.fixture
def reserved_tcp_port() -> Iterator[socket.socket]:
    """Keep an ephemeral loopback port reserved until fixture teardown."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        reservation.bind(("127.0.0.1", 0))
        yield reservation


# --- Parallel scheduling ----------------------------------------------------------------------
# Files that must share one xdist worker because they use one resource outside their isolated
# project root.  Every entry needs a reason; tests/test_parallel_scheduling.py rejects stale
# entries.  Tests that must not run concurrently with anything use @pytest.mark.serial in the file.
SHARED_RESOURCE_GROUPS: dict[str, tuple[str, tuple[str, ...]]] = {
    "parity_pipeline_capture": (
        "the pipeline captures (tests/refactor_parity/conftest.py) are built once per run and shard; "
        "one shard for all five files keeps it to one build per capture",
        (
            "tests/refactor_parity/test_backtest_golden.py",
            "tests/refactor_parity/test_clock_independence.py",
            "tests/refactor_parity/test_persisted_schema_golden.py",
            "tests/refactor_parity/test_scoreboard_golden.py",
            "tests/refactor_parity/test_snapshot_golden.py",
        ),
    ),
}
_DURATIONS_PATH = Path(__file__).with_name("file_durations.json")


def _scheduling_scope(nodeid: str) -> str:
    path = nodeid.split("::", 1)[0].replace("\\", "/")
    for group, (_reason, files) in SHARED_RESOURCE_GROUPS.items():
        if path in files:
            return f"group:{group}"
    return path


def _file_weights() -> dict[str, float]:
    try:
        payload = json.loads(_DURATIONS_PATH.read_text(encoding="utf-8"))
        return {str(key): float(value) for key, value in payload["files"].items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _serial_weights() -> dict[str, float]:
    """Seconds per file spent in the serial phase (``serial_files``); absent or malformed means none."""

    try:
        payload = json.loads(_DURATIONS_PATH.read_text(encoding="utf-8"))
        return {str(key): float(value) for key, value in payload.get("serial_files", {}).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


# CI runs the "not serial" phase under xdist with scripts/release_gate.py --xdist-workers auto, i.e.
# min(usable CPUs, ETF_COCKPIT_XDIST_MAX); the workflow sets ETF_COCKPIT_XDIST_MAX=4 for every shard.
# Shard balancing reads the same variable (not the CPU count, so the assignment stays machine
# independent) and falls back to 1 worker, which weighs serial and parallel seconds equally.
_XDIST_MAX_ENV = "ETF_COCKPIT_XDIST_MAX"


def _parallel_workers() -> int:
    try:
        return max(1, int(os.environ.get(_XDIST_MAX_ENV, "1")))
    except ValueError:
        return 1


# --- CI sharding ------------------------------------------------------------------------------
# ETF_COCKPIT_TEST_SHARD="k/N" keeps only the scheduling scopes (files, or shared-resource groups) of
# shard k.  The assignment is a pure function of the scope and N, independent of which tests a run
# collects, so the N shards partition the suite for every marker selection and every process.
_SHARD_ENV = "ETF_COCKPIT_TEST_SHARD"
# Captured at import: processes that run tests drop the variable (pytest_configure) so pytest
# subprocesses started by tests see the whole suite; an xdist controller keeps it for its workers.
_SHARD_VALUE = os.environ.get(_SHARD_ENV, "")


def _parse_shard(value: str) -> tuple[int, int] | None:
    if not value.strip():
        return None
    index, _, count = value.partition("/")
    try:
        shard, total = int(index), int(count)
    except ValueError:
        raise pytest.UsageError(f"{_SHARD_ENV} must look like k/N, got {value!r}") from None
    if not 1 <= shard <= total:
        raise pytest.UsageError(f"{_SHARD_ENV} must satisfy 1 <= k <= N, got {value!r}")
    return shard, total


def _shard_assignment(total: int) -> dict[str, int]:
    """LPT over the recorded file durations: balanced, deterministic, 1-based shard per scope.

    A shard's wall time is parallel seconds / W (xdist workers) plus serial seconds, because the
    serial phase runs one test at a time.  Durations without ``serial_files`` weigh as before.
    """

    workers = _parallel_workers()
    serial = _serial_weights()
    weights: dict[str, float] = {}
    for path, seconds in _file_weights().items():
        serial_seconds = min(max(serial.get(path, 0.0), 0.0), seconds)
        scope = _scheduling_scope(f"{path}::x")
        weights[scope] = weights.get(scope, 0.0) + (seconds - serial_seconds) / workers + serial_seconds
    loads = [0.0] * total
    assignment: dict[str, int] = {}
    for scope, seconds in sorted(weights.items(), key=lambda item: (-item[1], item[0])):
        target = min(range(total), key=lambda index: (loads[index], index))
        assignment[scope] = target + 1
        loads[target] += seconds
    return assignment


def _shard_of(scope: str, total: int, assignment: dict[str, int]) -> int:
    import zlib

    # Files without a recorded duration (new tests) are spread by a stable hash.
    return assignment.get(scope) or zlib.crc32(scope.encode("utf-8")) % total + 1


@functools.lru_cache(maxsize=1)
def _session_shard_assignment(total: int) -> dict[str, int]:
    return _shard_assignment(total)


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """A shard does not import the test modules of the other shards (importing all of them takes most of a minute).

    The result equals the deselection in pytest_collection_modifyitems, which stays as the authority.
    """

    shard = _parse_shard(_SHARD_VALUE)
    if shard is None or not collection_path.match("test_*.py") or not collection_path.is_relative_to(config.rootpath):
        return None
    index, total = shard
    scope = _scheduling_scope(collection_path.relative_to(config.rootpath).as_posix())
    return _shard_of(scope, total, _session_shard_assignment(total)) != index or None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    shard = _parse_shard(_SHARD_VALUE)
    if shard is not None:
        index, total = shard
        assignment = _shard_assignment(total)
        keep, dropped = [], []
        for item in items:
            (keep if _shard_of(_scheduling_scope(item.nodeid), total, assignment) == index else dropped).append(item)
        if dropped:
            config.hook.pytest_deselected(items=dropped)
            items[:] = keep
    if not getattr(config.option, "numprocesses", None) and not _XDIST_WORKER:
        return  # serial runs keep pytest's natural order
    # Longest scheduling scopes first (LPT): the heaviest files cannot end up as the tail.  The sort
    # is deterministic, so every worker collects the identical order that xdist requires.
    weights = _file_weights()
    default = sorted(weights.values())[len(weights) // 2] if weights else 1.0  # unknown file: median
    scopes = {item.nodeid: _scheduling_scope(item.nodeid) for item in items}
    paths_by_scope: dict[str, set[str]] = {}
    first_seen: dict[str, int] = {}
    for index, item in enumerate(items):
        paths_by_scope.setdefault(scopes[item.nodeid], set()).add(item.nodeid.split("::", 1)[0].replace("\\", "/"))
        first_seen.setdefault(scopes[item.nodeid], index)
    scope_weight = {scope: sum(weights.get(path, default) for path in paths) for scope, paths in paths_by_scope.items()}
    items.sort(key=lambda item: (-scope_weight[scopes[item.nodeid]], first_seen[scopes[item.nodeid]]))


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_make_scheduler(config: pytest.Config, log: object) -> object | None:
    """With ``--dist loadfile``: keep each file (or shared-resource group) on one worker.

    Module fixtures such as the build_snapshot() templates are then built once per file instead of
    once per worker, and nodeids stay unchanged (unlike ``loadgroup``'s ``@group`` suffix).
    """

    if config.getoption("dist") != "loadfile":
        return None
    from xdist.scheduler import LoadScopeScheduling

    class _FileScopeScheduling(LoadScopeScheduling):
        def _split_scope(self, nodeid: str) -> str:
            return _scheduling_scope(nodeid)

    return _FileScopeScheduling(config, log)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    # Passing runs leave nothing behind; a failing run keeps its root for inspection until the
    # stale-root pruning of a later session removes it.
    if exitstatus == 0:
        try:
            _remove_isolated_root(ISOLATED_ROOT)
        except OSError as exc:
            print(f"warning: could not remove isolated project root {ISOLATED_ROOT}: {exc}", file=sys.stderr)
