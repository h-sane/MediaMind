"""Reading a file without locking it against Explorer on Windows.

Python's `open()` on Windows asks for read and write sharing but not delete sharing. While
such a file is open, Explorer cannot rename, move or delete that file. Hashing a large video can
keep a file open for minutes, so every plain read here goes through `open_shared`, which also
allows delete sharing: the file can be renamed, moved or deleted while it is read, and the read
finishes on the open handle (the watcher picks the change up afterwards).

Windows never lets a folder be renamed or moved while any file in it is open, whatever the
sharing (tests/test_shared_open.py shows both on the Windows runner). Making new folders beside
an open file is never blocked.

Elsewhere `open_shared` is the same as `open(path, "rb")`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

if os.name == "nt":  # pragma: no cover - exercised on Windows only
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _GENERIC_READ = 0x80000000
    _SHARE_ALL = 0x1 | 0x2 | 0x4  # read, write, delete
    _OPEN_EXISTING = 3
    _FILE_ATTRIBUTE_NORMAL = 0x80
    _INVALID_HANDLE = wintypes.HANDLE(-1).value

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CreateFileW = _kernel32.CreateFileW
    _CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    _CreateFileW.restype = wintypes.HANDLE
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = (wintypes.HANDLE,)

    def held_for_writing(path: str | Path) -> bool:
        """True while another program has the file open for writing: Windows then refuses a handle
        that does not share writing. A downloader keeps its file open this way."""
        handle = _CreateFileW(
            os.fspath(path), _GENERIC_READ, 0x1 | 0x4, None, _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None
        )
        if handle == _INVALID_HANDLE:
            return ctypes.get_last_error() == 32  # ERROR_SHARING_VIOLATION
        _CloseHandle(handle)
        return False

    def open_shared(path: str | Path, buffering: int = -1) -> BinaryIO:
        handle = _CreateFileW(
            os.fspath(path), _GENERIC_READ, _SHARE_ALL, None, _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None
        )
        if handle == _INVALID_HANDLE:
            err = ctypes.get_last_error()
            raise ctypes.WinError(err, f"{ctypes.FormatError(err)}: {os.fspath(path)!r}")
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except Exception:
            _CloseHandle(handle)
            raise
        return os.fdopen(fd, "rb", buffering=buffering)

else:

    def held_for_writing(path: str | Path) -> bool:
        return False  # no such lock to ask about outside Windows

    def open_shared(path: str | Path, buffering: int = -1) -> BinaryIO:
        return open(path, "rb", buffering=buffering)
