"""Normalization layer: convert OpenDroneMap outputs into LogosCarto deliverable contract."""

from __future__ import annotations

import csv
import json
import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import numpy as np
from pyproj import Transformer

from logoscarto.util import geo
from logoscarto.util.ply import write_ply

if TYPE_CHECKING:
    from logoscarto.pipeline import StageContext

log = logging.getLogger(__name__)
WEB_MAX_POINTS = 1_500_000


def _voxel_downsample(xyz: np.ndarray, cols: dict, voxel: float):
    key = np.floor(xyz / voxel).astype(np.int64)
    _, idx = np.unique(key, axis=0, return_index=True)
    idx.sort()
    return xyz[idx], {k: v[idx] for k, v in cols.items()}


def establish_origin(ctx: StageContext) -> Optional[dict]:
    """Ensure georef/origin.json exists using the first keyframe GPS fix from frames.csv.
    If telemetry is absent or contains no valid GPS fixes, returns None and does not write origin.json."""
    paths = ctx.paths
    if paths.georef_origin.exists():
        try:
            orig = json.loads(paths.georef_origin.read_text(encoding="utf-8"))
            if orig.get("lat") and orig.get("lon") and (float(orig["lat"]) != 0.0 or float(orig["lon"]) != 0.0):
                return orig
        except Exception:
            pass

    origin = None
    if paths.frames_csv.exists():
        with open(paths.frames_csv, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lat_str = r.get("lat")
                lon_str = r.get("lon")
                if lat_str and lon_str and lat_str != "" and lon_str != "":
                    try:
                        lat = float(lat_str)
                        lon = float(lon_str)
                        if not (np.isfinite(lat) and np.isfinite(lon)):
                            continue
                        if lat == 0.0 and lon == 0.0:
                            continue
                        alt = float(r.get("alt") or 0.0)
                        epsg = geo.utm_epsg(lat, lon)
                        origin = {"lat": lat, "lon": lon, "alt": alt, "utm_epsg": epsg}
                        break
                    except (ValueError, TypeError):
                        continue

    if origin is not None:
        paths.georef.mkdir(parents=True, exist_ok=True)
        paths.georef_origin.write_text(json.dumps(origin, indent=2), encoding="utf-8")
    elif paths.georef_origin.exists():
        try:
            paths.georef_origin.unlink(missing_ok=True)
        except Exception:
            pass

    return origin


def normalize_pointcloud(odm_dir: Path, paths, origin: Optional[dict], log) -> tuple[Optional[int], Optional[list], float]:
    """Convert ODM point cloud -> outputs/pointcloud.ply, pointcloud.las, and web assets.

    When origin is None (no telemetry), coordinates remain strictly in ODM's local Cartesian space
    and are NEVER transformed through UTM -> WGS84 -> ENU.
    """
    odm_geo = odm_dir / "odm_georeferencing"
    las_candidates = [
        odm_geo / "odm_georeferenced_model.las",
        odm_geo / "odm_georeferenced_model.laz",
    ]
    las_path = next((p for p in las_candidates if p.exists()), None)
    if not las_path:
        log.warning("normalize: no ODM LAS/LAZ point cloud found in %s", odm_geo)
        return None, None, 0.05

    try:
        import laspy

        las = laspy.read(str(las_path))
        x = np.asarray(las.x, dtype=float)
        y = np.asarray(las.y, dtype=float)
        z = np.asarray(las.z, dtype=float)
        n_points = len(x)
        if n_points == 0:
            return 0, None, 0.05

        has_gps = origin is not None and origin.get("lat") is not None and origin.get("lon") is not None

        if has_gps:
            # Parse CRS from LAS header or default to origin utm_epsg
            epsg = int(origin.get("utm_epsg", 32643))
            try:
                crs = las.header.parse_crs()
                if crs is not None and crs.to_epsg():
                    epsg = int(crs.to_epsg())
            except Exception:
                pass

            # 1. UTM (x, y) -> WGS84 (lon, lat)
            tr = Transformer.from_crs(epsg, 4326, always_xy=True)
            lons, lats = tr.transform(x, y)

            # 2. WGS84 (lat, lon, alt) -> Local ENU (E, N, U) metres
            E, N, U = geo.wgs84_to_enu(lats, lons, z, origin)
            xyz_enu = np.column_stack([E, N, U])
        else:
            # NO-GPS: strictly preserve ODM/local reconstruction Cartesian coordinates!
            # Never run local XYZ through a UTM -> WGS84 transformation.
            xyz_enu = np.column_stack([x, y, z])

        # Verify finite coordinates
        finite_mask = np.all(np.isfinite(xyz_enu), axis=1)
        if not np.all(finite_mask):
            xyz_enu = xyz_enu[finite_mask]
            n_points = len(xyz_enu)

        # Colors: detect if 16-bit (0-65535) or already 8-bit (0-255)
        try:
            r_raw = np.asarray(las.red)
            g_raw = np.asarray(las.green)
            b_raw = np.asarray(las.blue)
            is_16bit = bool(r_raw.max() > 255 or g_raw.max() > 255 or b_raw.max() > 255)
            if is_16bit:
                r8 = (r_raw >> 8).astype(np.uint8)
                g8 = (g_raw >> 8).astype(np.uint8)
                b8 = (b_raw >> 8).astype(np.uint8)
            else:
                r8 = np.clip(r_raw, 0, 255).astype(np.uint8)
                g8 = np.clip(g_raw, 0, 255).astype(np.uint8)
                b8 = np.clip(b_raw, 0, 255).astype(np.uint8)
            if not np.all(finite_mask):
                r8, g8, b8 = r8[finite_mask], g8[finite_mask], b8[finite_mask]
        except (AttributeError, KeyError):
            r8 = np.full(n_points, 200, dtype=np.uint8)
            g8 = np.full(n_points, 200, dtype=np.uint8)
            b8 = np.full(n_points, 200, dtype=np.uint8)

        # Write outputs/pointcloud.ply in local coordinates
        write_ply(
            paths.outputs / "pointcloud.ply",
            xyz_enu.astype(np.float32),
            {"red": r8, "green": g8, "blue": b8},
        )

        # Copy or write LAS to outputs/pointcloud.las
        out_las = paths.outputs / "pointcloud.las"
        if las_path.suffix.lower() == ".las":
            shutil.copy2(las_path, out_las)
        else:
            # Re-write uncompressed standard LAS for universal tooling
            las.write(str(out_las))

        # Downsampled web asset for browser viewer
        orig_cols = {"red": r8, "green": g8, "blue": b8}
        w_xyz = xyz_enu
        w_cols = orig_cols
        if len(w_xyz) > WEB_MAX_POINTS:
            voxel = 0.1
            while len(w_xyz) > WEB_MAX_POINTS:
                w_xyz, w_cols = _voxel_downsample(xyz_enu, orig_cols, voxel)
                voxel *= 1.4

        write_ply(
            paths.outputs_web / "pointcloud.ply",
            w_xyz.astype(np.float32),
            w_cols,
        )

        lo = xyz_enu.min(axis=0).round(3).tolist()
        hi = xyz_enu.max(axis=0).round(3).tolist()
        bbox = [lo, hi]

        # Estimate median spacing via scipy k=1 NN
        med_sp = 0.05
        if len(xyz_enu) >= 64:
            try:
                from scipy.spatial import cKDTree

                sample = xyz_enu[np.random.default_rng(0).choice(len(xyz_enu), size=min(1024, len(xyz_enu)), replace=False)]
                tree = cKDTree(sample)
                dists, _ = tree.query(sample, k=[2])
                med_sp = float(np.median(dists))
            except Exception:
                pass

        return n_points, bbox, med_sp

    except Exception as exc:
        log.warning("normalize: pointcloud conversion failed: %s", exc)
        return None, None, 0.05


def normalize_mesh(odm_dir: Path, paths, log) -> tuple[Optional[int], Optional[int], Optional[list]]:
    """Convert ODM textured OBJ -> outputs/mesh.obj, model.glb, and web/mesh.ply.

    Supports both trimesh.Trimesh and multi-material trimesh.Scene outputs.
    Strictly verifies geometry count, vertex count, face count, finite coordinates,
    and non-zero triangles before export.
    Returns (triangles_count, vertices_count, bbox).
    """
    odm_texturing = odm_dir / "odm_texturing"
    candidates = [
        odm_texturing / "odm_textured_model.obj",
        odm_texturing / "odm_textured_model_geo.obj",
    ]
    obj_path = next((p for p in candidates if p.exists()), None)
    if not obj_path:
        log.warning("normalize: no OBJ mesh found in %s", odm_texturing)
        return None, None, None

    try:
        import trimesh

        # Load OBJ without lossy processing
        mesh = trimesh.load(str(obj_path), process=False)

        if isinstance(mesh, trimesh.Scene):
            geom_count = len(mesh.geometry)
            if geom_count == 0:
                raise ValueError(f"ODM OBJ scene in {obj_path} contains 0 geometries")
            # Convert Scene into a single consolidated Trimesh
            geom = mesh.to_geometry()
            if isinstance(geom, trimesh.Scene):
                geoms = [
                    g for g in geom.geometry.values()
                    if isinstance(g, trimesh.Trimesh) and len(g.vertices) > 0
                ]
                geom = trimesh.util.concatenate(geoms)
        elif isinstance(mesh, trimesh.Trimesh):
            geom_count = 1
            geom = mesh
        else:
            raise TypeError(f"unexpected mesh type loaded from {obj_path}: {type(mesh)}")

        # Verification:
        # - verify geometry count
        # - verify vertices > 0
        # - verify faces > 0
        # - verify finite coordinates
        # - verify non-zero triangle count
        n_verts = len(geom.vertices) if hasattr(geom, "vertices") else 0
        n_faces = len(geom.faces) if hasattr(geom, "faces") else 0

        if geom_count == 0:
            raise ValueError("converted mesh has 0 geometries")
        if n_verts == 0:
            raise ValueError("converted mesh has 0 vertices")
        if n_faces == 0:
            raise ValueError("converted mesh has 0 faces")
        if not np.all(np.isfinite(geom.vertices)):
            raise ValueError("converted mesh contains non-finite vertex coordinates")

        tri_count = int(n_faces)
        vert_count = int(n_verts)
        bounds = geom.bounds.round(3).tolist()

        log.info("Verified mesh: %d geometries, %d vertices, %d triangles",
                 geom_count, vert_count, tri_count)

        # Bake material textures to vertex colors so PLY viewer has colors
        try:
            geom.visual = geom.visual.to_color()
        except Exception as exc:
            log.warning("normalize: baking vertex colors from textures failed: %s", exc)

        # Export PLY (the primary asset contract for ViewerHost.tsx)
        ply_bytes = geom.export(file_type="ply")
        (paths.mesh / "mesh.ply").write_bytes(ply_bytes)
        (paths.outputs_web / "mesh.ply").write_bytes(ply_bytes)

        # Copy original OBJ + textures to outputs/ for raw downloads
        dst_obj = paths.outputs / "mesh.obj"
        shutil.copy2(obj_path, dst_obj)
        for extra in odm_texturing.glob("*"):
            if extra.suffix.lower() in (".mtl", ".png", ".jpg", ".jpeg") and extra != obj_path:
                shutil.copy2(extra, paths.outputs / extra.name)

        # Also export model.glb for downstream 3D/glTF tools
        try:
            glb_bytes = mesh.export(file_type="glb")
            (paths.outputs / "model.glb").write_bytes(glb_bytes)
            (paths.outputs_web / "model.glb").write_bytes(glb_bytes)
        except Exception as exc:
            log.warning("normalize: GLB export failed: %s", exc)

        return tri_count, vert_count, bounds
    except Exception as exc:
        log.warning("normalize: mesh processing failed: %s", exc)
        return None, None, None


def normalize_rasters(odm_dir: Path, paths, log) -> tuple[bool, bool]:
    """Copy DSM and orthophoto GeoTIFFs to outputs/."""
    dsm_src = odm_dir / "odm_dem" / "dsm.tif"
    has_dsm = False
    if dsm_src.exists():
        shutil.copy2(dsm_src, paths.outputs / "dsm.tif")
        has_dsm = True

    ortho_src = odm_dir / "odm_orthophoto" / "odm_orthophoto.tif"
    has_ortho = False
    if ortho_src.exists():
        shutil.copy2(ortho_src, paths.outputs / "color.tif")
        has_ortho = True

    return has_dsm, has_ortho


def normalize_trajectory(paths, origin: Optional[dict]) -> list[list[float]]:
    """Build outputs/trajectory.geojson from LogosCarto frames.csv if GPS is present."""
    feats = []
    cams_enu = []

    has_gps = origin is not None and origin.get("lat") is not None and origin.get("lon") is not None

    if has_gps and paths.frames_csv.exists():
        coords_ll = []
        rows = []
        with open(paths.frames_csv, newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                lat_str = r.get("lat")
                lon_str = r.get("lon")
                if lat_str and lon_str and lat_str != "" and lon_str != "":
                    try:
                        lat = float(lat_str)
                        lon = float(lon_str)
                        alt = float(r.get("alt") or 0.0)
                        t = float(r.get("t") or 0.0)
                        coords_ll.append([round(lon, 8), round(lat, 8), round(alt, 3)])
                        rows.append((r["name"], lat, lon, alt, t))
                    except (ValueError, TypeError):
                        continue

        if coords_ll:
            feats.append({
                "type": "Feature",
                "properties": {"kind": "trajectory"},
                "geometry": {"type": "LineString", "coordinates": coords_ll},
            })

            lats = np.array([r[1] for r in rows])
            lons = np.array([r[2] for r in rows])
            alts = np.array([r[3] for r in rows])
            E, N, U = geo.wgs84_to_enu(lats, lons, alts, origin)

            for (name, _la, _lo, _al, t), pt, e, n, u in zip(rows, coords_ll, E, N, U):
                feats.append({
                    "type": "Feature",
                    "properties": {"name": name, "t": t, "inlier": True},
                    "geometry": {"type": "Point", "coordinates": pt},
                })
                cams_enu.append([round(float(e), 3), round(float(n), 3), round(float(u), 3)])

    (paths.outputs / "trajectory.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": feats}, indent=2),
        encoding="utf-8",
    )
    return cams_enu


