"""Background and SendInput mouse/keyboard input via Win32 APIs."""

from __future__ import annotations

import ctypes
import time
from contextlib import contextmanager
from typing import Iterator

import win32api
import win32con
import win32gui
import win32process

from blackwind.config import ButtonType

_user32 = ctypes.windll.user32

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("union", _INPUT_UNION),
    ]


def make_lparam(x: int, y: int) -> int:
    """Pack client (x, y) coordinates into a Win32 LPARAM."""
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def resolve_target_hwnd(root_hwnd: int, client_x: int, client_y: int) -> tuple[int, int, int]:
    """Find the deepest visible child window at (client_x, client_y), if any.

    Returns (target_hwnd, target_client_x, target_client_y).
    """
    try:
        screen_pt = win32gui.ClientToScreen(root_hwnd, (int(client_x), int(client_y)))
    except win32gui.error:
        return root_hwnd, int(client_x), int(client_y)

    current = root_hwnd
    cur_x, cur_y = int(client_x), int(client_y)

    # Walk down child hierarchy up to a reasonable depth
    for _ in range(8):
        try:
            child = win32gui.ChildWindowFromPointEx(
                current,
                (cur_x, cur_y),
                win32con.CWP_SKIPINVISIBLE | win32con.CWP_SKIPDISABLED,
            )
        except Exception:
            break
        if not child or child == current:
            break
        try:
            cur_x, cur_y = win32gui.ScreenToClient(child, screen_pt)
            current = child
        except win32gui.error:
            break

    return current, cur_x, cur_y


def background_click(
    root_hwnd: int,
    x: int,
    y: int,
    button: ButtonType = "left",
    hold_sec: float = 0.04,
) -> bool:
    """Send a mouse click to (x, y) in client coordinates without moving the cursor."""
    if not win32gui.IsWindow(root_hwnd):
        return False

    target_hwnd, tx, ty = resolve_target_hwnd(root_hwnd, x, y)
    lparam = make_lparam(tx, ty)

    win32api.PostMessage(target_hwnd, win32con.WM_MOUSEMOVE, 0, lparam)

    if button == "right":
        down_msg, up_msg, wparam = win32con.WM_RBUTTONDOWN, win32con.WM_RBUTTONUP, win32con.MK_RBUTTON
        clicks = 1
    elif button == "double":
        down_msg, up_msg, wparam = win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON
        clicks = 2
    else:
        down_msg, up_msg, wparam = win32con.WM_LBUTTONDOWN, win32con.WM_LBUTTONUP, win32con.MK_LBUTTON
        clicks = 1

    for idx in range(clicks):
        win32api.PostMessage(target_hwnd, down_msg, wparam, lparam)
        time.sleep(hold_sec)
        win32api.PostMessage(target_hwnd, up_msg, 0, lparam)
        if idx + 1 < clicks:
            time.sleep(0.05)

    return True


def _post_key(hwnd: int, vk_code: int) -> None:
    scan = win32api.MapVirtualKey(vk_code, 0)
    lparam_down = 1 | (scan << 16)
    lparam_up = 1 | (scan << 16) | (1 << 30) | (1 << 31)
    win32api.PostMessage(hwnd, win32con.WM_KEYDOWN, vk_code, lparam_down)
    win32api.PostMessage(hwnd, win32con.WM_KEYUP, vk_code, lparam_up)


