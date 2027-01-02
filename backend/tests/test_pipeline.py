import json

import pytest

from logoscarto import pipeline
from logoscarto.config import JobConfig


def _mk_stage(name, counter):
    def _run(ctx):
        counter[name] = counter.get(name, 0) + 1
        return {"runs": counter[name]}
    return _run


def _read_status(job_dir):
    return json.loads((job_dir / "status.json").read_text(encoding="utf-8"))


def test_second_run_skips_cached_stages(tmp_path, monkeypatch):
    counter = {}
    monkeypatch.setattr(pipeline, "STAGES", [
        ("a", _mk_stage("a", counter)),
        ("b", _mk_stage("b", counter)),
    ])
    job_dir = tmp_path / "job"
    cfg = JobConfig()

    pipeline.run_job(job_dir, cfg)
    assert counter == {"a": 1, "b": 1}

    pipeline.run_job(job_dir, cfg)  # everything cached
    assert counter == {"a": 1, "b": 1}

    state = _read_status(job_dir)
    assert state["state"] == "done"
    assert state["progress"] == 1.0


def test_force_from_reruns_that_stage_and_later_only(tmp_path, monkeypatch):
    counter = {}
    monkeypatch.setattr(pipeline, "STAGES", [
        ("a", _mk_stage("a", counter)),
        ("b", _mk_stage("b", counter)),
        ("c", _mk_stage("c", counter)),
    ])
    job_dir = tmp_path / "job"

    pipeline.run_job(job_dir, JobConfig())
    assert counter == {"a": 1, "b": 1, "c": 1}

    pipeline.run_job(job_dir, JobConfig(force_from="b"))
    assert counter == {"a": 1, "b": 2, "c": 2}


def test_failing_stage_sets_failed_status_and_message(tmp_path, monkeypatch):
    def boom(ctx):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(pipeline, "STAGES", [
        ("ok", _mk_stage("ok", {})),
        ("boom", boom),
    ])
    job_dir = tmp_path / "job"

    with pytest.raises(RuntimeError):
        pipeline.run_job(job_dir, JobConfig())

    state = _read_status(job_dir)
    assert state["state"] == "failed"
    assert state["message"] == "boom: RuntimeError: kaboom"


def test_status_json_always_valid(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "STAGES", [("a", _mk_stage("a", {}))])
    job_dir = tmp_path / "job"
    pipeline.run_job(job_dir, JobConfig())

    state = _read_status(job_dir)  # raises if not valid JSON
    for key in ("job_id", "state", "stage", "progress", "message", "warnings", "updated_at"):
        assert key in state
    metrics = json.loads((job_dir / "report" / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["stages"]["a"]["runs"] == 1
    assert "seconds" in metrics["stages"]["a"]
    assert "total_seconds" in metrics


def test_non_finite_metrics_serialized_as_null(tmp_path, monkeypatch):
    def nan_stage(ctx):
        return {
            "holdout_rmse_h": float("nan"),
            "inf_val": float("inf"),
            "folds": [1.23, float("nan"), float("-inf")],
        }

    monkeypatch.setattr(pipeline, "STAGES", [("g", nan_stage)])
    job_dir = tmp_path / "job"
    pipeline.run_job(job_dir, JobConfig())

    raw = (job_dir / "report" / "metrics.json").read_text(encoding="utf-8")
    assert "NaN" not in raw and "Infinity" not in raw
    parsed = json.loads(raw, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    g = parsed["stages"]["g"]
    assert g["holdout_rmse_h"] is None
    assert g["inf_val"] is None
    assert g["folds"] == [1.23, None, None]


def test_force_from_cleans_stale_outputs_and_preserves_opensfm_on_remesh(tmp_path, monkeypatch):
    from logoscarto.config import OdmCfg
    from logoscarto.pipeline import JobPaths

    paths = JobPaths.for_job(tmp_path / "job").ensure()
    (paths.outputs / "stale.tif").write_bytes(b"old")
    (paths.odm / "geo.txt").write_text("EPSG:4326\n", encoding="utf-8")
    (paths.odm_images / "old.jpg").write_bytes(b"old")
    opensfm_marker = paths.odm / "opensfm" / "reconstruction.json"
    opensfm_marker.parent.mkdir(parents=True, exist_ok=True)
    opensfm_marker.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(pipeline, "ODM_STAGES", [
        ("odm", lambda ctx: {}),
        ("normalize", lambda ctx: {}),
    ])
    # Remeshing preserves odm/opensfm while clearing stale geo.txt, images, and outputs
    pipeline.run_job(
        paths.root,
        JobConfig(engine="odm", force_from="odm", odm=OdmCfg(rerun_from="odm_meshing")),
    )
    assert opensfm_marker.exists()
    assert not (paths.odm / "geo.txt").exists()
    assert not (paths.odm_images / "old.jpg").exists()
    assert not (paths.outputs / "stale.tif").exists()

    # Full ODM rerun without rerun_from clears odm/opensfm too
    pipeline.run_job(paths.root, JobConfig(engine="odm", force_from="odm"))
    assert not opensfm_marker.exists()


def test_job_lock_rejects_concurrent_run(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "STAGES", [("a", _mk_stage("a", {}))])
    job_dir = tmp_path / "job"
    job_dir.mkdir(parents=True)
    with pipeline._job_lock(job_dir):
        with pytest.raises(RuntimeError, match="already running"):
            pipeline.run_job(job_dir, JobConfig())
    # Lock released cleanly afterward
    state = pipeline.run_job(job_dir, JobConfig())
    assert state["state"] == "done"
