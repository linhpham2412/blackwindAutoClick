"""Lightweight global hotkey listener using Win32 GetAsyncKeyState."""

from __future__ import annotations

import ctypes
import threading
import time
from collections.abc import Callable

import win32con

_user32 = ctypes.windll.user32

_VK_MAP: dict[str, int] = {
    "F1": win32con.VK_F1,
    "F2": win32con.VK_F2,
    "F3": win32con.VK_F3,
    "F4": win32con.VK_F4,
    "F5": win32con.VK_F5,
    "F6": win32con.VK_F6,
    "F7": win32con.VK_F7,
    "F8": win32con.VK_F8,
    "F9": win32con.VK_F9,
    "F10": win32con.VK_F10,
    "F11": win32con.VK_F11,
    "F12": win32con.VK_F12,
    "ESC": win32con.VK_ESCAPE,
    "ESCAPE": win32con.VK_ESCAPE,
    "PAUSE": win32con.VK_PAUSE,
    "HOME": win32con.VK_HOME,
    "END": win32con.VK_END,
}


class HotkeyListener:
    """Polls global key states in a daemon thread and fires callbacks on key-down."""

    def __init__(self, bindings: dict[str, Callable[[], None]], poll_sec: float = 0.05) -> None:
        self._bindings: list[tuple[int, Callable[[], None]]] = []
        for key_name, cb in bindings.items():
            if not key_name:
                continue
            vk = _VK_MAP.get(key_name.strip().upper())
            if vk is None and len(key_name.strip()) == 1:
                vk = ord(key_name.strip().upper())
            if vk is not None:
                self._bindings.append((vk, cb))
        self._poll_sec = poll_sec
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._was_down: dict[int, bool] = {}

    def start(self) -> None:
        if not self._bindings or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _run(self) -> None:
        while not self._stop_event.is_set():
            for vk, cb in self._bindings:
                is_down = bool(_user32.GetAsyncKeyState(vk) & 0x8000)
                if is_down and not self._was_down.get(vk, False):
                    try:
                        cb()
                    except Exception:
                        pass
                self._was_down[vk] = is_down
            time.sleep(self._poll_sec)
