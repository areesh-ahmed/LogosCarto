"""Comprehensive unit and integration tests for ODM engine and normalization."""

from __future__ import annotations

import csv
import json
import queue
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

from api import jobs
from api.main import app
from logoscarto import pipeline
from logoscarto.config import JobConfig, OdmCfg, settings
from logoscarto.engines.odm_engine import OdmEngine, validate_odm_cfg
from logoscarto.engines.odm_preflight import (
    check_docker_installed,
    check_docker_running,
    ensure_docker_ready,
    probe_docker,
)
from logoscarto.pipeline import JobPaths, StageContext, run_job
from logoscarto.util.ply import read_ply, write_ply


# --------------------------------------------------------------------------- #
# 1. Config & Defaults
# --------------------------------------------------------------------------- #
def test_engine_defaults_to_logoscarto():
    cfg = JobConfig()
    assert cfg.engine == "logoscarto"
    assert cfg.odm_image is None
    assert settings.odm_image == "opendronemap/odm:3.6.2"


def test_odm_config_serialization(tmp_path):
    cfg = JobConfig(engine="odm", odm_image="opendronemap/odm:3.6.2-gpu")
    cfg.to_json(tmp_path)
    loaded = JobConfig.from_json(tmp_path)
    assert loaded.engine == "odm"
    assert loaded.odm_image == "opendronemap/odm:3.6.2-gpu"


# --------------------------------------------------------------------------- #
# 2. Pipeline Dispatching & Backward-Compatibility
# --------------------------------------------------------------------------- #
def test_pipeline_get_stages_preserves_logoscarto():
    logoscarto_stages = pipeline.get_stages(JobConfig(engine="logoscarto"))
    stage_names = [n for n, _ in logoscarto_stages]
    assert stage_names == [
        "ingest", "keyframes", "masking", "sfm", "georef", "dense", "mesh", "export", "validate"
    ]
    # STAGES module attribute remains identical
    assert [n for n, _ in pipeline.STAGES] == stage_names


def test_pipeline_get_stages_odm():
    odm_stages = pipeline.get_stages(JobConfig(engine="odm"))
    stage_names = [n for n, _ in odm_stages]
    assert stage_names == ["ingest", "keyframes", "odm", "normalize", "validate"]


# --------------------------------------------------------------------------- #
# 3. Preflight Checks
# --------------------------------------------------------------------------- #
def test_preflight_checks(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/bin/docker" if cmd == "docker" else None)
    assert check_docker_installed() is True

    # Test daemon down
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=1, stdout="")
        assert check_docker_running() is False
        with pytest.raises(RuntimeError, match="Docker daemon is not running"):
            ensure_docker_ready("opendronemap/odm:3.6.2")

    # Test docker missing
    monkeypatch.setattr("shutil.which", lambda cmd: None)
    with pytest.raises(RuntimeError, match="Docker CLI is not installed"):
        ensure_docker_ready("opendronemap/odm:3.6.2")


def test_probe_docker(monkeypatch):
    from logoscarto.engines.odm_preflight import reset_probe_cache

    reset_probe_cache()
    monkeypatch.setattr("shutil.which", lambda cmd: "/usr/bin/docker")
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="24.0.5")
        h = probe_docker("opendronemap/odm:3.6.2")
        assert h["installed"] is True
        assert h["running"] is True
        assert h["image"] == "opendronemap/odm:3.6.2"
        first_calls = mock_run.call_count
        assert first_calls == 3  # info (version), image inspect, info (runtimes)
        # Second call within TTL hits cache
        probe_docker("opendronemap/odm:3.6.2")
        assert mock_run.call_count == first_calls
    reset_probe_cache()


# --------------------------------------------------------------------------- #
# 4. ODM Workspace Preparation & Georeferencing
# --------------------------------------------------------------------------- #
def test_odm_prepare_workspace(tmp_path):
    paths = JobPaths.for_job(tmp_path).ensure()
    from PIL import Image

    # Create two mock keyframes
    im = Image.new("RGB", (100, 100), color=(128, 128, 128))
    im.save(paths.frames / "f_000000.jpg")
    im.save(paths.frames / "f_000001.jpg")

    # Write frames.csv
    with open(paths.frames_csv, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["name", "t", "lat", "lon", "alt", "sharpness"])
        writer.writeheader()
        writer.writerow({"name": "f_000000.jpg", "t": "0.0", "lat": "18.5204", "lon": "73.8567", "alt": "560.0", "sharpness": "100"})
        writer.writerow({"name": "f_000001.jpg", "t": "1.0", "lat": "18.5205", "lon": "73.8568", "alt": "561.0", "sharpness": "110"})

    ctx = StageContext(
        job_id="test-job",
        paths=paths,
        cfg=JobConfig(engine="odm"),
        preset=JobConfig().resolved_preset,
        log=MagicMock(),
        warnings=[],
        persist_status=lambda: None,
    )

    engine = OdmEngine()
    odm_dir, count = engine.prepare_workspace(ctx)

    assert count == 2
    assert (odm_dir / "images" / "f_000000.jpg").exists()
    assert (odm_dir / "images" / "f_000001.jpg").exists()

    geo_txt = odm_dir / "geo.txt"
    assert geo_txt.exists()
    lines = geo_txt.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "EPSG:4326"
    assert "f_000000.jpg 73.85670000 18.52040000 560.000" in lines[1]
    assert "f_000001.jpg 73.85680000 18.52050000 561.000" in lines[2]


