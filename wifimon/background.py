"""Rodar sem janela: uma só instância por modo, e como pará-la."""

import ctypes
import os
from ctypes import wintypes
from pathlib import Path

import psutil

ERROR_ALREADY_EXISTS = 183


def claim(name):
    """Marca esta instância. Devolve None se já houver outra com o mesmo nome."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    handle = kernel.CreateMutexW(None, False, f"Local\\MonitorWiFi.{name}")
    if not handle or ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return None
    return handle  # liberado pelo Windows quando o processo termina


def is_monitor(cmdline, app):
    """A linha de comando é este programa monitorando (com ou sem janela)?"""
    if not cmdline or "--modo" not in cmdline or "--parar" in cmdline:
        return False
    wanted = os.path.normcase(str(app))
    return any(os.path.normcase(str(Path(arg))) == wanted for arg in cmdline)


def stop(app):
    """Encerra os monitores abertos a partir deste app.py. Devolve quantos."""
    found = []
    for process in psutil.process_iter(["pid", "cmdline"]):
        if process.pid != os.getpid() and is_monitor(process.info["cmdline"], app):
            try:
                process.terminate()
                found.append(process)
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                pass
    psutil.wait_procs(found, timeout=5)
    return len(found)
