from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from settings import account
from web.services.artifacts import ensure_dir, now_iso, project_root

SHARED_JOBS_MESSAGE = account.SHARED_WORK_MESSAGE


@dataclass(frozen=True)
class JobInfo:
    job_id: str
    created_at: str
    cmd: list[str]
    cwd: str
    status_path: Path
    log_path: Path


# ── Conflict matrix ───────────────────────────────────────────────────────────
# Jobs in the same conflict group share DIR_INPUT / DIR_DATA artifacts and must
# not run concurrently.  The value for each key is the set of job types that
# cannot co-exist with it.
_CONFLICT_MATRIX: dict[str, set[str]] = {
    "curve-backtest": {"eod", "update-data", "intraday", "refresh"},
    "eod":            {"curve-backtest"},
    "update-data":    {"curve-backtest"},
    "intraday":       {"curve-backtest"},
    "refresh":        {"curve-backtest"},
}


def jobs_dir() -> Path:
    return project_root() / "runs" / "_jobs"


def get_job_status(job_id: str) -> dict[str, Any] | None:
    p = jobs_dir() / job_id / "status.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def tail_log(job_id: str, max_lines: int = 200) -> str:
    p = jobs_dir() / job_id / "job.log"
    if not p.exists():
        return ""
    try:
        lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        return "\n".join(lines[-max_lines:])
    except Exception:
        return ""


# ── PID liveness ──────────────────────────────────────────────────────────────

def _win_kernel32():
    """kernel32 with explicit prototypes.

    Without argtypes/restype ctypes treats HANDLEs as 32-bit C ints and
    mis-marshals pointers on 64-bit Windows, which can hard-crash the whole
    server process (no Python traceback) from the header's job-status poll.
    """
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.GetExitCodeProcess.restype = wintypes.BOOL
    k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    k.GetProcessTimes.restype = wintypes.BOOL
    k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateProcess.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    return k


def _is_pid_running(pid: int) -> bool:
    """Return True if the process with *pid* is still alive."""
    try:
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes
            STILL_ACTIVE = 259
            k32 = _win_kernel32()
            handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                ec = wintypes.DWORD(0)
                if not k32.GetExitCodeProcess(handle, ctypes.byref(ec)):
                    return False
                return ec.value == STILL_ACTIVE
            finally:
                k32.CloseHandle(handle)
        else:
            os.kill(pid, 0)  # signal 0 = existence check only
            return True
    except Exception:
        return False


def _parse_status_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except Exception:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _get_process_started_at(pid: int) -> datetime | None:
    try:
        if sys.platform.startswith("win"):
            import ctypes
            from ctypes import wintypes

            k32 = _win_kernel32()
            handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                ft = [wintypes.FILETIME() for _ in range(4)]
                if not k32.GetProcessTimes(handle, *[ctypes.byref(f) for f in ft]):
                    return None
                ticks = (ft[0].dwHighDateTime << 32) | ft[0].dwLowDateTime
                windows_epoch = 116444736000000000
                seconds = (ticks - windows_epoch) / 10_000_000
                return datetime.fromtimestamp(seconds, tz=timezone.utc)
            finally:
                k32.CloseHandle(handle)
    except Exception:
        return None
    return None


def _matches_recorded_process(status: dict[str, Any], pid: int) -> bool:
    if not _is_pid_running(pid):
        return False

    expected_start = _parse_status_time(
        status.get("pid_started_at") or status.get("started_at") or status.get("created_at")
    )
    actual_start = _get_process_started_at(pid)

    if expected_start is None or actual_start is None:
        return True

    tolerance = timedelta(seconds=10) if status.get("pid_started_at") else timedelta(minutes=1)
    return abs(actual_start - expected_start) <= tolerance


def finalize_job_if_done(job_id: str) -> dict[str, Any] | None:
    """If a job is marked RUNNING but its PID is dead, mark it FINISHED on disk.

    Returns the (possibly updated) status dict, or None if not found.
    """
    status = get_job_status(job_id)
    if status is None:
        return None
    if status.get("state") != "RUNNING":
        return status
    pid = status.get("pid")
    should_finalize = False
    if not pid:
        should_finalize = True
        status["error"] = status.get("error") or "RUNNING job record had no PID; marked stale."
    else:
        try:
            should_finalize = not _matches_recorded_process(status, int(pid))
        except Exception:
            should_finalize = True

    if should_finalize:
        status["state"] = "FINISHED"
        status["ended_at"] = now_iso()
        p = jobs_dir() / job_id / "status.json"
        try:
            p.write_text(json.dumps(status, indent=2), encoding="utf-8")
        except Exception:
            pass
    return status


