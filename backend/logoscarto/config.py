"""Settings, presets and per-job configuration."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BACKEND_DIR = Path(__file__).resolve().parents[1]          # .../backend


class Settings(BaseSettings):
    """Process-wide settings, overridable via LOGOSCARTO_* env vars."""

    model_config = SettingsConfigDict(
        env_prefix="LOGOSCARTO_",
        extra="ignore",
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
    )

    jobs_dir: str = "jobs"
    models_dir: str = "models"
    max_upload_mb: int = 2048
    min_free_disk_mb: int = 2048
    colmap_backend: Literal["pycolmap", "cli"] = "pycolmap"
    colmap_bin: str = ""          # path to a CUDA COLMAP CLI (LOGOSCARTO_COLMAP_BIN)
    odm_image: str = "opendronemap/odm:3.6.2"
    odm_gpu_image: str = "opendronemap/odm:3.6.2-gpu"
    odm_use_gpu: bool = False
    odm_timeout_s: float = 0.0    # 0 = no limit (LOGOSCARTO_ODM_TIMEOUT_S)
    # Optional API security settings (LOGOSCARTO_API_KEY, LOGOSCARTO_RATE_LIMIT_*).
    # Leave api_key empty only for local single-user development on 127.0.0.1.
    api_key: str = ""
    rate_limit_per_min: int = 300
    rate_limit_create_per_min: int = 20
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def resolved_jobs_dir(self) -> Path:
        root = Path(self.jobs_dir)
        return root if root.is_absolute() else BACKEND_DIR / root

    @property
    def resolved_models_dir(self) -> Path:
        root = Path(self.models_dir)
        return root if root.is_absolute() else BACKEND_DIR / root


settings = Settings()


@dataclass(frozen=True)
class Preset:
    max_keyframes: int
    frame_long_side: int
    mvs_max_image_size: int
    # dense MVS speed knobs (see DenseCfg); accurate widens them
    mvs_num_src_images: int = 8
    mvs_window_radius: int = 4
    mvs_num_iterations: int = 4
    mvs_ref_stride: int = 1
    # mesh (see MeshCfg)
    poisson_depth: int = 9
    mesh_max_tris: int = 200_000
    # ODM quality knobs (see OdmEngine)
    odm_feature_quality: str = "medium"
    odm_pc_quality: str = "low"
    odm_mesh_size: int = 200_000
    odm_mesh_octree_depth: int = 9
    odm_max_time_gap_s: float = 1.0


PRESETS: dict[str, Preset] = {
    # dense.ref_stride stays 1 for every preset (halving depth maps thins the
    # fused cloud ~4x); keep it as an opt-in knob via ``--set dense.ref_stride``.
    "fast": Preset(max_keyframes=150, frame_long_side=1280, mvs_max_image_size=640,
                   mvs_num_iterations=3, mvs_num_src_images=6,
                   odm_feature_quality="medium", odm_pc_quality="low",
                   odm_mesh_size=200_000, odm_mesh_octree_depth=9, odm_max_time_gap_s=1.0),
    "balanced": Preset(max_keyframes=300, frame_long_side=1600, mvs_max_image_size=1200,
                       poisson_depth=10, mesh_max_tris=400_000,
                       odm_feature_quality="high", odm_pc_quality="high",
                       odm_mesh_size=600_000, odm_mesh_octree_depth=11, odm_max_time_gap_s=1.0),
    "accurate": Preset(max_keyframes=600, frame_long_side=3840, mvs_max_image_size=1600,
                       mvs_num_src_images=12, mvs_window_radius=5, mvs_num_iterations=5,
                       poisson_depth=11, mesh_max_tris=800_000,
                       odm_feature_quality="ultra", odm_pc_quality="high",
                       odm_mesh_size=800_000, odm_mesh_octree_depth=12, odm_max_time_gap_s=1.0),
}


class KeyframeCfg(BaseModel):
    """Keyframe-selection tuning. ``flow_frac`` is a fraction of the diagonal
    of the 640px-wide analysis frame (the actual pixel threshold is derived
    by the stage)."""

    model_config = ConfigDict(frozen=True)

    analysis_fps: int = 10
    blur_ratio: float = 0.6
    blur_window: int = 31
    flow_frac: float = 0.10
    odm_flow_frac: float = 0.05
    odm_min_keyframes: int = 20
    odm_max_time_gap_s: float = 1.0
    max_time_gap_s: float = 0.0
    min_gps_move_m: float = 0.5
    jpeg_quality: int = 95
    max_keyframes: Optional[int] = None


class MaskCfg(BaseModel):
    """Dynamic-object (YOLO segmentation) masking tuning."""

    model_config = ConfigDict(frozen=True)

    model: str = "yolo11n-seg.pt"
    imgsz: int = 1280
    conf: float = 0.25
    # COCO ids: person/bicycle/car/motorcycle/bus/train/truck/boat + common animals.
    classes: list[int] = Field(
        default_factory=lambda: [0, 1, 2, 3, 5, 6, 7, 8, 14, 15, 16, 17, 18, 19]
    )
    dilate_frac: float = 0.01
    batch: int = 8
    max_masked_warn: float = 0.5


class SfmCfg(BaseModel):
    """Structure-from-Motion (pycolmap) tuning."""

    model_config = ConfigDict(frozen=True)

    camera_model: str = "SIMPLE_RADIAL"
    max_features: int = 8192
    seq_overlap: int = 12
    quadratic_overlap: bool = True
    mapper: str = "global"            # "global" (GLOMAP) | "incremental"
    min_model_size: int = 6
    use_gpu: Union[bool, str] = "auto"   # "auto" | true | false


class GeorefCfg(BaseModel):
    """Georeferencing (SfM -> local ENU) tuning."""

    model_config = ConfigDict(frozen=True)

    mode: str = "auto"                 # "auto" | "sim3" | "collinear"
    collinear_ratio: float = 0.1       # sigma2/sigma1 below this -> collinear branch
    ransac_thr_m: float = 5.0
    ransac_iters: int = 1000
    plane_thr_frac: float = 0.02       # x cloud extent -> ground-plane inlier band
    holdout_folds: int = 5
    seed: int = 0
    # branch "none" (no telemetry) only: scale so median camera height above
    # the levelled ground plane equals this many metres. None -> normalise to
    # a median height of 100 (relative units, scale_source "normalised").
    assumed_altitude_m: Optional[float] = None


class DenseCfg(BaseModel):
    """Dense MVS (patch-match) speed knobs. Defaults match the fast/balanced
    presets; ``accurate`` widens them. An explicit override here (e.g.
    ``--set dense.window_radius=6``) wins over the preset."""

    model_config = ConfigDict(frozen=True)

    num_src_images: int = 8      # image_undistorter --num_patch_match_src_images
    window_radius: int = 4       # PatchMatchStereo.window_radius
    num_iterations: int = 4      # PatchMatchStereo.num_iterations
    ref_stride: int = 1          # compute a depth map for every Nth keyframe only


class MeshCfg(BaseModel):
    """Meshing tuning. Defaults match ``fast``; presets widen depth / tri budget.
    An explicit override here wins over the preset."""

    model_config = ConfigDict(frozen=True)

    method: str = "auto"        # "auto" | "poisson" | "heightfield"
    poisson_depth: int = 9      # PoissonMeshing.depth
    poisson_trim: int = 7       # PoissonMeshing.trim
    max_tris: int = 200_000     # decimation target
    min_points_for_poisson: int = 50_000
    max_seconds: float = 300.0  # poisson over this -> heightfield fallback


VALID_ODM_QUALITIES = {"ultra", "high", "medium", "low", "lowest"}
VALID_ODM_RERUN_STAGES = frozenset({
    "dataset",
    "split",
    "merge",
    "opensfm",
    "openmvs",
    "odm_filterpoints",
    "odm_meshing",
    "mvs_texturing",
    "odm_georeferencing",
    "odm_dem",
    "odm_orthophoto",
    "odm_report",
    "odm_postprocess",
})


class OdmCfg(BaseModel):
    """ODM engine quality knobs. Unset fields resolve from the active Preset."""

    model_config = ConfigDict(frozen=True)

    feature_quality: Optional[str] = None
    pc_quality: Optional[str] = None
    mesh_size: Optional[int] = None
    mesh_octree_depth: Optional[int] = None
    max_time_gap_s: Optional[float] = None
    rerun_from: Optional[str] = None

    @field_validator("feature_quality", "pc_quality")
    @classmethod
    def _validate_quality(cls, v: Optional[str], info) -> Optional[str]:
        if v is not None:
            v_clean = v.strip().lower()
            if v_clean not in VALID_ODM_QUALITIES:
                raise ValueError(
                    f"invalid {info.field_name} {v!r}; choose from {sorted(VALID_ODM_QUALITIES)}"
                )
            return v_clean
        return v

    @field_validator("mesh_size")
    @classmethod
    def _validate_mesh_size(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and v <= 0:
            raise ValueError(f"invalid mesh_size {v!r}; must be a positive integer")
        return v

    @field_validator("mesh_octree_depth")
    @classmethod
    def _validate_octree_depth(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and not (1 <= v <= 14):
            raise ValueError(
                f"invalid mesh_octree_depth {v!r}; must be an integer between 1 and 14"
            )
        return v

    @field_validator("max_time_gap_s")
    @classmethod
    def _validate_max_time_gap(cls, v: Optional[float]) -> Optional[float]:
        if v is not None and v < 0:
            raise ValueError(f"invalid max_time_gap_s {v!r}; must be >= 0")
        return v

    @field_validator("rerun_from")
    @classmethod
    def _validate_rerun_from(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v_clean = v.strip().lower()
            if v_clean not in VALID_ODM_RERUN_STAGES:
                raise ValueError(
                    f"invalid rerun_from {v!r}; choose from {sorted(VALID_ODM_RERUN_STAGES)}"
                )
            return v_clean
        return v


class JobConfig(BaseModel):
    """Per-job configuration, serialised to ``<job_dir>/config.json``."""

    preset: str = "fast"
    engine: Literal["logoscarto", "odm"] = "logoscarto"
    odm_image: Optional[str] = None
    mask_dynamic: bool = True
    hfov_deg: Optional[float] = None
    force_from: Optional[str] = None
    # Source media, resolved to absolute paths by the CLI / API.
    video_path: str = ""
    telemetry_path: Optional[str] = None
    # telemetry_t = video_t + telemetry_offset_s (applied when sampling telemetry).
    telemetry_offset_s: float = 0.0
    keyframes: KeyframeCfg = KeyframeCfg()
    masking: MaskCfg = MaskCfg()
    sfm: SfmCfg = SfmCfg()
    georef: GeorefCfg = GeorefCfg()
    dense: DenseCfg = DenseCfg()
    mesh: MeshCfg = MeshCfg()
    odm: OdmCfg = OdmCfg()

    @property
    def resolved_preset(self) -> Preset:
        if self.preset not in PRESETS:
            raise ValueError(
                f"unknown preset {self.preset!r}; choose from {sorted(PRESETS)}"
            )
        return PRESETS[self.preset]

    @property
    def resolved_dense(self) -> DenseCfg:
        """Preset dense knobs unless the job overrode ``dense`` explicitly."""
        p = self.resolved_preset
        if self.dense != DenseCfg():
            return self.dense
        return DenseCfg(num_src_images=p.mvs_num_src_images,
                        window_radius=p.mvs_window_radius,
                        num_iterations=p.mvs_num_iterations,
                        ref_stride=p.mvs_ref_stride)

    @property
    def resolved_mesh(self) -> MeshCfg:
        """Preset mesh knobs unless the job overrode ``mesh`` explicitly."""
        p = self.resolved_preset
        if self.mesh != MeshCfg():
            return self.mesh
        return MeshCfg(poisson_depth=p.poisson_depth, max_tris=p.mesh_max_tris)

    @property
    def resolved_odm(self) -> OdmCfg:
        """Preset ODM knobs unless the job overrode ``odm`` explicitly."""
        p = self.resolved_preset
        max_gap = (
            self.odm.max_time_gap_s
            if self.odm.max_time_gap_s is not None
            else (self.keyframes.max_time_gap_s if self.keyframes.max_time_gap_s > 0.0 else p.odm_max_time_gap_s)
        )
        return OdmCfg(
            feature_quality=self.odm.feature_quality or p.odm_feature_quality,
            pc_quality=self.odm.pc_quality or p.odm_pc_quality,
            mesh_size=self.odm.mesh_size or p.odm_mesh_size,
            mesh_octree_depth=self.odm.mesh_octree_depth or p.odm_mesh_octree_depth,
            max_time_gap_s=max_gap,
            rerun_from=self.odm.rerun_from,
        )

    @property
    def resolved_keyframes(self) -> KeyframeCfg:
        """Keyframe config with engine-specific defaults unless explicitly overridden."""
        if self.engine == "odm":
            max_gap = self.resolved_odm.max_time_gap_s if self.resolved_odm.max_time_gap_s is not None else 1.0
            return self.keyframes.model_copy(update={"max_time_gap_s": max_gap})
        return self.keyframes

    def to_json(self, job_dir) -> Path:
        path = Path(job_dir) / "config.json"
        path.write_text(json.dumps(self.model_dump(), indent=2), encoding="utf-8")
        return path

    @classmethod
    def from_json(cls, job_dir) -> "JobConfig":
        path = Path(job_dir) / "config.json"
        return cls.model_validate_json(path.read_text(encoding="utf-8"))