def background_input_text(
    root_hwnd: int,
    x: int,
    y: int,
    text: str,
    clear_first: bool = True,
    press_enter: bool = False,
    char_delay_sec: float = 0.005,
) -> bool:
    """Click an input element and type text in the background via PostMessage."""
    if not win32gui.IsWindow(root_hwnd):
        return False

    target_hwnd, tx, ty = resolve_target_hwnd(root_hwnd, x, y)
    lparam = make_lparam(tx, ty)

    # Click the field so the target app focuses the input control internally
    win32api.PostMessage(target_hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
    win32api.PostMessage(target_hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
    time.sleep(0.04)
    win32api.PostMessage(target_hwnd, win32con.WM_LBUTTONUP, 0, lparam)
    time.sleep(0.06)

    if clear_first:
        # Works for native Win32 Edit controls; harmless for custom canvases
        win32api.PostMessage(target_hwnd, win32con.EM_SETSEL, 0, -1)
        # Move to end and send backspaces so custom-rendered inputs also clear cleanly
        _post_key(target_hwnd, win32con.VK_END)
        for _ in range(32):
            _post_key(target_hwnd, win32con.VK_BACK)
        time.sleep(0.03)

    for ch in text:
        if ch == "\n":
            _post_key(target_hwnd, win32con.VK_RETURN)
        else:
            win32api.PostMessage(target_hwnd, win32con.WM_CHAR, ord(ch), 1)
        if char_delay_sec > 0:
            time.sleep(char_delay_sec)

    if press_enter:
        time.sleep(0.03)
        _post_key(target_hwnd, win32con.VK_RETURN)

    return True


def _to_virtual_abs(screen_x: int, screen_y: int) -> tuple[int, int]:
    vx = win32api.GetSystemMetrics(win32con.SM_XVIRTUALSCREEN)
    vy = win32api.GetSystemMetrics(win32con.SM_YVIRTUALSCREEN)
    vw = max(1, win32api.GetSystemMetrics(win32con.SM_CXVIRTUALSCREEN))
    vy_h = max(1, win32api.GetSystemMetrics(win32con.SM_CYVIRTUALSCREEN))
    ax = int(((screen_x - vx) * 65535) / max(1, vw - 1))
    ay = int(((screen_y - vy) * 65535) / max(1, vy_h - 1))
    return ax, ay


def _send_mouse_event(flags: int, abs_x: int = 0, abs_y: int = 0) -> None:
    inp = _INPUT(type=INPUT_MOUSE)
    inp.union.mi = _MOUSEINPUT(dx=abs_x, dy=abs_y, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=None)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _send_vk(vk: int, key_up: bool = False) -> None:
    inp = _INPUT(type=INPUT_KEYBOARD)
    flags = KEYEVENTF_KEYUP if key_up else 0
    inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=None)
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _send_unicode_char(ch: str) -> None:
    code = ord(ch)
    for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
        inp = _INPUT(type=INPUT_KEYBOARD)
        inp.union.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=None)
        _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _brief_activate(root_hwnd: int) -> int | None:
    prev_fg = win32gui.GetForegroundWindow()
    if prev_fg == root_hwnd:
        return prev_fg
    fg_tid = win32process.GetWindowThreadProcessId(prev_fg)[0] if prev_fg else 0
    cur_tid = win32api.GetCurrentThreadId()
    attached = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
        win32gui.BringWindowToTop(root_hwnd)
        win32gui.SetForegroundWindow(root_hwnd)
        time.sleep(0.05)
    except win32gui.error:
        pass
    finally:
        if attached:
            try:
                _user32.AttachThreadInput(cur_tid, fg_tid, False)
            except Exception:
                pass
    return prev_fg


def _restore_window_focus(prev_fg: int | None, root_hwnd: int) -> None:
    if prev_fg and prev_fg != root_hwnd and win32gui.IsWindow(prev_fg):
        cur_fg = win32gui.GetForegroundWindow()
        fg_tid = win32process.GetWindowThreadProcessId(cur_fg)[0] if cur_fg else 0
        cur_tid = win32api.GetCurrentThreadId()
        attached = False
        try:
            if fg_tid and fg_tid != cur_tid:
                attached = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
            win32gui.SetForegroundWindow(prev_fg)
        except win32gui.error:
            pass
        finally:
            if attached:
                try:
                    _user32.AttachThreadInput(cur_tid, fg_tid, False)
                except Exception:
                    pass


@contextmanager
def send_input_batch(
    root_hwnd: int,
    activate_window: bool = True,
    restore_cursor: bool = True,
    restore_focus: bool = True,
) -> Iterator[None]:
    """Optionally activate target window once for a batch of SendInput calls, then restore cursor & focus."""
    old_pos = win32api.GetCursorPos() if restore_cursor else None
    prev_fg = _brief_activate(root_hwnd) if activate_window else None
    try:
        yield
    finally:
        if old_pos is not None:
            try:
                win32api.SetCursorPos(old_pos)
            except Exception:
                pass
        if activate_window and restore_focus:
            _restore_window_focus(prev_fg, root_hwnd)