# --------------------------------------------------------------------------- #
# 5. Docker Command Construction
# --------------------------------------------------------------------------- #
def test_odm_docker_command_construction(tmp_path):
    paths = JobPaths.for_job(tmp_path).ensure()
    (paths.root / "odm").mkdir(parents=True, exist_ok=True)
    (paths.root / "odm" / "geo.txt").write_text("EPSG:4326\n", encoding="utf-8")

    engine = OdmEngine(docker_image="opendronemap/odm:3.6.2", use_gpu=False)
    cmd = engine.build_docker_cmd(paths.root / "odm", "logoscarto_odm_123")

    mount_str = (paths.root / "odm").resolve().as_posix()
    assert cmd[0:5] == ["docker", "run", "--rm", "--name", "logoscarto_odm_123"]
    assert "-v" in cmd
    assert f"{mount_str}:/datasets/code" in cmd
    assert "opendronemap/odm:3.6.2" in cmd
    assert "--project-path" in cmd
    assert "code" in cmd
    assert "--dsm" in cmd
    assert "--pc-las" in cmd
    assert "--auto-boundary" in cmd
    assert "--build-overviews" in cmd
    assert "--geo" in cmd
    assert "/datasets/code/geo.txt" in cmd
    assert "--gpus" not in cmd

    # Test GPU mode
    gpu_engine = OdmEngine(docker_image="opendronemap/odm:3.6.2-gpu", use_gpu=True)
    gpu_cmd = gpu_engine.build_docker_cmd(paths.root / "odm", "logoscarto_odm_123")
    assert "--gpus" in gpu_cmd
    assert "all" in gpu_cmd

    # Test quality flags construction
    from logoscarto.config import OdmCfg
    q_cfg = OdmCfg(
        feature_quality="high",
        pc_quality="high",
        mesh_size=600_000,
        mesh_octree_depth=11,
    )
    q_cmd = engine.build_docker_cmd(paths.root / "odm", "logoscarto_odm_123", odm_cfg=q_cfg)
    assert "--feature-quality" in q_cmd
    assert q_cmd[q_cmd.index("--feature-quality") + 1] == "high"
    assert "--pc-quality" in q_cmd
    assert q_cmd[q_cmd.index("--pc-quality") + 1] == "high"
    assert "--mesh-size" in q_cmd
    assert q_cmd[q_cmd.index("--mesh-size") + 1] == "600000"
    assert "--mesh-octree-depth" in q_cmd
    assert q_cmd[q_cmd.index("--mesh-octree-depth") + 1] == "11"


def test_odm_preset_resolution():
    from logoscarto.config import JobConfig

    cfg_fast = JobConfig(preset="fast", engine="odm")
    assert cfg_fast.resolved_odm.feature_quality == "medium"
    assert cfg_fast.resolved_odm.pc_quality == "low"
    assert cfg_fast.resolved_odm.mesh_size == 200_000
    assert cfg_fast.resolved_odm.mesh_octree_depth == 9
    assert cfg_fast.resolved_preset.frame_long_side == 1280

    cfg_bal = JobConfig(preset="balanced", engine="odm")
    assert cfg_bal.resolved_odm.feature_quality == "high"
    assert cfg_bal.resolved_odm.pc_quality == "high"
    assert cfg_bal.resolved_odm.mesh_size == 600_000
    assert cfg_bal.resolved_odm.mesh_octree_depth == 11
    assert cfg_bal.resolved_preset.frame_long_side == 1600

    cfg_acc = JobConfig(preset="accurate", engine="odm")
    assert cfg_acc.resolved_odm.feature_quality == "ultra"
    assert cfg_acc.resolved_odm.pc_quality == "high"
    assert cfg_acc.resolved_odm.mesh_size == 800_000
    assert cfg_acc.resolved_odm.mesh_octree_depth == 12
    assert cfg_acc.resolved_preset.frame_long_side == 3840

    # Test explicit override takes precedence over preset
    from logoscarto.config import OdmCfg
    cfg_override = JobConfig(preset="accurate", engine="odm", odm=OdmCfg(mesh_size=900_000))
    assert cfg_override.resolved_odm.mesh_size == 900_000
    assert cfg_override.resolved_odm.feature_quality == "ultra"


