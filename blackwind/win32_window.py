"""Win32 window discovery, non-intrusive restore, and background frame capture."""

from __future__ import annotations

import ctypes
import re
import time
from dataclasses import dataclass

import numpy as np
import win32api
import win32con
import win32gui
import win32process
import win32ui

from blackwind.config import WindowConfig

# PrintWindow flags
PW_CLIENTONLY = 0x00000001
PW_RENDERFULLCONTENT = 0x00000002

# Process access flags
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32
_psapi = ctypes.windll.psapi


def enable_dpi_awareness() -> None:
    """Ensure process coordinates match physical pixels on high-DPI displays."""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            _user32.SetProcessDPIAware()
        except Exception:
            pass


@dataclass
class WindowInfo:
    """Metadata for a top-level Windows window."""

    hwnd: int
    title: str
    pid: int
    process_name: str
    is_minimized: bool
    width: int
    height: int


def _get_process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = ctypes.c_ulong(260)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            full_path = buf.value
            return full_path.rsplit("\\", 1)[-1]
        # Fallback to GetModuleBaseNameW
        if _psapi.GetModuleBaseNameW(handle, None, buf, 260):
            return buf.value
        return ""
    finally:
        _kernel32.CloseHandle(handle)


def list_windows(include_empty_titles: bool = False) -> list[WindowInfo]:
    """Enumerate all visible (including minimized) top-level windows."""
    results: list[WindowInfo] = []

    def _enum_cb(hwnd: int, _: object) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd) or ""
        if not include_empty_titles and not title.strip():
            return True

        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc_name = _get_process_name(pid)
        is_min = bool(win32gui.IsIconic(hwnd))
        try:
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            w, h = max(0, right - left), max(0, bottom - top)
        except win32gui.error:
            w, h = 0, 0

        results.append(
            WindowInfo(
                hwnd=hwnd,
                title=title,
                pid=pid,
                process_name=proc_name,
                is_minimized=is_min,
                width=w,
                height=h,
            )
        )
        return True

    win32gui.EnumWindows(_enum_cb, None)
    return results


def find_window(cfg: WindowConfig) -> WindowInfo | None:
    """Find the first window matching the given WindowConfig."""
    if cfg.hwnd:
        if win32gui.IsWindow(cfg.hwnd):
            title = win32gui.GetWindowText(cfg.hwnd) or ""
            _, pid = win32process.GetWindowThreadProcessId(cfg.hwnd)
            left, top, right, bottom = win32gui.GetClientRect(cfg.hwnd)
            return WindowInfo(
                hwnd=cfg.hwnd,
                title=title,
                pid=pid,
                process_name=_get_process_name(pid),
                is_minimized=bool(win32gui.IsIconic(cfg.hwnd)),
                width=max(0, right - left),
                height=max(0, bottom - top),
            )
        return None

    title_re = re.compile(cfg.title_regex, re.IGNORECASE) if cfg.title_regex else None
    title_sub = cfg.title.lower() if cfg.title else None
    proc_target = cfg.process_name.lower() if cfg.process_name else None

    for win in list_windows():
        if title_sub and title_sub not in win.title.lower():
            continue
        if title_re and not title_re.search(win.title):
            continue
        if proc_target and proc_target != win.process_name.lower():
            continue
        return win
    return None


def ensure_capturable(hwnd: int, restore_if_minimized: bool = True) -> bool:
    """Ensure the window is not minimized so it can render frames in the background.

    Uses SW_SHOWNOACTIVATE when restoring so focus is not stolen from the user.
    """
    if not win32gui.IsWindow(hwnd):
        return False

    if win32gui.IsIconic(hwnd):
        if not restore_if_minimized:
            return False
        win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
        time.sleep(0.18)
    return True


def capture_client_frame(hwnd: int) -> np.ndarray | None:
    """Capture the client area of a window in the background as a BGR numpy array."""
    if not win32gui.IsWindow(hwnd) or win32gui.IsIconic(hwnd):
        return None

    try:
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
    except win32gui.error:
        return None

    width = right - left
    height = bottom - top
    if width <= 0 or height <= 0:
        return None

    hwnd_dc = win32gui.GetDC(hwnd)
    if not hwnd_dc:
        return None

    mfc_dc = None
    save_dc = None
    bitmap = None
    try:
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        bitmap = win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        save_dc.SelectObject(bitmap)

        # PW_CLIENTONLY | PW_RENDERFULLCONTENT works for DirectX/OpenGL/DWM windows even when occluded
        ok = _user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), PW_CLIENTONLY | PW_RENDERFULLCONTENT)
        if not ok:
            # Fallback to BitBlt
            save_dc.BitBlt((0, 0), (width, height), mfc_dc, (0, 0), win32con.SRCCOPY)

        raw_bits = bitmap.GetBitmapBits(True)
        img = np.frombuffer(raw_bits, dtype=np.uint8).reshape((height, width, 4))
        # Drop alpha channel -> BGR
        return img[:, :, :3].copy()
    except Exception:
        return None
    finally:
        if bitmap is not None:
            try:
                win32gui.DeleteObject(bitmap.GetHandle())
            except Exception:
                pass
        if save_dc is not None:
            try:
                save_dc.DeleteDC()
            except Exception:
                pass
        if mfc_dc is not None:
            try:
                mfc_dc.DeleteDC()
            except Exception:
                pass
        win32gui.ReleaseDC(hwnd, hwnd_dc)
