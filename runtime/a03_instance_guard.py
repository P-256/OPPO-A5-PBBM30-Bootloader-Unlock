from contextlib import contextmanager
import ctypes
from ctypes import wintypes


@contextmanager
def single_instance():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    )
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL

    handle = kernel.CreateMutexW(
        None, True, "Local\\OPPOA5_PBBM30_UBL_DeviceOperation_v1"
    )
    if not handle:
        raise OSError(ctypes.get_last_error(), "CreateMutexW failed")
    try:
        if ctypes.get_last_error() == 183:
            raise RuntimeError("another PBBM30 operation is already running")
        yield
    finally:
        kernel.CloseHandle(handle)