# --------------------------------------------------------------------------- #
# 6. ODM Execution & Failure Handling
# --------------------------------------------------------------------------- #
def test_odm_execution_success(tmp_path):
    paths = JobPaths.for_job(tmp_path).ensure()
    from PIL import Image

    im = Image.new("RGB", (50, 50), color=(100, 100, 100))
    im.save(paths.frames / "f_000000.jpg")
    with open(paths.frames_csv, "w", newline="", encoding="utf-8") as fh:
        fh.write("name,t,lat,lon,alt,sharpness\nf_000000.jpg,0.0,18.5,73.8,500.0,100\n")

    ctx = StageContext(
        job_id="test-job",
        paths=paths,
        cfg=JobConfig(engine="odm"),
        preset=JobConfig().resolved_preset,
        log=MagicMock(),
        warnings=[],
        persist_status=lambda: None,
    )

    engine = OdmEngine()
    fake_output = [
        "[INFO]    Running ODM OpenSfM Stage\n",
        "[INFO]    Running ODM Meshing Stage\n",
        "[INFO]    Running ODM DEM Stage\n",
    ]

    class FakeProc:
        def __init__(self, *args, **kwargs):
            self.stdout = iter(fake_output)
            self.returncode = 0

        def wait(self):
            return 0

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return False

    with patch("logoscarto.engines.odm_engine.ensure_docker_ready"):
        with patch("logoscarto.engines.odm_engine.subprocess.Popen", FakeProc):
            with patch("subprocess.run"):
                res = engine.run(ctx)
                assert res["engine"] == "odm"
                assert len(res["detected_stages"]) == 3


def test_odm_execution_failure_raises(tmp_path):
    paths = JobPaths.for_job(tmp_path).ensure()
    from PIL import Image

    im = Image.new("RGB", (50, 50), color=(100, 100, 100))
    im.save(paths.frames / "f_000000.jpg")
    with open(paths.frames_csv, "w", newline="", encoding="utf-8") as fh:
        fh.write("name,t,lat,lon,alt,sharpness\nf_000000.jpg,0.0,18.5,73.8,500.0,100\n")

    ctx = StageContext(
        job_id="test-job",
        paths=paths,
        cfg=JobConfig(engine="odm"),
        preset=JobConfig().resolved_preset,
        log=MagicMock(),
        warnings=[],
        persist_status=lambda: None,
    )

    class FailingProc:
        def __init__(self, *args, **kwargs):
            self.stdout = iter(["Error occurred in OpenSfM\n"])
            self.returncode = 1

        def wait(self):
            return 1

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return False

    with patch("logoscarto.engines.odm_engine.ensure_docker_ready"):
        with patch("logoscarto.engines.odm_engine.subprocess.Popen", FailingProc):
            with patch("subprocess.run"):
                with pytest.raises(RuntimeError, match="exited with error code 1"):
                    OdmEngine().run(ctx)


