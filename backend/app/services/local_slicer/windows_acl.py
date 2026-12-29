"""Who could replace a program: asked before BamDude's service, which has the system's rights, runs it.

A program in ``C:\\Program Files`` can be changed by administrators only. One in ``D:\\Programs`` usually by every
user of the computer, and running it from the service would hand each of them the system's rights. Read by SID:
the names are translated on a localised Windows.
"""

from __future__ import annotations

import ctypes
import os
import stat
from pathlib import Path

# TrustedInstaller, the owner of Windows' own files.
_TRUSTED_INSTALLER = "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"
_SYSTEM = "S-1-5-18"
_ADMINISTRATORS = "S-1-5-32-544"
# Placeholders for "whoever owns it": no one's access by themselves, and the owner is asked separately.
_OWNER_PLACEHOLDERS = frozenset({"S-1-3-0", "S-1-3-4"})

_WRITE_DATA = 0x2  # a folder: add a file
_APPEND_DATA = 0x4  # a folder: add a folder
_DELETE_CHILD = 0x40
_DELETE = 0x10000
_WRITE_DAC = 0x40000
_WRITE_OWNER = 0x80000
_GENERIC_ALL = 0x10000000
_GENERIC_WRITE = 0x40000000

#: What lets a person replace this file, or put one beside it (a DLL is loaded from the program's folder first).
_CHANGE = (
    _WRITE_DATA | _APPEND_DATA | _DELETE_CHILD | _DELETE | _WRITE_DAC | _WRITE_OWNER | _GENERIC_ALL | _GENERIC_WRITE
)
#: What lets a person put another folder in the place of one below. (``C:\\`` lets every user ADD folders: harmless.)
_REPLACE_BELOW = _DELETE_CHILD | _DELETE | _WRITE_DAC | _WRITE_OWNER | _GENERIC_ALL

_INHERIT_ONLY = 0x08
_ALLOWED, _ALLOWED_CALLBACK = 0, 9
_FILE_OBJECT = 1
_OWNER_INFORMATION, _DACL_INFORMATION = 0x1, 0x4
_TOKEN_QUERY, _TOKEN_USER = 0x8, 1


class _ACL(ctypes.Structure):
    _fields_ = [
        ("AclRevision", ctypes.c_ubyte),
        ("Sbz1", ctypes.c_ubyte),
        ("AclSize", ctypes.c_ushort),
        ("AceCount", ctypes.c_ushort),
        ("Sbz2", ctypes.c_ushort),
    ]


class _ACE(ctypes.Structure):
    """ACCESS_ALLOWED_ACE and its callback twin: the SID starts at ``SidStart``."""

    _fields_ = [
        ("AceType", ctypes.c_ubyte),
        ("AceFlags", ctypes.c_ubyte),
        ("AceSize", ctypes.c_ushort),
        ("Mask", ctypes.c_uint32),
        ("SidStart", ctypes.c_uint32),
    ]


def _libraries():
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    pointer = ctypes.c_void_p
    advapi32.GetNamedSecurityInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32, *[pointer] * 5]
    advapi32.GetNamedSecurityInfoW.restype = ctypes.c_uint32
    advapi32.GetAce.argtypes = [pointer, ctypes.c_uint32, pointer]
    advapi32.ConvertSidToStringSidW.argtypes = [pointer, pointer]
    advapi32.OpenProcessToken.argtypes = [pointer, ctypes.c_uint32, pointer]
    advapi32.GetTokenInformation.argtypes = [pointer, ctypes.c_int, pointer, ctypes.c_uint32, pointer]
    kernel32.GetCurrentProcess.restype = pointer
    kernel32.CloseHandle.argtypes = [pointer]
    kernel32.LocalFree.argtypes = [pointer]
    kernel32.LocalFree.restype = pointer
    return advapi32, kernel32


