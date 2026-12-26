"""Terminate optional parsing without blocking the Telegram event loop."""

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from telegram_mcp.adapters.extraction.limits import MEMORY_LIMIT_EXIT_CODE
from telegram_mcp.adapters.extraction.sandbox import attach_windows_job, close_windows_job
from telegram_mcp.adapters.private_paths import protect_private_path
from telegram_mcp.application.extraction_ports import (
    MAX_RESULT_BYTES,
    MAX_WORKER_MEMORY_BYTES,
    PARSER_TIMEOUT_SECONDS,
)
from telegram_mcp.domain.extraction import ExtractedDocument
from telegram_mcp.domain.models import ToolError

_ALLOWED_ENV = frozenset({"PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL", "LC_CTYPE"})

_ERRORS = {
    "DOCUMENT_UNSUPPORTED",
    "DOCUMENT_INVALID",
    "DOCUMENT_ENCRYPTED",
    "DOCUMENT_NO_TEXT",
    "EXTRACTION_LIMIT_EXCEEDED",
    "EXTRACTION_UNAVAILABLE",
    "EXTRACTION_FAILED",
    "ATTACHMENT_TOO_LARGE",
}


class DocumentParser:
    def __init__(self) -> None:
        self._processes: set[asyncio.subprocess.Process] = set()
        self._jobs: dict[asyncio.subprocess.Process, object] = {}
        self._workdirs: dict[asyncio.subprocess.Process, tempfile.TemporaryDirectory[str]] = {}
        self._closed = False
        self.last_isolation: dict[str, object] | None = None

    @property
    def available(self) -> bool:
        return all(importlib.util.find_spec(name) is not None for name in ("pypdf", "docx"))

    async def extract(self, data: bytes) -> ExtractedDocument:
        if self._closed:
            raise ToolError("EXTRACTION_FAILED", "The document parser has closed.")
        process = await self._spawn()
        self._processes.add(process)
        try:
            if self._closed:
                raise ToolError("EXTRACTION_FAILED", "The document parser has closed.")
            async with asyncio.timeout(PARSER_TIMEOUT_SECONDS):
                payload = await self._exchange(process, data)
                document, report = await asyncio.to_thread(self._decode, payload)
            if report is not None:
                report["windows_job"] = process in self._jobs
                if process in self._jobs:
                    report["memory_limit_bytes"] = MAX_WORKER_MEMORY_BYTES
            self.last_isolation = report
            return document
        except TimeoutError:
            raise ToolError("EXTRACTION_TIMEOUT", "Document parsing exceeded 30 seconds.") from None
        except (OSError, ValueError, ValidationError):
            raise ToolError(
                "EXTRACTION_FAILED", "The document worker did not return a valid result."
            ) from None
        finally:
            await self._stop(process)
            self._processes.discard(process)

    async def _spawn(self) -> asyncio.subprocess.Process:
        env = {key: value for key, value in os.environ.items() if key.upper() in _ALLOWED_ENV}
        try:
            workdir = tempfile.TemporaryDirectory(prefix="telegram-mcp-worker-")
            protect_private_path(Path(workdir.name), directory=True)
        except OSError:
            raise ToolError("EXTRACTION_FAILED", "Cannot prepare the document worker.") from None
        spawn_kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.DEVNULL,
            "cwd": workdir.name,
            "env": env,
        }
        if sys.platform == "win32":
            spawn_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        creation = asyncio.create_task(
            asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-m",
                "telegram_mcp.adapters.extraction.worker",
                **spawn_kwargs,
            )
        )
        try:
            process = await asyncio.shield(creation)
        except asyncio.CancelledError:
            while not creation.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(creation)
            with suppress(Exception):
                await self._stop(creation.result())
            with suppress(OSError):
                workdir.cleanup()
            raise
        except OSError:
            with suppress(OSError):
                workdir.cleanup()
            raise ToolError("EXTRACTION_FAILED", "Cannot start the document worker.") from None
        self._workdirs[process] = workdir
        try:
            job = attach_windows_job(process.pid, memory_limit=MAX_WORKER_MEMORY_BYTES)
        except OSError:
            await self._stop(process)
            raise ToolError("EXTRACTION_FAILED", "Cannot restrict the document worker.") from None
        if job is not None:
            self._jobs[process] = job
        return process

    async def _exchange(self, process: asyncio.subprocess.Process, data: bytes) -> bytes:
        assert process.stdin is not None and process.stdout is not None  # noqa: S101
        # The worker may reject startup or run out of memory before consuming stdin.
        # Read its response/exit code rather than hiding it behind a broken pipe.
        with suppress(BrokenPipeError, ConnectionResetError):
            process.stdin.write(data)
            await process.stdin.drain()
        process.stdin.close()
        with suppress(BrokenPipeError, ConnectionResetError):
            await process.stdin.wait_closed()
        chunks, size = [], 0
        while chunk := await process.stdout.read(min(65536, MAX_RESULT_BYTES - size + 1)):
            size += len(chunk)
            if size > MAX_RESULT_BYTES:
                raise ToolError(
                    "EXTRACTION_LIMIT_EXCEEDED", "The document worker exceeded 8 MiB of output."
                )
            chunks.append(chunk)
        returncode = await process.wait()
        if returncode == MEMORY_LIMIT_EXIT_CODE:
            raise ToolError(
                "EXTRACTION_LIMIT_EXCEEDED", "The document worker could not allocate enough memory."
            )
        if returncode != 0:
            raise ToolError("EXTRACTION_FAILED", "The document worker stopped unexpectedly.")
        return b"".join(chunks)

    @staticmethod
    def _decode(payload: bytes) -> tuple[ExtractedDocument, dict[str, object] | None]:
        result = json.loads(payload)
        if isinstance(result, dict) and "error" in result:
            error = result["error"]
            if isinstance(error, dict) and error.get("code") in _ERRORS:
                message = error.get("message")
                if isinstance(message, str) and len(message) <= 1000:
                    raise ToolError(error["code"], message)
            raise ValueError("Invalid worker error")
        report = None
        if isinstance(result, dict) and "worker" in result:
            raw = result["worker"]
            if not isinstance(raw, dict) or not isinstance(raw.get("landlock"), bool):
                raise ValueError("Invalid isolation report")
            memory = raw.get("memory_limit_bytes")
            if memory is not None and (type(memory) is not int or memory <= 0):
                raise ValueError("Invalid memory bound")
            report = {"landlock": raw["landlock"], "memory_limit_bytes": memory}
            result = result.get("document")
        return ExtractedDocument.model_validate(result), report

    async def _stop(self, process: asyncio.subprocess.Process, *, drain: bool = True) -> None:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        # Keep ownership through repeated cancellation until the child is reaped.
        waiter = asyncio.create_task(DocumentParser._reap(process, drain=drain))
        try:
            while not waiter.done():
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(waiter)
            waiter.result()
        finally:
            close_windows_job(self._jobs.pop(process, None))
            workdir = self._workdirs.pop(process, None)
            if workdir is not None:
                with suppress(OSError):
                    workdir.cleanup()

    @staticmethod
    async def _reap(process: asyncio.subprocess.Process, *, drain: bool) -> None:
        # A full stdout reader can pause its pipe and delay Process.wait() even
        # after the child is killed. Drain remaining bytes without accumulating them.
        if drain and process.stdout is not None:
            while await process.stdout.read(65536):
                pass
        await process.wait()

    async def close(self) -> None:
        self._closed = True
        for process in list(self._processes):
            # extract() owns stdout and drains it in its finally block.
            await self._stop(process, drain=False)
