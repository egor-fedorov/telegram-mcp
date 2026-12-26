"""Private subprocess protocol: bounded document bytes in, bounded JSON out."""

import importlib
import json
import logging
import os
import sys
from pathlib import Path

from telegram_mcp.adapters.extraction.limits import MEMORY_LIMIT_EXIT_CODE, limit_memory
from telegram_mcp.adapters.extraction.sandbox import apply_worker_sandbox
from telegram_mcp.application.attachment_ports import MAX_ATTACHMENT_BYTES
from telegram_mcp.application.extraction_ports import MAX_RESULT_BYTES
from telegram_mcp.domain.models import ToolError


def _preload_parsers() -> None:
    for name in (
        "encodings",
        "docx",
        "docx.opc.exceptions",
        "docx.table",
        "docx.text.paragraph",
        "lxml.etree",
        "pypdf",
        "pypdf.errors",
        # pypdf 7 lazily imports standard library modules when creating its first reader.
        "pypdf.filters",
    ):
        importlib.import_module(name)


def _runtime_read_dirs() -> tuple[Path, ...]:
    dirs: list[Path] = []
    for name in ("encodings", "pypdf", "docx"):
        module = sys.modules.get(name)
        origin = getattr(module, "__file__", None)
        if origin:
            parent = Path(origin).resolve().parent
            if parent not in dirs:
                dirs.append(parent)
    return tuple(dirs)


def apply_sandbox() -> bool:
    return apply_worker_sandbox(allowed_read_dirs=_runtime_read_dirs())


def main() -> None:
    logging.disable(logging.CRITICAL)
    try:
        sys.stdout.buffer.write(_parse_input())
        sys.stdout.buffer.flush()
    except MemoryError:
        # Avoid allocating JSON or running interpreter cleanup while out of memory.
        os._exit(MEMORY_LIMIT_EXIT_CODE)


def _parse_input() -> bytes:
    try:
        limit_memory()
        from telegram_mcp.adapters.extraction.parsers import extract_document

        _preload_parsers()
        data = sys.stdin.buffer.read(MAX_ATTACHMENT_BYTES + 1)
        if len(data) > MAX_ATTACHMENT_BYTES:
            raise ToolError("ATTACHMENT_TOO_LARGE", "Attachments are limited to 20 MiB.")
        memory = None
        if sys.platform == "linux":
            import resource

            memory = resource.getrlimit(resource.RLIMIT_AS)[0]
        landlock = apply_sandbox()
        report = json.dumps({"landlock": bool(landlock), "memory_limit_bytes": memory}).encode()
        document = extract_document(data).model_dump_json().encode("utf-8")
        result = b'{"worker":' + report + b',"document":' + document + b"}"
        if len(result) > MAX_RESULT_BYTES:
            raise ToolError("EXTRACTION_LIMIT_EXCEEDED", "The extracted result exceeds 8 MiB.")
    except ImportError:
        result = _error("EXTRACTION_UNAVAILABLE", "Install telegram-context-mcp[extraction].")
    except ToolError as exc:
        result = _error(exc.code, exc.detail)
    except MemoryError:
        raise
    except Exception:
        result = _error("EXTRACTION_FAILED", "The document worker failed unexpectedly.")
    return result


def _error(code: str, message: str) -> bytes:
    return json.dumps({"error": {"code": code, "message": message}}).encode("utf-8")


if __name__ == "__main__":
    main()
