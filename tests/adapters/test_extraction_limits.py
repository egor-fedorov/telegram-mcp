"""Resource limits and OS sandbox setup preserve stricter caps and fail safely."""

import errno
import sys
from types import SimpleNamespace

import pytest

from telegram_mcp.adapters.extraction import limits, sandbox
from telegram_mcp.domain.models import ToolError


@pytest.mark.parametrize("infinity", [-1, 2**64 - 1])
@pytest.mark.parametrize("inherited", [(None, None), (100, None), (100, 200), (2**31, 2**32)])
def test_linux_limit_preserves_stricter_limits(monkeypatch, infinity: int, inherited: tuple):
    calls = []
    resource = SimpleNamespace(
        RLIMIT_AS=9,
        RLIMIT_CPU=0,
        RLIMIT_FSIZE=1,
        RLIMIT_CORE=4,
        RLIMIT_NOFILE=7,
        RLIM_INFINITY=infinity,
        getrlimit=lambda _: tuple(infinity if value is None else value for value in inherited),
        setrlimit=lambda kind, values: calls.append((kind, values)),
    )
    monkeypatch.setattr(limits, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setitem(sys.modules, "resource", resource)
    limits.limit_memory()
    expected = [
        (kind, tuple(cap if value is None else min(value, cap) for value in inherited))
        for kind, cap in (
            (resource.RLIMIT_AS, 1024**3),
            (resource.RLIMIT_CPU, limits.MAX_WORKER_CPU_SECONDS),
            (resource.RLIMIT_FSIZE, 0),
            (resource.RLIMIT_CORE, 0),
            (resource.RLIMIT_NOFILE, limits.MAX_WORKER_OPEN_FILES),
        )
    ]
    assert calls == expected


def test_windows_does_not_import_resource_and_macos_skips_rlimit_as(monkeypatch):
    monkeypatch.setattr(limits, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "resource", None)
    limits.limit_memory()

    calls = []
    resource = SimpleNamespace(
        RLIMIT_AS=9,
        RLIMIT_CPU=0,
        RLIMIT_FSIZE=1,
        RLIMIT_CORE=4,
        RLIMIT_NOFILE=7,
        RLIM_INFINITY=-1,
        getrlimit=lambda _: (-1, -1),
        setrlimit=lambda kind, values: calls.append((kind, values)),
    )
    monkeypatch.setattr(limits, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setitem(sys.modules, "resource", resource)
    limits.limit_memory()
    assert [kind for kind, _ in calls] == [
        resource.RLIMIT_CPU,
        resource.RLIMIT_FSIZE,
        resource.RLIMIT_CORE,
        resource.RLIMIT_NOFILE,
    ]


@pytest.mark.parametrize("stage", ["get", "set", "import"])
def test_linux_limit_setup_failure_is_closed_and_sanitized(monkeypatch, stage: str):
    def failure(*args):
        raise OSError("private-canary")

    resource = SimpleNamespace(
        RLIMIT_AS=9,
        RLIM_INFINITY=-1,
        getrlimit=failure if stage == "get" else lambda _: (-1, -1),
        setrlimit=failure,
    )
    monkeypatch.setattr(limits, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setitem(sys.modules, "resource", None if stage == "import" else resource)
    with pytest.raises(ToolError, match="EXTRACTION_FAILED") as caught:
        limits.limit_memory()
    assert "private-canary" not in caught.value.detail


@pytest.mark.parametrize(
    ("abi", "expected_size", "has_net", "has_scope"),
    [
        (1, 8, False, False),
        (2, 8, False, False),
        (3, 8, False, False),
        (4, 16, True, False),
        (5, 16, True, False),
        (6, 24, True, True),
    ],
)
def test_landlock_masks_match_kernel_abi(
    abi: int, expected_size: int, has_net: bool, has_scope: bool
):
    fs_mask, net_mask, scope_mask, attr_size = sandbox._landlock_masks(abi)
    assert fs_mask >= (1 << 13) - 1
    assert attr_size == expected_size
    assert bool(net_mask) is has_net
    assert bool(scope_mask) is has_scope


@pytest.mark.parametrize("err", [errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM])
def test_landlock_handles_unsupported_kernels_and_unexpected_errors(monkeypatch, err: int):
    class FakeLibc:
        def syscall(self, *_args):
            return -1

        def prctl(self, *_args):
            return 0

    monkeypatch.setattr(sandbox, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(sandbox, "_load_libc", lambda: FakeLibc())
    monkeypatch.setattr(sandbox.ctypes, "get_errno", lambda: err)
    if err in (errno.ENOSYS, errno.EOPNOTSUPP):
        assert sandbox.apply_worker_sandbox() is False
    else:
        with pytest.raises(ToolError, match="EXTRACTION_FAILED"):
            sandbox.apply_worker_sandbox()


def test_landlock_is_noop_on_non_linux(monkeypatch):
    monkeypatch.setattr(sandbox, "sys", SimpleNamespace(platform="darwin"))
    assert sandbox.apply_worker_sandbox() is False
    assert sandbox.attach_windows_job(1234, memory_limit=1024) is None
