"""FastAPI app for the LogosCarto demo — job submission, status, artifacts."""

from __future__ import annotations

import json
import logging
import math
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from logoscarto.config import PRESETS, GeorefCfg, JobConfig, OdmCfg, settings

from . import jobs

log = logging.getLogger("logoscarto.api")

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_RATE_WINDOW_S = 60.0
_rate_lock = threading.Lock()
_rate_hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

_MEDIA = {
    ".ply": "application/octet-stream", ".las": "application/octet-stream",
    ".glb": "model/gltf-binary", ".obj": "text/plain", ".tif": "image/tiff",
    ".geojson": "application/geo+json", ".png": "image/png",
    ".md": "text/markdown", ".json": "application/json",
}


def reset_rate_limits() -> None:
    """Clear in-memory rate-limit counters (used by tests)."""
    with _rate_lock:
        _rate_hits.clear()


def _extract_api_key(request: Request) -> str:
    header = request.headers.get("x-api-key")
    if header:
        return header.strip()
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _is_authenticated(request: Request) -> bool:
    expected = settings.api_key
    if not expected:
        return True
    provided = _extract_api_key(request)
    return bool(provided) and secrets.compare_digest(provided, expected)


def _check_rate_limit(client_ip: str, bucket: str, limit: int) -> bool:
    """Return True if the request is allowed, False if limit is exceeded."""
    if limit <= 0:
        return True
    now = time.monotonic()
    cutoff = now - _RATE_WINDOW_S
    key = (client_ip, bucket)
    with _rate_lock:
        dq = _rate_hits[key]
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= limit:
            return False
        dq.append(now)
        return True


@asynccontextmanager
async def _lifespan(app: FastAPI):
    if not settings.api_key:
        log.warning(
            "LOGOSCARTO_API_KEY is not set; API endpoints are unauthenticated. "
            "Bind to 127.0.0.1 for local use or set LOGOSCARTO_API_KEY before exposing the server."
        )
    # Recover persisted queue/running state before starting the single FIFO worker
    # (kept single-threaded intentionally to avoid GPU/COLMAP memory contention).
    jobs.recover_on_startup()
    jobs.start_worker()
    yield


app = FastAPI(title="LogosCarto", lifespan=_lifespan)


@app.middleware("http")
async def _security_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and request.method != "OPTIONS":
        client_ip = request.client.host if request.client else "unknown"
        if not _check_rate_limit(client_ip, "api", settings.rate_limit_per_min):
            return JSONResponse(
                status_code=429,
                content={"detail": "rate limit exceeded"},
                headers={"Retry-After": "60"},
            )
        if path != "/api/health" and not _is_authenticated(request):
            return JSONResponse(
                status_code=401,
                content={"detail": "invalid or missing API key"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        if path == "/api/jobs" and request.method == "POST":
            if not _check_rate_limit(client_ip, "create", settings.rate_limit_create_per_min):
                return JSONResponse(
                    status_code=429,
                    content={"detail": "job creation rate limit exceeded"},
                    headers={"Retry-After": "60"},
                )
            cl_header = request.headers.get("content-length")
            if cl_header:
                try:
                    cl_val = int(cl_header)
                except ValueError:
                    cl_val = -1
                max_bytes = settings.max_upload_mb * (1 << 20) + (16 << 20)
                if cl_val > max_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": f"upload exceeds {settings.max_upload_mb} MB"},
                    )
    return await call_next(request)


# Added after _security_middleware so CORS headers apply to 401/429 responses too.
_cors_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware, allow_origins=_cors_origins,
    allow_methods=["*"], allow_headers=["*"],
)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _job_dir(job_id: str) -> Path:
    if not _JOB_ID_RE.match(job_id) or ".." in job_id:
        raise HTTPException(404, f"unknown job {job_id!r}")
    root = jobs.jobs_root().resolve()
    d = (root / job_id).resolve()
    if d.parent != root or not d.is_dir():
        raise HTTPException(404, f"unknown job {job_id!r}")
    return d


def _mtime_iso(p: Path) -> str | None:
    if not p.exists():
        return None
    from datetime import datetime, timezone

    return datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()


def _check_ext(name: str, allowed: set[str], kind: str) -> str:
    ext = Path(name or "").suffix.lower()
    if ext not in allowed:
        raise HTTPException(400, f"{kind} must be one of {sorted(allowed)}, got {ext or '?'}")
    return ext


async def _stream_upload(upload: UploadFile, dst: Path, limit_bytes: int) -> Path:
    written = 0
    with open(dst, "wb") as fh:
        while True:
            chunk = await upload.read(jobs.CHUNK)
            if not chunk:
                break
            written += len(chunk)
            if written > limit_bytes:
                raise jobs.UploadTooLarge()
            fh.write(chunk)
    return dst


