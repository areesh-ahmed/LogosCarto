"""Native LogosCarto reconstruction engine implementation."""

from __future__ import annotations

from typing import TYPE_CHECKING

from logoscarto.engines.base import ReconstructionEngine
from logoscarto.stages import dense as _dense_stage
from logoscarto.stages import export as _export_stage
from logoscarto.stages import georef as _georef_stage
from logoscarto.stages import masking as _masking_stage
from logoscarto.stages import mesh as _mesh_stage
from logoscarto.stages import sfm as _sfm_stage

if TYPE_CHECKING:
    from logoscarto.pipeline import StageContext


class LogosCartoEngine(ReconstructionEngine):
    """LogosCarto native photogrammetry engine.

    Sequentially executes masking, pycolmap SfM, georeferencing,
    CUDA/CPU dense MVS, Poisson meshing, and delivery export.
    """

    STAGES = [
        ("masking", _masking_stage.run),
        ("sfm", _sfm_stage.run),
        ("georef", _georef_stage.run),
        ("dense", _dense_stage.run),
        ("mesh", _mesh_stage.run),
        ("export", _export_stage.run),
    ]

    def run(self, ctx: StageContext) -> dict:
        combined_metrics = {}
        for name, fn in self.STAGES:
            ctx.log.info("LogosCarto engine: starting %s", name)
            metrics = fn(ctx) or {}
            combined_metrics[name] = metrics
        return combined_metrics