def _sid_text(advapi32, kernel32, sid: int | None) -> str:
    text = ctypes.c_wchar_p()
    if not sid or not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(sid), ctypes.byref(text)):
        raise OSError("a security identifier could not be read")
    try:
        return text.value or ""
    finally:
        kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))


def own_sid() -> str:
    """The account BamDude runs under."""
    advapi32, kernel32 = _libraries()
    token = ctypes.c_void_p()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
        raise OSError("this process's token could not be read")
    try:
        size = ctypes.c_uint32()
        advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, _TOKEN_USER, buffer, size, ctypes.byref(size)):
            raise OSError("this process's account could not be read")
        # TOKEN_USER starts with the pointer to the SID, which lies in the same buffer.
        return _sid_text(advapi32, kernel32, ctypes.c_void_p.from_buffer(buffer).value)
    finally:
        kernel32.CloseHandle(token)


def _grants(path: Path) -> tuple[str, list[tuple[str, int]]]:
    """The owner of ``path`` and every (SID, rights) its own access list grants; raises OSError when unreadable."""
    advapi32, kernel32 = _libraries()
    owner, dacl, descriptor = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    code = advapi32.GetNamedSecurityInfoW(
        str(path),
        _FILE_OBJECT,
        _OWNER_INFORMATION | _DACL_INFORMATION,
        ctypes.byref(owner),
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if code:
        raise OSError(code, "the access list could not be read", str(path))
    try:
        if not dacl.value:
            raise OSError(f"{path} has no access list: everyone may change it")
        granted = []
        for index in range(_ACL.from_address(dacl.value).AceCount):
            entry = ctypes.c_void_p()
            if not advapi32.GetAce(dacl, index, ctypes.byref(entry)) or not entry.value:
                raise OSError(f"the access list of {path} could not be read")
            ace = _ACE.from_address(entry.value)
            if ace.AceType not in (_ALLOWED, _ALLOWED_CALLBACK) or ace.AceFlags & _INHERIT_ONLY:
                continue
            sid = _sid_text(advapi32, kernel32, entry.value + _ACE.SidStart.offset)
            granted.append((sid, ace.Mask))
        return _sid_text(advapi32, kernel32, owner.value), granted
    finally:
        kernel32.LocalFree(descriptor)


def _trusted() -> set[str]:
    return {_SYSTEM, _ADMINISTRATORS, _TRUSTED_INSTALLER, own_sid()}


def _stranger(path: Path, asked: int, trusted: set[str]) -> str | None:
    """Who else owns this one file or folder or has one of the ``asked`` rights over it; raises OSError."""
    if os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return f"{path} is a link"
    owner, granted = _grants(path)
    if owner not in trusted:
        return owner
    for sid, rights in granted:
        if rights & asked and sid not in trusted and sid not in _OWNER_PLACEHOLDERS:
            return sid
    return None


def changeable_by(folder: Path) -> str | None:
    """Who else could change what is in ``folder`` or the folder itself: a SID or a reason, None when nobody."""
    try:
        return _stranger(folder, _CHANGE, _trusted())
    except OSError as exc:
        return str(exc) or type(exc).__name__


def replaceable_by(program: Path) -> str | None:
    """Who else could change ``program``, a library beside it, its folder or a folder above.

    A SID or a reason, None when nobody. Both slicers' programs only load the DLL that is the slicer. A deny entry never makes a grant harmless here, and what cannot be read is not trusted.
    """
    if os.name != "nt":
        raise RuntimeError("access lists are read on Windows only")
    try:
        trusted = _trusted()
        beside = [Path(entry.path) for entry in os.scandir(program.parent) if entry.name.lower().endswith(".dll")]
        files = {program, *beside}
        for path in (program, *beside, *program.parents):
            asked = _CHANGE if path in files or path == program.parent else _REPLACE_BELOW
            if path == path.parent:
                asked &= ~_DELETE  # a drive itself cannot be deleted
            if who := _stranger(path, asked, trusted):
                return who
    except OSError as exc:
        return str(exc) or type(exc).__name__
    return None
