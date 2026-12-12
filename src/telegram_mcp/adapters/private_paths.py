"""Restrict local files and directories before writing private content."""

import os
import stat
import sys
from pathlib import Path

PRIVATE_OPEN_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)


def reject_redirected_database_files(path: Path) -> None:
    """Reject a SQLite file or any of its sidecar files if redirected."""
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = Path(str(path) + suffix)
        if candidate.is_symlink() or candidate.is_junction():
            raise OSError("Redirected database file")


def create_private_parents(path: Path) -> None:
    """Create missing parent directories privately without modifying pre-existing parents."""
    if path.is_symlink() or path.is_junction():
        raise OSError("Private storage cannot use redirected paths")
    missing: list[Path] = []
    current = path
    while not current.exists():
        if current.is_symlink() or current.is_junction():
            raise OSError("Private storage cannot use redirected paths")
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for candidate in reversed(missing):
        try:
            candidate.mkdir(mode=0o700)
        except FileExistsError:
            if candidate.is_symlink() or candidate.is_junction() or not candidate.is_dir():
                raise
        else:
            protect_private_path(candidate, directory=True)


def prepare_private_directory(path: Path) -> None:
    """Protect directories we create, but never rewrite an existing directory's ACL."""
    for candidate in (path, *path.parents):
        if candidate.is_symlink() or candidate.is_junction():
            raise OSError("Private storage cannot use redirected paths")
    create_private_parents(path)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or path.is_junction():
        raise OSError("Private storage requires a directory")
    if sys.platform == "win32":
        try:
            _check_windows_directory(path)
        except Exception:
            raise OSError("Use a dedicated directory without shared write access") from None
    elif info.st_uid != os.geteuid() or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise PermissionError("Use an owner-controlled directory without shared write access")


def protect_private_path(path: Path, *, directory: bool = False) -> None:
    if path.is_symlink() or path.is_junction():
        raise OSError("Private storage cannot use a symbolic link or junction")
    if sys.platform == "win32":
        try:
            protect_windows_path(path, directory=directory)
        except Exception:
            raise OSError("Cannot restrict private storage to the current user") from None
    else:
        path.chmod(0o700 if directory else 0o600)


def _windows_user_sid():
    if sys.platform == "win32":
        import win32api
        import win32con
        import win32security

        process_token = win32security.OpenProcessToken(
            win32api.GetCurrentProcess(), win32con.TOKEN_QUERY
        )
        try:
            return win32security.GetTokenInformation(process_token, win32security.TokenUser)[0]
        finally:
            process_token.Close()


def _check_windows_directory(path: Path) -> None:
    if sys.platform == "win32":
        import ntsecuritycon as rights
        import win32security as security

        flags = security.DACL_SECURITY_INFORMATION | security.OWNER_SECURITY_INFORMATION
        descriptor = security.GetFileSecurity(str(path), flags)
        acl = descriptor.GetSecurityDescriptorDacl()
        if acl is None:
            raise PermissionError("Unrestricted directory")
        trusted = {
            security.ConvertSidToStringSid(_windows_user_sid()),
            "S-1-5-18",  # Local System
            "S-1-5-32-544",  # Built-in administrators
        }
        owner = descriptor.GetSecurityDescriptorOwner()
        if owner is None or security.ConvertSidToStringSid(owner) not in trusted:
            raise PermissionError("Untrusted directory owner")
        # Python's mkdir(mode=0o700) grants OWNER RIGHTS to this verified owner.
        trusted.add("S-1-3-4")
        write_access = (
            rights.FILE_WRITE_DATA
            | rights.FILE_APPEND_DATA
            | rights.FILE_DELETE_CHILD
            | rights.WRITE_DAC
            | rights.WRITE_OWNER
            | rights.DELETE
            | rights.GENERIC_ALL
            | rights.GENERIC_WRITE
        )
        for index in range(acl.GetAceCount()):
            (kind, flags), mask, *_, sid = acl.GetAce(index)
            if flags & security.INHERIT_ONLY_ACE or kind == security.ACCESS_DENIED_ACE_TYPE:
                continue
            if mask & write_access and security.ConvertSidToStringSid(sid) not in trusted:
                raise PermissionError("Shared write access")


def protect_windows_path(path: Path, *, directory: bool = False) -> None:
    if sys.platform == "win32":
        import ntsecuritycon
        import win32security

        sid = _windows_user_sid()
        dacl = win32security.ACL()
        if directory:
            # Preserve current-user access for existing and future children when
            # Windows replaces their inherited ACEs after this directory changes.
            dacl.AddAccessAllowedAceEx(
                win32security.ACL_REVISION_DS,
                win32security.OBJECT_INHERIT_ACE | win32security.CONTAINER_INHERIT_ACE,
                ntsecuritycon.FILE_ALL_ACCESS,
                sid,
            )
        else:
            dacl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, sid)
        win32security.SetNamedSecurityInfo(
            str(path),
            win32security.SE_FILE_OBJECT,
            win32security.DACL_SECURITY_INFORMATION
            | win32security.PROTECTED_DACL_SECURITY_INFORMATION,
            None,
            None,
            dacl,
            None,
        )
