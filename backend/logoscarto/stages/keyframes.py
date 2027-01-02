"""Keyframe-selection stage.

Three phases:
  1. analyse  - one sequential decode pass, sub-sampled to ``analysis_fps``;
                per analysed frame record sharpness, step displacement (LK flow)
                and interpolated GPS.  Written to ``report/keyframes_timeline.csv``.
  2. select   - pure function over the phase-1 arrays: blur gate, motion
                accumulation, hover gate, keyframe cap.  No I/O.
  3. extract  - second sequential pass, decode only the selected frames,
                resize to the preset, write ``frames/f_*.jpg`` + ``frames.csv``
                and a contact sheet.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np
import pandas as pd

from logoscarto.config import KeyframeCfg
from logoscarto.ingest.telemetry import sample_at_video_time

if TYPE_CHECKING:
    from logoscarto.pipeline import StageContext

ANALYSIS_W = 640
_EARTH_R = 6_371_000.0
_GFTT = dict(maxCorners=400, qualityLevel=0.01, minDistance=8)
_MIN_TRACKS = 20


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _find_video(input_dir: Path) -> Path:
    hits = sorted(p for p in input_dir.glob("video.*") if p.suffix.lower() != ".csv")
    if not hits:
        raise ValueError(f"no ingested video found in {input_dir}")
    return hits[0]


def _equirect_xy(lat: np.ndarray, lon: np.ndarray):
    """Local metres via equirectangular projection about the first valid fix."""
    ok = np.isfinite(lat) & np.isfinite(lon)
    x = np.full(lat.shape, np.nan)
    y = np.full(lat.shape, np.nan)
    if not ok.any():
        return x, y
    i0 = int(np.argmax(ok))
    lat0 = math.radians(float(lat[i0]))
    x[ok] = np.radians(lon[ok] - lon[i0]) * math.cos(lat0) * _EARTH_R
    y[ok] = np.radians(lat[ok] - lat[i0]) * _EARTH_R
    return x, y


# --------------------------------------------------------------------------- #
# phase 1
# --------------------------------------------------------------------------- #
def _analyse(video: Path, analysis_fps: int, tel_df, offset_s: float, log):
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f"cannot open video: {video}")
    raw_fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    if raw_fps <= 0.0:
        log.warning("video %s has missing FPS metadata; assuming 30.0 fps (CFR)", video.name)
        fps = 30.0
    else:
        fps = raw_fps
    k = max(1, round(fps / max(1, analysis_fps)))

    frame_idx = -1
    grabbed = 0
    prev_gray = None
    prev_pts = None
    lost = 0
    rows: list[tuple] = []
    a_h = 0

    t0 = time.time()
    try:
        while True:
            if not cap.grab():
                break
            frame_idx += 1
            grabbed += 1
            if frame_idx % k:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break

            h0, w0 = frame.shape[:2]
            a_h = max(1, round(h0 * ANALYSIS_W / w0))
            small = cv2.resize(frame, (ANALYSIS_W, a_h), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            sharp = float(cv2.Laplacian(gray, cv2.CV_64F).var())

            disp = np.nan
            if prev_gray is not None:
                if prev_pts is not None and len(prev_pts) >= 1:
                    nxt, st, _ = cv2.calcOpticalFlowPyrLK(prev_gray, gray, prev_pts, None)
                    good = (st.ravel() == 1)
                    if int(good.sum()) >= _MIN_TRACKS:
                        d = np.linalg.norm(
                            (nxt[good] - prev_pts[good]).reshape(-1, 2), axis=1)
                        disp = float(np.median(d))
                    else:
                        lost += 1
                else:
                    lost += 1
            # re-detect features on the current frame for the next step
            prev_pts = cv2.goodFeaturesToTrack(gray, **_GFTT)
            prev_gray = gray

            rows.append((frame_idx, frame_idx / fps, sharp, disp))
    finally:
        cap.release()
    seconds = time.time() - t0

    arr = np.array(rows, dtype=float) if rows else np.zeros((0, 4))
    frame_idx_a = arr[:, 0].astype(int)
    t_a = arr[:, 1]
    sharp_a = arr[:, 2]
    disp_a = arr[:, 3]

    if tel_df is not None and len(t_a):
        lat, lon, alt, oob = sample_at_video_time(tel_df, t_a, offset_s)
        lat = np.where(oob, np.nan, lat)
        lon = np.where(oob, np.nan, lon)
        alt = np.where(oob, np.nan, alt)
    else:
        lat = lon = alt = np.full(len(t_a), np.nan)

    log.info("analysed %d frames (every %d of %.2f fps), %d grabbed, %d lost-tracking",
             len(t_a), k, fps, grabbed, lost)
    return {
        "frame_idx": frame_idx_a, "t": t_a, "sharpness": sharp_a, "disp": disp_a,
        "lat": lat, "lon": lon, "alt": alt,
        "a_h": a_h, "grabbed": grabbed, "lost": lost, "seconds": seconds,
    }


# --------------------------------------------------------------------------- #
# phase 2  (pure)
# --------------------------------------------------------------------------- #
def select(sharpness, disp, lat, lon, cfg: KeyframeCfg, flow_thr_px: float,
           max_keyframes: int = 250, min_keyframes: int = 0,
           timestamps: Optional[np.ndarray] = None, max_time_gap_s: float = 0.0,
           alt: Optional[np.ndarray] = None, log = None):
    """Pick keyframe positions from the analysed arrays. Pure: no I/O.

    Returns ``(positions, reasons, final_thr)`` where ``positions`` indexes the
    input arrays and ``reasons`` counts
    ``rejected_blur / rejected_hover / forced / forced_lost / forced_interval``.
    """
    sharpness = np.asarray(sharpness, dtype=float)
    disp_raw = np.asarray(disp, dtype=float)
    lost_mask = ~np.isfinite(disp_raw)
    n = len(sharpness)
    _zero = {"rejected_blur": 0, "rejected_hover": 0, "forced": 0, "forced_lost": 0, "forced_interval": 0}
    if n == 0:
        return [], dict(_zero), flow_thr_px

    med = (pd.Series(sharpness)
           .rolling(cfg.blur_window, center=True, min_periods=1)
           .median().to_numpy())
    sharp_ok = sharpness >= cfg.blur_ratio * med
    x, y = _equirect_xy(np.asarray(lat, dtype=float), np.asarray(lon, dtype=float))
    has_xy = np.isfinite(x) & np.isfinite(y)
    step_move = np.full(n, np.nan)
    if n > 1:
        step_move[1:] = np.hypot(np.diff(x), np.diff(y))

    def _eff_disp(i: int, thr: float, reasons: dict) -> float:
        """Per-step displacement, resolving lost-tracking frames via GPS."""
        if not lost_mask[i]:
            return float(disp_raw[i])
        moved = (i > 0 and has_xy[i] and has_xy[i - 1]
                 and step_move[i] >= cfg.min_gps_move_m)
        no_gps = not (i > 0 and has_xy[i] and has_xy[i - 1])
        if moved or no_gps:                        # force a boundary
            reasons["forced_lost"] += 1
            return thr
        return 0.0                                 # lost but GPS says we hovered

    def _run(thr: float):
        idxs: list[int] = []
        reasons = dict(_zero)
        accum = 0.0
        win: list[tuple[int, float]] = []   # (pos, accum_at_pos)
        last: int | None = None
        last_sharp: int | None = None

        for i in range(n):
            eff = _eff_disp(i, thr, reasons) if last is not None else 0.0
            if not sharp_ok[i]:
                reasons["rejected_blur"] += 1
                if last is not None:
                    accum += eff
                continue
            last_sharp = i
            if last is None:                       # first sharp candidate: always in
                idxs.append(i)
                last = i
                accum = 0.0
                win = []
                continue

            accum += eff
            if accum >= 0.7 * thr:
                win.append((i, accum))
            if not (accum >= thr or (accum >= 1.5 * thr and not win)):
                continue

            if win:
                cpos, cacc = max(win, key=lambda p: (sharpness[p[0]], p[1]))
            else:
                cpos, cacc = i, accum

            if has_xy[cpos] and has_xy[last]:
                if math.hypot(x[cpos] - x[last], y[cpos] - y[last]) < cfg.min_gps_move_m:
                    reasons["rejected_hover"] += 1
                    win = []
                    continue

            idxs.append(cpos)
            last = cpos
            accum -= cacc
            win = [(p, a - cacc) for (p, a) in win if p > cpos]

        # make sure the last usable stretch ends on a keyframe
        if last is not None and last_sharp is not None and last_sharp > last:
            if accum >= 0.3 * thr:
                tail = [i for i in range(last + 1, n) if sharp_ok[i]]
                cpos = max(tail, key=lambda p: sharpness[p])
                idxs.append(cpos)
                reasons["forced"] += 1

        return sorted(set(idxs)), reasons

    idxs, reasons = _run(flow_thr_px)
    final_thr = flow_thr_px
    if len(idxs) > max_keyframes:
        lo, hi = flow_thr_px, flow_thr_px
        for _ in range(12):                         # bracket an upper bound
            hi *= 2
            if len(_run(hi)[0]) <= max_keyframes:
                break
        for _ in range(12):                         # binary search
            mid = 0.5 * (lo + hi)
            m_idx, m_rsn = _run(mid)
            if len(m_idx) <= max_keyframes:
                hi, idxs, reasons, final_thr = mid, m_idx, m_rsn, mid
            else:
                lo = mid
    elif min_keyframes > 0 and len(idxs) < min_keyframes:
        # Prevent legitimate slow flights from collapsing below min_keyframes.
        # Quality gates (blur, hover, motion accumulation) in _run() remain strictly enforced.
        lo, hi = flow_thr_px, flow_thr_px
        for _ in range(8):
            lo = max(1.0, lo / 2.0)
            if len(_run(lo)[0]) >= min_keyframes or lo <= 1.0:
                break
        for _ in range(8):
            mid = 0.5 * (lo + hi)
            m_idx, m_rsn = _run(mid)
            if len(m_idx) >= min_keyframes:
                lo, idxs, reasons, final_thr = mid, m_idx, m_rsn, mid
            else:
                hi = mid

    # Post-selection interval gate: enforce max_time_gap_s between consecutive keyframes
    eff_max_gap = max_time_gap_s if max_time_gap_s > 0.0 else getattr(cfg, "max_time_gap_s", 0.0)
    if timestamps is not None and eff_max_gap > 0.0 and len(idxs) >= 2:
        t = np.asarray(timestamps, dtype=float)

        def _is_valid_candidate(j: int, ref_idx: int) -> bool:
            if not sharp_ok[j]:
                return False
            if has_xy[j] and has_xy[ref_idx]:
                if math.hypot(x[j] - x[ref_idx], y[j] - y[ref_idx]) < cfg.min_gps_move_m:
                    return False
            return True

        filled = [idxs[0]]
        for next_idx in idxs[1:]:
            curr_idx = filled[-1]
            t_curr = t[curr_idx]
            t_next = t[next_idx]
            while t_next - t_curr > eff_max_gap + 1e-4:
                t_target = t_curr + eff_max_gap
                cands = [
                    j for j in range(curr_idx + 1, next_idx)
                    if t[j] > t_curr + 1e-4 and t[j] <= t_target + 1e-4
                ]
                valid = [j for j in cands if _is_valid_candidate(j, curr_idx)]

                if not valid:
                    wider = [
                        j for j in range(curr_idx + 1, next_idx)
                        if t[j] > t_curr + 1e-4 and _is_valid_candidate(j, curr_idx)
                    ]
                    if wider:
                        chosen = wider[0]
                        filled.append(chosen)
                        reasons["forced_interval"] += 1
                        curr_idx = chosen
                        t_curr = t[chosen]
                        continue
                    else:
                        break

                t_min_window = max(t_curr + 1e-4, t_target - 0.4 * eff_max_gap)
                window_cands = [j for j in valid if t[j] >= t_min_window]
                pool = window_cands if window_cands else valid
                chosen = max(pool, key=lambda j: (sharpness[j], t[j]))

                filled.append(chosen)
                reasons["forced_interval"] += 1
                curr_idx = chosen
                t_curr = t[chosen]

            filled.append(next_idx)

        idxs = sorted(set(filled))

    # ---- Final intelligent keyframe filtering stage ----
    ts_arr = np.asarray(timestamps, dtype=float) if timestamps is not None else np.arange(n, dtype=float) * 0.1
    idxs = filter_keyframes(
        candidate_indices=idxs,
        sharpness=sharpness,
        disp=disp_raw,
        lat=lat,
        lon=lon,
        timestamps=ts_arr,
        alt=alt,
        max_keyframes=max_keyframes,
        min_gps_move_m=cfg.min_gps_move_m,
        max_time_gap_s=eff_max_gap,
        log=log,
    )

    return idxs, reasons, final_thr


def filter_keyframes(
    candidate_indices: list[int] | np.ndarray,
    sharpness: np.ndarray,
    disp: np.ndarray,
    lat: np.ndarray,
    lon: np.ndarray,
    timestamps: np.ndarray,
    alt: Optional[np.ndarray] = None,
    max_keyframes: int = 250,
    min_gps_move_m: float = 0.5,
    max_time_gap_s: float = 0.0,
    log=None,
) -> list[int]:
    """Intelligent diversity-aware keyframe filtering.

    Guarantees:
      - Obvious redundant frames (hover clusters / stationary views) are pruned
      - Diversity-aware selection balancing temporal, viewpoint, and sharpness coverage
      - When telemetry is available, GPS 3D Euclidean distances guide viewpoint diversity
      - When telemetry is absent, optical flow & temporal signals provide visual fallback
      - HARD REQUIREMENT: final_selected_frames <= max_keyframes
      - Fully deterministic: identical input produces identical output
      - Standard statistics printed and logged
    """
    cands = np.asarray(candidate_indices, dtype=int)
    n_source = len(cands)
    if n_source == 0:
        return []
    if n_source == 1:
        return [int(cands[0])]

    sharp = np.asarray(sharpness, dtype=float)
    t = np.asarray(timestamps, dtype=float)
    d = np.asarray(disp, dtype=float)
    lat_arr = np.asarray(lat, dtype=float) if lat is not None else np.full(len(sharp), np.nan)
    lon_arr = np.asarray(lon, dtype=float) if lon is not None else np.full(len(sharp), np.nan)
    alt_arr = np.asarray(alt, dtype=float) if alt is not None else np.zeros(len(sharp), dtype=float)

    has_tel = bool(np.isfinite(lat_arr[cands]).any() and np.isfinite(lon_arr[cands]).any())
    x, y = _equirect_xy(lat_arr, lon_arr)
    has_xy = np.isfinite(x) & np.isfinite(y)

    # 1. Prune obvious redundant frames (consecutive hover frames with negligible motion)
    sorted_cands = sorted(cands, key=lambda idx: (t[idx], idx))
    pruned: list[int] = []
    i = 0
    while i < len(sorted_cands):
        j = i + 1
        cluster = [sorted_cands[i]]
        while j < len(sorted_cands):
            idx_prev = cluster[-1]
            idx_curr = sorted_cands[j]
            dt = t[idx_curr] - t[idx_prev]
            if dt > 0.35:
                break
            is_hover = False
            if has_xy[idx_curr] and has_xy[idx_prev]:
                dist = math.hypot(x[idx_curr] - x[idx_prev], y[idx_curr] - y[idx_prev])
                if dist < min_gps_move_m:
                    is_hover = True
            else:
                step_d = d[idx_curr] if np.isfinite(d[idx_curr]) else 0.0
                if step_d < 0.2:
                    is_hover = True
            if is_hover:
                cluster.append(idx_curr)
                j += 1
            else:
                break
        best_in_cluster = max(cluster, key=lambda idx: (sharp[idx], -t[idx], -idx))
        pruned.append(best_in_cluster)
        i = j

    working_cands = np.array(pruned, dtype=int)
    if len(working_cands) <= max_keyframes:
        selected_set = set(working_cands)
    else:
        # 2. Score candidates using normalized sharpness & motion displacement
        c_sharp = sharp[working_cands]
        s_min, s_max = float(np.min(c_sharp)), float(np.max(c_sharp))
        s_norm = (c_sharp - s_min) / (s_max - s_min + 1e-6)

        c_disp = np.where(np.isfinite(d[working_cands]), d[working_cands], 0.0)
        d_max = float(np.percentile(c_disp, 95)) if np.max(c_disp) > 0 else 1.0
        m_norm = np.clip(c_disp / (d_max + 1e-6), 0.0, 1.0)

        base_score = 0.6 * s_norm + 0.4 * m_norm + 0.05

        cand_t = t[working_cands]
        t_duration = max(1.0, cand_t[-1] - cand_t[0])
        sigma_t = max(0.5, t_duration / max_keyframes)

        if has_tel:
            cand_x = x[working_cands]
            cand_y = y[working_cands]
            cand_z = np.where(np.isfinite(alt_arr[working_cands]), alt_arr[working_cands], 0.0)
            sigma_spatial = max(2.5, min_gps_move_m * 3.0)
        else:
            cum_disp = np.cumsum(np.where(np.isfinite(d), d, 0.0))
            cand_flow = cum_disp[working_cands]
            total_flow = max(1.0, cand_flow[-1] - cand_flow[0])
            sigma_flow = max(15.0, total_flow / max_keyframes)

        # 3. First guarantee temporal coverage across the full video
        selected_indices: list[int] = []
        selected_set = set()

        first_cand = int(working_cands[0])
        last_cand = int(working_cands[-1])
        selected_indices.append(first_cand)
        selected_set.add(first_cand)
        if last_cand != first_cand:
            selected_indices.append(last_cand)
            selected_set.add(last_cand)

        n_anchors = min(max_keyframes // 4, max(4, int(t_duration / max(1.0, max_time_gap_s)) if max_time_gap_s > 0 else 15))
        n_anchors = min(n_anchors, len(working_cands))
        if n_anchors > 2:
            target_times = np.linspace(cand_t[0], cand_t[-1], n_anchors)[1:-1]
            bin_window = t_duration / n_anchors
            for tgt in target_times:
                time_diffs = np.abs(cand_t - tgt)
                window_mask = time_diffs <= bin_window
                candidates_in_bin = np.where(window_mask)[0]
                if len(candidates_in_bin) > 0:
                    best_k = max(
                        candidates_in_bin,
                        key=lambda k: (
                            base_score[k] - 0.2 * (time_diffs[k] / bin_window),
                            sharp[working_cands[k]],
                            -cand_t[k],
                        ),
                    )
                    chosen = int(working_cands[best_k])
                    if chosen not in selected_set and len(selected_indices) < max_keyframes:
                        selected_indices.append(chosen)
                        selected_set.add(chosen)

        # 4. Greedy diversity-aware selection
        def _sim(cand_k: int, sel_idx: int) -> float:
            dt = abs(cand_t[cand_k] - t[sel_idx])
            k_time = math.exp(-0.5 * (dt / sigma_t) ** 2)
            if has_tel and has_xy[working_cands[cand_k]] and has_xy[sel_idx]:
                dx = cand_x[cand_k] - x[sel_idx]
                dy = cand_y[cand_k] - y[sel_idx]
                dz = cand_z[cand_k] - (alt_arr[sel_idx] if np.isfinite(alt_arr[sel_idx]) else 0.0)
                dist = math.sqrt(dx * dx + dy * dy + dz * dz)
                k_spatial = math.exp(-0.5 * (dist / sigma_spatial) ** 2)
                return 0.5 * k_time + 0.5 * k_spatial
            elif not has_tel:
                dflow = abs(cand_flow[cand_k] - cum_disp[sel_idx])
                k_flow = math.exp(-0.5 * (dflow / sigma_flow) ** 2)
                return 0.5 * k_time + 0.5 * k_flow
            else:
                return k_time

        dyn_scores = base_score.copy()
        beta = 0.85
        for sel_idx in selected_indices:
            for k in range(len(working_cands)):
                if working_cands[k] not in selected_set:
                    dyn_scores[k] *= (1.0 - beta * _sim(k, sel_idx))

        while len(selected_indices) < max_keyframes:
            curr_sel_sorted = sorted(selected_indices, key=lambda idx: t[idx])
            gaps = [
                (curr_sel_sorted[g], curr_sel_sorted[g + 1], t[curr_sel_sorted[g + 1]] - t[curr_sel_sorted[g]])
                for g in range(len(curr_sel_sorted) - 1)
            ]

            best_val = -1.0
            best_k = -1

            for k in range(len(working_cands)):
                cand_idx = working_cands[k]
                if cand_idx in selected_set:
                    continue
                score = dyn_scores[k]
                if max_time_gap_s > 0:
                    cand_time = cand_t[k]
                    for g_start, g_end, g_dur in gaps:
                        if t[g_start] < cand_time < t[g_end] and g_dur > max_time_gap_s:
                            score *= (1.0 + min(2.0, (g_dur - max_time_gap_s) / max_time_gap_s))
                            break
                if score > best_val:
                    best_val = score
                    best_k = k
                elif abs(score - best_val) < 1e-9 and best_k >= 0:
                    if (sharp[cand_idx], -cand_t[k], -cand_idx) > (sharp[working_cands[best_k]], -cand_t[best_k], -working_cands[best_k]):
                        best_val = score
                        best_k = k

            if best_k < 0:
                break

            chosen = int(working_cands[best_k])
            selected_indices.append(chosen)
            selected_set.add(chosen)

            for k in range(len(working_cands)):
                if working_cands[k] not in selected_set:
                    dyn_scores[k] *= (1.0 - beta * _sim(k, chosen))

    final_selected = sorted(selected_set, key=lambda idx: (t[idx], idx))
    final_selected = final_selected[:max_keyframes]
    assert len(final_selected) <= max_keyframes

    if len(final_selected) >= 2:
        sel_t = t[final_selected]
        gap_diffs = np.diff(sel_t)
        mean_gap = float(np.mean(gap_diffs))
        median_gap = float(np.median(gap_diffs))
        max_gap = float(np.max(gap_diffs))
    else:
        mean_gap = median_gap = max_gap = 0.0

    tel_str = "YES" if has_tel else "NO"
    tel_cov_str = f"{np.isfinite(lat_arr[cands]).mean():.1%}" if has_tel else "N/A - unscaled"
    first_frame_str = f"{final_selected[0]} (t={t[final_selected[0]]:.2f}s)" if final_selected else "None"
    last_frame_str = f"{final_selected[-1]} (t={t[final_selected[-1]]:.2f}s)" if final_selected else "None"
    mean_sharp_cands = float(np.mean(sharp[cands])) if len(cands) else 0.0
    mean_sharp_sel = float(np.mean(sharp[final_selected])) if len(final_selected) else 0.0

    msg_lines = [
        f"Candidate frames: {n_source}",
        f"Maximum keyframe budget: {max_keyframes}",
        f"Final selected frames: {len(final_selected)}",
        "",
        "Temporal coverage:",
        f"    First selected frame: {first_frame_str}",
        f"    Last selected frame: {last_frame_str}",
        f"    Mean gap: {mean_gap:.2f} s",
        f"    Median gap: {median_gap:.2f} s",
        f"    Maximum gap: {max_gap:.2f} s",
        "",
        "Quality:",
        f"    Mean sharpness of candidates: {mean_sharp_cands:.2f}",
        f"    Mean sharpness of selected: {mean_sharp_sel:.2f}",
        "",
        "Telemetry:",
        f"    Available: {tel_str}",
        f"    Trajectory coverage: {tel_cov_str}",
    ]
    for line in msg_lines:
        print(line)
        if log:
            log.info(line)

    return final_selected


# --------------------------------------------------------------------------- #
# phase 3
# --------------------------------------------------------------------------- #
def _extract(video: Path, positions, data, long_side: int, jpeg_q: int,
             frames_dir: Path, report_dir: Path, log):
    fi = data["frame_idx"]
    pos_by_fi = {int(fi[p]): p for p in positions}
    want = set(pos_by_fi)

    cap = cv2.VideoCapture(str(video))
    idx = -1
    grabbed = 0
    rows: list[dict] = []
    t0 = time.time()
    while want:
        if not cap.grab():
            break
        idx += 1
        grabbed += 1
        if idx not in want:
            continue
        ok, frame = cap.retrieve()
        if not ok:
            continue
        want.discard(idx)

        h0, w0 = frame.shape[:2]
        s = min(1.0, long_side / max(h0, w0))
        if s < 1.0:
            frame = cv2.resize(frame, (round(w0 * s), round(h0 * s)),
                               interpolation=cv2.INTER_AREA)
        name = f"f_{idx:06d}.jpg"
        cv2.imwrite(str(frames_dir / name), frame,
                    [cv2.IMWRITE_JPEG_QUALITY, int(jpeg_q)])
        p = pos_by_fi[idx]
        rows.append({
            "name": name, "frame_idx": idx, "t": round(float(data["t"][p]), 4),
            "lat": data["lat"][p], "lon": data["lon"][p], "alt": data["alt"][p],
            "sharpness": round(float(data["sharpness"][p]), 3),
            "disp_px": data["disp"][p],
        })
    cap.release()

    rows.sort(key=lambda r: r["frame_idx"])
    df = pd.DataFrame(rows, columns=["name", "frame_idx", "t", "lat", "lon", "alt",
                                     "sharpness", "disp_px"])
    df.to_csv(frames_dir / "frames.csv", index=False)
    _contact_sheet(rows, frames_dir, report_dir)
    log.info("extracted %d keyframes (%d grabbed)", len(rows), grabbed)
    return rows, grabbed, time.time() - t0


def _contact_sheet(rows, frames_dir: Path, report_dir: Path):
    thumbs = []
    for r in rows[:12]:
        img = cv2.imread(str(frames_dir / r["name"]))
        if img is None:
            continue
        h0, w0 = img.shape[:2]
        s = 240.0 / max(h0, w0)
        th = cv2.resize(img, (max(1, round(w0 * s)), max(1, round(h0 * s))))
        base = th.shape[0] - 6
        cv2.putText(th, r["name"], (4, base), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (0, 0, 0), 3)
        cv2.putText(th, r["name"], (4, base), cv2.FONT_HERSHEY_SIMPLEX, 0.4,
                    (255, 255, 255), 1)
        thumbs.append(th)
    if not thumbs:
        return
    cols = min(4, len(thumbs))
    rows_n = (len(thumbs) + cols - 1) // cols
    ch = max(t.shape[0] for t in thumbs)
    cw = max(t.shape[1] for t in thumbs)
    sheet = np.zeros((rows_n * ch, cols * cw, 3), np.uint8)
    for i, th in enumerate(thumbs):
        rr, cc = divmod(i, cols)
        sheet[rr * ch:rr * ch + th.shape[0], cc * cw:cc * cw + th.shape[1]] = th
    cv2.imwrite(str(report_dir / "keyframes_contact.jpg"), sheet)


# --------------------------------------------------------------------------- #
# stage entry point
# --------------------------------------------------------------------------- #
def run(ctx: "StageContext") -> dict:
    cfg = ctx.cfg
    kf: KeyframeCfg = getattr(cfg, "resolved_keyframes", cfg.keyframes)
    paths = ctx.paths
    video = _find_video(paths.input)

    tel_path = paths.input / "telemetry_norm.csv"
    has_tel = tel_path.exists()
    tel_df = pd.read_csv(tel_path) if has_tel else None

    # ---- phase 1 -------------------------------------------------------------
    data = _analyse(video, kf.analysis_fps, tel_df, cfg.telemetry_offset_s, ctx.log)
    n = len(data["t"])
    if n == 0:
        raise ValueError("keyframes: analysis produced no frames")

    a_diag = math.hypot(ANALYSIS_W, data["a_h"])
    is_odm = getattr(cfg, "engine", "logoscarto") == "odm"
    flow_frac = getattr(kf, "odm_flow_frac", 0.05) if is_odm else kf.flow_frac
    flow_thr_px = flow_frac * a_diag
    min_keyframes = getattr(kf, "odm_min_keyframes", 20) if is_odm else 0
    max_time_gap_s = (
        (kf.max_time_gap_s if kf.max_time_gap_s > 0.0 else getattr(kf, "odm_max_time_gap_s", 1.0))
        if is_odm else 0.0
    )

    pd.DataFrame({
        "frame_idx": data["frame_idx"], "t": data["t"],
        "sharpness": data["sharpness"], "step_disp_px": data["disp"],
        "lat": data["lat"], "lon": data["lon"], "alt": data["alt"],
    }).to_csv(paths.report / "keyframes_timeline.csv", index=False)

    # ---- phase 2 ----------------------------------------------------------
    t_sel = time.time()
    budget = kf.max_keyframes if kf.max_keyframes is not None else ctx.preset.max_keyframes
    positions, reasons, final_thr = select(
        data["sharpness"], data["disp"], data["lat"], data["lon"],
        kf, flow_thr_px, budget, min_keyframes=min_keyframes,
        timestamps=data["t"], max_time_gap_s=max_time_gap_s,
        alt=data.get("alt"), log=ctx.log,
    )
    select_s = time.time() - t_sel
    ctx.log.info("selected %d keyframes (thr %.1f px, blur-rej %d, hover-rej %d, "
                 "forced %d, forced-lost %d, forced-interval %d)",
                 len(positions), final_thr, reasons["rejected_blur"],
                 reasons["rejected_hover"], reasons["forced"], reasons["forced_lost"],
                 reasons.get("forced_interval", 0))

    # ---- phase 3 ----------------------------------------------------------
    rows, grab3, extract_s = _extract(
        video, positions, data, ctx.preset.frame_long_side, kf.jpeg_quality,
        paths.frames, paths.report, ctx.log,
    )

    med = (pd.Series(data["sharpness"])
           .rolling(kf.blur_window, center=True, min_periods=1).median().to_numpy())
    candidates = int(np.sum(data["sharpness"] >= kf.blur_ratio * med))
    valid_disp = data["disp"][np.isfinite(data["disp"])]
    est_overlap = (float(np.clip(1.0 - valid_disp / data["a_h"], 0.0, 1.0).mean())
                   if valid_disp.size else 0.0)
    decode_fps = ((data["grabbed"] + grab3) / (data["seconds"] + extract_s)
                  if (data["seconds"] + extract_s) > 0 else 0.0)

    n_missing_gps = sum(1 for r in rows if not np.isfinite(r["lat"]))
    if has_tel and n_missing_gps:
        ctx.warn(f"{n_missing_gps}/{len(rows)} selected keyframes have no GPS fix")
    if len(rows) < 20:
        ctx.warn(f"only {len(rows)} keyframes selected (<20)")
    if est_overlap < 0.6:
        ctx.warn(f"estimated frame overlap {est_overlap:.0%} is low (<60%)")

    return {
        "analysed": n,
        "candidates": candidates,
        "keyframes": len(rows),
        "rejected_blur": reasons["rejected_blur"],
        "rejected_hover": reasons["rejected_hover"],
        "forced": reasons["forced"],
        "forced_lost": reasons["forced_lost"],
        "forced_interval": reasons.get("forced_interval", 0),
        "lost_tracking": data["lost"],
        "flow_thr_px": round(final_thr, 3),
        "est_overlap_mean": round(est_overlap, 4),
        "sharpness_mean": round(float(np.mean(data["sharpness"])), 3),
        "sharpness_min": round(float(np.min(data["sharpness"])), 3),
        "decode_fps": round(float(decode_fps), 2),
        "analyse_s": round(data["seconds"], 3),
        "select_s": round(select_s, 3),
        "extract_s": round(extract_s, 3),
    }