def normalize_stage_run(ctx: StageContext) -> dict:
    """Entry point for the normalize pipeline stage."""
    paths = ctx.paths
    paths.outputs.mkdir(parents=True, exist_ok=True)
    paths.outputs_web.mkdir(parents=True, exist_ok=True)
    paths.mesh.mkdir(parents=True, exist_ok=True)
    odm_dir = paths.root / "odm"

    origin = establish_origin(ctx)
    is_georef = (
        origin is not None
        and origin.get("lat") is not None
        and origin.get("lon") is not None
    )

    if is_georef:
        ctx.log.info("Established georeferencing origin: lat=%.6f, lon=%.6f, alt=%.1f",
                     origin["lat"], origin["lon"], origin["alt"])
    else:
        ctx.log.info("No GPS telemetry present: maintaining unscaled local Cartesian coordinates")

    points_cnt, bbox, med_sp = normalize_pointcloud(odm_dir, paths, origin, ctx.log)
    tris_cnt, verts_cnt, mesh_bounds = normalize_mesh(odm_dir, paths, ctx.log)
    has_dsm, has_ortho = normalize_rasters(odm_dir, paths, ctx.log)
    cams_enu = normalize_trajectory(paths, origin)

    # Use cloud bbox or mesh bounds for camera framing
    if bbox is None and mesh_bounds is not None:
        bbox = mesh_bounds
    elif bbox is None:
        if cams_enu:
            c_arr = np.array(cams_enu)
            bbox = [
                [float(np.min(c_arr[:, 0])), float(np.min(c_arr[:, 1])), float(np.min(c_arr[:, 2]))],
                [float(np.max(c_arr[:, 0])), float(np.max(c_arr[:, 1])), float(np.max(c_arr[:, 2]))],
            ]
        else:
            bbox = [[-10.0, -10.0, -10.0], [10.0, 10.0, 10.0]]

    # Write web/meta.json matching ViewerMeta contract
    web_meta = {
        "georeferenced": is_georef,
        "origin": ({k: origin[k] for k in ("lat", "lon", "alt")} if is_georef else None),
        "utm_epsg": int(origin.get("utm_epsg", 0)) if is_georef else 0,
        "units": "m" if is_georef else "unscaled",
        "scale_source": "gps" if is_georef else "unscaled",
        "up": "+Z",
        "bbox_enu": {"min": bbox[0], "max": bbox[1]},
        "points": int(points_cnt or 0),
        "triangles": int(tris_cnt or 0),
        "median_spacing_m": round(med_sp, 4),
        "trajectory_enu": cams_enu,
        "height_ref": "ellipsoidal (GPS)" if is_georef else "n/a",
    }
    (paths.outputs_web / "meta.json").write_text(json.dumps(web_meta, indent=2), encoding="utf-8")

    # Record transform metadata in georef/transform.json
    georef_transform = {
        "s": 1.0,
        "R": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        "t": [0.0, 0.0, 0.0],
        "georeferenced": is_georef,
        "scale_source": "gps" if is_georef else "unscaled",
        "units": "m" if is_georef else "unscaled",
        "engine": "odm",
    }
    paths.georef_transform.write_text(json.dumps(georef_transform, indent=2), encoding="utf-8")

    ctx.log.info(
        "Normalized ODM outputs: %s points, %s triangles (%s vertices), dsm=%s, ortho=%s, georeferenced=%s",
        points_cnt if points_cnt is not None else "n/a",
        tris_cnt if tris_cnt is not None else "n/a",
        verts_cnt if verts_cnt is not None else "n/a",
        has_dsm,
        has_ortho,
        is_georef,
    )

    return {
        "engine": "odm",
        "georeferenced": is_georef,
        "points": points_cnt,
        "triangles": tris_cnt,
        "vertices": verts_cnt,
        "has_dsm": has_dsm,
        "has_ortho": has_ortho,
        "origin": origin,
    }
