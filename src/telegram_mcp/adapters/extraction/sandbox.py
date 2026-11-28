"""OS-level filesystem, network, and process isolation for the document extraction worker."""

import ctypes
import errno
import os
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

from telegram_mcp.domain.models import ToolError

# Unified Linux syscall numbers across all modern architectures (>= 5.13).
_SYS_LANDLOCK_CREATE_RULESET = 444
_SYS_LANDLOCK_ADD_RULE = 445
_SYS_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1 << 0
_LANDLOCK_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

_LANDLOCK_ACCESS_FS_READ_FILE = 1 << 2
_LANDLOCK_ACCESS_FS_READ_DIR = 1 << 3
_LANDLOCK_READ_ONLY = _LANDLOCK_ACCESS_FS_READ_FILE | _LANDLOCK_ACCESS_FS_READ_DIR
_LANDLOCK_ACCESS_NET_BIND_TCP = 1 << 0
_LANDLOCK_ACCESS_NET_CONNECT_TCP = 1 << 1
_LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
_LANDLOCK_SCOPE_SIGNAL = 1 << 1

_UNSUPPORTED_ERRNOS = frozenset({errno.ENOSYS, errno.EOPNOTSUPP})


class _RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]


class _PathBeneathAttr(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
    ]


def _sandbox_error() -> ToolError:
    return ToolError("EXTRACTION_FAILED", "Cannot apply the document worker sandbox.")


def _landlock_masks(abi: int) -> tuple[int, int, int, int]:
    """Return (fs_mask, net_mask, scope_mask, attr_size) matching the running kernel ABI."""
    fs_mask = (1 << 13) - 1
    if abi >= 2:
        fs_mask |= 1 << 13  # REFER
    if abi >= 3:
        fs_mask |= 1 << 14  # TRUNCATE
    if abi >= 5:
        fs_mask |= 1 << 15  # IOCTL_DEV
    net_mask = _LANDLOCK_ACCESS_NET_BIND_TCP | _LANDLOCK_ACCESS_NET_CONNECT_TCP if abi >= 4 else 0
    scope_mask = _LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET | _LANDLOCK_SCOPE_SIGNAL if abi >= 6 else 0
    attr_size = 8 if abi < 4 else 16 if abi < 6 else 24
    return fs_mask, net_mask, scope_mask, attr_size


def _add_read_only_rules(libc: Any, ruleset_fd: int, directories: tuple[Path, ...]) -> None:
    open_flags = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | getattr(os, "O_CLOEXEC", 0)
    for directory in directories:
        if not directory.is_dir():
            continue
        try:
            dir_fd = os.open(directory, open_flags)
        except OSError:
            continue
        try:
            rule = _PathBeneathAttr(allowed_access=_LANDLOCK_READ_ONLY, parent_fd=dir_fd)
            rc = libc.syscall(
                ctypes.c_long(_SYS_LANDLOCK_ADD_RULE),
                ctypes.c_int(ruleset_fd),
                ctypes.c_uint32(_LANDLOCK_RULE_PATH_BENEATH),
                ctypes.byref(rule),
                ctypes.c_uint32(0),
            )
            if rc < 0:
                raise _sandbox_error()
        finally:
            os.close(dir_fd)


def _load_libc() -> Any | None:
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        libc.prctl.restype = ctypes.c_int
        return libc
    except (OSError, AttributeError):
        return None


def apply_worker_sandbox(*, allowed_read_dirs: tuple[Path, ...] = ()) -> bool:
    """Confine a Linux worker with Landlock; return False when the kernel lacks support."""
    if sys.platform != "linux":
        return False
    libc = _load_libc()
    if libc is None:
        return False
    abi = libc.syscall(
        ctypes.c_long(_SYS_LANDLOCK_CREATE_RULESET),
        ctypes.c_void_p(0),
        ctypes.c_size_t(0),
        ctypes.c_uint32(_LANDLOCK_CREATE_RULESET_VERSION),
    )
    if abi < 0:
        if ctypes.get_errno() in _UNSUPPORTED_ERRNOS:
            return False
        raise _sandbox_error()
    if (
        libc.prctl(
            ctypes.c_int(_PR_SET_NO_NEW_PRIVS),
            ctypes.c_ulong(1),
            ctypes.c_ulong(0),
            ctypes.c_ulong(0),
            ctypes.c_ulong(0),
        )
        != 0
    ):
        raise _sandbox_error()
    fs_mask, net_mask, scope_mask, attr_size = _landlock_masks(int(abi))
    attr = _RulesetAttr(
        handled_access_fs=fs_mask,
        handled_access_net=net_mask,
        scoped=scope_mask,
    )
    ruleset_fd = libc.syscall(
        ctypes.c_long(_SYS_LANDLOCK_CREATE_RULESET),
        ctypes.byref(attr),
        ctypes.c_size_t(attr_size),
        ctypes.c_uint32(0),
    )
    if ruleset_fd < 0:
        if ctypes.get_errno() in _UNSUPPORTED_ERRNOS:
            return False
        raise _sandbox_error()
    try:
        _add_read_only_rules(libc, int(ruleset_fd), allowed_read_dirs)
        rc = libc.syscall(
            ctypes.c_long(_SYS_LANDLOCK_RESTRICT_SELF),
            ctypes.c_int(int(ruleset_fd)),
            ctypes.c_uint32(0),
        )
        if rc < 0:
            raise _sandbox_error()
    finally:
        os.close(int(ruleset_fd))
    return True


def attach_windows_job(pid: int, *, memory_limit: int, max_processes: int = 2) -> object | None:
    """Attach a Windows worker process to a memory- and process-bounded Job Object."""
    if sys.platform != "win32":
        return None
    import win32api
    import win32con
    import win32job

    job = win32job.CreateJobObject(None, "")
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= (
            win32job.JOB_OBJECT_LIMIT_PROCESS_MEMORY
            | win32job.JOB_OBJECT_LIMIT_JOB_MEMORY
            | win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
            | win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        # Windows venv shims (.venv\Scripts\python.exe) spawn the base python.exe,
        # requiring two active process slots (launcher + interpreter).
        info["BasicLimitInformation"]["ActiveProcessLimit"] = max_processes
        info["ProcessMemoryLimit"] = memory_limit
        info["JobMemoryLimit"] = memory_limit
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        process_handle = win32api.OpenProcess(
            win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, pid
        )
        try:
            win32job.AssignProcessToJobObject(job, process_handle)
        finally:
            win32api.CloseHandle(process_handle)
        return job
    except Exception:
        with suppress(Exception):
            win32api.CloseHandle(job)
        raise OSError("Cannot attach Windows Job Object to document worker") from None


def close_windows_job(handle: object | None) -> None:
    if handle is None or sys.platform != "win32":
        return
    import win32api

    with suppress(Exception):
        win32api.CloseHandle(handle)
