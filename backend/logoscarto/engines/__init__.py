"""Reconstruction engines package for LogosCarto."""

from __future__ import annotations

from logoscarto.engines.base import ReconstructionEngine
from logoscarto.engines.logoscarto_engine import LogosCartoEngine
from logoscarto.engines.odm_engine import OdmEngine


def get_engine(name: str = "logoscarto") -> ReconstructionEngine:
    """Return a reconstruction engine instance by name."""
    s = (name or "logoscarto").strip().lower()
    if s == "odm":
        return OdmEngine()
    if s == "logoscarto":
        return LogosCartoEngine()
    raise ValueError(f"Unknown reconstruction engine {name!r}; choose 'logoscarto' or 'odm'")


__all__ = [
    "ReconstructionEngine",
    "LogosCartoEngine",
    "OdmEngine",
    "get_engine",
]
