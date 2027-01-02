"""OpenDroneMap (ODM) reconstruction engine using Docker."""

from __future__ import annotations

import csv
import logging
import math
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import numpy as np
from PIL import ExifTags, Image

from logoscarto.config import VALID_ODM_QUALITIES, VALID_ODM_RERUN_STAGES, settings
from logoscarto.engines.base import ReconstructionEngine
from logoscarto.engines.odm_preflight import ensure_docker_ready

if TYPE_CHECKING:
    from logoscarto.pipeline import StageContext

log = logging.getLogger(__name__)

# Regex for capturing high-level progress stages from ODM stdout
_STAGE_RE = re.compile(r"\[INFO\]\s+Running\s+(ODM\s+[\w\s]+Stage)", re.IGNORECASE)


def _dec_to_dms_rational(deg_float: float):
    """Convert float degrees into ((degrees, 1), (minutes, 1), (seconds*1000, 1000))."""
    deg = abs(float(deg_float))
    d = int(deg)
    m_float = (deg - d) * 60.0
    m = int(m_float)
    s_float = (m_float - m) * 60.0
    s_int = int(round(s_float * 1000))
    return ((d, 1), (m, 1), (s_int, 1000))


def _inject_exif_gps(src_jpg: Path, dst_jpg: Path, lat: float, lon: float, alt: float) -> None:
    """Copy src_jpg to dst_jpg with standard EXIF GPS tags injected."""
    try:
        with Image.open(src_jpg) as img:
            exif = img.getexif()
            gps_ifd = exif.get_ifd(ExifTags.IFD.GPSInfo)
            gps_ifd[ExifTags.GPS.GPSLatitudeRef] = "N" if lat >= 0 else "S"
            gps_ifd[ExifTags.GPS.GPSLatitude] = _dec_to_dms_rational(lat)
            gps_ifd[ExifTags.GPS.GPSLongitudeRef] = "E" if lon >= 0 else "W"
            gps_ifd[ExifTags.GPS.GPSLongitude] = _dec_to_dms_rational(lon)
            gps_ifd[ExifTags.GPS.GPSAltitudeRef] = b"\x00" if alt >= 0 else b"\x01"
            gps_ifd[ExifTags.GPS.GPSAltitude] = (int(round(abs(alt) * 1000)), 1000)
            img.save(dst_jpg, quality=95, exif=exif)
    except Exception as exc:
        log.warning("EXIF GPS injection failed for %s (%s); copying frame without GPS tags", src_jpg.name, exc)
        shutil.copy2(src_jpg, dst_jpg)


def validate_odm_cfg(odm_cfg: Optional[Any]) -> None:
    """Validate ODM configuration values before constructing commands."""
    if not odm_cfg:
        return
    fq = getattr(odm_cfg, "feature_quality", None)
    if fq is not None:
        if not isinstance(fq, str) or fq.strip().lower() not in VALID_ODM_QUALITIES:
            raise ValueError(
                f"invalid feature_quality {fq!r}; choose from {sorted(VALID_ODM_QUALITIES)}"
            )
    pq = getattr(odm_cfg, "pc_quality", None)
    if pq is not None:
        if not isinstance(pq, str) or pq.strip().lower() not in VALID_ODM_QUALITIES:
            raise ValueError(
                f"invalid pc_quality {pq!r}; choose from {sorted(VALID_ODM_QUALITIES)}"
            )
    ms = getattr(odm_cfg, "mesh_size", None)
    if ms is not None:
        if not isinstance(ms, int) or ms <= 0:
            raise ValueError(f"invalid mesh_size {ms!r}; must be a positive integer")
    mod = getattr(odm_cfg, "mesh_octree_depth", None)
    if mod is not None:
        if not isinstance(mod, int) or not (1 <= mod <= 14):
            raise ValueError(
                f"invalid mesh_octree_depth {mod!r}; must be an integer between 1 and 14"
            )
    mtg = getattr(odm_cfg, "max_time_gap_s", None)
    if mtg is not None:
        if not isinstance(mtg, (int, float)) or mtg < 0:
            raise ValueError(f"invalid max_time_gap_s {mtg!r}; must be >= 0")
    rf = getattr(odm_cfg, "rerun_from", None)
    if rf is not None:
        if not isinstance(rf, str) or rf.strip().lower() not in VALID_ODM_RERUN_STAGES:
            raise ValueError(
                f"invalid rerun_from {rf!r}; choose from {sorted(VALID_ODM_RERUN_STAGES)}"
            )