def _serve(base: Path, rel: str) -> FileResponse:
    base = base.resolve()
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        raise HTTPException(403, "path escapes the job directory")
    if not target.is_file():
        raise HTTPException(404, "file not found")
    return FileResponse(target, media_type=_MEDIA.get(target.suffix.lower()))


# --------------------------------------------------------------------------- #
# routes
# --------------------------------------------------------------------------- #
@app.get("/api/health")
def health(request: Request) -> dict:
    import pycolmap

    from logoscarto.engines.odm_preflight import probe_docker
    from logoscarto.util import colmap_cli

    try:
        import torch

        torch_cuda = bool(torch.cuda.is_available())
        gpu_name = torch.cuda.get_device_name(0) if torch_cuda else None
    except Exception:                                       # noqa: BLE001
        torch_cuda, gpu_name = False, None
    authed = _is_authenticated(request)
    return {
        "torch_cuda": torch_cuda,
        "gpu_name": gpu_name,
        "colmap": colmap_cli.probe(),
        "docker": probe_docker(settings.odm_image),
        "pycolmap_version": pycolmap.__version__,
        "queue_len": jobs.queue_len(),
        "running_job": jobs.running_job() if authed else None,
        "auth_required": bool(settings.api_key),
        "max_upload_mb": settings.max_upload_mb,
    }


@app.post("/api/jobs", status_code=201)
async def create_job(
    video: UploadFile = File(...),
    telemetry: UploadFile | None = File(None),
    preset: str = Form("fast"),
    engine: str = Form("logoscarto"),
    mask_dynamic: bool = Form(True),
    telemetry_offset_s: float = Form(0.0),
    assumed_altitude_m: float | None = Form(None),
    hfov_deg: float | None = Form(None),
    odm_feature_quality: str | None = Form(None),
    odm_pc_quality: str | None = Form(None),
    odm_mesh_size: int | None = Form(None),
    odm_mesh_octree_depth: int | None = Form(None),
) -> dict:
    if preset not in PRESETS:
        raise HTTPException(400, f"unknown preset {preset!r}; choose {sorted(PRESETS)}")
    if engine not in ("logoscarto", "odm"):
        raise HTTPException(400, f"unknown engine {engine!r}; choose 'logoscarto' or 'odm'")
    if not math.isfinite(telemetry_offset_s):
        raise HTTPException(400, "telemetry_offset_s must be finite")
    if assumed_altitude_m is not None and (not math.isfinite(assumed_altitude_m) or assumed_altitude_m <= 0):
        raise HTTPException(400, "assumed_altitude_m must be a positive finite number")
    if hfov_deg is not None and (not math.isfinite(hfov_deg) or not (0 < hfov_deg < 180)):
        raise HTTPException(400, "hfov_deg must be between 0 and 180")
    try:
        odm_cfg = OdmCfg(
            feature_quality=odm_feature_quality or None,
            pc_quality=odm_pc_quality or None,
            mesh_size=odm_mesh_size,
            mesh_octree_depth=odm_mesh_octree_depth,
        )
    except ValueError as exc:
        raise HTTPException(400, f"invalid ODM option: {exc}")
    v_ext = _check_ext(video.filename, jobs.VIDEO_EXT, "video")
    have_tel = telemetry is not None and (telemetry.filename or "")
    t_ext = _check_ext(telemetry.filename, jobs.TELEMETRY_EXT, "telemetry") if have_tel else None

    job_id = jobs.new_id()
    job_dir = jobs.jobs_root() / job_id
    try:
        jobs.check_disk_space()
    except jobs.InsufficientDiskSpace as exc:
        raise HTTPException(507, str(exc))
    (job_dir / "input").mkdir(parents=True, exist_ok=True)
    limit = settings.max_upload_mb * (1 << 20)
    try:
        v_path = await _stream_upload(video, job_dir / "input" / f"video{v_ext}", limit)
        used = v_path.stat().st_size
        t_path = None
        if have_tel:
            t_path = await _stream_upload(
                telemetry, job_dir / "input" / f"telemetry{t_ext}", limit - used)
    except jobs.UploadTooLarge:
        import shutil

        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(413, f"upload exceeds {settings.max_upload_mb} MB")

    try:
        cfg = JobConfig(
            video_path=str(v_path),
            telemetry_path=str(t_path) if t_path else None,
            preset=preset,
            engine=engine,
            mask_dynamic=mask_dynamic,
            telemetry_offset_s=telemetry_offset_s,
            hfov_deg=hfov_deg,
            georef=GeorefCfg(assumed_altitude_m=assumed_altitude_m),
            odm=odm_cfg,
        )
    except ValueError as exc:
        import shutil

        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(400, f"invalid job configuration: {exc}")
    cfg.to_json(job_dir)
    odm_dump = cfg.resolved_odm.model_dump() if engine == "odm" else None
    jobs.init_status(job_dir, job_id, preset, engine=engine, odm=odm_dump)
    jobs.enqueue(job_id)
    return {"job_id": job_id}


