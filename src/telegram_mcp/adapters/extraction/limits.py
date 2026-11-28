"""Process-local resource enforcement and the worker's allocation-failure exit code."""

import sys
from typing import Any

from telegram_mcp.application.extraction_ports import (
    MAX_WORKER_MEMORY_BYTES,
    PARSER_TIMEOUT_SECONDS,
)
from telegram_mcp.domain.models import ToolError

MEMORY_LIMIT_EXIT_CODE = 3
MAX_WORKER_CPU_SECONDS = PARSER_TIMEOUT_SECONDS + 5
MAX_WORKER_OPEN_FILES = 64


def _clamp_rlimit(resource: Any, kind: int, maximum: int) -> None:
    inherited = resource.getrlimit(kind)
    soft, hard = (
        maximum if value == resource.RLIM_INFINITY else min(value, maximum) for value in inherited
    )
    resource.setrlimit(kind, (soft, hard))


def limit_memory() -> None:
    """Cap worker resources without relaxing inherited limits or affecting the parent."""
    if sys.platform == "win32":
        return
    try:
        import resource

        if sys.platform == "linux":
            _clamp_rlimit(resource, resource.RLIMIT_AS, MAX_WORKER_MEMORY_BYTES)
        for name, maximum in (
            ("RLIMIT_CPU", MAX_WORKER_CPU_SECONDS),
            ("RLIMIT_FSIZE", 0),
            ("RLIMIT_CORE", 0),
            ("RLIMIT_NOFILE", MAX_WORKER_OPEN_FILES),
        ):
            kind = getattr(resource, name, None)
            if kind is not None:
                _clamp_rlimit(resource, kind, maximum)
    except (ImportError, OSError, ValueError):
        raise ToolError(
            "EXTRACTION_FAILED", "Cannot apply the document worker memory limit."
        ) from None
