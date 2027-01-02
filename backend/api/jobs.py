"""Background job queue for the demo API.

One worker thread drains a FIFO queue; each job runs as an isolated subprocess
``python -m logoscarto.cli run --job <id>`` (cwd = ``backend/``) so a crash or a
GPU-memory leak can't touch the API and COLMAP's memory is reclaimed per job.
Job state lives entirely on the filesystem (``jobs/<id>/status.json``).
"""

from __future__ import annotations

import json
import math
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

import psutil

from logoscarto.config import settings

BACKEND_DIR = Path(__file__).resolve().parents[1]          # .../backend
CHUNK = 1 << 20                                            # 1 MiB upload chunks
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi"}
TELEMETRY_EXT = {".srt", ".csv"}


class UploadTooLarge(Exception):
    pass


class BadUpload(Exception):
    pass


class InsufficientDiskSpace(Exception):
    pass


class JobBusy(Exception):
    pass


def check_disk_space(required_bytes: int = 0) -> None:
    """Raise InsufficientDiskSpace if free disk falls below reserve + required_bytes."""
    root = jobs_root()
    root.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(root).free
    min_free = settings.min_free_disk_mb * (1 << 20)
    if free < required_bytes + min_free:
        free_mb = free // (1 << 20)
        raise InsufficientDiskSpace(
            f"insufficient disk space: {free_mb} MB free, need at least "
            f"{(required_bytes + min_free) // (1 << 20)} MB"
        )


def jobs_root() -> Path:
    return settings.resolved_jobs_dir


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(2)


def _read_status(job_dir: Path) -> dict:
    p = job_dir / "status.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def _sanitize_json(obj):
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    return obj


def write_status(job_dir: Path, patch: dict) -> dict:
    """Atomic merge-write of ``status.json`` using a unique temp file + os.replace."""
    cur = _read_status(job_dir)
    cur.update(patch)
    cur["updated_at"] = _now_iso()
    target = job_dir / "status.json"
    data = json.dumps(_sanitize_json(cur), indent=2, allow_nan=False)
    fd, tmp_name = tempfile.mkstemp(dir=str(job_dir), prefix=".status.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return cur


def init_status(job_dir: Path, job_id: str, preset: str, engine: str = "logoscarto", odm: dict | None = None) -> dict:
    payload = {
        "job_id": job_id, "state": "queued", "stage": None, "progress": 0.0,
        "message": "", "warnings": [], "created_at": _now_iso(), "preset": preset,
        "engine": engine,
    }
    if odm is not None:
        payload["odm"] = odm
    return write_status(job_dir, payload)


# --------------------------------------------------------------------------- #
# queue + single worker
# --------------------------------------------------------------------------- #
_q: "queue.Queue[str]" = queue.Queue()
_lock = threading.Lock()
_running: dict = {"job_id": None, "proc": None}
_cancelled: set[str] = set()
_worker: threading.Thread | None = None


def queue_len() -> int:
    return _q.qsize()


def running_job() -> str | None:
    with _lock:
        return _running["job_id"]


def enqueue(job_id: str) -> None:
    _q.put(job_id)


def _spawn(job_id: str) -> subprocess.Popen:
    """Launch the CLI runner as an isolated subprocess. Patched out in tests."""
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    with open(jobs_root() / job_id / "input" / "runner.log", "wb") as log:
        return subprocess.Popen(
            [sys.executable, "-m", "logoscarto.cli", "run", "--job", job_id],
            cwd=str(BACKEND_DIR), stdout=log, stderr=subprocess.STDOUT,
            creationflags=flags,
        )


def _run_one(job_id: str) -> None:
    job_dir = jobs_root() / job_id
    with _lock:
        skip = job_id in _cancelled
    if skip:
        with _lock:
            _cancelled.discard(job_id)
        if job_dir.exists():
            write_status(job_dir, {"state": "failed", "message": "cancelled"})
        return

    write_status(job_dir, {"state": "running", "message": ""})
    proc = _spawn(job_id)
    with _lock:
        _running.update(job_id=job_id, proc=proc)
    try:
        proc.wait()
    finally:
        with _lock:
            _running.update(job_id=None, proc=None)
            was_cancelled = job_id in _cancelled
            _cancelled.discard(job_id)

    st = _read_status(job_dir)
    if was_cancelled:
        write_status(job_dir, {"state": "failed", "message": "cancelled"})
    elif st.get("state") not in ("done", "failed"):
        write_status(job_dir, {"state": "failed",
                               "message": "runner exited without finishing"})


def _worker_loop() -> None:
    while True:
        job_id = _q.get()
        try:
            _run_one(job_id)
        except Exception as exc:                           # noqa: BLE001
            try:
                write_status(jobs_root() / job_id,
                             {"state": "failed", "message": f"runner: {exc}"})
            except OSError:
                pass
        finally:
            _q.task_done()


def start_worker() -> None:
    global _worker
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_worker_loop, daemon=True,
                                   name="logoscarto-worker")
        _worker.start()