# --------------------------------------------------------------------------- #
# 7. Output Normalization Layer
# --------------------------------------------------------------------------- #
def test_output_normalization(tmp_path):
    from logoscarto.engines.normalize import normalize_stage_run
    import trimesh

    paths = JobPaths.for_job(tmp_path).ensure()
    odm_dir = paths.root / "odm"
    (odm_dir / "odm_georeferencing").mkdir(parents=True, exist_ok=True)
    (odm_dir / "odm_texturing").mkdir(parents=True, exist_ok=True)
    (odm_dir / "odm_dem").mkdir(parents=True, exist_ok=True)
    (odm_dir / "odm_orthophoto").mkdir(parents=True, exist_ok=True)

    # Write mock frames.csv
    with open(paths.frames_csv, "w", newline="", encoding="utf-8") as fh:
        fh.write("name,t,lat,lon,alt,sharpness\nf_000000.jpg,0.0,18.5204,73.8567,560.0,100\n")

    # Create mock ODM OBJ
    mock_mesh = trimesh.creation.box(extents=(10, 10, 5))
    mock_mesh.export(str(odm_dir / "odm_texturing" / "odm_textured_model.obj"))

    # Create mock ODM GeoTIFFs
    (odm_dir / "odm_dem" / "dsm.tif").write_bytes(b"FAKE_TIFF_DSM")
    (odm_dir / "odm_orthophoto" / "odm_orthophoto.tif").write_bytes(b"FAKE_TIFF_ORTHO")

    # Create mock LAS in UTM using laspy
    import laspy
    hdr = laspy.LasHeader(point_format=3, version="1.4")
    las = laspy.LasData(hdr)
    las.x = np.array([379000.0, 379010.0])
    las.y = np.array([2048000.0, 2048010.0])
    las.z = np.array([560.0, 565.0])
    las.red = np.array([65000, 32000], dtype=np.uint16)
    las.green = np.array([65000, 32000], dtype=np.uint16)
    las.blue = np.array([65000, 32000], dtype=np.uint16)
    las.write(str(odm_dir / "odm_georeferencing" / "odm_georeferenced_model.las"))

    ctx = StageContext(
        job_id="test-job",
        paths=paths,
        cfg=JobConfig(engine="odm"),
        preset=JobConfig().resolved_preset,
        log=MagicMock(),
        warnings=[],
        persist_status=lambda: None,
    )

    metrics = normalize_stage_run(ctx)
    assert metrics["engine"] == "odm"
    assert metrics["points"] == 2
    assert metrics["has_dsm"] is True
    assert metrics["has_ortho"] is True

    # Check deliverables
    assert (paths.outputs / "pointcloud.ply").exists()
    assert (paths.outputs / "pointcloud.las").exists()
    assert (paths.outputs / "mesh.obj").exists()
    assert (paths.outputs / "model.glb").exists()
    assert (paths.outputs / "dsm.tif").exists()
    assert (paths.outputs / "color.tif").exists()
    assert (paths.outputs / "trajectory.geojson").exists()
    assert (paths.outputs_web / "meta.json").exists()
    assert (paths.outputs_web / "pointcloud.ply").exists()
    assert (paths.outputs_web / "model.glb").exists()

    # Verify origin.json was written
    assert paths.georef_origin.exists()
    orig = json.loads(paths.georef_origin.read_text(encoding="utf-8"))
    assert orig["lat"] == 18.5204


def test_normalization_missing_outputs_graceful(tmp_path):
    from logoscarto.engines.normalize import normalize_stage_run

    paths = JobPaths.for_job(tmp_path).ensure()
    (paths.root / "odm").mkdir(parents=True, exist_ok=True)

    ctx = StageContext(
        job_id="test-job",
        paths=paths,
        cfg=JobConfig(engine="odm"),
        preset=JobConfig().resolved_preset,
        log=MagicMock(),
        warnings=[],
        persist_status=lambda: None,
    )

    # Should not raise exception even when ODM produced no files
    metrics = normalize_stage_run(ctx)
    assert metrics["points"] is None
    assert metrics["triangles"] is None
    assert metrics["has_dsm"] is False
    assert metrics["has_ortho"] is False
    assert not (paths.outputs / "model.glb").exists()  # Never fabricates missing files


# --------------------------------------------------------------------------- #
# 8. Cancellation
# --------------------------------------------------------------------------- #
def test_cancellation_cleans_docker_container(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "jobs_dir", str(tmp_path / "jobs"))
    job_dir = jobs.jobs_root() / "test-cancel"
    job_dir.mkdir(parents=True, exist_ok=True)
    jobs.init_status(job_dir, "test-cancel", "fast", engine="odm")

    with patch("subprocess.run") as mock_sub:
        cancelled = jobs.cancel("test-cancel")
        assert cancelled is True
        st = json.loads((job_dir / "status.json").read_text(encoding="utf-8"))
        assert st["state"] == "failed"
        assert st["message"] == "cancelled"

        # Verify docker stop/rm was called for the named container
        calls = [c[0][0] for c in mock_sub.call_args_list if c[0] and isinstance(c[0][0], list)]
        assert any("docker" in call and "logoscarto_odm_test-cancel" in call for call in calls)


# --------------------------------------------------------------------------- #
# 9. API Engine Endpoints
# --------------------------------------------------------------------------- #
@pytest.fixture
def api(tmp_path, monkeypatch):
    from api.main import reset_rate_limits

    monkeypatch.setattr(settings, "jobs_dir", str(tmp_path / "jobs"))
    monkeypatch.setattr(settings, "api_key", "")
    monkeypatch.setattr(jobs, "start_worker", lambda: None)
    reset_rate_limits()
    jobs._q = queue.Queue()
    jobs._cancelled = set()
    jobs._running = {"job_id": None, "proc": None}
    with TestClient(app) as client:
        yield client


