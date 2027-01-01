import json

import numpy as np
import pandas as pd
import pytest

from logoscarto import pipeline
from logoscarto.config import JobConfig, KeyframeCfg
from logoscarto.stages.keyframes import filter_keyframes, select

CFG = KeyframeCfg()


def _moving(n):
    lat = 18.5 + np.arange(n) * 1e-4
    lon = 73.85 + np.arange(n) * 1e-4
    return lat, lon


# --------------------------------------------------------------------------- #
# select() - pure
# --------------------------------------------------------------------------- #
def test_select_hover_yields_single_keyframe():
    n = 200
    sharp = np.full(n, 100.0)
    disp = np.full(n, 0.01)                 # essentially stationary
    lat = np.full(n, 18.5)
    lon = np.full(n, 73.85)
    pos, reasons, thr = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=300)
    assert pos == [0]


def test_select_never_picks_blurred_frames():
    n = 240
    sharp = np.full(n, 100.0)
    sharp[95:105] = 8.0                     # narrow blur dip
    disp = np.full(n, 2.0)
    lat, lon = _moving(n)
    pos, reasons, thr = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=300)
    assert len(pos) > 3
    assert all(not (95 <= p <= 104) for p in pos)
    assert reasons["rejected_blur"] >= 10


def test_select_respects_cap_and_raises_threshold():
    n = 400
    sharp = np.full(n, 100.0)
    disp = np.full(n, 2.0)
    lat, lon = _moving(n)
    pos, reasons, thr = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=8)
    assert len(pos) <= 8
    assert thr > 20.0


def test_select_uniform_motion_spacing_near_threshold():
    n = 300
    sharp = np.full(n, 100.0)
    disp = np.full(n, 2.0)                  # thr / disp = 10
    lat, lon = _moving(n)
    pos, reasons, thr = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=300)
    gaps = np.diff(pos)
    assert abs(float(np.median(gaps)) - 10.0) <= 1.0


def test_select_forces_boundaries_across_lost_tracking_with_moving_gps():
    n = 120
    sharp = np.full(n, 100.0)
    disp = np.full(n, 2.0)
    disp[40:75] = np.nan                    # long lost-tracking stretch
    lat = 18.5 + np.arange(n) * 2.0e-5      # ~2.2 m per analysed step -> not hover
    lon = np.full(n, 73.85)
    pos, reasons, thr = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=500)
    assert reasons["forced_lost"] > 0
    assert any(40 <= p <= 74 for p in pos), "no keyframe across the lost stretch"

    # with the same lost stretch but a *stationary* GPS track it must not force
    lat_hover = np.full(n, 18.5)
    lon_hover = np.full(n, 73.85)
    p2, r2, _ = select(sharp, disp, lat_hover, lon_hover, CFG, 20.0, max_keyframes=500)
    assert r2["forced_lost"] == 0


# --------------------------------------------------------------------------- #
# full stage on a synthetic clip
# --------------------------------------------------------------------------- #
def test_keyframes_integration(tmp_path, synth_clip, monkeypatch):
    monkeypatch.setattr(pipeline, "STAGES", pipeline.STAGES[:2])  # ingest + keyframes only
    video, srt = synth_clip(seconds=6.0, fps=20, w=640, h=360,
                            speed_px=5.0, blur_seg=(2.0, 2.5))
    job_dir = tmp_path / "job"
    cfg = JobConfig(video_path=str(video), telemetry_path=str(srt), preset="fast")
    state = pipeline.run_job(job_dir, cfg)
    assert state["state"] == "done", state

    m = json.loads((job_dir / "report" / "metrics.json").read_text("utf-8"))
    kf = m["stages"]["keyframes"]
    assert kf["keyframes"] > 5

    fdf = pd.read_csv(job_dir / "frames" / "frames.csv")
    jpgs = sorted((job_dir / "frames").glob("f_*.jpg"))
    assert len(fdf) == len(jpgs) == kf["keyframes"]
    assert fdf["lat"].notna().all() and fdf["lon"].notna().all()
    assert not ((fdf["t"] >= 2.0) & (fdf["t"] < 2.5)).any()
    assert (job_dir / "report" / "keyframes_contact.jpg").exists()
    assert (job_dir / "report" / "keyframes_timeline.csv").exists()


