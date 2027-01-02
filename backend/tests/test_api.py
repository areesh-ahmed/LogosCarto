import json
import queue

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api import jobs
from api.main import _job_dir, _serve, app, reset_rate_limits
from logoscarto.config import settings


class _FakeProc:
    """Stand-in for the CLI subprocess: on wait() it writes a finished job."""

    def __init__(self, job_dir):
        self.job_dir = job_dir
        self.pid = -1

    def wait(self, timeout=None):
        (self.job_dir / "report").mkdir(parents=True, exist_ok=True)
        (self.job_dir / "report" / "metrics.json").write_text(json.dumps(
            {"stages": {"ingest": {"seconds": 0.1}, "sfm": {"seconds": 1.0}},
             "total_seconds": 1.1}))
        jobs.write_status(self.job_dir,
                          {"state": "done", "message": "ok", "progress": 1.0})
        return 0


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "jobs_dir", str(tmp_path / "jobs"))
    monkeypatch.setattr(settings, "api_key", "")
    monkeypatch.setattr(jobs, "start_worker", lambda: None)      # no background thread
    reset_rate_limits()
    jobs._q = queue.Queue()
    jobs._cancelled = set()
    jobs._running = {"job_id": None, "proc": None}
    monkeypatch.setattr(jobs, "_spawn",
                        lambda job_id: _FakeProc(jobs.jobs_root() / job_id))
    with TestClient(app) as client:
        yield client


def _post_job(client, *, video=("clip.mp4", b"video-bytes"), tel=None, **form):
    files = {"video": (video[0], video[1], "application/octet-stream")}
    if tel is not None:
        files["telemetry"] = (tel[0], tel[1], "text/plain")
    return client.post("/api/jobs", files=files, data={"preset": "fast", **form})


def test_health(api):
    h = api.get("/api/health").json()
    assert set(h) >= {"torch_cuda", "gpu_name", "colmap", "pycolmap_version",
                      "queue_len", "running_job"}
    assert h["colmap"].keys() >= {"available", "version", "cuda"}


def test_create_then_queued_then_done(api):
    r = _post_job(api, tel=("t.csv", b"t,lat,lon\n0,1,2\n"))
    assert r.status_code == 201
    jid = r.json()["job_id"]

    st = api.get(f"/api/jobs/{jid}").json()
    assert st["state"] == "queued" and st["preset"] == "fast"
    assert st["created_at"] and st["metrics"] is None

    jobs._run_one(jid)                                          # drain synchronously

    st = api.get(f"/api/jobs/{jid}").json()
    assert st["state"] == "done"
    assert st["metrics"]["total_seconds"] == 1.1
    listing = api.get("/api/jobs").json()
    row = next(j for j in listing if j["job_id"] == jid)
    assert row["total_seconds"] == 1.1 and row["preset"] == "fast"


