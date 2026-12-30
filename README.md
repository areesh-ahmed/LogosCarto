<div align="center">

<!-- Add your logo here once you've picked one
<img src="docs/logo.png" width="360" alt="LogosCarto">
-->

# LogosCarto

**Turn a single-pass drone video into a 3D model, georeferenced when you have telemetry.**

![Python](https://img.shields.io/badge/Python-3.10--3.13-3776AB?logo=python&logoColor=white)
![Node](https://img.shields.io/badge/Node-18%2B-5FA04E?logo=nodedotjs&logoColor=white)
![React](https://img.shields.io/badge/Frontend-React-61DAFB?logo=react&logoColor=black)
![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688?logo=fastapi&logoColor=white)
![ODM](https://img.shields.io/badge/OpenDroneMap-3.6.2-2496ED?logo=docker&logoColor=white)

[Overview](#overview) · [Quick start](#quick-start) · [Run](#run) · [CLI](#cli) · [Troubleshooting](#troubleshooting)

</div>

<!-- Add screenshots to docs/, then remove these comment lines
<p align="center">
  <img src="docs/new-job.png" width="48%" alt="New job page">
  <img src="docs/viewer.png" width="48%" alt="3D viewer">
</p>
-->

---

## Overview

LogosCarto takes an oblique or nadir drone video and produces a 3D reconstruction and map outputs.

```mermaid
flowchart LR
    A[Drone video] --> C[Keyframes]
    B[Telemetry, optional] --> C
    C --> D{Engine}
    D -->|odm| E[OpenDroneMap]
    D -->|logoscarto| F[pycolmap + COLMAP]
    E --> G[Outputs]
    F --> G
    G --> H[Web viewer]
```

**Input:** 1080p or 4K drone video (`.mp4`, `.mov`) and optional telemetry (DJI `.SRT` or timestamped CSV).

### Outputs

| Type | Files |
| :--- | :--- |
| Point cloud | `pointcloud.las` (ASPRS), `pointcloud.ply` (binary) |
| 3D mesh | `mesh.obj` with material atlases, `model.glb` (glTF 2.0) |
| Rasters | `dsm.tif` (surface model), `color.tif` (orthophoto), both GeoTIFF |
| Web viewer | Distance, area, height and elevation profile tools, wireframe and point cloud overlays, 2D flight path |

---

## Features

### Two engines

| Engine | Flag | What it does |
| :--- | :--- | :--- |
| OpenDroneMap 3.6.2 (Docker) | `odm` | Structure-from-motion, dense stereo, Poisson meshing, texturing, DSM and orthophoto |
| Native (pycolmap + COLMAP) | `logoscarto` | Incremental SfM on GPU or CPU, YOLOv8 masking of moving people and vehicles, Sim(3) georeferencing |

### Presets

| Preset | Use it for | Settings |
| :--- | :--- | :--- |
| `fast` | Quick checks | 1280px frames, fast meshing |
| `balanced` | Normal runs | 1600px frames, Poisson depth 11, 600k vertices |
| `accurate` | Best quality | 2000px/4K frames, Poisson depth 12, 800k vertices, 8192px texture atlas |

### Smart remeshing

Change mesh depth and vertex count in about 5 to 9 minutes. It reuses the existing features and dense cloud, so you skip 40+ minutes of matching. See the last command in [CLI](#cli).

### Georeferencing

- **With continuous GPS telemetry:** coordinates are converted to local ENU (metres) and projected to UTM.
- **Without telemetry:** the model stays in an unscaled local space (`georeferenced: false`, `scale_source: "unscaled"`).

### Tech stack

React, Vite, TypeScript, Tailwind CSS, Three.js, React Three Fiber, Drei, React-Leaflet, FastAPI.

---

## Requirements

| Component | Minimum | Recommended | Notes |
| :--- | :--- | :--- | :--- |
| OS | Windows 10/11, Ubuntu 22.04+, macOS | Windows 11 or Ubuntu 22.04 | Tested on Windows 11 and Linux |
| Python | 3.10 to 3.13 | 3.13 | `python --version` |
| Node.js | 18+ | 20+ LTS | `node --version` |
| Docker Desktop | 4.25+ | Latest | Needed for the ODM engine |
| RAM | 8 GB | 16 GB+ | 12 GB+ allocated to Docker |
| Storage | 15 GB free | 30 GB+ SSD | Docker images and job folders |
| GPU | Not required | NVIDIA with CUDA 12 | Faster SIFT matching |

---

## Quick start

### 1. Clone

```bash
git clone https://github.com/areesh-ahmed/LogosCarto.git
cd LogosCarto
```

### 2. Backend

<details open>
<summary><b>Windows (PowerShell)</b></summary>

```powershell
python -m venv .venv

# If PowerShell blocks scripts, run this first:
# Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned

.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r backend/requirements.txt
```

</details>

<details>
<summary><b>Linux / macOS</b></summary>

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r backend/requirements.txt
```

</details>

### 3. Docker (for the ODM engine)

Recommended for high-detail aerial scans.

1. Install and open [Docker Desktop](https://www.docker.com/products/docker-desktop/). On Windows, enable the WSL 2 backend.
2. Go to **Settings → Resources** and give Docker at least 8 GB of memory (12 GB+ recommended).
3. Pull the image:

```bash
docker pull opendronemap/odm:3.6.2
```

### 4. Frontend

```bash
cd frontend
npm install
cd ..
```

---

## Run

You need two terminals.

> [!IMPORTANT]
> Start the backend from inside `backend/` (or set `PYTHONPATH=backend`), with the virtual environment active.

**Terminal 1: API**

```bash
cd backend
uvicorn api.main:app --reload --port 8000
```

**Terminal 2: web UI**

```bash
cd frontend
npm run dev
```

| Service | URL |
| :--- | :--- |
| Web UI | http://localhost:5173 |
| API | http://localhost:8000 |
| API docs (Swagger) | http://localhost:8000/docs |

Open the web UI, create a job, upload your video (and `.SRT` if you have it), pick an engine and preset, then view the 3D model in the browser.

---

## CLI

Run from `backend/` with the virtual environment active.

```bash
# ODM, balanced preset
python -m logoscarto.cli run --job survey_01 --video "path/to/drone_video.mp4" --engine odm --preset balanced

# With DJI telemetry (metric, georeferenced output)
python -m logoscarto.cli run --job survey_gps --video "path/to/video.mp4" --telemetry "path/to/video.SRT" --engine odm --preset balanced

# High-quality 4K run
python -m logoscarto.cli run --job survey_4k --video "path/to/video.mp4" --engine odm --preset accurate

# Remesh an existing job without redoing SfM
python -m logoscarto.cli run --job survey_4k --force-from odm --set preset=accurate --set odm.rerun_from=odm_meshing
```

---

## Tests

```bash
# from the repo root
python -m pytest backend/tests

# or from backend/
cd backend
pytest
```

All 151 unit and integration tests should pass.

---

## Project layout

<details>
<summary><b>Folder structure</b></summary>

```
LogosCarto/
├── backend/
│   ├── api/
│   │   ├── main.py              # FastAPI app and REST endpoints
│   │   └── jobs.py              # Background job runner, queue and worker
│   ├── logoscarto/
│   │   ├── config.py            # Pydantic config schemas and presets
│   │   ├── pipeline.py          # Stage runner and metrics
│   │   ├── cli.py               # Command line interface
│   │   ├── engines/
│   │   │   ├── odm_engine.py    # OpenDroneMap Docker orchestrator
│   │   │   └── normalize.py     # Converts ODM results to LogosCarto outputs
│   │   ├── ingest/              # Video decoding and SRT/CSV parsers
│   │   ├── stages/              # Keyframes, masking, SfM, dense, meshing
│   │   └── util/                # Geometry, Sim(3), pyproj, PLY I/O
│   ├── tests/                   # Automated tests
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── components/viewer/   # 3D viewer (Three.js / React Three Fiber)
│   │   ├── components/measure/  # Measurement tools
│   │   ├── components/map/      # Leaflet 2D map
│   │   ├── pages/               # JobDetail, JobList, NewJob
│   │   └── api/                 # API client and types
│   ├── package.json
│   └── vite.config.ts
├── scripts/                     # Inspection and fixture scripts
├── .gitignore
└── README.md
```

</details>

<details>
<summary><b>What each job folder contains</b></summary>

```
jobs/<job_id>/
├── input/             # Uploaded video and telemetry
├── frames/            # Keyframes, with blurry and hover frames suppressed
├── odm/               # ODM workspace (OpenSfM, dense MVS, meshing)
├── outputs/
│   ├── mesh.obj       # Textured mesh and material atlases
│   ├── model.glb      # Binary glTF model
│   ├── pointcloud.las
│   ├── pointcloud.ply
│   ├── dsm.tif
│   ├── color.tif
│   └── web/           # Browser-ready assets
│       ├── mesh.ply   # Vertex-coloured mesh
│       ├── model.glb
│       └── meta.json  # Bounding box, point count, units, georeferencing
├── report/
│   └── metrics.json   # Stage timings, reprojection errors, counts
├── status.json        # Live state and progress
└── log.txt
```

</details>

---

## Troubleshooting

<details>
<summary><code>ModuleNotFoundError: No module named 'logoscarto'</code></summary>

Python is looking in the wrong folder. Either `cd backend` first, or set the path:

- Windows: `$env:PYTHONPATH="backend"`
- Linux/macOS: `export PYTHONPATH=backend`

</details>

<details>
<summary><code>Docker is not running</code> or <code>logoscarto_odm_&lt;id&gt; error</code></summary>

- Check that Docker Desktop is running.
- On Windows, check that WSL 2 is active: `wsl -l -v`
- Check the image is there: `docker images` should list `opendronemap/odm:3.6.2`.

</details>

<details>
<summary>PowerShell says running scripts is disabled</summary>

Run this in PowerShell:

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

</details>

<details>
<summary>Out of memory during meshing</summary>

For large 4K videos on `accurate`, raise Docker memory to 12 GB+ under **Settings → Resources**, or use `balanced` or `fast`.

</details>

---

## Credits

LogosCarto is derived from the GeoRecon codebase and built on OpenDroneMap, COLMAP, OpenSfM, Three.js and FastAPI.