class OdmEngine(ReconstructionEngine):
    """Executes photogrammetry through OpenDroneMap running inside Docker."""

    def __init__(self, docker_image: Optional[str] = None, use_gpu: Optional[bool] = None) -> None:
        self.use_gpu = settings.odm_use_gpu if use_gpu is None else bool(use_gpu)
        if docker_image:
            self.docker_image = docker_image
        else:
            self.docker_image = (
                settings.odm_gpu_image if self.use_gpu else settings.odm_image
            )

    def prepare_workspace(self, ctx: StageContext) -> tuple[Path, int]:
        """Create odm/images, inject EXIF into copied keyframes, and write geo.txt."""
        paths = ctx.paths
        odm_dir = paths.root / "odm"
        odm_images = odm_dir / "images"
        if odm_images.exists():
            shutil.rmtree(odm_images)
        odm_images.mkdir(parents=True, exist_ok=True)

        frames_csv = paths.frames_csv
        frames_data = []
        if frames_csv.exists():
            with open(frames_csv, newline="", encoding="utf-8") as fh:
                frames_data = list(csv.DictReader(fh))

        geo_lines = ["EPSG:4326"]
        count = 0

        for r in frames_data:
            name = r["name"]
            src_path = paths.frames / name
            if not src_path.exists():
                continue
            dst_path = odm_images / name

            lat_val = r.get("lat")
            lon_val = r.get("lon")
            alt_val = r.get("alt")

            try:
                lat_f = float(lat_val) if lat_val not in (None, "") else float("nan")
                lon_f = float(lon_val) if lon_val not in (None, "") else float("nan")
            except (TypeError, ValueError):
                lat_f = lon_f = float("nan")

            has_gps = (
                math.isfinite(lat_f)
                and math.isfinite(lon_f)
                and not (lat_f == 0.0 and lon_f == 0.0)
            )

            if has_gps:
                lat, lon = lat_f, lon_f
                try:
                    alt = float(alt_val) if alt_val not in (None, "") else 0.0
                    if not math.isfinite(alt):
                        alt = 0.0
                except (TypeError, ValueError):
                    alt = 0.0
                _inject_exif_gps(src_path, dst_path, lat, lon, alt)
                # geo.txt format: image_name lon(X) lat(Y) alt(Z)
                geo_lines.append(f"{name} {lon:.8f} {lat:.8f} {alt:.3f}")
            else:
                shutil.copy2(src_path, dst_path)
            count += 1

        if len(geo_lines) > 1:
            (odm_dir / "geo.txt").write_text("\n".join(geo_lines) + "\n", encoding="utf-8")
            ctx.log.info("Wrote %d georeferenced frames to odm/geo.txt", len(geo_lines) - 1)
        else:
            (odm_dir / "geo.txt").unlink(missing_ok=True)

        return odm_dir, count

    def build_docker_cmd(
        self,
        odm_dir: Path,
        container_name: str,
        odm_cfg: Optional[Any] = None,
    ) -> list[str]:
        """Construct the official ODM Docker command line."""
        validate_odm_cfg(odm_cfg)
        # Mount host workspace as /datasets/code inside the container
        mount_path = odm_dir.resolve().as_posix()

        cmd = [
            "docker",
            "run",
            "--rm",
            "--name",
            container_name,
            "-v",
            f"{mount_path}:/datasets/code",
        ]

        if self.use_gpu:
            cmd.extend(["--gpus", "all"])

        cmd.extend([
            self.docker_image,
            "--project-path",
            "/datasets",
            "code",
            "--dsm",
            "--pc-las",
            "--auto-boundary",
            "--build-overviews",
        ])

        if odm_cfg:
            fq = getattr(odm_cfg, "feature_quality", None)
            if fq:
                cmd.extend(["--feature-quality", str(fq)])
            pq = getattr(odm_cfg, "pc_quality", None)
            if pq:
                cmd.extend(["--pc-quality", str(pq)])
            ms = getattr(odm_cfg, "mesh_size", None)
            if ms:
                cmd.extend(["--mesh-size", str(ms)])
            mod = getattr(odm_cfg, "mesh_octree_depth", None)
            if mod:
                cmd.extend(["--mesh-octree-depth", str(mod)])
            rf = getattr(odm_cfg, "rerun_from", None)
            if rf:
                cmd.extend(["--rerun-from", rf.strip().lower()])

        if (odm_dir / "geo.txt").exists():
            cmd.extend(["--geo", "/datasets/code/geo.txt"])

        return cmd

    def run(self, ctx: StageContext) -> dict:
        paths = ctx.paths
        job_id = ctx.job_id
        container_name = f"logoscarto_odm_{job_id}"

        # 1. Preflight checks
        ensure_docker_ready(self.docker_image, use_gpu=self.use_gpu)

        # 2. Prepare workspace
        odm_dir, image_count = self.prepare_workspace(ctx)
        if image_count == 0:
            raise RuntimeError(f"No keyframes found in {paths.frames} for ODM reconstruction")

        ctx.log.info(
            "Prepared ODM workspace with %d images in %s",
            image_count,
            odm_dir,
        )

        # 3. Build command
        odm_cfg = getattr(ctx.cfg, "resolved_odm", None) if hasattr(ctx, "cfg") else None
        if odm_cfg and getattr(odm_cfg, "rerun_from", None) == "odm_meshing":
            if not (odm_dir / "opensfm").exists():
                ctx.warn(
                    "ODM rerun-from odm_meshing requested, but opensfm directory does not exist in workspace; running full pipeline instead"
                )
                odm_cfg = odm_cfg.model_copy(update={"rerun_from": None})
            else:
                ctx.log.info("ODM rerun requested from stage: %s (reusing existing OpenSfM artifacts)", odm_cfg.rerun_from)

        cmd = self.build_docker_cmd(odm_dir, container_name, odm_cfg=odm_cfg)
        ctx.log.info("Executing ODM via Docker: %s", " ".join(cmd))

        # 4. Stream subprocess execution
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            encoding="utf-8",
            errors="replace",
        )

        detected_stages = []
        timeout_s = float(getattr(settings, "odm_timeout_s", 0.0) or 0.0)
        timed_out = threading.Event()
        timer: Optional[threading.Timer] = None

        def _on_timeout() -> None:
            timed_out.set()
            ctx.log.error("ODM exceeded timeout of %.0fs; stopping container %s", timeout_s, container_name)
            try:
                subprocess.run(["docker", "stop", "-t", "2", container_name], capture_output=True, check=False, timeout=10)
                subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, check=False, timeout=10)
            except (FileNotFoundError, subprocess.SubprocessError, OSError):
                pass
            try:
                proc.kill()
            except OSError:
                pass

        if timeout_s > 0:
            timer = threading.Timer(timeout_s, _on_timeout)
            timer.daemon = True
            timer.start()

        try:
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    ctx.log.info("[ODM] %s", line)

                    m = _STAGE_RE.search(line)
                    if m:
                        stage_name = m.group(1).strip()
                        detected_stages.append(stage_name)
                        ctx.log.info("ODM stage detected: %s", stage_name)

            ret = proc.wait()
            if timed_out.is_set():
                raise TimeoutError(f"OpenDroneMap Docker process timed out after {timeout_s:.0f}s")
            if ret != 0:
                raise RuntimeError(
                    f"OpenDroneMap Docker process exited with error code {ret}. "
                    f"Check job log for details."
                )
        except Exception:
            # On exception or interrupt, clean up container
            try:
                subprocess.run(["docker", "stop", "-t", "2", container_name], capture_output=True, check=False, timeout=10)
                subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, check=False, timeout=10)
            except (FileNotFoundError, subprocess.SubprocessError, OSError):
                pass
            raise
        finally:
            if timer is not None:
                timer.cancel()
            # Guarantee container removal
            try:
                subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, check=False, timeout=10)
            except (FileNotFoundError, subprocess.SubprocessError, OSError):
                pass

        return {
            "engine": "odm",
            "docker_image": self.docker_image,
            "images": image_count,
            "gpu": self.use_gpu,
            "detected_stages": detected_stages,
        }


def odm_stage_run(ctx: StageContext) -> dict:
    """Stage runner entry point for pipeline.py."""
    cfg = ctx.cfg
    custom_img = getattr(cfg, "odm_image", None)
    engine = OdmEngine(docker_image=custom_img)
    return engine.run(ctx)