def list_running_jobs() -> list[dict[str, Any]]:
    """Scan all job directories, auto-finalize stale ones, return only truly running jobs.

    A job is truly running when its status.json says RUNNING *and* its PID is still alive.
    """
    jd = jobs_dir()
    if not jd.exists():
        return []
    running: list[dict[str, Any]] = []
    for job_dir in sorted(jd.iterdir()):
        if not job_dir.is_dir():
            continue
        status_path = job_dir / "status.json"
        if not status_path.exists():
            continue
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if status.get("state") == "RUNNING":
            status = finalize_job_if_done(status["job_id"])
            if status and status.get("state") == "RUNNING":
                running.append(status)
    return running


def latest_job_status(*, job_types: set[str] | None = None) -> dict[str, Any] | None:
    """Return the most recent job status, optionally filtered by job type.

    Recency is based on ended_at, then started_at, then created_at.
    """
    jd = jobs_dir()
    if not jd.exists():
        return None

    latest: dict[str, Any] | None = None
    latest_ts: datetime | None = None

    for job_dir in jd.iterdir():
        if not job_dir.is_dir():
            continue
        status_path = job_dir / "status.json"
        if not status_path.exists():
            continue
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
        except Exception:
            continue

        jtype = _cmd_type(status.get("cmd", []))
        if job_types is not None and jtype not in job_types:
            continue

        ts = (
            _parse_status_time(status.get("ended_at"))
            or _parse_status_time(status.get("started_at"))
            or _parse_status_time(status.get("created_at"))
        )
        if ts is None:
            continue

        if latest_ts is None or ts > latest_ts:
            latest_ts = ts
            latest = status

    return latest


def _cmd_type(cmd: list[str]) -> str | None:
    """Extract the subcommand type from a cmd list like ['python', 'main.py', 'eod', ...]."""
    for i, arg in enumerate(cmd):
        if arg.endswith("main.py") and i + 1 < len(cmd):
            return cmd[i + 1]
    return None


def check_conflict(new_argv: list[str]) -> str | None:
    """Check if starting *new_argv* would conflict with an already-running job.

    Returns a human-readable error string if conflicting, None if safe to start.
    """
    new_type = new_argv[0] if new_argv else None
    conflicts_with = _CONFLICT_MATRIX.get(new_type, set())
    if not conflicts_with and new_type not in _CONFLICT_MATRIX:
        return None  # not a tracked type — always allowed

    running = list_running_jobs()
    for job in running:
        existing_type = _cmd_type(job.get("cmd", []))
        if existing_type in conflicts_with or existing_type == new_type:
            return (
                f"Cannot start '{new_type}': job {job['job_id']} "
                f"({existing_type}) is already RUNNING and shares data artifacts. "
                f"Wait for it to finish first."
            )
    return None


# ── Job launcher ──────────────────────────────────────────────────────────────

def start_engine_job(*, argv: list[str], extra_env: dict | None = None) -> JobInfo:
    """Start an engine job as a subprocess and write status/log files.

    The subprocess runs:
        python main.py <argv...>

    Status file is created immediately as RUNNING.
    Raises ``RuntimeError`` if a conflicting job is already running.

    ``extra_env`` values are merged into the child process environment after
    the defaults (FI_SHOW_LOG_WINDOW, PYTHONUNBUFFERED) are applied.
    """
    if not account.does_shared_work():   # data and EOD jobs write the shared files
        raise RuntimeError(SHARED_JOBS_MESSAGE)
    conflict = check_conflict(argv)
    if conflict:
        raise RuntimeError(conflict)

    job_id = uuid.uuid4().hex[:12]
    root = project_root()
    job_folder = jobs_dir() / job_id
    ensure_dir(job_folder)

    status_path = job_folder / "status.json"
    log_path = job_folder / "job.log"

    cmd = [sys.executable, str(root / "main.py"), *argv]

    status = {
        "job_id": job_id,
        "state": "STARTING",
        "created_at": now_iso(),
        "started_at": None,
        "ended_at": None,
        "cmd": cmd,
        "returncode": None,
        "error": None,
    }
    status_path.write_text(json.dumps(status, indent=2), encoding="utf-8")

    # Start subprocess, redirect stdout/stderr to log file.
    log_f = log_path.open("w", encoding="utf-8")
    child_env = os.environ.copy()
    child_env.setdefault("FI_SHOW_LOG_WINDOW", "0")
    child_env.setdefault("PYTHONUNBUFFERED", "1")
    if extra_env:
        child_env.update(extra_env)
    child_env["FI_ACCOUNT"] = account.ONSHORE   # the pipeline writes shared data, whichever server starts it
    try:
        p = subprocess.Popen(
            cmd,
            cwd=str(root),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform.startswith("win") else 0,
        )
    except Exception as exc:
        log_f.write(f"Failed to start job: {exc}\n")
        log_f.flush()
        log_f.close()
        status["state"] = "FAILED"
        status["ended_at"] = now_iso()
        status["error"] = str(exc)
        status_path.write_text(json.dumps(status, indent=2), encoding="utf-8")
        raise

    # Store PID in status (best effort)
    status["state"] = "RUNNING"
    status["started_at"] = now_iso()
    status["pid"] = p.pid
    proc_started_at = _get_process_started_at(p.pid)
    if proc_started_at is not None:
        status["pid_started_at"] = proc_started_at.isoformat()
    status_path.write_text(json.dumps(status, indent=2), encoding="utf-8")

    # Daemon thread watches the subprocess and writes FINISHED immediately on exit,
    # avoiding the zombie-PID false-positive that previously caused >10min delays.
    threading.Thread(
        target=_status_watcher,
        args=(p, status_path),
        daemon=True,
        name=f"job-watcher-{job_id}",
    ).start()

    return JobInfo(
        job_id=job_id,
        created_at=status["created_at"],
        cmd=cmd,
        cwd=str(root),
        status_path=status_path,
        log_path=log_path,
    )