@app.get("/api/jobs")
def list_jobs() -> list[dict]:
    root = jobs.jobs_root()
    out: list[dict] = []
    if not root.exists():
        return out
    for d in root.iterdir():
        if not (d / "status.json").exists():
            continue
        try:
            st = json.loads((d / "status.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        total = None
        mj = d / "report" / "metrics.json"
        if mj.exists():
            try:
                total = json.loads(mj.read_text(encoding="utf-8")).get("total_seconds")
            except (OSError, json.JSONDecodeError):
                pass
        out.append({
            **st,
            "job_id": d.name,
            "created_at": st.get("created_at") or _mtime_iso(d / "config.json"),
            "preset": st.get("preset"),
            "engine": st.get("engine") or "logoscarto",
            "odm": st.get("odm"),
            "total_seconds": total,
        })
    out.sort(key=lambda j: j.get("created_at") or "", reverse=True)
    return out


@app.get("/api/jobs/{job_id}")
def job_detail(job_id: str) -> dict:
    d = _job_dir(job_id)
    st = {"job_id": job_id, "engine": "logoscarto"}
    status_path = d / "status.json"
    if status_path.exists():
        try:
            st = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise HTTPException(500, f"corrupted status.json for job {job_id!r}: {exc}")
    if not st.get("engine"):
        cfg_path = d / "config.json"
        if cfg_path.exists():
            try:
                st["engine"] = json.loads(cfg_path.read_text(encoding="utf-8")).get("engine", "logoscarto")
            except (OSError, json.JSONDecodeError):
                st["engine"] = "logoscarto"
        else:
            st["engine"] = "logoscarto"
    if st.get("engine") == "odm" and not st.get("odm"):
        cfg_path = d / "config.json"
        if cfg_path.exists():
            try:
                cfg_obj = JobConfig.from_json(d)
                st["odm"] = cfg_obj.resolved_odm.model_dump()
            except Exception:
                pass
    mj = d / "report" / "metrics.json"
    if mj.exists():
        try:
            st["metrics"] = json.loads(mj.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            st["metrics"] = None
    else:
        st["metrics"] = None
    return st


@app.get("/api/jobs/{job_id}/log", response_class=PlainTextResponse)
def job_log(job_id: str, tail: int = Query(200, ge=1, le=20000)) -> str:
    log = _job_dir(job_id) / "log.txt"
    if not log.exists():
        return ""
    with open(log, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - 256 * 1024))                 # tail of the file only
        text = fh.read().decode("utf-8", "replace")
    return "\n".join(text.splitlines()[-tail:])


@app.get("/api/jobs/{job_id}/files")
def job_files(job_id: str) -> list[dict]:
    out_dir = _job_dir(job_id) / "outputs"
    if not out_dir.exists():
        return []
    return [
        {"path": p.relative_to(out_dir).as_posix(), "bytes": p.stat().st_size}
        for p in sorted(out_dir.rglob("*")) if p.is_file()
    ]


@app.get("/api/jobs/{job_id}/files/{path:path}")
def job_file(job_id: str, path: str) -> FileResponse:
    return _serve(_job_dir(job_id) / "outputs", path)


@app.get("/api/jobs/{job_id}/report/{path:path}")
def job_report_file(job_id: str, path: str) -> FileResponse:
    return _serve(_job_dir(job_id) / "report", path)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict:
    _job_dir(job_id)
    return {"cancelled": jobs.cancel(job_id)}


@app.delete("/api/jobs/{job_id}")
def delete_job_endpoint(job_id: str) -> dict:
    _job_dir(job_id)
    try:
        deleted = jobs.delete_job(job_id)
    except jobs.JobBusy as exc:
        raise HTTPException(409, str(exc))
    if not deleted:
        raise HTTPException(404, f"unknown job {job_id!r}")
    return {"deleted": True, "job_id": job_id}


# --------------------------------------------------------------------------- #
# optional: serve a built frontend from the same process (demo convenience)
# --------------------------------------------------------------------------- #
def _serve_spa(dist_dir: Path, full_path: str) -> FileResponse:
    """Serve static assets from ``dist_dir`` with index.html fallback for SPA routes."""
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(404, "not found")
    base = dist_dir.resolve()
    if full_path:
        candidate = (base / full_path).resolve()
        if candidate != base and base not in candidate.parents:
            raise HTTPException(403, "path escapes dist directory")
        if candidate.is_file():
            return FileResponse(candidate)
    index = base / "index.html"
    if index.is_file():
        return FileResponse(index, media_type="text/html")
    raise HTTPException(404, "not found")


_DIST = jobs.BACKEND_DIR.parent / "frontend" / "dist"
if _DIST.is_dir():
    _assets = _DIST / "assets"
    if _assets.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa_fallback(full_path: str) -> FileResponse:
        return _serve_spa(_DIST, full_path)
