import pytest

from logoscarto.cli import _deep_merge, parse_set_overrides
from logoscarto.config import JobConfig


def test_parse_set_overrides_types_and_nesting():
    out = parse_set_overrides([
        "sfm.seq_overlap=20",
        "sfm.mapper=incremental",
        "sfm.quadratic_overlap=false",
        "masking.classes=[0, 2, 7]",
        "preset=accurate",
    ])
    assert out == {
        "sfm": {"seq_overlap": 20, "mapper": "incremental", "quadratic_overlap": False},
        "masking": {"classes": [0, 2, 7]},
        "preset": "accurate",
    }


def test_parse_set_overrides_bad_item():
    with pytest.raises(ValueError):
        parse_set_overrides(["missing_equals"])


def test_overrides_apply_to_jobconfig():
    merged = _deep_merge(
        dict(preset="fast", video_path="v.mp4"),
        parse_set_overrides(["sfm.seq_overlap=20", "sfm.min_model_size=4"]),
    )
    cfg = JobConfig(**merged)
    assert cfg.sfm.seq_overlap == 20
    assert cfg.sfm.min_model_size == 4
    assert cfg.sfm.camera_model == "SIMPLE_RADIAL"      # untouched default
    assert cfg.preset == "fast"


def test_relative_settings_paths_anchor_to_backend_dir(tmp_path, monkeypatch):
    from logoscarto.cli import _job_dir
    from logoscarto.config import BACKEND_DIR, Settings

    monkeypatch.chdir(tmp_path)
    s = Settings(jobs_dir="jobs", models_dir="models")
    assert s.resolved_jobs_dir == BACKEND_DIR / "jobs"
    assert s.resolved_models_dir == BACKEND_DIR / "models"
    assert _job_dir("demo").parent == BACKEND_DIR / "jobs"

    abs_dir = tmp_path / "custom"
    s_abs = Settings(jobs_dir=str(abs_dir), models_dir=str(abs_dir))
    assert s_abs.resolved_jobs_dir == abs_dir
    assert s_abs.resolved_models_dir == abs_dir