def _status_watcher(proc: subprocess.Popen, status_path: Path) -> None:
    """Block until *proc* exits, then immediately write FINISHED/FAILED to status.json.

    Runs in a daemon thread so the Dash process doesn't have to wait.
    This eliminates the >10-minute delay that occurred because zombie processes
    still pass the os.kill(pid, 0) check in finalize_job_if_done.
    """
    proc.wait()
    rc = proc.returncode
    try:
        raw = status_path.read_text(encoding="utf-8")
        st = json.loads(raw)
        if st.get("state") == "RUNNING":
            st["state"] = "FINISHED" if rc == 0 else "FAILED"
            st["ended_at"] = now_iso()
            st["returncode"] = rc
            if rc != 0:
                st["error"] = st.get("error") or f"Process exited with returncode {rc}"
            status_path.write_text(json.dumps(st, indent=2), encoding="utf-8")
    except Exception:
        pass


def refresh_job_state(job_id: str) -> dict[str, Any] | None:
    """Finalize the job if its PID has exited, then return the latest status."""
    return finalize_job_if_done(job_id)


def kill_job(job_id: str) -> str:
    """Kill a running job by its job_id.

    Returns a status message describing what was done.
    """
    status = get_job_status(job_id)
    if status is None:
        return f"Job {job_id} not found."

    if status.get("state") != "RUNNING":
        return f"Job {job_id} is {status.get('state', 'UNKNOWN')} (not running)."

    pid = status.get("pid")
    if not pid:
        status["state"] = "FINISHED"
        status["ended_at"] = now_iso()
        status["error"] = "Job marked as RUNNING but had no PID; finalized."
        (jobs_dir() / job_id / "status.json").write_text(
            json.dumps(status, indent=2), encoding="utf-8"
        )
        return f"Job {job_id}: No PID recorded; marked FINISHED."

    try:
        pid = int(pid)
        # Attempt to kill the process
        if sys.platform.startswith("win"):
            k32 = _win_kernel32()
            h = k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
            if h:
                try:
                    k32.TerminateProcess(h, 1)
                finally:
                    k32.CloseHandle(h)
        else:
            os.kill(pid, 9)  # SIGKILL on Unix

        # Mark job as finished
        status["state"] = "FINISHED"
        status["ended_at"] = now_iso()
        status["error"] = "Job killed by user."
        (jobs_dir() / job_id / "status.json").write_text(
            json.dumps(status, indent=2), encoding="utf-8"
        )
        return f"Job {job_id} (PID {pid}) killed successfully."
    except ProcessLookupError:
        # Process already gone
        status["state"] = "FINISHED"
        status["ended_at"] = now_iso()
        status["error"] = "Job process not found (may have already exited)."
        (jobs_dir() / job_id / "status.json").write_text(
            json.dumps(status, indent=2), encoding="utf-8"
        )
        return f"Job {job_id}: Process not found; marked FINISHED."
    except Exception as e:
        return f"Error killing job {job_id}: {e}"