def test_upload_too_large_413(api, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    r = _post_job(api, video=("big.mp4", b"x" * (2 << 20)))
    assert r.status_code == 413
    assert not (jobs.jobs_root()).exists() or not any(jobs.jobs_root().iterdir())


def test_bad_extension_400(api):
    assert _post_job(api, video=("notes.txt", b"nope")).status_code == 400
    assert _post_job(api, tel=("t.json", b"{}")).status_code == 400


def test_path_traversal_403(api, tmp_path):
    base = tmp_path / "outputs"
    (base).mkdir()
    (tmp_path / "secret.txt").write_text("shhh")
    with pytest.raises(HTTPException) as exc:
        _serve(base, "../secret.txt")
    assert exc.value.status_code == 403


def test_legacy_job_listed_with_mtime_created_at(api, tmp_path):
    d = jobs.jobs_root() / "legacy-run"
    d.mkdir(parents=True)
    (d / "config.json").write_text(json.dumps({"preset": "balanced", "video_path": "x"}))
    (d / "status.json").write_text(json.dumps(
        {"job_id": "legacy-run", "state": "done", "stage": "validate", "progress": 1.0}))

    rows = api.get("/api/jobs").json()
    row = next(j for j in rows if j["job_id"] == "legacy-run")
    from api.main import _mtime_iso

    assert row["created_at"] == _mtime_iso(d / "config.json")
    assert row["created_at"] is not None


def test_cancel_queued_job(api):
    jid = _post_job(api).json()["job_id"]
    assert api.get(f"/api/jobs/{jid}").json()["state"] == "queued"

    r = api.post(f"/api/jobs/{jid}/cancel")
    assert r.status_code == 200 and r.json()["cancelled"] is True
    st = api.get(f"/api/jobs/{jid}").json()
    assert st["state"] == "failed" and st["message"] == "cancelled"


def test_startup_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "jobs_dir", str(tmp_path / "jobs"))
    jobs._q = queue.Queue()
    root = jobs.jobs_root()
    for name, state, created in [("r1", "running", "2026-01-01T00:00:00+00:00"),
                                 ("q1", "queued", "2026-01-02T00:00:00+00:00"),
                                 ("q2", "queued", "2026-01-01T12:00:00+00:00")]:
        d = root / name
        d.mkdir(parents=True)
        (d / "status.json").write_text(json.dumps(
            {"job_id": name, "state": state, "created_at": created}))

    jobs.recover_on_startup()

    assert json.loads((root / "r1" / "status.json").read_text())["state"] == "failed"
    assert "interrupted" in json.loads((root / "r1" / "status.json").read_text())["message"]
    assert [jobs._q.get_nowait() for _ in range(2)] == ["q2", "q1"]   # by created_at


def test_job_dir_rejects_traversal_and_dot_segments(api):
    for bad in ("..", ".", "../outside", "a..b", "foo/bar", "foo\\bar"):
        with pytest.raises(HTTPException) as exc:
            _job_dir(bad)
        assert exc.value.status_code == 404
    assert jobs.cancel("..") is False
    assert api.post("/api/jobs/%2e%2e/cancel").status_code == 404


