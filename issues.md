# LogosCarto — Known Issues & Potential Flaws

A static audit of the LogosCarto repository covering bugs, security gaps, geospatial/data-integrity flaws, frontend/backend contract mismatches, performance bottlenecks, documentation drift, and repository hygiene.

> **Note:** Findings are based on code inspection of commit `d93dfd2`. Backend tests (`pytest`) could not be executed in the current environment because Python is not installed.

---

## Summary by Severity

| Severity | Count | Highlights |
| :--- | :---: | :--- |
| **Critical** | 5 (5 fixed) | C1–C5 fixed (downsampling crash, `cancel()` without Docker, `..` path check, unvalidated `rerun_from`, optional API key auth & rate limiting) |
| **High** | 11 | Keyframe preset cap bug (stuck at 250), ODM coordinate misalignment, broken `validate` stage for ODM, fake sine-wave confidence colors, SPA 404s on refresh, `NaN` JSON output, 20 GB vs 2 GB upload mismatch, `scaleInfoFor` defaulting to `georeferenced: true`, no auth/disk limits, stale artifacts on reruns, `models_dir`/`jobs_dir` CWD bugs |
| **Medium** | 14 | Unclosed file handles, concurrent `.tmp` race, 4K RAM blowup in masking, missing LAZ dep, unguarded grid/raster OOMs, hardcoded CORS, VFR/rel_alt/GPS edge cases, frontend error parsing & mock mismatches |
| **Low** | 10 | Missing `LICENSE` & CI, unpinned deps, large unsplit JS bundle, unused/stale files, minor doc drift and UI polish |

---

## Critical (Fixed)

