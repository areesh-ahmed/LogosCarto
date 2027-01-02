"""Stage runner: workspace paths, per-job logging, caching and status updates."""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import sys
import tempfile
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from logoscarto.config import JobConfig, Preset
from logoscarto.stages import ingest as _ingest_stage
from logoscarto.stages import keyframes as _keyframes_stage
from logoscarto.stages import masking as _masking_stage
from logoscarto.stages import sfm as _sfm_stage
from logoscarto.stages import georef as _georef_stage
from logoscarto.stages import dense as _dense_stage
from logoscarto.stages import mesh as _mesh_stage
from logoscarto.stages import export as _export_stage
from logoscarto.stages import validate as _validate_stage

# Ordered stage registry. Later PRs append their stages here.
STAGES: list[tuple[str, Callable[["StageContext"], dict]]] = [
    ("ingest", _ingest_stage.run),
    ("keyframes", _keyframes_stage.run),
    ("masking", _masking_stage.run),
    ("sfm", _sfm_stage.run),
    ("georef", _georef_stage.run),
    ("dense", _dense_stage.run),
    ("mesh", _mesh_stage.run),
    ("export", _export_stage.run),
    ("validate", _validate_stage.run),
]


def _odm_stage_dispatch(ctx: StageContext) -> dict:
    from logoscarto.engines.odm_engine import odm_stage_run
    return odm_stage_run(ctx)


def _normalize_stage_dispatch(ctx: StageContext) -> dict:
    from logoscarto.engines.normalize import normalize_stage_run
    return normalize_stage_run(ctx)


ODM_STAGES: list[tuple[str, Callable[["StageContext"], dict]]] = [
    ("ingest", _ingest_stage.run),
    ("keyframes", _keyframes_stage.run),
    ("odm", _odm_stage_dispatch),
    ("normalize", _normalize_stage_dispatch),
    ("validate", _validate_stage.run),
]


def get_stages(cfg: JobConfig) -> list[tuple[str, Callable[["StageContext"], dict]]]:
    if getattr(cfg, "engine", "logoscarto") == "odm":
        return ODM_STAGES
    return STAGES


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _job_created_at(paths: "JobPaths") -> str:
    """Preserve created_at across the run: keep the one the API wrote, else
    fall back to the config.json mtime (legacy CLI jobs), else now."""
    if paths.status_json.exists():
        try:
            prev = json.loads(paths.status_json.read_text(encoding="utf-8"))
            if prev.get("created_at"):
                return str(prev["created_at"])
        except (OSError, json.JSONDecodeError):
            pass
    cfg_json = paths.root / "config.json"
    if cfg_json.exists():
        return datetime.fromtimestamp(cfg_json.stat().st_mtime, timezone.utc).isoformat()
    return _now_iso()