def test_select_min_keyframes_adapts_for_slow_motion():
    n = 160
    sharp = np.full(n, 100.0)
    disp = np.full(n, 0.5)                 # slow moving, at thr=73.4 would collapse to ~2 frames
    lat = 18.5 + np.arange(n) * 1e-4
    lon = 73.85 + np.arange(n) * 1e-4
    pos_default, _, _ = select(sharp, disp, lat, lon, CFG, 73.4, max_keyframes=150, min_keyframes=0)
    assert len(pos_default) < 5

    pos_adapted, _, thr = select(sharp, disp, lat, lon, CFG, 73.4, max_keyframes=150, min_keyframes=20)
    assert len(pos_adapted) >= 20
    assert thr < 73.4


def test_select_min_keyframes_respects_hover_suppression():
    n = 200
    sharp = np.full(n, 100.0)
    disp = np.full(n, 0.01)                # stationary hover
    lat = np.full(n, 18.5)
    lon = np.full(n, 73.85)
    # Even when min_keyframes=20, hover suppression must NOT force duplicate frames
    pos, reasons, _ = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=300, min_keyframes=20)
    assert pos == [0]


def test_select_min_keyframes_respects_blur_filtering():
    n = 100
    sharp = np.full(n, 100.0)
    # Mark frames 40:55 as severely blurred relative to 31-frame rolling median
    sharp[40:55] = 8.0
    disp = np.full(n, 1.0)
    lat, lon = _moving(n)
    # Even when min_keyframes=20 adapts threshold downward, blurry frames are NEVER picked
    pos, reasons, thr = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=300, min_keyframes=20)
    assert len(pos) >= 20
    assert all(not (40 <= p < 55) for p in pos)
    assert reasons["rejected_blur"] >= 15


# --------------------------------------------------------------------------- #
# max_time_gap_s (ODM interval gating)
# --------------------------------------------------------------------------- #
def test_odm_synthetic_sequence_fills_3s_gap():
    """1. ODM with a synthetic candidate sequence containing a 3-second gap: verify the gap is filled."""
    n = 100
    t = np.arange(n) * 0.1  # 0.0 to 9.9s at 10 fps
    sharp = np.full(n, 100.0)
    disp = np.full(n, 0.05)
    lat, lon = _moving(n)
    disp[20] = 25.0
    disp[50] = 25.0

    # Baseline with max_time_gap_s=0 has a 3-second gap between 2.0s and 5.0s
    pos_base, r_base, _ = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=100, timestamps=t, max_time_gap_s=0.0)
    assert 20 in pos_base and 50 in pos_base
    assert not any(20 < p < 50 for p in pos_base)

    # With ODM max_time_gap_s=1.0, the gap must be filled with valid candidates
    pos_filled, r_filled, _ = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=100, timestamps=t, max_time_gap_s=1.0)
    inserted = [p for p in pos_filled if 20 < p < 50]
    assert len(inserted) >= 2
    assert r_filled["forced_interval"] >= 2

    # Verify all consecutive timestamps in that gap are <= 1.0s apart
    times_in_gap = [t[p] for p in pos_filled if 20 <= p <= 50]
    gaps = np.diff(times_in_gap)
    assert np.all(gaps <= 1.0 + 1e-4)


def test_selected_timestamps_never_exceed_max_time_gap():
    """2. Verify final selected timestamps never exceed 1.0s apart when max_time_gap_s=1.0."""
    n = 150
    t = np.arange(n) * 0.1  # 15s sequence
    sharp = np.full(n, 100.0)
    disp = np.full(n, 0.1)
    lat, lon = _moving(n)
    # Irregular motion bursts creating large multi-second gaps
    disp[10] = 30.0
    disp[45] = 30.0
    disp[90] = 30.0
    disp[140] = 30.0

    pos, reasons, _ = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=200, timestamps=t, max_time_gap_s=1.0)
    sel_t = t[pos]
    diffs = np.diff(sel_t)
    assert np.all(diffs <= 1.0 + 1e-4)
    assert np.max(diffs) <= 1.0 + 1e-4