def test_cancel_skips_docker_for_native_and_handles_missing_docker(tmp_path, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(settings, "jobs_dir", str(tmp_path / "jobs"))
    native_dir = jobs.jobs_root() / "native-job"
    native_dir.mkdir(parents=True)
    jobs.init_status(native_dir, "native-job", "fast", engine="logoscarto")
    with patch("subprocess.run") as mock_sub:
        assert jobs.cancel("native-job") is True
        mock_sub.assert_not_called()

    odm_dir = jobs.jobs_root() / "odm-no-docker"
    odm_dir.mkdir(parents=True)
    jobs.init_status(odm_dir, "odm-no-docker", "fast", engine="odm")
    with patch("subprocess.run", side_effect=FileNotFoundError("docker")):
        assert jobs.cancel("odm-no-docker") is True
    st = json.loads((odm_dir / "status.json").read_text(encoding="utf-8"))
    assert st["state"] == "failed" and st["message"] == "cancelled"


def test_api_key_auth_when_configured(api, monkeypatch):
    monkeypatch.setattr(settings, "api_key", "s3cr3t-token")

    h = api.get("/api/health")
    assert h.status_code == 200
    assert h.json()["auth_required"] is True
    assert h.json()["running_job"] is None

    assert api.get("/api/jobs").status_code == 401
    assert api.get("/api/jobs", headers={"X-API-Key": "wrong"}).status_code == 401
    assert api.get("/api/jobs", headers={"X-API-Key": "s3cr3t-token"}).status_code == 200
    assert api.get(
        "/api/jobs", headers={"Authorization": "Bearer s3cr3t-token"}
    ).status_code == 200


def test_rate_limit_returns_429(api, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_per_min", 2)
    reset_rate_limits()
    assert api.get("/api/jobs").status_code == 200
    assert api.get("/api/jobs").status_code == 200
    r = api.get("/api/jobs")
    assert r.status_code == 429
    assert r.headers.get("retry-after") == "60"


def test_health_exposes_max_upload_mb_and_early_413(api, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    assert api.get("/api/health").json()["max_upload_mb"] == 1
    with api.stream(
        "POST",
        "/api/jobs",
        content=iter([b""]),
        headers={"Content-Length": str(50 << 20), "Content-Type": "multipart/form-data; boundary=x"},
    ) as r:
        assert r.status_code == 413


def test_spa_fallback_routes_and_guards(tmp_path):
    from api.main import _serve_spa

    dist = tmp_path / "dist"
    dist.mkdir()
    index = dist / "index.html"
    index.write_text("<html>SPA</html>", encoding="utf-8")
    favicon = dist / "favicon.svg"
    favicon.write_text("<svg/>", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")

    from pathlib import Path

    # Known asset returns itself
    assert Path(_serve_spa(dist, "favicon.svg").path).resolve() == favicon.resolve()
    # Client-side routes fall back to index.html
    assert Path(_serve_spa(dist, "").path).resolve() == index.resolve()
    assert Path(_serve_spa(dist, "new").path).resolve() == index.resolve()
    assert Path(_serve_spa(dist, "jobs/abc-123").path).resolve() == index.resolve()
    # Unknown API paths stay 404
    with pytest.raises(HTTPException) as exc:
        _serve_spa(dist, "api/missing")
    assert exc.value.status_code == 404
    # Traversal blocked
    with pytest.raises(HTTPException) as exc:
        _serve_spa(dist, "../secret.txt")
    assert exc.value.status_code == 403


def test_delete_job_and_disk_space_check(api, monkeypatch):
    # Delete removes completed/queued job workspace
    jid = _post_job(api).json()["job_id"]
    job_dir = jobs.jobs_root() / jid
    assert job_dir.is_dir()
    r = api.delete(f"/api/jobs/{jid}")
    assert r.status_code == 200 and r.json() == {"deleted": True, "job_id": jid}
    assert not job_dir.exists()
    assert api.delete(f"/api/jobs/{jid}").status_code == 404

    # Actively running job refuses delete with 409
    jid2 = _post_job(api).json()["job_id"]
    jobs._running = {"job_id": jid2, "proc": object()}
    try:
        assert api.delete(f"/api/jobs/{jid2}").status_code == 409
    finally:
        jobs._running = {"job_id": None, "proc": None}

    # Insufficient disk space returns 507 before saving upload
    monkeypatch.setattr(jobs, "check_disk_space", lambda required_bytes=0: (_ for _ in ()).throw(jobs.InsufficientDiskSpace("disk full")))
    assert _post_job(api).status_code == 507


def test_create_job_validates_numeric_inputs_and_handles_corrupt_json(api):
    assert _post_job(api, assumed_altitude_m="-5").status_code == 400
    assert _post_job(api, assumed_altitude_m="0").status_code == 400
    assert _post_job(api, telemetry_offset_s="nan").status_code == 400

    d = jobs.jobs_root() / "corrupt-job"
    d.mkdir(parents=True)
    (d / "status.json").write_text("{bad json", encoding="utf-8")
    assert api.get("/api/jobs/corrupt-job").status_code == 500


def test_create_job_supports_hfov_and_odm_overrides(api):
    assert _post_job(api, hfov_deg="200").status_code == 400
    assert _post_job(api, engine="odm", odm_feature_quality="bogus").status_code == 400

    r = _post_job(
        api,
        engine="odm",
        hfov_deg="82.5",
        odm_feature_quality="high",
        odm_pc_quality="medium",
        odm_mesh_size="450000",
        odm_mesh_octree_depth="10",
    )
    assert r.status_code == 201
    jid = r.json()["job_id"]
    cfg = json.loads((jobs.jobs_root() / jid / "config.json").read_text(encoding="utf-8"))
    assert cfg["hfov_deg"] == 82.5
    assert cfg["odm"]["feature_quality"] == "high"
    assert cfg["odm"]["pc_quality"] == "medium"
    assert cfg["odm"]["mesh_size"] == 450000
    assert cfg["odm"]["mesh_octree_depth"] == 10
