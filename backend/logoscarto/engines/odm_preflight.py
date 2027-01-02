"""Docker preflight validation for OpenDroneMap (ODM) execution."""

from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from typing import Optional

log = logging.getLogger(__name__)

_PROBE_CACHE_TTL_S = 20.0
_probe_lock = threading.Lock()
_probe_cache: dict[str, tuple[float, dict]] = {}


def reset_probe_cache() -> None:
    """Clear cached probe_docker() results."""
    with _probe_lock:
        _probe_cache.clear()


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


def check_image_available(image: str, timeout: float = 5.0, *, _assume_running: bool = False) -> bool:
    """Return True if the specified Docker image is cached locally."""
    if not _assume_running and not check_docker_running(timeout=timeout):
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


def check_gpu_support(timeout: float = 4.0, *, _assume_running: bool = False) -> bool:
    """Check if Docker supports the NVIDIA GPU container runtime."""
    if not _assume_running and not check_docker_running(timeout=timeout):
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


def probe_docker(image: Optional[str] = None, *, use_cache: bool = True) -> dict:
    """Probe Docker environment once and cache briefly for /api/health polling."""
    target_img = image or "opendronemap/odm:3.6.2"
    now = time.monotonic()
    if use_cache:
        with _probe_lock:
            hit = _probe_cache.get(target_img)
            if hit is not None and (now - hit[0]) < _PROBE_CACHE_TTL_S:
                return dict(hit[1])

    installed = check_docker_installed()
    running = check_docker_running() if installed else False
    img_available = check_image_available(target_img, _assume_running=True) if running else False
    gpu = check_gpu_support(_assume_running=True) if running else False

    result = {
        "installed": installed,
        "running": running,
        "image": target_img,
        "image_available": img_available,
        "gpu_available": gpu,
    }
    if use_cache:
        with _probe_lock:
            _probe_cache[target_img] = (now, dict(result))
    return result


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
