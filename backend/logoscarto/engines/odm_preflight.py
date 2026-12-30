"""Docker preflight validation for OpenDroneMap (ODM) execution."""

from __future__ import annotations

import logging
import shutil
import subprocess
from typing import Optional

log = logging.getLogger(__name__)


def check_docker_installed() -> bool:
    """Return True if the docker CLI executable is present in PATH."""
    return shutil.which("docker") is not None


def check_docker_running(timeout: float = 4.0) -> bool:
    """Return True if the Docker daemon is responding."""
    if not check_docker_installed():
        return False
    try:
        res = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=timeout,
            check=False,
            text=True,
        )
        return res.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def check_image_available(image: str, timeout: float = 5.0) -> bool:
    """Return True if the specified Docker image is cached locally."""
    if not check_docker_running(timeout=timeout):
        return False
    try:
        res = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return res.returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def check_gpu_support(timeout: float = 4.0) -> bool:
    """Check if Docker supports the NVIDIA GPU container runtime."""
    if not check_docker_running(timeout=timeout):
        return False
    try:
        res = subprocess.run(
            ["docker", "info", "--format", "{{json .Runtimes}}"],
            capture_output=True,
            timeout=timeout,
            check=False,
            text=True,
        )
        if res.returncode == 0 and "nvidia" in res.stdout.lower():
            return True
    except (subprocess.SubprocessError, OSError):
        pass
    return False


def probe_docker(image: Optional[str] = None) -> dict:
    """Probe Docker environment and return a summary dictionary for /api/health."""
    installed = check_docker_installed()
    running = check_docker_running() if installed else False
    target_img = image or "opendronemap/odm:3.6.2"
    img_available = check_image_available(target_img) if running else False
    gpu = check_gpu_support() if running else False

    return {
        "installed": installed,
        "running": running,
        "image": target_img,
        "image_available": img_available,
        "gpu_available": gpu,
    }


def ensure_docker_ready(image: str, use_gpu: bool = False) -> None:
    """Verify Docker prerequisites before launching an ODM job.

    Raises RuntimeError with an explicit explanation if requirements fail.
    """
    if not check_docker_installed():
        raise RuntimeError(
            "Docker CLI is not installed or not found in system PATH. "
            "ODM requires Docker Desktop or Docker Engine."
        )
    if not check_docker_running():
        raise RuntimeError(
            "Docker daemon is not running. Please start Docker Desktop/daemon "
            "before running an ODM reconstruction job."
        )
    if use_gpu and not check_gpu_support():
        log.warning("GPU mode requested for ODM, but Docker NVIDIA runtime was not detected.")
