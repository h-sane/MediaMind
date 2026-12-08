"""Who is at the other end of a named pipe. Any account on the PC can create a pipe with
MediaMind's name, and it would receive the folder paths the command line sends."""

from __future__ import annotations

import ctypes
import msvcrt
from ctypes import wintypes

_QUERY_LIMITED = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1


def served_by_this_user(fileno: int) -> bool:
    """False when the pipe's server runs as someone else, or that cannot be established."""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.OpenProcess.restype = k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    adv.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

    pid = wintypes.ULONG()
    if not k32.GetNamedPipeServerProcessId(wintypes.HANDLE(msvcrt.get_osfhandle(fileno)), ctypes.byref(pid)):
        return False

    def user_of(process):
        """A buffer starting with a pointer to the user's SID, or None."""
        token, size = wintypes.HANDLE(), wintypes.DWORD()
        if not adv.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            buffer = ctypes.create_string_buffer(256)
            ok = adv.GetTokenInformation(token, _TOKEN_USER, buffer, len(buffer), ctypes.byref(size))
            return buffer if ok else None
        finally:
            k32.CloseHandle(token)

    server = k32.OpenProcess(_QUERY_LIMITED, False, pid.value)
    if not server:
        return False
    try:
        theirs, ours = user_of(server), user_of(k32.GetCurrentProcess())
        if theirs is None or ours is None:
            return False
        sid = lambda b: ctypes.cast(b, ctypes.POINTER(ctypes.c_void_p))[0]
        return bool(adv.EqualSid(sid(theirs), sid(ours)))
    finally:
        k32.CloseHandle(server)