### C1. [FIXED] Guaranteed `IndexError` when downsampling clouds over 1.5M points (both engines)
- **Where:**
  - [normalize.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/normalize.py#L170-L178)
  - [export.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/export.py#L265-L273)
- **Fix applied:** Preserved `orig_cols` separately from the loop output `w_cols`, so every voxel-downsample iteration samples `xyz_enu`/`xyz` with matching full-length attribute arrays. Added multi-pass regression tests in `test_odm.py` and `test_export.py`.

### C2. [FIXED] `cancel()` crashes with HTTP 500 when Docker CLI is not installed
- **Where:** [jobs.py](file:///c:/Users/WIN11/LogosCarto/backend/api/jobs.py#L192-L232)
- **Fix applied:** Extracted `_cleanup_odm_container()` with `timeout=10` and exception handling for `(FileNotFoundError, subprocess.SubprocessError, OSError)`, skipped Docker calls for non-ODM (`logoscarto`) jobs, and validated `job_id` containment inside `jobs_root()`. Added regression test in `test_api.py`.

### C3. [FIXED] Path-traversal check in `_job_dir()` misses `".."`
- **Where:** [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L25), [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L130-L137)
- **Fix applied:** Enforced strict allowlist regex `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`, rejected `".."`, and verified `d.resolve().parent == jobs_root().resolve()` and `d.is_dir()`. Added regression test in `test_api.py`.

### C4. [FIXED] Unvalidated `odm.rerun_from` enables arbitrary flag injection into ODM
- **Where:**
  - [config.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/config.py#L171-L236)
  - [odm_engine.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/odm_engine.py#L17), [odm_engine.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/odm_engine.py#L86-L92), [odm_engine.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/odm_engine.py#L205-L212)
- **Fix applied:** Defined `VALID_ODM_RERUN_STAGES` (the 13 official ODM 3.6 stages) in `config.py`, validated it via Pydantic `@field_validator` in `OdmCfg` and again in `validate_odm_cfg()`, and normalized the value before appending to Docker args. Added regression test in `test_odm.py`.

### C5. [FIXED] No authentication, authorization, or rate limiting on the API
- **Where:** [config.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/config.py#L28-L32), [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L43-L121), [client.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/api/client.ts#L56-L148)
- **Fix applied:**
  - Added optional `LOGOSCARTO_API_KEY` (`X-API-Key` or `Authorization: Bearer`, verified via `secrets.compare_digest`) protecting all `/api/*` endpoints except `/api/health` (which hides `running_job` and reports `auth_required: true` when unauthenticated). Logs a startup warning when unset.
  - Added per-IP sliding-window rate limiting (`LOGOSCARTO_RATE_LIMIT_PER_MIN=300`, `LOGOSCARTO_RATE_LIMIT_CREATE_PER_MIN=20`, `0` disables), returning HTTP `429` with `Retry-After: 60`.
  - Registered `CORSMiddleware` outside the security middleware so `401`/`429` responses carry CORS headers, and added optional `VITE_API_KEY` header support in `frontend/src/api/client.ts`.
  - *Note:* Direct browser `<a download>` and `<img>` tags (e.g. `DownloadsPanel`) do not send custom headers; when enabling `LOGOSCARTO_API_KEY` in production, front them with an auth proxy/cookie rather than putting keys in query strings. Added regression tests in `test_api.py`.

---

## High

### H1. `balanced` and `accurate` presets are silently capped at 250 keyframes
- **Where:** [keyframes.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/keyframes.py#L712-L714)
- **Cause:**
  ```python
  budget = getattr(kf, "max_keyframes", 250)
  if ctx.preset and ctx.preset.max_keyframes < budget and getattr(kf, "max_keyframes", 250) == 250:
      budget = ctx.preset.max_keyframes
  ```
  `kf.max_keyframes` defaults to `250`, so `ctx.preset.max_keyframes < 250` is **false** for `balanced` (`300`) and `accurate` (`600`).
- **Impact:** `fast` gets 150 keyframes, while both `balanced` and `accurate` are silently capped at **250** unless `--set keyframes.max_keyframes=...` is explicitly passed. This contradicts `config.py`, `README.md`, `claude.md`, and the UI hints.
- **Fix:** Change `KeyframeCfg.max_keyframes` to `Optional[int] = None` and fall back to `ctx.preset.max_keyframes` when unset.

### H2. ODM coordinate-frame mismatch between point cloud, mesh, and LAS
- **Where:** [normalize.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/normalize.py#L118-L168), [normalize.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/normalize.py#L219-L290)
- **Cause:**
  - When GPS is present, `outputs/pointcloud.ply` is converted to **local ENU**.
  - `outputs/pointcloud.las` is copied verbatim in **UTM**.
  - `normalize_mesh()` checks `odm_textured_model.obj` before `odm_textured_model_geo.obj` and **never transforms mesh vertices into local ENU** (nor applies ODM's `odm_georeferencing_model_geo.txt` offset).
- **Impact:** In the 3D viewer, `web/mesh.ply` and `web/pointcloud.ply` can be offset, rotated, or completely disjoint for georeferenced ODM jobs. Measurements and bounding boxes become inconsistent.
- **Fix:** Transform ODM mesh vertices into the exact same ENU frame as `pointcloud.ply` (using the same CRS/origin and geo offset metadata) and export `outputs/mesh.obj`/`model.glb` consistently.

### H3. `validate` stage produces empty/incorrect metrics for ODM jobs
- **Where:** [validate.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/validate.py#L22), [validate.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/validate.py#L69-L119)
- **Cause:** `validate.py` only reads `georef`, `sfm`, `dense`, `mesh`, and `export` stage outputs — none of which exist in `ODM_STAGES` (`ingest`, `keyframes`, `odm`, `normalize`, `validate`).
- **Impact:** For ODM jobs:
  - `accuracy` is always `"n/a — no GPS telemetry"` even when GPS was used.
  - `coverage_pct`, `dense_points`, `points_per_m2`, `mesh_surface_area_m2`, and `registered_pct` are always `None`.
  - `_FRAME_DEPENDENT` omits `"odm"` and `"normalize"`, skewing the 10-minute runtime projection.
  - Additionally, `_coverage_pct` checks `(arr.ravel() != nodata)` (line 60), which breaks when `nodata` is `None` or `NaN`.
- **Fix:** Read `st.get("normalize")` when `engine == "odm"`, include `"odm"`/`"normalize"` in `_FRAME_DEPENDENT`, handle `nodata is None` / `np.isnan(nodata)` properly, and avoid logging `holdout_h or 0.0` as `0.00m` when unavailable (line 133).

### H4. Viewer fabricates fake sine-wave confidence values when `conf` is missing
- **Where:** [PointCloud.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/components/viewer/PointCloud.tsx#L56)
- **Cause:** `let c = confAttr ? confAttr.getX(i) : 0.5 + 0.45 * Math.sin(i * 0.37)`. `normalize.py` never writes a `conf` attribute into ODM's `web/pointcloud.ply`.
- **Impact:** Selecting **Confidence** on any ODM job (or any cloud lacking `conf`) displays a completely fabricated rainbow pattern as if it were real reconstruction confidence.
- **Fix:** Disable or hide the `Confidence` color mode (or render neutral gray with an explicit `"no confidence data"` label) when `geom.attributes.conf` is absent.

### H5. `scaleInfoFor()` defaults `georeferenced` to `true`
- **Where:** [scale.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/lib/scale.ts#L17)
- **Cause:** `const georeferenced = meta?.georeferenced ?? georefStage?.georeferenced ?? true`.
- **Impact:** Whenever `meta` isn't loaded yet and there is no `georef` stage metric (e.g., all **ODM** jobs before opening the 3D viewer, or running/failed jobs), the UI assumes `georeferenced: true`, labels unscaled outputs as `"m"`, and leaves the **Map** tab enabled.
- **Fix:** Default to `false` (or an explicit `'unknown'` state) until confirmed by `meta.georeferenced`, `metrics.stages.georef.georeferenced`, or `metrics.stages.normalize.georeferenced`.

### H6. Frontend upload limit (20 GB) contradicts backend limit (2 GB)
- **Where:**
  - [NewJob.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/pages/NewJob.tsx#L80) (`maxBytes={20 * GB}`)
  - [config.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/config.py#L23) (`max_upload_mb: int = 2048`)
  - [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L145) (`limit - used`)
- **Cause:** The UI accepts videos up to 20 GB while the backend rejects total uploads over 2048 MiB with HTTP 413 (after streaming the first 2 GB to disk!).
- **Impact:** Users can wait minutes uploading a 2–20 GB 4K video only to receive a generic `Payload Too Large` failure.
- **Fix:** Align the frontend limit with backend config (e.g. expose `max_upload_mb` via `/api/health`) and check `Content-Length` early where possible.

### H7. Non-standard JSON `NaN` can break browser `response.json()`
- **Where:** [georef.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/georef.py#L176-L185), [georef.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/georef.py#L358-L363), [pipeline.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/pipeline.py#L90)
- **Cause:** `holdout_rmse()` returns `float("nan")` when folds have fewer than 3 training inliers, and `json.dumps(...)` defaults to `allow_nan=True`.
- **Impact:** `metrics.json` can contain literal `NaN`, which is invalid RFC 8259 JSON and causes `fetch().json()` in the frontend to throw a syntax error on `/api/jobs/{id}`.
- **Fix:** Convert non-finite floats (`NaN`/`Inf`) to `None` before serializing, and pass `allow_nan=False` to catch regressions.

### H8. Refreshing client-side routes returns 404 when served by FastAPI
- **Where:** [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L274)
- **Cause:** `app.mount("/", StaticFiles(directory=str(_DIST), html=True), name="spa")` only serves `index.html` for `/`, not React Router sub-routes like `/new` or `/jobs/<id>`.
- **Impact:** Production single-server mode returns 404 on browser refresh or direct links to `/new` or `/jobs/<id>`.
- **Fix:** Add a catch-all GET fallback (after `/api/*` and static assets) that returns `_DIST / "index.html"` for non-API paths.

### H9. No job deletion, disk-space checks, or retention cleanup
- **Where:** [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py), [jobs.py](file:///c:/Users/WIN11/LogosCarto/backend/api/jobs.py)
- **Cause:** Each job keeps raw video, extracted keyframes, masks, SfM DB, dense workspace, ODM workspace, and outputs indefinitely, with no `DELETE /api/jobs/{id}` endpoint and no free-space check.
- **Impact:** A few 4K jobs can easily exhaust 50–100+ GB of disk space and fail mid-stage.
- **Fix:** Add `DELETE /api/jobs/{id}` (refusing or cancelling active jobs), pre-flight disk-space checks, and optional pruning of intermediate directories (`dense/ws`, `frames/`, etc.).

### H10. Stale artifacts survive across reruns and `--force-from`
- **Where:**
  - [pipeline.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/pipeline.py#L277-L283)
  - [odm_engine.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/odm_engine.py#L152), [odm_engine.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/odm_engine.py#L209-L210)
  - [ingest.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/ingest.py#L51-L55)
- **Cause:**
  - `force_from` deletes `.stages/*.json` markers but does **not** clear stale outputs in `outputs/`, `georef/`, or `odm/geo.txt`.
  - If a rerun switches from GPS to no-GPS, old `odm/geo.txt`, `dsm.tif`, `color.tif`, and `trajectory.geojson` remain and are still served or passed via `--geo`.
  - `_ingest_media()` reuses an existing `input/video.*` even if `video_path` changed.
- **Impact:** Mixed/stale deliverables from a previous run can be served alongside new metrics.
- **Fix:** Remove obsolete stage outputs when forcing a rerun (preserving `odm/opensfm` explicitly when `rerun_from == "odm_meshing"`), and remove `odm/geo.txt` when the current run has no GPS.

### H11. Relative `jobs_dir`, `models_dir`, and `.env` resolve against CWD
- **Where:**
  - [cli.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/cli.py#L14-L15)
  - [config.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/config.py#L18)
  - [masking.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/masking.py#L147)
- **Cause:** Unlike `api/jobs.py` (which anchors `jobs_dir` to `BACKEND_DIR`), `cli.py`, `config.py`, and `masking.py` resolve relative paths against the current working directory.
- **Impact:** Running `python -m logoscarto.cli` with `PYTHONPATH=backend` from the repo root creates `./jobs` and `./models` at the root and misses `backend/.env`, so the API and CLI disagree on where jobs live.
- **Fix:** Anchor default relative `jobs_dir`, `models_dir`, and `.env` resolution to `BACKEND_DIR` (or the repo root) consistently across API, CLI, and stages.

---

## Medium

### M1. Unclosed file handles in `jobs._spawn()` and `export._registered_cameras()`
- **Where:** [jobs.py](file:///c:/Users/WIN11/LogosCarto/backend/api/jobs.py#L111), [export.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/export.py#L64-L71)
- **Impact:** Descriptor leaks in long-running API processes and Windows file-locking issues when deleting/moving job directories.
- **Fix:** Use `with open(...)` context managers (close parent's handle right after `Popen()` returns).

### M2. Concurrent writes race on fixed `.tmp` filename
- **Where:** [jobs.py](file:///c:/Users/WIN11/LogosCarto/backend/api/jobs.py#L69), [pipeline.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/pipeline.py#L89)
- **Cause:** Both write to `status.json.tmp` / `<name>.tmp` without a unique temp filename (and there is no job lockfile preventing simultaneous CLI + API runs on the same `job_id`).
- **Impact:** Race conditions between the API `cancel()` path, worker thread, and subprocess can corrupt or lose `status.json` updates (`FileNotFoundError` / `PermissionError` on `os.replace`).
- **Fix:** Use `tempfile.NamedTemporaryFile(dir=path.parent, delete=False)` for atomic writes, and add a per-job lockfile.

### M3. `masking` stage loads all full-res keyframes into RAM and uses huge CPU erosion kernels
- **Where:** [masking.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/masking.py#L152-L185)
- **Cause:** All keyframes (up to 600 × 4K images ≈ 15 GB uncompressed) are buffered in `imgs = []` before inference, and `cv2.erode` runs with kernel width `2 * round(0.01 * 3840) + 1 = 77×77` on CPU per frame.
- **Impact:** OOM crashes on 4K `accurate` jobs and severe CPU slowdowns.
- **Fix:** Read and infer in batches (`mcfg.batch`), and dilate the mask at a downscaled resolution (or with a separable/elliptical morphological pass).

### M4. Missing LAZ decompression dependency (`lazrs` / `laszip`)
- **Where:** [normalize.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/normalize.py#L168), [requirements.txt](file:///c:/Users/WIN11/LogosCarto/backend/requirements.txt)
- **Cause:** `normalize_pointcloud()` falls back to `odm_georeferenced_model.laz` and calls `laspy.read(...)`, which requires `lazrs` or `laszip` — neither is in `backend/requirements.txt`.
- **Impact:** If ODM outputs `.laz` instead of `.las`, point-cloud normalization silently fails and logs a warning while dropping the cloud.
- **Fix:** Add `laspy[lazrs]` (or `lazrs`) to `backend/requirements.txt`.

### M5. ODM `normalize` lacks real accuracy metrics, camera poses, and `inlier` flags
- **Where:** [normalize.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/normalize.py#L365), [normalize.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/normalize.py#L433-L443)
- **Cause:** `normalize_trajectory()` hardcodes `"inlier": True` for every frame (even dropped/unregistered ones), `transform.json` is an identity matrix, and neither `cameras_enu.csv` nor `residuals.csv` is written.
- **Impact:** ODM jobs falsely show 100% camera inliers on the map and lack RMSE/hold-out validation metrics; `scripts/inspect_cloud.py` reports `height_above_ground n/a`.
- **Fix:** Extract registered poses/stats from ODM's `opensfm/reconstruction.json` and `odm_report/stats.json`.

### M6. Unbounded grid allocation in `heightfield_mesh()` and `_rasterise()`
- **Where:** [mesh.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/mesh.py#L118-L120), [export.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/export.py#L101-L106)
- **Impact:** A single noisy outlier point kilometres away with a small `cell` size produces an enormous `nx × ny` NumPy array, causing OOM crashes.
- **Fix:** Filter extreme spatial outliers (or enforce a maximum raster dimension with a warning and coarser `cell`).

### M7. Blocking Docker subprocess calls in `/api/health` and missing timeout in `odm_engine`
- **Where:** [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L92-L114), [odm_preflight.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/odm_preflight.py#L35-L60), [odm_engine.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/odm_engine.py#L268-L274)
- **Cause:** `/api/health` is polled every 10 s and calls `check_docker_running()` repeatedly across helper functions (each with 4–5 s timeout), plus cold-imports `pycolmap` and `torch`. Meanwhile `OdmEngine.run()` has no timeout on `proc.wait()`.
- **Impact:** Slow or stalled UI health checks when Docker is hung; wedged ODM containers block the single FIFO worker forever.
- **Fix:** Cache Docker probe results briefly (e.g. 15–30 s), run one `docker info` check per probe, and add a configurable job timeout.

### M8. Unhandled exceptions in `job_detail`, `create_job`, and `georef`
- **Where:**
  - [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L151-L160) (`JobConfig` without `try/except ValueError`; no validation on `assumed_altitude_m <= 0` or non-finite floats)
  - [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L206-L225) (`json.loads` without `try/except (OSError, json.JSONDecodeError)`)
  - [georef.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/georef.py#L293) (`read_ply(paths.sfm / "sparse.ply")` without `.exists()` check)
  - [sim3.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/util/sim3.py#L95), [sim3.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/util/sim3.py#L131) (`fit_plane_ransac` without `n < 3` guard; `quat_wxyz_to_R` without zero-norm guard)
  - [ply.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/util/ply.py#L82) (`line.split()` crashes on `property list` headers; `write_ply` silently narrows `int64`/`uint16` to `float32`)
- **Impact:** Corrupted state files, bad form inputs, or edge-case point clouds produce unhandled HTTP 500s or cryptic crashes.
- **Fix:** Add explicit validation and return HTTP 400/500 with clear messages; guard math/PLY helpers against degenerate inputs.

### M9. Telemetry parsing and video-timing assumptions can silently mis-georeference
- **Where:**
  - [telemetry.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/ingest/telemetry.py#L115-L120) (falls back to `rel_alt` AGL while downstream labels it `"ellipsoidal (GPS)"`)
  - [telemetry.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/ingest/telemetry.py#L176-L180) (`num.notna().any()` breaks if a string timestamp column has one numeric entry; `dt - dt.iloc[0]` fails if row 0 is `NaT`)
  - [telemetry.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/ingest/telemetry.py#L194) (silently assumes 1 Hz if no time column exists)
  - [keyframes.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/keyframes.py#L68-L115) (assumes 30 fps if container metadata is missing; `frame_idx / fps` assumes constant frame rate, drifting on VFR clips; `cap.release()` not in `try/finally`)
  - [odm_engine.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/engines/odm_engine.py#L52) (silently swallows all EXIF GPS injection errors without warning; allows `(0.0, 0.0)` null-island coords)
- **Impact:** Subtle vertical offsets, time-drift between frames and GPS positions, or silently un-geotagged ODM images.
- **Fix:** Preserve vertical datum metadata (`abs_alt` vs `rel_alt`), emit warnings on fallback paths, reject `(0, 0)` in `odm_engine.py`, wrap `cv2.VideoCapture` in `try/finally`, and extract frame PTS via `ffprobe`/PyAV when handling VFR video.

### M10. Hardcoded CORS origin (`http://localhost:5173`)
- **Where:** [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L35)
- **Impact:** Direct browser API requests fail from `http://127.0.0.1:5173`, `localhost:5174`, or deployed origins (only works when going through Vite's dev proxy).
- **Fix:** Make allowed origins configurable via `LOGOSCARTO_CORS_ORIGINS` env var.

### M11. Frontend API error handling drops FastAPI `detail` messages on uploads
- **Where:** [client.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/api/client.ts#L91-L97)
- **Cause:** `xhr.onload` rejects with `xhr.statusText` instead of parsing `JSON.parse(xhr.responseText).detail`.
- **Impact:** Upload validation errors (400/413) show blank or generic messages in HTTP/2 or proxy setups.
- **Fix:** Parse `{ detail }` from `xhr.responseText` inside a `try/catch` before falling back to `statusText`.

### M12. Mock backend diverges from real backend behavior
- **Where:** [mock.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/api/mock.ts#L67), [mock.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/api/mock.ts#L195), [mock.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/api/mock.ts#L266), [mock.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/api/mock.ts#L275), [mock.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/api/mock.ts#L438-L469)
- **Issues:**
  - `createJob()` ignores `input.engine`, so selecting `OpenDroneMap` in mock mode still runs the 9-stage native pipeline.
  - `MOCK_HEALTH` omits `docker`.
  - `mock-bad-telemetry` claims `<3 GPS pairs` raises `ValueError`, whereas the real backend falls back gracefully to `branch = "none"`.
  - `SYNTH.mesh` uses `faces` instead of `triangles`, and mock logs say `YOLOv8x-seg` instead of `yolo11n-seg.pt`.
  - Download links and `trajectory.geojson` point to `/mock/<id>/...`, which Vite serves as `index.html` (causing JSON parse errors in `MapPanel` and broken HTML downloads).
  - `setInterval(tick, TICK_MS)` runs unconditionally at module import time even in production because `client.ts` statically imports `mock.ts`.
- **Fix:** Dynamically `import('./mock')` only when `USE_MOCKS` is true, and align mock shapes/engine behavior with the real API.

### M13. 3D viewer robustness and measurement accuracy edge cases
- **Where:**
  - [SceneCanvas.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/components/viewer/SceneCanvas.tsx#L132) (`northRad` projects `(0,0,0)` and `(0,1,0)`, which flips 180° when the origin is behind the camera)
  - [SceneCanvas.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/components/viewer/SceneCanvas.tsx#L174-L175) (`Math.max(0.35, ...)` / `Math.max(0.3, ...)` yields oversized markers and sloppy raycast snapping on small unscaled or high-density scenes)
  - [SceneCanvas.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/components/viewer/SceneCanvas.tsx#L253-L269) (`memo` comparator omits `meta` and callbacks)
  - [ViewerHost.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/components/viewer/ViewerHost.tsx#L175-L195) (both `PointCloud` and `MeshModel` share one `ErrorBoundary`/`Suspense`, so a missing `web/mesh.ply` crashes the entire viewer instead of showing the point cloud)
  - [MeasureLayer.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/components/viewer/MeasureLayer.tsx#L19), [MeasureLayer.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/components/viewer/MeasureLayer.tsx#L32) (`distanceFactor={220}` scales labels poorly on very small/large models; markers/lines still use `#22d3ee` cyan instead of the neutral monochrome palette)
  - [measure.ts](file:///c:/Users/WIN11/LogosCarto/frontend/src/lib/measure.ts#L50-L60) (spherical tangent approximation instead of ellipsoidal WGS84; 2D planar polygon area only, no slope/3D area or self-intersection warning)
- **Fix:** Separate error boundaries for cloud/mesh, compute compass heading from camera direction projected onto ENU XY, remove hard minimum floors on `markerRadius`/`pointThreshold`, and document/label 2D planar area.

### M14. Single-threaded FIFO queue and missing UI controls for backend features
- **Where:** [jobs.py](file:///c:/Users/WIN11/LogosCarto/backend/api/jobs.py#L86-L170), [main.py](file:///c:/Users/WIN11/LogosCarto/backend/api/main.py#L118-L126), [NewJob.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/pages/NewJob.tsx)
- **Issues:** One long 4K job blocks every queued job indefinitely; `recover_on_startup()` is called after `start_worker()`. The API/UI do not expose `hfov_deg` or ODM quality/remesh options (`feature_quality`, `pc_quality`, `mesh_size`, `mesh_octree_depth`, `rerun_from`) despite being advertised in `README.md`.
- **Fix:** Document the single-worker limitation or add configurable concurrency; expose optional advanced fields (`hfov_deg`, ODM overrides) in `POST /api/jobs` and `NewJob.tsx`.

---

## Low

### L1. No `LICENSE` file in repository
- The repository is derived from GeoRecon with no `LICENSE` file present. Clarify upstream licensing terms before redistribution.

### L2. Unpinned Python dependencies & implicit PyTorch install
- **Where:** [requirements.txt](file:///c:/Users/WIN11/LogosCarto/backend/requirements.txt)
- Every dependency is unpinned (`pycolmap`, `numpy`, `pydantic`, `trimesh`, `ultralytics`, `rasterio`, etc.). Upstream major releases (especially `pycolmap` API breaks between versions) can break installs. `torch` is only pulled transitively via `ultralytics` (often installing CPU-only wheels on GPU machines).
- **Fix:** Pin tested versions (or add a lockfile) and document GPU PyTorch installation explicitly.

### L3. No CI/CD workflow, Dockerfile, or frontend automated tests
- There is no `.github/workflows/`, `Dockerfile`, `docker-compose.yml`, `pyproject.toml`, or frontend test suite (Vitest/Playwright).

### L4. Large unsplit production JS bundle
- `npm run build` outputs a single `1.47 MB` JS bundle (`415 kB` gzipped), triggering Vite's >500 kB chunk warning. Three.js, Leaflet, and `mock.ts`/`mockSite.ts` are all eagerly bundled into the main chunk.
- **Fix:** Lazy-load `ViewerHost`, `MapPanel`, and `mock.ts` via dynamic `import()`.

### L5. Documentation drift across `README.md`, `claude.md`, and `frontend/README.md`
- [README.md](file:///c:/Users/WIN11/LogosCarto/README.md):
  - Mentions elevation profile tools and wireframe overlays (not implemented in the viewer).
  - Says `YOLOv8` masking (`config.py:92` defaults to `yolo11n-seg.pt`).
  - Says `accurate` uses `2000px/4K`, `8192px texture atlas`, and `Poisson depth 12` (`config.py` uses `3840`, native Poisson `11`, ODM octree `12`, and passes no `--texturing-size` flag).
  - Lists `.mp4, .mov` input only (backend and UI also accept `.mkv, .avi`).
- [claude.md](file:///c:/Users/WIN11/LogosCarto/claude.md): Still references non-existent `ingest/video.py`, `frame_long_side=2000`, `data/samples/tiny/`, and omits the `odm` engine and `/cancel` endpoint.
- [frontend/README.md](file:///c:/Users/WIN11/LogosCarto/frontend/README.md): Still claims the backend API doesn't exist yet, `.env.development` defaults to mocks (`1`), and 3D/Measure/Map tabs are placeholders.

### L6. Stray empty root `package-lock.json`
- An untracked root [package-lock.json](file:///c:/Users/WIN11/LogosCarto/package-lock.json) with `"packages": {}` exists with no root `package.json`. Safe to delete.

### L7. Unused scaffold asset & minor code duplication
- [frontend/public/icons.svg](file:///c:/Users/WIN11/LogosCarto/frontend/public/icons.svg) is an unused Vite starter asset.
- `VALID_ODM_QUALITIES` is duplicated in [config.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/config.py#L170) (no longer duplicated in `odm_engine.py`, which now imports it from `config.py`).
- `odm_engine.py` has unused imports (`os`, `numpy`).

### L8. Native `<input type="file">` displays rejected filenames after validation error
- **Where:** [FileDrop.tsx](file:///c:/Users/WIN11/LogosCarto/frontend/src/components/FileDrop.tsx#L38-L45)
- **Cause:** When a user selects an unsupported file type or oversized file, React sets `file` state to `null` and shows an error, but the uncontrolled native file input keeps displaying the rejected filename.
- **Fix:** Clear `e.target.value = ''` when validation fails.

### L9. `config.py` `resolved_odm` treats explicit `keyframes.max_time_gap_s=0.0` as unset
- **Where:** [config.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/config.py#L277)
- **Cause:** Checks `self.keyframes.max_time_gap_s > 0.0`, so setting `0.0` to disable forced interval sampling for ODM silently reverts to `1.0`.

### L10. `dense.py` wastes I/O and retries indiscriminately
- **Where:** [dense.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/dense.py#L184-L191), [dense.py](file:///c:/Users/WIN11/LogosCarto/backend/logoscarto/stages/dense.py#L214)
- Re-reads `dense_fused` from disk immediately after writing it just to compute `points_per_m2`, and catches *any* `RuntimeError` from `patch_match_stereo` (even missing binary/disk full) to trigger a 0.75× retry without clearing partial depth maps.
