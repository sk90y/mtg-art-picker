"""Check the actual Windows GUI in an empty directory without a deck or network calls."""

import ctypes
import pathlib
import subprocess
import sys
import tempfile
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.FindWindowW.restype = ctypes.c_void_p
user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
exe = pathlib.Path(sys.argv[1]).resolve()
title = "MTG Art Picker — Start"
with tempfile.TemporaryDirectory() as folder:
    with subprocess.Popen([str(exe)], cwd=folder) as process:
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"Application exited before startup ({process.returncode})")
                window = user32.FindWindowW(None, title)
                if window:
                    print(f"Found {title}")
                    if not user32.PostMessageW(window, 0x0010, 0, 0):  # WM_CLOSE
                        raise ctypes.WinError(ctypes.get_last_error())
                    if process.wait(timeout=30) != 0:
                        raise RuntimeError(f"Unexpected exit code {process.returncode}")
                    print("Packaged application closed successfully")
                    break
                time.sleep(0.25)
            else:
                raise TimeoutError("Packaged application did not display the start dialog")
        finally:
            if process.poll() is None:
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False)