def test_api_post_job_with_engine(api):
    files = {"video": ("test.mp4", b"data", "application/octet-stream")}
    res = api.post("/api/jobs", files=files, data={"preset": "fast", "engine": "odm"})
    assert res.status_code == 201
    jid = res.json()["job_id"]

    detail = api.get(f"/api/jobs/{jid}").json()
    assert detail["engine"] == "odm"

    # Listing exposes engine
    listing = api.get("/api/jobs").json()
    assert any(j["job_id"] == jid and j["engine"] == "odm" for j in listing)


def test_api_post_job_invalid_engine_400(api):
    files = {"video": ("test.mp4", b"data", "application/octet-stream")}
    res = api.post("/api/jobs", files=files, data={"preset": "fast", "engine": "unsupported"})
    assert res.status_code == 400
    assert "unknown engine" in res.json()["detail"]


def test_api_health_includes_docker(api):
    h = api.get("/api/health").json()
    assert "docker" in h
    assert "installed" in h["docker"]
    assert "running" in h["docker"]


# --------------------------------------------------------------------------- #
# 10. Focused Tests: Scene Mesh, No-GPS Coordinates, ODM Keyframe Adaptation
# --------------------------------------------------------------------------- #
def test_normalize_mesh_scene_to_trimesh(tmp_path):
    import trimesh
    from logoscarto.engines.normalize import normalize_mesh

    paths = JobPaths.for_job(tmp_path).ensure()
    odm_dir = paths.root / "odm"
    texturing = odm_dir / "odm_texturing"
    texturing.mkdir(parents=True, exist_ok=True)

    # Create multi-geometry scene
    b1 = trimesh.creation.box(extents=(2, 2, 2))
    b2 = trimesh.creation.box(extents=(1, 1, 1))
    b2.apply_translation([5, 0, 0])
    scene = trimesh.Scene({"geom1": b1, "geom2": b2})

    # Export as OBJ
    obj_path = texturing / "odm_textured_model_geo.obj"
    scene.export(str(obj_path), file_type="obj")

    tris, verts, bounds = normalize_mesh(odm_dir, paths, MagicMock())
    assert tris == len(b1.faces) + len(b2.faces)
    assert verts == len(b1.vertices) + len(b2.vertices)
    assert tris > 0
    assert verts > 0

    # Verify primary viewer contract: web/mesh.ply
    web_mesh = paths.outputs_web / "mesh.ply"
    assert web_mesh.exists()
    loaded_ply = trimesh.load(str(web_mesh), file_type="ply")
    assert len(loaded_ply.faces) == tris
    assert np.all(np.isfinite(loaded_ply.vertices))


def test_normalize_no_telemetry_honest_cartesian(tmp_path):
    import laspy
    from logoscarto.engines.normalize import normalize_stage_run
    import trimesh

    paths = JobPaths.for_job(tmp_path).ensure()
    odm_dir = paths.root / "odm"
    (odm_dir / "odm_georeferencing").mkdir(parents=True, exist_ok=True)
    (odm_dir / "odm_texturing").mkdir(parents=True, exist_ok=True)

    # Mock frames.csv WITHOUT GPS fixes
    with open(paths.frames_csv, "w", newline="", encoding="utf-8") as fh:
        fh.write("name,t,lat,lon,alt,sharpness\nf_000000.jpg,0.0,,,\nf_000001.jpg,1.0,,,\n")

    # Mock OBJ mesh
    box = trimesh.creation.box(extents=(4, 4, 2))
    box.export(str(odm_dir / "odm_texturing" / "odm_textured_model.obj"))

    # Mock LAS with local coordinates near 0
    hdr = laspy.LasHeader(point_format=3, version="1.4")
    las = laspy.LasData(hdr)
    las.x = np.array([-5.0, 5.0])
    las.y = np.array([-3.0, 3.0])
    las.z = np.array([-1.0, 1.0])
    las.write(str(odm_dir / "odm_georeferencing" / "odm_georeferenced_model.las"))

    ctx = StageContext(
        job_id="test-no-gps",
        paths=paths,
        cfg=JobConfig(engine="odm"),
        preset=JobConfig().resolved_preset,
        log=MagicMock(),
        warnings=[],
        persist_status=lambda: None,
    )

    metrics = normalize_stage_run(ctx)
    assert metrics["georeferenced"] is False
    assert metrics["origin"] is None
    assert metrics["points"] == 2
    assert metrics["triangles"] == len(box.faces)

    # Origin.json MUST NOT be fabricated
    assert not paths.georef_origin.exists()

    # web/meta.json contract
    meta_json = json.loads((paths.outputs_web / "meta.json").read_text("utf-8"))
    assert meta_json["georeferenced"] is False
    assert meta_json["origin"] is None
    assert meta_json["units"] == "unscaled"
    assert meta_json["scale_source"] == "unscaled"
    assert meta_json["points"] == 2
    assert meta_json["triangles"] == len(box.faces)

    # Point cloud MUST remain in local Cartesian coordinates [-5 to +5], NOT millions of meters
    ply_cloud = read_ply(paths.outputs / "pointcloud.ply")
    assert np.allclose(ply_cloud["x"], [-5.0, 5.0])
    assert np.allclose(ply_cloud["y"], [-3.0, 3.0])