def test_max_time_gap_preserves_sharpness_quality_gate():
    """3. Verify inserted frames still satisfy the existing sharpness/quality gate."""
    n = 120
    t = np.arange(n) * 0.1
    sharp = np.full(n, 100.0)
    # Mark frames 20 to 32 as blurry
    sharp[20:32] = 5.0
    disp = np.full(n, 0.05)
    disp[10] = 25.0
    disp[45] = 25.0
    lat, lon = _moving(n)

    med = pd.Series(sharp).rolling(CFG.blur_window, center=True, min_periods=1).median().to_numpy()
    sharp_ok = sharp >= CFG.blur_ratio * med
    assert not np.any(sharp_ok[20:32]), "Test setup check: frames 20:32 must fail sharpness gate"

    pos, reasons, _ = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=100, timestamps=t, max_time_gap_s=1.0)
    # Blurry frames 20:32 must NEVER be inserted
    assert all(not (20 <= p < 32) for p in pos)
    # All inserted frames strictly satisfy the sharpness quality gate
    assert all(sharp_ok[p] for p in pos)


def test_max_time_gap_preserves_hover_suppression():
    """4. Verify hover-suppressed frames are never inserted."""
    n = 80
    t = np.arange(n) * 0.1
    sharp = np.full(n, 100.0)
    disp = np.full(n, 0.05)
    disp[10] = 25.0
    disp[50] = 25.0
    # Lat/lon moves, then stationary hover between frame 10 and 50, then moves again
    lat = np.zeros(n)
    lon = np.full(n, 73.85)
    lat[:11] = 18.5 + np.arange(11) * 1e-4
    lat[11:51] = lat[10]  # stationary hover!
    lat[51:] = lat[10] + np.arange(n - 51) * 1e-4

    pos, reasons, _ = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=100, timestamps=t, max_time_gap_s=1.0)
    # No frames between 10 and 50 should be inserted because the drone is hovering
    assert not any(10 < p < 50 for p in pos)


def test_max_time_gap_zero_preserves_existing_behavior():
    """5. Verify max_time_gap_s=0 preserves existing behavior."""
    n = 150
    t = np.arange(n) * 0.1
    sharp = np.full(n, 100.0)
    disp = np.full(n, 0.1)
    lat, lon = _moving(n)
    disp[10] = 30.0
    disp[45] = 30.0

    pos_none, r_none, thr_none = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=200, timestamps=None, max_time_gap_s=0.0)
    pos_zero, r_zero, thr_zero = select(sharp, disp, lat, lon, CFG, 20.0, max_keyframes=200, timestamps=t, max_time_gap_s=0.0)
    assert pos_none == pos_zero
    assert r_none == r_zero
    assert thr_none == thr_zero


def test_native_logoscarto_uses_max_time_gap_zero():
    """6. Verify native LogosCarto uses max_time_gap_s=0."""
    cfg_geo = JobConfig(engine="logoscarto")
    assert cfg_geo.resolved_keyframes.max_time_gap_s == 0.0

    cfg_odm = JobConfig(engine="odm")
    assert cfg_odm.resolved_keyframes.max_time_gap_s == 1.0

    # Custom override is also preserved
    cfg_custom = JobConfig(engine="odm", keyframes=KeyframeCfg(max_time_gap_s=2.5))
    assert cfg_custom.resolved_keyframes.max_time_gap_s == 2.5


def test_preset_max_keyframes_not_capped_at_250():
    """H1: balanced (300) and accurate (600) must not be capped at 250."""
    for preset, expected in (("fast", 150), ("balanced", 300), ("accurate", 600)):
        cfg = JobConfig(preset=preset)
        assert cfg.keyframes.max_keyframes is None
        budget = (
            cfg.keyframes.max_keyframes
            if cfg.keyframes.max_keyframes is not None
            else cfg.resolved_preset.max_keyframes
        )
        assert budget == expected

    override = JobConfig(preset="accurate", keyframes=KeyframeCfg(max_keyframes=180))
    assert override.keyframes.max_keyframes == 180


# --------------------------------------------------------------------------- #
# Intelligent Keyframe Filtering Unit Tests
# --------------------------------------------------------------------------- #
def test_filter_700_plus_candidates_to_budget():
    """1. 700+ candidates -> <=250 final frames."""
    n = 750
    t = np.linspace(0.0, 300.0, n)
    sharp = 800.0 + 200.0 * np.sin(np.linspace(0, 10, n))
    disp = 5.0 + 2.0 * np.cos(np.linspace(0, 10, n))
    lat = 51.37 + np.linspace(0, 0.005, n)
    lon = -2.55 + np.linspace(0, 0.005, n)
    cands = np.arange(n)

    result = filter_keyframes(
        candidate_indices=cands,
        sharpness=sharp,
        disp=disp,
        lat=lat,
        lon=lon,
        timestamps=t,
        max_keyframes=250,
    )
    assert len(result) <= 250
    assert len(result) == 250