def _sanitize_json(obj):
    """Recursively replace non-finite floats (NaN, Inf, -Inf) with None for RFC 8259 JSON."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    if hasattr(obj, "item") and callable(obj.item):
        try:
            return _sanitize_json(obj.item())
        except (ValueError, TypeError):
            pass
    return obj


def _atomic_write_json(path: Path, payload) -> None:
    """Write JSON via a unique temp file + os.replace, retrying the replace on
    Windows where a virus scanner or indexer can briefly lock the destination."""
    data = json.dumps(_sanitize_json(payload), indent=2, allow_nan=False)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.05)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


@contextmanager
def _job_lock(job_dir: Path):
    """Acquire a non-blocking cross-process lock on ``<job_dir>/.job.lock``."""
    lock_path = job_dir / ".job.lock"
    fh = open(lock_path, "a+b")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError as exc:
                raise RuntimeError(f"job {job_dir.name!r} is already running") from exc
        else:
            import fcntl

            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError as exc:
                raise RuntimeError(f"job {job_dir.name!r} is already running") from exc
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()


@dataclass
class JobPaths:
    """One attribute per directory / file in the job workspace contract."""

    root: Path
    input: Path
    frames: Path
    frames_csv: Path
    masks: Path
    sfm: Path
    sfm_db: Path
    sfm_sparse: Path
    georef: Path
    georef_transform: Path
    georef_origin: Path
    georef_cameras: Path
    georef_residuals: Path
    dense: Path
    dense_fused: Path
    mesh: Path
    mesh_ply: Path
    mesh_preview: Path
    outputs: Path
    outputs_web: Path
    report: Path
    metrics_json: Path
    summary_md: Path
    status_json: Path
    log_txt: Path
    stages_dir: Path
    odm: Path
    odm_images: Path

    @classmethod
    def for_job(cls, job_dir) -> "JobPaths":
        r = Path(job_dir)
        return cls(
            root=r,
            input=r / "input",
            frames=r / "frames",
            frames_csv=r / "frames" / "frames.csv",
            masks=r / "masks",
            sfm=r / "sfm",
            sfm_db=r / "sfm" / "database.db",
            sfm_sparse=r / "sfm" / "sparse",
            georef=r / "georef",
            georef_transform=r / "georef" / "transform.json",
            georef_origin=r / "georef" / "origin.json",
            georef_cameras=r / "georef" / "cameras_enu.csv",
            georef_residuals=r / "georef" / "residuals.csv",
            dense=r / "dense",
            dense_fused=r / "dense" / "fused.ply",
            mesh=r / "mesh",
            mesh_ply=r / "mesh" / "mesh.ply",
            mesh_preview=r / "report" / "mesh_preview.png",
            outputs=r / "outputs",
            outputs_web=r / "outputs" / "web",
            report=r / "report",
            metrics_json=r / "report" / "metrics.json",
            summary_md=r / "report" / "summary.md",
            status_json=r / "status.json",
            log_txt=r / "log.txt",
            stages_dir=r / ".stages",
            odm=r / "odm",
            odm_images=r / "odm" / "images",
        )

    def ensure(self) -> "JobPaths":
        for d in (
            self.input, self.frames, self.masks, self.sfm, self.sfm_sparse,
            self.georef, self.dense, self.mesh, self.outputs, self.outputs_web,
            self.report, self.stages_dir, self.odm, self.odm_images,
        ):
            d.mkdir(parents=True, exist_ok=True)
        return self


class _StageFilter(logging.Filter):
    """Injects the current stage name into every log record."""

    def __init__(self) -> None:
        super().__init__()
        self.stage = "-"

    def filter(self, record: logging.LogRecord) -> bool:
        record.stage = self.stage
        return True


class StageContext:
    """Everything a stage needs: paths, config, resolved preset, logger, warn()."""

    def __init__(self, job_id, paths, cfg, preset, log, warnings, persist_status):
        self.job_id: str = job_id
        self.paths: JobPaths = paths
        self.cfg: JobConfig = cfg
        self.preset: Preset = preset
        self.log: logging.Logger = log
        self.warnings: list[str] = warnings
        self._persist_status = persist_status

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)
        self.log.warning(msg)
        self._persist_status()


def _setup_logging(job_id: str, log_path: Path):
    logger = logging.getLogger(f"logoscarto.job.{job_id}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for h in list(logger.handlers):
        h.close()
        logger.removeHandler(h)

    stage_filter = _StageFilter()
    fmt = logging.Formatter("%(asctime)s [%(stage)s] %(levelname)s %(message)s")
    handlers = [logging.FileHandler(log_path, encoding="utf-8"),
                logging.StreamHandler(sys.stdout)]
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(stage_filter)
        logger.addHandler(h)
    return logger, stage_filter, handlers


def _marker_path(paths: JobPaths, name: str) -> Path:
    return paths.stages_dir / f"{name}.json"


def _rebuild_metrics(paths: JobPaths, names: list[str]) -> None:
    stages: dict[str, dict] = {}
    total = 0.0
    for n in names:
        m = _marker_path(paths, n)
        if not m.exists():
            continue
        data = json.loads(m.read_text(encoding="utf-8"))
        seconds = float(data.get("seconds", 0.0) or 0.0)
        entry = dict(data.get("metrics") or {})
        entry["seconds"] = seconds
        stages[n] = entry
        total += seconds
    _atomic_write_json(paths.metrics_json, {"stages": stages, "total_seconds": round(total, 3)})


def _clear_dir(d: Path) -> None:
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True, exist_ok=True)


def _clean_stale_outputs(paths: "JobPaths", stages_to_clear: list[str], cfg: JobConfig) -> None:
    """Remove stale stage-owned outputs when force_from invalidates prior stages."""
    for name in stages_to_clear:
        if name == "keyframes":
            _clear_dir(paths.frames)
        elif name == "masking":
            _clear_dir(paths.masks)
        elif name == "sfm":
            _clear_dir(paths.sfm)
            paths.sfm_sparse.mkdir(parents=True, exist_ok=True)
        elif name == "georef":
            _clear_dir(paths.georef)
        elif name == "dense":
            _clear_dir(paths.dense)
        elif name == "mesh":
            _clear_dir(paths.mesh)
        elif name == "export":
            _clear_dir(paths.outputs)
            paths.outputs_web.mkdir(parents=True, exist_ok=True)
        elif name == "normalize":
            _clear_dir(paths.outputs)
            paths.outputs_web.mkdir(parents=True, exist_ok=True)
            paths.georef_origin.unlink(missing_ok=True)
        elif name == "odm":
            rerun_from = getattr(getattr(cfg, "resolved_odm", None), "rerun_from", None)
            if rerun_from == "odm_meshing":
                _clear_dir(paths.odm_images)
                (paths.odm / "geo.txt").unlink(missing_ok=True)
            else:
                _clear_dir(paths.odm)
                paths.odm_images.mkdir(parents=True, exist_ok=True)
        elif name == "validate":
            paths.summary_md.unlink(missing_ok=True)


def run_job(job_dir, cfg: JobConfig) -> dict:
    """Run every registered stage in order, with caching and status updates."""

    paths = JobPaths.for_job(job_dir).ensure()
    with _job_lock(paths.root):
        return _run_job_locked(paths, cfg)


def _run_job_locked(paths: JobPaths, cfg: JobConfig) -> dict:
    job_id = paths.root.name
    logger, stage_filter, handlers = _setup_logging(job_id, paths.log_txt)

    warnings: list[str] = []
    state = {
        "job_id": job_id,
        "state": "queued",
        "stage": None,
        "progress": 0.0,
        "message": "",
        "warnings": warnings,
        "created_at": _job_created_at(paths),
        "preset": cfg.preset,
        "engine": getattr(cfg, "engine", "logoscarto"),
        "odm": cfg.resolved_odm.model_dump() if getattr(cfg, "engine", "logoscarto") == "odm" else None,
        "updated_at": None,
    }

    def write_status() -> None:
        state["updated_at"] = _now_iso()
        _atomic_write_json(paths.status_json, state)

    stages = list(get_stages(cfg))
    names = [n for n, _ in stages]
    total = len(stages)

    if cfg.force_from:
        if cfg.force_from not in names:
            raise ValueError(
                f"force_from={cfg.force_from!r} is not a known stage: {names}"
            )
        to_clear = names[names.index(cfg.force_from):]
        for n in to_clear:
            _marker_path(paths, n).unlink(missing_ok=True)
        _clean_stale_outputs(paths, to_clear, cfg)

    state["state"] = "running"
    write_status()

    done = 0
    try:
        for name, fn in stages:
            stage_filter.stage = name
            state["stage"] = name
            marker = _marker_path(paths, name)
            if marker.exists():
                logger.info("skip (cached)")
                done += 1
                state["progress"] = done / total
                write_status()
                _rebuild_metrics(paths, names)
                continue

            write_status()
            ctx = StageContext(job_id, paths, cfg, cfg.resolved_preset,
                               logger, warnings, write_status)
            logger.info("start")
            t0 = time.time()
            metrics = fn(ctx) or {}
            seconds = round(time.time() - t0, 3)
            marker.write_text(
                json.dumps(
                    _sanitize_json({
                        "metrics": metrics,
                        "seconds": seconds,
                        "finished_at": _now_iso(),
                    }),
                    indent=2,
                    allow_nan=False,
                ),
                encoding="utf-8",
            )
            done += 1
            state["progress"] = done / total
            logger.info("done (%.3fs)", seconds)
            write_status()
            _rebuild_metrics(paths, names)

        state["state"] = "done"
        state["progress"] = 1.0
        state["message"] = "ok"
        write_status()
    except Exception as exc:
        stage = state["stage"]
        logger.error("failed\n%s", traceback.format_exc())
        state["state"] = "failed"
        state["message"] = f"{stage}: {type(exc).__name__}: {exc}"
        write_status()
        raise
    finally:
        _rebuild_metrics(paths, names)
        for h in handlers:
            h.close()
            logger.removeHandler(h)

    return state
