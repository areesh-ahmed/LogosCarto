"""Base interface for 3D reconstruction engines."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from logoscarto.pipeline import StageContext


class ReconstructionEngine(ABC):
    """Abstract base class for photogrammetry / reconstruction engines."""

    @abstractmethod
    def run(self, ctx: StageContext) -> dict:
        """Run reconstruction on extracted keyframes and populate workspace outputs.

        Args:
            ctx: StageContext providing paths, config, logger, and warning handler.

        Returns:
            Dictionary of stage metrics.
        """
        ...