def test_filter_final_count_never_exceeds_budget():
    """2. Final count never exceeds the budget."""
    n = 800
    t = np.linspace(0.0, 400.0, n)
    sharp = np.random.default_rng(42).uniform(300, 1500, n)
    disp = np.full(n, 4.0)
    lat = 51.37 + np.arange(n) * 1e-5
    lon = -2.55 + np.arange(n) * 1e-5
    cands = np.arange(n)

    for budget in (20, 50, 100, 250, 300):
        res = filter_keyframes(
            candidate_indices=cands,
            sharpness=sharp,
            disp=disp,
            lat=lat,
            lon=lon,
            timestamps=t,
            max_keyframes=budget,
            max_time_gap_s=0.5,  # even with tight time gap request
        )
        assert len(res) <= budget, f"Exceeded budget {budget}: got {len(res)}"


def test_filter_selected_frames_distributed_across_video():
    """3. Selected frames are distributed across the video."""
    n = 700
    t = np.linspace(0.0, 350.0, n)
    sharp = np.full(n, 1000.0)
    disp = np.full(n, 3.0)
    lat = 51.37 + np.arange(n) * 1e-5
    lon = -2.55 + np.arange(n) * 1e-5
    cands = np.arange(n)

    res = filter_keyframes(
        candidate_indices=cands,
        sharpness=sharp,
        disp=disp,
        lat=lat,
        lon=lon,
        timestamps=t,
        max_keyframes=250,
    )
    res_t = t[res]
    # Check start and end coverage
    assert res_t[0] <= 5.0
    assert res_t[-1] >= 345.0
    # Check all 4 quartiles have selected frames
    q1 = ((res_t >= 0.0) & (res_t < 87.5)).sum()
    q2 = ((res_t >= 87.5) & (res_t < 175.0)).sum()
    q3 = ((res_t >= 175.0) & (res_t < 262.5)).sum()
    q4 = ((res_t >= 262.5) & (res_t <= 350.0)).sum()
    assert q1 > 20 and q2 > 20 and q3 > 20 and q4 > 20


def test_filter_duplicate_hover_frames_reduced():
    """4. Duplicate/hover frames are reduced."""
    n = 100
    t = np.arange(n) * 0.1
    sharp = np.full(n, 500.0)
    disp = np.full(n, 0.1)  # stationary
    # stationary GPS
    lat = np.full(n, 18.5)
    lon = np.full(n, 73.85)
    sharp[10] = 1200.0  # single best frame in hover
    cands = np.arange(n)

    res = filter_keyframes(
        candidate_indices=cands,
        sharpness=sharp,
        disp=disp,
        lat=lat,
        lon=lon,
        timestamps=t,
        max_keyframes=50,
        min_gps_move_m=0.5,
    )
    # The entire hover cluster must collapse to the sharpest frame
    assert len(res) == 1
    assert res[0] == 10


def test_filter_sharpness_influences_selection():
    """5. Sharpness influences selection."""
    n = 6
    t = np.array([0.0, 0.1, 10.0, 10.1, 20.0, 20.1])
    # Pairs of frames at near-identical times and positions
    lat = np.array([18.5, 18.5, 18.51, 18.51, 18.52, 18.52])
    lon = np.array([73.85, 73.85, 73.86, 73.86, 73.87, 73.87])
    disp = np.array([0.1, 0.1, 0.1, 0.1, 0.1, 0.1])
    # In each pair, one is sharp (1200), one is blurry (200)
    sharp = np.array([1200.0, 200.0, 1200.0, 200.0, 1200.0, 200.0])
    cands = np.arange(n)

    res = filter_keyframes(
        candidate_indices=cands,
        sharpness=sharp,
        disp=disp,
        lat=lat,
        lon=lon,
        timestamps=t,
        max_keyframes=3,
    )
    assert res == [0, 2, 4]