def test_odm_keyframes_flow_adaptation():
    cfg = JobConfig(engine="odm")
    assert cfg.keyframes.flow_frac == 0.10
    assert cfg.keyframes.odm_flow_frac == 0.05
    assert cfg.keyframes.odm_min_keyframes == 20


# --------------------------------------------------------------------------- #
# 11. Quality Profiles, Parameter Validation & Command Generation
# --------------------------------------------------------------------------- #
def test_odm_balanced_profile_resolution():
    """Verify balanced profile resolves to high/high/600000/11/1.0."""
    cfg = JobConfig(engine="odm", preset="balanced")
    ro = cfg.resolved_odm
    assert ro.feature_quality == "high"
    assert ro.pc_quality == "high"
    assert ro.mesh_size == 600_000
    assert ro.mesh_octree_depth == 11
    assert ro.max_time_gap_s == 1.0


def test_odm_accurate_profile_resolution():
    """Verify accurate profile resolves to ultra/high/800000/12/1.0."""
    cfg = JobConfig(engine="odm", preset="accurate")
    ro = cfg.resolved_odm
    assert ro.feature_quality == "ultra"
    assert ro.pc_quality == "high"
    assert ro.mesh_size == 800_000
    assert ro.mesh_octree_depth == 12
    assert ro.max_time_gap_s == 1.0


def test_odm_invalid_mesh_size_rejected():
    """Verify non-positive or invalid mesh_size is rejected."""
    with pytest.raises(ValueError, match="mesh_size"):
        OdmCfg(mesh_size=-100)
    with pytest.raises(ValueError, match="mesh_size"):
        OdmCfg(mesh_size=0)

    # Validate directly in validate_odm_cfg and build_docker_cmd
    engine = OdmEngine()
    mock_bad = MagicMock(mesh_size=-1, feature_quality=None, pc_quality=None, mesh_octree_depth=None, max_time_gap_s=None, rerun_from=None)
    with pytest.raises(ValueError, match="mesh_size"):
        engine.build_docker_cmd(Path("."), "test_container", odm_cfg=mock_bad)


def test_odm_invalid_octree_depth_rejected():
    """Verify octree depth outside 1-14 is rejected."""
    with pytest.raises(ValueError, match="mesh_octree_depth"):
        OdmCfg(mesh_octree_depth=0)
    with pytest.raises(ValueError, match="mesh_octree_depth"):
        OdmCfg(mesh_octree_depth=15)
    with pytest.raises(ValueError, match="mesh_octree_depth"):
        OdmCfg(mesh_octree_depth=-2)

    engine = OdmEngine()
    mock_bad = MagicMock(mesh_octree_depth=18, feature_quality=None, pc_quality=None, mesh_size=None, max_time_gap_s=None, rerun_from=None)
    with pytest.raises(ValueError, match="mesh_octree_depth"):
        engine.build_docker_cmd(Path("."), "test_container", odm_cfg=mock_bad)


def test_odm_invalid_quality_values_rejected():
    """Verify invalid quality values (not in ultra/high/medium/low/lowest) are rejected."""
    with pytest.raises(ValueError, match="feature_quality"):
        OdmCfg(feature_quality="extreme")
    with pytest.raises(ValueError, match="pc_quality"):
        OdmCfg(pc_quality="super_ultra")

    engine = OdmEngine()
    mock_bad = MagicMock(feature_quality="invalid", pc_quality=None, mesh_size=None, mesh_octree_depth=None, max_time_gap_s=None, rerun_from=None)
    with pytest.raises(ValueError, match="feature_quality"):
        engine.build_docker_cmd(Path("."), "test_container", odm_cfg=mock_bad)


def test_odm_max_time_gap_remains_1_for_odm():
    """Verify max_time_gap_s remains 1.0 for ODM across fast, balanced, and accurate."""
    for preset in ("fast", "balanced", "accurate"):
        cfg = JobConfig(engine="odm", preset=preset)
        assert cfg.resolved_keyframes.max_time_gap_s == 1.0
        assert cfg.resolved_odm.max_time_gap_s == 1.0