# --------------------------------------------------------------------------- #
# cancel + startup recovery
# --------------------------------------------------------------------------- #
def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        parent = psutil.Process(proc.pid)
    except psutil.NoSuchProcess:
        return
    for child in parent.children(recursive=True):          # COLMAP etc.
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    try:
        parent.kill()
    except psutil.NoSuchProcess:
        pass


def _cleanup_odm_container(container_name: str) -> None:
    """Best-effort Docker stop/rm for an ODM job container."""
    for args in (
        ["docker", "stop", "-t", "2", container_name],
        ["docker", "rm", "-f", container_name],
    ):
        try:
            subprocess.run(args, capture_output=True, check=False, timeout=10)
        except (FileNotFoundError, subprocess.SubprocessError, OSError):
            return


def cancel(job_id: str) -> bool:
    root = jobs_root().resolve()
    if not job_id or "/" in job_id or "\\" in job_id or ".." in job_id:
        return False
    job_dir = (root / job_id).resolve()
    if job_dir.parent != root or not job_dir.is_dir():
        return False
    st = _read_status(job_dir)
    is_odm = (st.get("engine") or "logoscarto") == "odm"
    container_name = f"logoscarto_odm_{job_id}"
    with _lock:
        if _running["job_id"] == job_id and _running["proc"] is not None:
            proc = _running["proc"]
            _cancelled.add(job_id)
        else:
            proc = None
            state = st.get("state")
            if state in ("queued", None, "running"):
                _cancelled.add(job_id)                     # skipped on dequeue
                if is_odm:
                    _cleanup_odm_container(container_name)
                write_status(job_dir, {"state": "failed", "message": "cancelled"})
                return True
            return False
    _kill_tree(proc)
    if is_odm:
        _cleanup_odm_container(container_name)
    write_status(job_dir, {"state": "failed", "message": "cancelled"})
    return True


def delete_job(job_id: str) -> bool:
    """Delete a non-running job workspace. Raises JobBusy if actively running."""
    root = jobs_root().resolve()
    if not job_id or "/" in job_id or "\\" in job_id or ".." in job_id:
        return False
    job_dir = (root / job_id).resolve()
    if job_dir.parent != root or not job_dir.is_dir():
        return False
    with _lock:
        if _running["job_id"] == job_id and _running["proc"] is not None:
            raise JobBusy(f"job {job_id!r} is currently running; cancel it first")
        state = _read_status(job_dir).get("state")
        if state == "queued":
            _cancelled.add(job_id)
    shutil.rmtree(job_dir)
    return True


def recover_on_startup() -> None:
    root = jobs_root()
    if not root.exists():
        return
    resume: list[tuple[str, str]] = []
    for d in sorted(root.iterdir()):
        if not (d / "status.json").exists():
            continue
        st = _read_status(d)
        if st.get("state") == "running":
            write_status(d, {"state": "failed",
                             "message": "interrupted (server restart)"})
        elif st.get("state") == "queued":
            resume.append((st.get("created_at") or "", d.name))
    for _, job_id in sorted(resume):
        enqueue(job_id)
