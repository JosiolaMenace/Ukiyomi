"""Mouse "on the overlay" while reading (mouse_layer setting).

After Alt+S, a low-level mouse hook (WH_MOUSE_LL) holds back movements, clicks and wheel before
Windows applies them: the real cursor stays frozen (and hidden) where it was at capture time, and
the software underneath, a game for example, no longer sees the mouse move. Ukiyomi follows a virtual
pointer instead, which it draws on the overlay and which is used for hover, selection and clicks on the card.

Natural exit (`pass_clicks`, `pass_wheel`): a click outside the card, or a wheel notch outside the highlighted
word (`wheel_zone`), ends the overlay on the spot: the real cursor reappears under Ukiyomi's pointer and
the event goes to the software underneath, without an extra click to "leave" Ukiyomi. `left` tells the interface.

Limit: games that read raw mouse movements themselves (Raw Input) still receive them;
Windows does not let an ordinary program hold them back.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from ...pointer import WM_MOUSEMOVE, WM_MOUSEWHEEL, Point, PointerState, Rect   # shared logic

IS_WINDOWS = sys.platform == "win32"

# Windows pointer speed (setting 1 to 20, 10 by default) -> pixels per raw mouse unit
SPEED_GAIN = (1 / 32, 1 / 16, 1 / 8, 2 / 8, 3 / 8, 4 / 8, 5 / 8, 6 / 8, 7 / 8, 1.0,
              1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 2.75, 3.0, 3.25, 3.5)


# ---------------------------------------------------------------- Windows
WM_APP = 0x8000
WM_APP_ENGAGE, WM_APP_UNHOOK, WM_QUIT, WM_INPUT = WM_APP + 11, WM_APP + 12, 0x0012, 0x00FF
WM_APP_WHEEL = WM_APP + 13   # wParam 1 / 0: hold only the wheel (without the mouse layer)
WM_APP_REPLAY = WM_APP + 14  # replay the exit click under the pointer
# pressed button -> SendInput flag (MOUSEEVENTF_LEFTDOWN…)
REPLAY_FLAGS = {0x0201: 0x0002, 0x0204: 0x0008, 0x0207: 0x0020, 0x020B: 0x0080}
WH_MOUSE_LL, RIDEV_INPUTSINK, RIDEV_REMOVE, RID_INPUT = 14, 0x100, 0x1, 0x10000003
MOUSE_MOVE_ABSOLUTE = 0x01
SPI_GETMOUSESPEED, SPI_SETCURSORS = 0x0070, 0x0057
# System cursors replaced by an empty cursor during the overlay (arrow, text, hand, wait…)
SYSTEM_CURSORS = (32512, 32513, 32514, 32515, 32516, 32642, 32643, 32644, 32645, 32646, 32648, 32649,
                  32650, 32651, 32671, 32672)

if IS_WINDOWS:
    from ctypes import wintypes as W

    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, W.WPARAM, W.LPARAM)
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("pt", W.POINT), ("mouseData", W.DWORD), ("flags", W.DWORD), ("time", W.DWORD),
                    ("extra", ctypes.c_size_t)]

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", W.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", W.HINSTANCE), ("hIcon", W.HICON),
                    ("hCursor", W.HANDLE), ("hbrBackground", W.HBRUSH), ("lpszMenuName", W.LPCWSTR),
                    ("lpszClassName", W.LPCWSTR)]

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [("usUsagePage", W.USHORT), ("usUsage", W.USHORT), ("dwFlags", W.DWORD),
                    ("hwndTarget", W.HWND)]

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [("dwType", W.DWORD), ("dwSize", W.DWORD), ("hDevice", W.HANDLE), ("wParam", W.WPARAM)]

    class RAWMOUSE(ctypes.Structure):
        _fields_ = [("usFlags", W.USHORT), ("ulButtons", W.ULONG), ("ulRawButtons", W.ULONG),
                    ("lLastX", W.LONG), ("lLastY", W.LONG), ("ulExtraInformation", W.ULONG)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("mouseData", W.DWORD), ("dwFlags", W.DWORD),
                    ("time", W.DWORD), ("dwExtraInfo", ctypes.c_size_t)]

    class INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("_pad", ctypes.c_byte * 32)]   # size of the union (KEYBDINPUT…)
        _anonymous_ = ("u",)
        _fields_ = [("type", W.DWORD), ("u", _U)]

    class RAWINPUT(ctypes.Structure):
        _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE)]

    _u32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, W.HINSTANCE, W.DWORD]
    _u32.SetWindowsHookExW.restype = W.HHOOK
    _u32.CallNextHookEx.argtypes = [W.HHOOK, ctypes.c_int, W.WPARAM, W.LPARAM]
    _u32.CallNextHookEx.restype = LRESULT
    _u32.UnhookWindowsHookEx.argtypes = [W.HHOOK]
    _u32.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    _u32.DefWindowProcW.restype = LRESULT
    _u32.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, W.HWND, W.HMENU, W.HINSTANCE, W.LPVOID]
    _u32.CreateWindowExW.restype = W.HWND
    _u32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    _u32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), W.UINT, W.UINT]
    _u32.GetRawInputData.argtypes = [W.HANDLE, W.UINT, W.LPVOID, ctypes.POINTER(W.UINT), W.UINT]
    _u32.GetRawInputData.restype = W.UINT
    _u32.GetPhysicalCursorPos.argtypes = [ctypes.POINTER(W.POINT)]
    _u32.SetPhysicalCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    _u32.GetClipCursor.argtypes = [ctypes.POINTER(W.RECT)]
    _u32.MonitorFromPoint.argtypes = [W.POINT, W.DWORD]
    _u32.MonitorFromPoint.restype = W.HMONITOR
    _u32.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
    _u32.PeekMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
    _u32.PostThreadMessageW.argtypes = [W.DWORD, W.UINT, W.WPARAM, W.LPARAM]
    _u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _u32.GetAsyncKeyState.restype = ctypes.c_short
    _u32.CreateCursor.argtypes = [W.HINSTANCE, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_void_p, ctypes.c_void_p]
    _u32.CreateCursor.restype = W.HANDLE
    _u32.SetSystemCursor.argtypes = [W.HANDLE, W.DWORD]
    _u32.SystemParametersInfoW.argtypes = [W.UINT, W.UINT, ctypes.c_void_p, W.UINT]
    _u32.SendInput.argtypes = [W.UINT, ctypes.c_void_p, ctypes.c_int]
    _k32.GetModuleHandleW.argtypes = [W.LPCWSTR]
    _k32.GetModuleHandleW.restype = W.HMODULE
    _k32.GetCurrentThreadId.restype = W.DWORD


def mouse_speed_gain() -> float:
    """Pointer speed set in Windows, in pixels per raw mouse unit."""
    if not IS_WINDOWS:
        return 1.0
    speed = ctypes.c_int(10)
    _u32.SystemParametersInfoW(SPI_GETMOUSESPEED, 0, ctypes.byref(speed), 0)
    return SPEED_GAIN[min(max(speed.value, 1), 20) - 1]


def hide_system_cursors() -> None:
    """Replaces Windows' cursors with an empty cursor (in all software)."""
    if not IS_WINDOWS:
        return
    inst = _k32.GetModuleHandleW(None)
    and_mask, xor_mask = (ctypes.c_ubyte * 128)(*([0xFF] * 128)), (ctypes.c_ubyte * 128)()
    for cid in SYSTEM_CURSORS:
        blank = _u32.CreateCursor(inst, 0, 0, 32, 32, and_mask, xor_mask)
        if blank:
            _u32.SetSystemCursor(blank, cid)   # Windows keeps this cursor and will destroy it itself