def test_filter_viewpoint_motion_diversity_influences_selection():
    """6. Viewpoint/motion diversity influences selection (new viewpoint preferred over sharper duplicate)."""
    # 3 candidates:
    # 0: at viewpoint A, t=0, sharp=1000
    # 1: at viewpoint A (duplicate, 0.1m away), t=0.5, sharp=1400 (sharper duplicate!)
    # 2: at viewpoint B (new viewpoint, 30m away), t=1.0, sharp=900 (slightly less sharp)
    t = np.array([0.0, 0.5, 1.0])
    lat = np.array([18.5, 18.500001, 18.5003])  # 0 and 1 are ~0.1m apart; 2 is ~33m away
    lon = np.array([73.85, 73.85, 73.85])
    disp = np.array([5.0, 0.1, 5.0])
    sharp = np.array([1000.0, 1400.0, 900.0])
    cands = np.array([0, 1, 2])

    res = filter_keyframes(
        candidate_indices=cands,
        sharpness=sharp,
        disp=disp,
        lat=lat,
        lon=lon,
        timestamps=t,
        max_keyframes=2,
    )
    # 0 is anchor at start. For the 2nd slot, viewpoint B (index 2) must be preferred over duplicate (index 1)
    assert 2 in res
    assert 1 not in res


def test_filter_telemetry_influences_selection_when_available():
    """7. Telemetry influences selection when available."""
    n = 20
    t = np.linspace(0, 20, n)
    sharp = np.full(n, 1000.0)
    disp = np.full(n, 2.0)
    # Circular drone arc
    angles = np.linspace(0, np.pi, n)
    lat = 18.5 + 0.001 * np.cos(angles)
    lon = 73.85 + 0.001 * np.sin(angles)
    cands = np.arange(n)

    res = filter_keyframes(
        candidate_indices=cands,
        sharpness=sharp,
        disp=disp,
        lat=lat,
        lon=lon,
        timestamps=t,
        max_keyframes=5,
    )
    assert len(res) == 5
    # First and last arc positions must be included
    assert res[0] == 0
    assert res[-1] == n - 1


def test_filter_no_telemetry_fallback(capsys):
    """8. No-telemetry fallback works and logs Telemetry available: NO."""
    n = 300
    t = np.linspace(0, 100, n)
    sharp = np.random.default_rng(0).uniform(400, 1200, n)
    disp = np.random.default_rng(0).uniform(2.0, 8.0, n)
    lat = np.full(n, np.nan)
    lon = np.full(n, np.nan)
    cands = np.arange(n)

    res = filter_keyframes(
        candidate_indices=cands,
        sharpness=sharp,
        disp=disp,
        lat=lat,
        lon=lon,
        timestamps=t,
        max_keyframes=100,
    )
    assert len(res) == 100
    captured = capsys.readouterr().out
    assert "Available: NO" in captured
    assert "Maximum keyframe budget: 100" in captured
    assert "Final selected frames: 100" in captured


def test_filter_deterministic_results():
    """9. Deterministic results on same input data."""
    n = 400
    rng = np.random.default_rng(12345)
    t = np.sort(rng.uniform(0, 200, n))
    sharp = rng.uniform(200, 2000, n)
    disp = rng.uniform(0.5, 10.0, n)
    lat = 51.37 + rng.uniform(0, 0.01, n)
    lon = -2.55 + rng.uniform(0, 0.01, n)
    cands = np.arange(n)

    res1 = filter_keyframes(cands, sharp, disp, lat, lon, t, max_keyframes=120)
    res2 = filter_keyframes(cands, sharp, disp, lat, lon, t, max_keyframes=120)
    assert res1 == res2


def test_filter_custom_max_keyframes():
    """10. Custom max_keyframes works."""
    n = 500
    t = np.linspace(0, 250, n)
    sharp = np.full(n, 1000.0)
    disp = np.full(n, 3.0)
    lat = 18.5 + np.arange(n) * 1e-5
    lon = 73.85 + np.arange(n) * 1e-5
    cands = np.arange(n)

    res_180 = filter_keyframes(cands, sharp, disp, lat, lon, t, max_keyframes=180)
    assert len(res_180) == 180

    res_320 = filter_keyframes(cands, sharp, disp, lat, lon, t, max_keyframes=320)
    assert len(res_320) == 320