def test_native_logoscarto_behavior_unchanged_gap_zero():
    """Verify native LogosCarto engine defaults to max_time_gap_s=0.0."""
    for preset in ("fast", "balanced", "accurate"):
        cfg = JobConfig(engine="logoscarto", preset=preset)
        assert cfg.resolved_keyframes.max_time_gap_s == 0.0


def test_odm_command_contains_expected_quality_flags(tmp_path):
    """Verify accurate ODM Docker command contains expected quality arguments."""
    cfg = JobConfig(engine="odm", preset="accurate")
    engine = OdmEngine()
    cmd = engine.build_docker_cmd(tmp_path, "logoscarto_odm_test", odm_cfg=cfg.resolved_odm)

    assert "--feature-quality" in cmd
    assert cmd[cmd.index("--feature-quality") + 1] == "ultra"
    assert "--pc-quality" in cmd
    assert cmd[cmd.index("--pc-quality") + 1] == "high"
    assert "--mesh-size" in cmd
    assert cmd[cmd.index("--mesh-size") + 1] == "800000"
    assert "--mesh-octree-depth" in cmd
    assert cmd[cmd.index("--mesh-octree-depth") + 1] == "12"

    # Base arguments must remain intact
    assert "--dsm" in cmd
    assert "--pc-las" in cmd
    assert "--auto-boundary" in cmd
    assert "--build-overviews" in cmd

    # Forbidden arguments must NOT be present
    forbidden = ["--ignore-gsd", "--texturing-keep-unseen-faces"]
    assert not any(f in cmd for f in forbidden)


def test_odm_rerun_from_meshing_support(tmp_path):
    """Verify --rerun-from odm_meshing is cleanly passed when requested."""
    cfg = JobConfig(engine="odm", odm=OdmCfg(rerun_from="odm_meshing"))
    engine = OdmEngine()
    cmd = engine.build_docker_cmd(tmp_path, "logoscarto_odm_test", odm_cfg=cfg.resolved_odm)
    assert "--rerun-from" in cmd
    assert cmd[cmd.index("--rerun-from") + 1] == "odm_meshing"


def test_odm_invalid_rerun_from_rejected():
    """Verify arbitrary or flag-like rerun_from values are rejected."""
    with pytest.raises(ValueError, match="rerun_from"):
        OdmCfg(rerun_from="--exec=id")
    with pytest.raises(ValueError, match="rerun_from"):
        OdmCfg(rerun_from="not_a_stage")

    engine = OdmEngine()
    mock_bad = MagicMock(
        feature_quality=None, pc_quality=None, mesh_size=None,
        mesh_octree_depth=None, max_time_gap_s=None, rerun_from="--bad-flag",
    )
    with pytest.raises(ValueError, match="rerun_from"):
        engine.build_docker_cmd(Path("."), "test_container", odm_cfg=mock_bad)


def test_odm_normalize_multipass_downsample(tmp_path, monkeypatch):
    """Verify multi-pass voxel downsampling does not crash with IndexError."""
    laspy = pytest.importorskip("laspy")
    from logoscarto.engines import normalize

    monkeypatch.setattr(normalize, "WEB_MAX_POINTS", 10)
    odm_dir = tmp_path / "odm"
    odm_geo = odm_dir / "odm_georeferencing"
    odm_geo.mkdir(parents=True)
    paths = JobPaths.for_job(tmp_path / "job").ensure()

    rng = np.random.default_rng(7)
    n = 200
    hdr = laspy.LasHeader(point_format=3, version="1.4")
    hdr.scales = [0.001, 0.001, 0.001]
    las = laspy.LasData(hdr)
    las.x = rng.uniform(0, 1.0, n)
    las.y = rng.uniform(0, 1.0, n)
    las.z = rng.uniform(0, 1.0, n)
    las.red = rng.integers(0, 256, n, dtype=np.uint16)
    las.green = rng.integers(0, 256, n, dtype=np.uint16)
    las.blue = rng.integers(0, 256, n, dtype=np.uint16)
    las.write(str(odm_geo / "odm_georeferenced_model.las"))

    count, bbox, _ = normalize.normalize_pointcloud(odm_dir, paths, None, MagicMock())
    assert count == n
    assert bbox is not None
    web_cloud = read_ply(paths.outputs_web / "pointcloud.ply")
    assert len(web_cloud["x"]) <= 10