def restore_system_cursors() -> None:
    """Restores the cursors chosen in Windows' settings."""
    if IS_WINDOWS:
        _u32.SystemParametersInfoW(SPI_SETCURSORS, 0, None, 0)


class MouseLayer(threading.Thread):
    """The mouse hook, in a dedicated thread with its message loop (the hook is called there).

    Two uses: the full mouse layer (`engage`), or only the wheel (`capture_wheel`): the mouse
    moves and clicks normally, only the wheel notches are held and reported.

    `notify()` is called from that thread when the pointer moves or a button is pressed: only one call
    pending at a time, until `ack()` (relay it to the interface through a Qt signal)."""

    WATCHDOG_S = 3.0   # with no sign of life from the interface during this time, the mouse is given back

    def __init__(self, notify: Callable[[], None], marker: Optional[Path] = None) -> None:
        super().__init__(name="mouse-layer", daemon=True)
        self.notify = notify
        self.marker = marker           # file present while the cursors are hidden
        self.state = PointerState()
        self._lock = threading.Lock()
        self._tid = 0
        self._ready = threading.Event()
        self._engaged_ev = threading.Event()
        self._request: Optional[tuple[Point, Rect, bool]] = None
        self._ok = False
        self._pending = False
        self._beat = time.monotonic()
        self._hook = None
        self._hwnd = None
        self._raw = [0, 0, False, 0.0]     # accumulated raw movement: dx, dy, absolute, time of the last one
        self._hidden = False
        self._raw_on = False           # raw movements received (only during the mouse layer)
        self.wheel_only = False        # wheel alone held (without the mouse layer)
        self._hook_proc = HOOKPROC(self._on_hook) if IS_WINDOWS else None
        self._wnd_proc = WNDPROC(self._on_window) if IS_WINDOWS else None

    # ------------------------------------------------------------ interface side
    def start(self) -> None:
        super().start()
        self._ready.wait(2)

    @property
    def active(self) -> bool:
        return self.state.active

    @property
    def pos(self) -> Point:
        return self.state.pos

    # natural exit: set by the interface, read by the hook (see PointerState)
    @property
    def pass_clicks(self) -> bool:
        return self.state.pass_clicks

    @pass_clicks.setter
    def pass_clicks(self, on: bool) -> None:
        self.state.pass_clicks = bool(on)

    @property
    def pass_wheel(self) -> bool:
        return self.state.pass_wheel

    @pass_wheel.setter
    def pass_wheel(self, on: bool) -> None:
        self.state.pass_wheel = bool(on)

    @property
    def wheel_zone(self) -> bool:
        return self.state.wheel_zone

    @wheel_zone.setter
    def wheel_zone(self, on: bool) -> None:
        self.state.wheel_zone = bool(on)

    def set_keep(self, rects: list[Rect]) -> None:
        """Areas (physical pixels) where clicks stay with Ukiyomi: the card."""
        with self._lock:
            self.state.keep = list(rects)

    def take_left(self) -> bool:
        """True once if the overlay has just ended on a click or wheel notch that was let through."""
        with self._lock:
            left, self.state.left = self.state.left, False
        return left

    @property
    def left_by_click(self) -> bool:
        """After take_left(): the overlay ended on a click (False: on the wheel)."""
        return self.state.left_click

    def engage(self, start: Point, bounds: Rect, hide_cursor: bool = True, timeout: float = 2.0) -> bool:
        """Holds the mouse; the virtual pointer starts at `start` and stays within `bounds`."""
        if not IS_WINDOWS or not self._tid:
            return False
        self.beat()
        self._engaged_ev.clear()
        self._request = (start, bounds, hide_cursor)
        _u32.PostThreadMessageW(self._tid, WM_APP_ENGAGE, 0, 0)
        self._engaged_ev.wait(timeout)
        return self._ok and self.state.active

    def capture_wheel(self, on: bool) -> None:
        """Holds the wheel (and only it); its notches arrive in `take_events` ("wheel", delta, x, y)."""
        if IS_WINDOWS and self._tid:
            self.beat()
            _u32.PostThreadMessageW(self._tid, WM_APP_WHEEL, 1 if on else 0, 0)

    def set_bounds(self, bounds: Rect) -> None:
        with self._lock:
            self.state.set_bounds(bounds)

    def release(self, warp: Optional[Point] = None) -> None:
        """Gives the mouse back (the release of a button pressed on the overlay stays held). With `warp`, the real
        cursor reappears at this point (where Ukiyomi's pointer was) instead of its previous place."""
        with self._lock:
            self.state.release()
            done = not self.state.engaged
        self._show_cursors()
        if warp is not None and IS_WINDOWS:
            _u32.SetPhysicalCursorPos(int(warp[0]), int(warp[1]))
        if done and self._tid:
            _u32.PostThreadMessageW(self._tid, WM_APP_UNHOOK, 0, 0)

    def take_events(self) -> list[tuple]:
        with self._lock:
            out = list(self.state.events)
            self.state.events.clear()
        return out

    def ack(self) -> None:
        self._pending = False

    def beat(self) -> None:
        """Sign of life from the interface (timer): without it, the hook gives the mouse back (WATCHDOG_S)."""
        self._beat = time.monotonic()

    def stop(self) -> None:
        self.wheel_only = False
        self.release()
        if self._tid:
            _u32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)

    @staticmethod
    def recover(marker: Optional[Path]) -> bool:
        """At startup: cursors left hidden (Ukiyomi stopped abruptly during the overlay) -> restored."""
        if marker is None or not marker.exists():
            return False
        restore_system_cursors()
        try:
            marker.unlink()
        except OSError:
            pass
        return True

    # ------------------------------------------------------------ cursors
    def _hide_cursors(self) -> None:
        if self._hidden:
            return
        if self.marker is not None:
            try:
                self.marker.parent.mkdir(parents=True, exist_ok=True)
                self.marker.write_text("cursors hidden by Ukiyomi's mouse layer\n", encoding="utf-8")
            except OSError:
                pass
        self._hidden = True
        hide_system_cursors()

    def _show_cursors(self) -> None:
        if not self._hidden:
            return
        self._hidden = False
        restore_system_cursors()
        if self.marker is not None:
            try:
                self.marker.unlink()
            except OSError:
                pass

    # ------------------------------------------------------------ hook thread
    def run(self) -> None:
        self._tid = _k32.GetCurrentThreadId()
        inst = _k32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc, wc.hInstance, wc.lpszClassName = self._wnd_proc, inst, "UkiyomiMouseLayer"
        _u32.RegisterClassW(ctypes.byref(wc))
        self._hwnd = _u32.CreateWindowExW(0, "UkiyomiMouseLayer", "Ukiyomi", 0, 0, 0, 0, 0, None, None, inst, None)
        msg = W.MSG()
        _u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)   # creates the message queue
        self._ready.set()
        while _u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            try:
                if msg.message == WM_APP_ENGAGE and not msg.hWnd:
                    self._do_engage(inst)
                elif msg.message == WM_APP_REPLAY and not msg.hWnd:
                    self._replay()
                elif msg.message == WM_APP_UNHOOK and not msg.hWnd:
                    if not self.state.engaged:   # exit through a click: cursors restored here, outside the hook
                        self._show_cursors()
                    self._unhook()
                elif msg.message == WM_APP_WHEEL and not msg.hWnd:
                    self.wheel_only = bool(msg.wParam)
                    if self.wheel_only:
                        self._install(inst, raw=False)   # wheel alone: no need for raw movements
                    else:
                        self._unhook()
                else:
                    _u32.TranslateMessage(ctypes.byref(msg))
                    _u32.DispatchMessageW(ctypes.byref(msg))
            except Exception:  # noqa: BLE001 — never kill the loop (the hook depends on it)
                self._engaged_ev.set()
        with self._lock:
            self.state.engaged = self.state.draining = False
        self._unhook()
        self._show_cursors()

    def _do_engage(self, inst) -> None:
        req, self._request = self._request, None
        if req is None:
            return
        start, bounds, hide = req
        self._install(inst, raw=True)
        self._ok = bool(self._hook)
        if self._ok:
            self._raw[:] = [0, 0, False, 0.0]
            with self._lock:
                self.state.engage(start, bounds, mouse_speed_gain())
            if hide:
                self._hide_cursors()
        self._engaged_ev.set()

    def _install(self, inst, raw: bool) -> None:
        """Sets the mouse hook; with `raw`, also receives raw movements (mouse layer only:
        to follow the mouse at the screen edge). Without the layer, each movement would wake Ukiyomi for nothing."""
        if not self._hook:
            self._hook = _u32.SetWindowsHookExW(WH_MOUSE_LL, self._hook_proc, inst, 0)
        if raw and self._hook and self._hwnd and not self._raw_on:
            rid = RAWINPUTDEVICE(1, 2, RIDEV_INPUTSINK, self._hwnd)
            self._raw_on = bool(_u32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(rid)))

    def _unhook(self) -> None:
        if self.state.engaged:
            return
        if self._raw_on:   # overlay closed: no more raw movements, even if the wheel stays held
            rid = RAWINPUTDEVICE(1, 2, RIDEV_REMOVE, None)
            _u32.RegisterRawInputDevices(ctypes.byref(rid), 1, ctypes.sizeof(rid))
            self._raw_on = False
        if self.wheel_only or not self._hook:
            return
        _u32.UnhookWindowsHookEx(self._hook)
        self._hook = None

    def _signal(self) -> None:
        if not self._pending:
            self._pending = True
            try:
                self.notify()
            except Exception:  # noqa: BLE001 — never an exception in the hook
                pass

    @staticmethod
    def _edge(p: Point, sx: int, sy: int) -> bool:
        q = W.POINT(p[0] + sx, p[1] + sy)
        clip = W.RECT()
        if _u32.GetClipCursor(ctypes.byref(clip)) and not (clip.left <= q.x < clip.right
                                                             and clip.top <= q.y < clip.bottom):
            return True
        return not _u32.MonitorFromPoint(q, 0)   # MONITOR_DEFAULTTONULL: outside every screen

    def _on_hook(self, code: int, wparam: int, lparam: int) -> int:
        try:
            if code == 0 and (self.state.engaged or self.wheel_only):
                if time.monotonic() - self._beat > self.WATCHDOG_S:   # the interface no longer responds
                    with self._lock:
                        self.state.engaged = self.state.draining = False
                    self.wheel_only = False
                    self._show_cursors()
                    _u32.PostThreadMessageW(self._tid, WM_APP_UNHOOK, 0, 0)
                elif self.state.engaged:
                    if self._handle(int(wparam), MSLLHOOKSTRUCT.from_address(lparam)):
                        return 1
                elif int(wparam) == WM_MOUSEWHEEL:   # wheel alone: held and reported, the rest goes through
                    info = MSLLHOOKSTRUCT.from_address(lparam)
                    delta = (info.mouseData >> 16) & 0xFFFF
                    with self._lock:
                        self.state.events.append(("wheel", delta - 0x10000 if delta >= 0x8000 else delta,
                                                  info.pt.x, info.pt.y))
                    self._signal()
                    return 1
        except Exception:  # noqa: BLE001 — if anything goes wrong, the event goes through normally
            pass
        return _u32.CallNextHookEx(None, code, wparam, lparam)

    def _handle(self, msg: int, info) -> bool:
        real, raw = W.POINT(), None
        if msg == WM_MOUSEMOVE:
            _u32.GetPhysicalCursorPos(ctypes.byref(real))
            dx, dy, absolute, t = self._raw
            self._raw[:] = [0, 0, False, 0.0]
            if t and time.monotonic() - t < 0.1:
                raw = (dx, dy, absolute)
        with self._lock:
            before = (self.state.pos, len(self.state.events))
            block = self.state.handle(msg, (info.pt.x, info.pt.y), info.mouseData, (real.x, real.y), raw,
                                      self._edge)
            changed = (self.state.pos, len(self.state.events)) != before
            done = not self.state.engaged
            left = done and self.state.left
        if left:
            # the real cursor goes under Ukiyomi's pointer; the wheel goes through as is, the click is held then
            # replayed once the hook has exited (otherwise Windows would send it at the frozen cursor's place)
            x, y = self.state.pos
            _u32.SetPhysicalCursorPos(x, y)
            if self.state.replay is not None:
                _u32.PostThreadMessageW(self._tid, WM_APP_REPLAY, 0, 0)
            self._signal()
        if done:
            _u32.PostThreadMessageW(self._tid, WM_APP_UNHOOK, 0, 0)
        elif changed:
            self._signal()
        return block

    def _replay(self) -> None:
        """Sends the exit click: it starts at the cursor's current place, under Ukiyomi's pointer. Its
        release comes from the real mouse (the overlay no longer holds it)."""
        replay, self.state.replay = self.state.replay, None
        if replay is None:
            return
        msg, data = replay
        flags = REPLAY_FLAGS.get(msg)
        if flags is None:
            return
        inp = INPUT(type=0)   # INPUT_MOUSE
        inp.mi = MOUSEINPUT(0, 0, (data >> 16) & 0xFFFF if msg == 0x020B else 0, flags, 0, 0)
        _u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _on_window(self, hwnd, msg, wparam, lparam) -> int:
        if msg == WM_INPUT and self.state.active:
            try:
                data = RAWINPUT()
                size = W.UINT(ctypes.sizeof(data))
                if _u32.GetRawInputData(W.HANDLE(lparam), RID_INPUT, ctypes.byref(data), ctypes.byref(size),
                                        ctypes.sizeof(RAWINPUTHEADER)) not in (0, 0xFFFFFFFF) \
                        and data.header.dwType == 0:   # RIM_TYPEMOUSE
                    m = data.mouse
                    if m.usFlags & MOUSE_MOVE_ABSOLUTE:
                        self._raw[2] = True
                    else:
                        self._raw[0] += m.lLastX
                        self._raw[1] += m.lLastY
                    self._raw[3] = time.monotonic()
            except Exception:  # noqa: BLE001
                pass
        return _u32.DefWindowProcW(hwnd, msg, wparam, lparam)