def _is_point_uncovered(root_hwnd: int, screen_x: int, screen_y: int) -> bool:
    """Return True if screen_x, screen_y hits root_hwnd (or one of its descendants) on top."""
    hit = win32gui.WindowFromPoint((int(screen_x), int(screen_y)))
    if not hit:
        return False
    # GA_ROOT = 2
    root_hit = _user32.GetAncestor(hit, 2)
    return hit == root_hwnd or root_hit == root_hwnd


def send_input_click(
    root_hwnd: int,
    x: int,
    y: int,
    button: ButtonType = "left",
    restore_cursor: bool = True,
    restore_focus: bool = True,
    skip_if_covered: bool = False,
    hold_sec: float = 0.04,
) -> bool:
    """Click (x, y) in client coordinates using OS-level SendInput (for WinUI 3 / UWP / RawInput)."""
    if not win32gui.IsWindow(root_hwnd):
        return False

    try:
        sx, sy = win32gui.ClientToScreen(root_hwnd, (int(x), int(y)))
    except win32gui.error:
        return False

    if skip_if_covered and not _is_point_uncovered(root_hwnd, sx, sy):
        return False

    old_pos = win32api.GetCursorPos() if restore_cursor else None
    prev_fg = _brief_activate(root_hwnd) if restore_focus else None
    try:
        ax, ay = _to_virtual_abs(sx, sy)
        _send_mouse_event(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, ax, ay)
        time.sleep(0.01)

        if button == "right":
            down_f, up_f, clicks = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 1
        elif button == "double":
            down_f, up_f, clicks = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 2
        else:
            down_f, up_f, clicks = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 1

        for idx in range(clicks):
            _send_mouse_event(down_f)
            time.sleep(hold_sec)
            _send_mouse_event(up_f)
            if idx + 1 < clicks:
                time.sleep(0.05)
        return True
    finally:
        if old_pos is not None:
            try:
                win32api.SetCursorPos(old_pos)
            except Exception:
                pass
        if restore_focus:
            _restore_window_focus(prev_fg, root_hwnd)


def send_input_text(
    root_hwnd: int,
    x: int,
    y: int,
    text: str,
    clear_first: bool = True,
    press_enter: bool = False,
    restore_cursor: bool = True,
    restore_focus: bool = True,
    skip_if_covered: bool = False,
    char_delay_sec: float = 0.005,
) -> bool:
    """Click an input field and type text using OS-level SendInput."""
    if not win32gui.IsWindow(root_hwnd):
        return False

    old_pos = win32api.GetCursorPos() if restore_cursor else None
    prev_fg = _brief_activate(root_hwnd) if restore_focus else None
    try:
        if not send_input_click(
            root_hwnd,
            x,
            y,
            button="left",
            restore_cursor=False,
            restore_focus=False,
            skip_if_covered=skip_if_covered,
        ):
            return False
        time.sleep(0.05)

        if clear_first:
            _send_vk(win32con.VK_CONTROL, key_up=False)
            _send_vk(ord("A"), key_up=False)
            _send_vk(ord("A"), key_up=True)
            _send_vk(win32con.VK_CONTROL, key_up=True)
            _send_vk(win32con.VK_BACK, key_up=False)
            _send_vk(win32con.VK_BACK, key_up=True)
            time.sleep(0.03)

        for ch in text:
            if ch == "\n":
                _send_vk(win32con.VK_RETURN, key_up=False)
                _send_vk(win32con.VK_RETURN, key_up=True)
            else:
                _send_unicode_char(ch)
            if char_delay_sec > 0:
                time.sleep(char_delay_sec)

        if press_enter:
            time.sleep(0.03)
            _send_vk(win32con.VK_RETURN, key_up=False)
            _send_vk(win32con.VK_RETURN, key_up=True)

        return True
    finally:
        if old_pos is not None:
            try:
                win32api.SetCursorPos(old_pos)
            except Exception:
                pass
        if restore_focus:
            _restore_window_focus(prev_fg, root_hwnd)