def test_odm_normalize_mesh_aligns_with_enu_pointcloud(tmp_path):
    """H2: odm_textured_model_geo.obj + offset transforms into the same ENU frame as pointcloud.ply."""
    laspy = pytest.importorskip("laspy")
    trimesh = pytest.importorskip("trimesh")
    from pyproj import Transformer
    from logoscarto.engines.normalize import normalize_stage_run
    from logoscarto.util import geo

    paths = JobPaths.for_job(tmp_path / "job").ensure()
    odm_dir = paths.root / "odm"
    odm_geo = odm_dir / "odm_georeferencing"
    odm_tex = odm_dir / "odm_texturing"
    odm_geo.mkdir(parents=True)
    odm_tex.mkdir(parents=True)

    lat0, lon0, alt0 = 18.5204, 73.8567, 560.0
    epsg = geo.utm_epsg(lat0, lon0)
    tr = Transformer.from_crs(4326, epsg, always_xy=True)
    cx, cy = tr.transform(lon0, lat0)
    ox, oy = round(cx), round(cy)

    with open(paths.frames_csv, "w", newline="", encoding="utf-8") as fh:
        fh.write(f"name,t,lat,lon,alt,sharpness\nf_000000.jpg,0.0,{lat0},{lon0},{alt0},100\n")

    (odm_geo / "odm_georeferencing_model_geo.txt").write_text(
        f"WGS84 UTM 43N\n{ox} {oy}\n", encoding="utf-8"
    )

    # Shifted OBJ mesh centered at (0, 0, alt0) relative to (ox, oy)
    box = trimesh.creation.box(extents=(10, 10, 4))
    box.apply_translation([0.0, 0.0, alt0])
    box.export(str(odm_tex / "odm_textured_model_geo.obj"))

    # LAS point cloud in absolute UTM around (ox, oy, alt0)
    hdr = laspy.LasHeader(point_format=3, version="1.4")
    hdr.scales = [0.001, 0.001, 0.001]
    las = laspy.LasData(hdr)
    las.x = np.array([ox - 5.0, ox + 5.0])
    las.y = np.array([oy - 5.0, oy + 5.0])
    las.z = np.array([alt0 - 2.0, alt0 + 2.0])
    las.write(str(odm_geo / "odm_georeferenced_model.las"))

    ctx = StageContext(
        job_id="test-enu-align",
        paths=paths,
        cfg=JobConfig(engine="odm"),
        preset=JobConfig().resolved_preset,
        log=MagicMock(),
        warnings=[],
        persist_status=lambda: None,
    )
    normalize_stage_run(ctx)

    cloud = read_ply(paths.outputs / "pointcloud.ply")
    mesh_ply = trimesh.load(str(paths.outputs_web / "mesh.ply"), file_type="ply")
    cloud_center = np.array([cloud["x"].mean(), cloud["y"].mean(), cloud["z"].mean()])
    mesh_center = np.asarray(mesh_ply.vertices, float).mean(axis=0)
    assert np.linalg.norm(mesh_center - cloud_center) < 1e-2
    assert np.linalg.norm(mesh_center) < 5.0


def test_odm_normalize_uses_opensfm_registered_shots_and_writes_cameras(tmp_path):
    """M5: trajectory inliers and registered_pct reflect reconstruction.json."""
    from logoscarto.engines.normalize import normalize_stage_run

    paths = JobPaths.for_job(tmp_path / "job").ensure()
    odm_dir = paths.root / "odm"
    (odm_dir / "opensfm").mkdir(parents=True)
    (odm_dir / "odm_report").mkdir(parents=True)

    with open(paths.frames_csv, "w", newline="", encoding="utf-8") as fh:
        fh.write("name,t,lat,lon,alt,sharpness\n")
        fh.write("f_0.jpg,0.0,18.5204,73.8567,560.0,100\n")
        fh.write("f_1.jpg,1.0,18.5205,73.8568,560.0,100\n")

    (odm_dir / "opensfm" / "reconstruction.json").write_text(
        json.dumps([{"shots": {"f_0.jpg": {}}}]), encoding="utf-8"
    )
    (odm_dir / "odm_report" / "stats.json").write_text(
        json.dumps({"processing_statistics": {"area": 100.0}}), encoding="utf-8"
    )

    ctx = StageContext(
        job_id="test-shots",
        paths=paths,
        cfg=JobConfig(engine="odm"),
        preset=JobConfig().resolved_preset,
        log=MagicMock(),
        warnings=[],
        persist_status=lambda: None,
    )
    metrics = normalize_stage_run(ctx)
    assert metrics["registered_pct"] == 50.0
    assert metrics["odm_stats"]["processing_statistics"]["area"] == 100.0
    assert paths.georef_cameras.exists()
    assert paths.georef_residuals.exists()

    traj = json.loads((paths.outputs / "trajectory.geojson").read_text(encoding="utf-8"))
    pts = [f["properties"] for f in traj["features"] if f["geometry"]["type"] == "Point"]
    by_name = {p["name"]: p["inlier"] for p in pts}
    assert by_name == {"f_0.jpg": True, "f_1.jpg": False}


