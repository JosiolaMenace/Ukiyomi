"""macOS: the mouse "on the overlay" while reading (setting mouse_layer, off by default on a Mac: for games).

After ⌥S, a Quartz event tap holds back the mouse's moves, clicks and wheel before the apps get them: the app
below, a game for instance, no longer sees the mouse. Ukiyomi follows a pointer of its own instead
(pointer.PointerState, shared with Windows), used for hovering, selecting, and clicks on the card.

macOS freezes and hides the real cursor only for the app in front, which Ukiyomi is not (it leaves the focus to
the game). When the real cursor still moves, it simply serves as the pointer (follows_cursor: the interface then
draws none); when it is frozen, Ukiyomi draws its own pointer on the overlay, as on Windows.

Needs the Accessibility permission for Ukiyomi (System Settings › Privacy & Security › Accessibility): without
it macOS refuses the tap, engage() returns False and the mouse stays free. It is asked only when the option is
turned on (ask_permission), never at launch.

Limits: games that read the mouse themselves (GameController framework, raw HID) still see it move.

Wheel (setting "On a highlighted word, the wheel changes its length"): while the overlay is shown, a second tap
sees the scrolls, and only them (watch_wheel). The interface says where the wheel means the word (wheel_zone: the
pointer rests on the highlighted word or its card); each scroll gesture is decided once, at its start, for all
its events, inertia included (_scroll_hold): held and turned into notches for the word, or let through to the
page, where input.ScrollWatcher closes the overlay (setting scroll_closes).
Leaving in one gesture (pass_clicks, pass_wheel, as on Windows): a click outside the card, or a scroll gesture
outside the highlighted word, ends the mouse layer at once. The real cursor goes under Ukiyomi's pointer and the
click or the scroll goes on to the app below, there (posted again at that point: macOS would send it where the
real cursor stood frozen); take_left() tells the interface, which closes the overlay. With the mouse layer, this
setting alone decides what the wheel does outside the word (held, or to the app under the pointer): scroll_closes
only applies without it.
Safety: the tap is on only while the mouse is held; everything stops with Ukiyomi (macOS removes the tap and
shows the cursor); without a sign of life from the interface for WATCHDOG_S, the mouse is given back.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from ...pointer import WM_MOUSEMOVE, WM_MOUSEWHEEL, Point, PointerState, Rect
from .system import displays, to_physical, to_points

# Quartz mouse events -> Windows mouse messages, the vocabulary of PointerState
WM_LDOWN, WM_LUP, WM_RDOWN, WM_RUP, WM_MDOWN, WM_MUP, WM_XDOWN, WM_XUP = (
    0x201, 0x202, 0x204, 0x205, 0x207, 0x208, 0x20B, 0x20C)
WHEEL_NOTCH = 120             # one notch of a Windows wheel
POINTS_PER_NOTCH = 40.0       # trackpad: 40 points of scrolling count as one notch (one length at a time)
ACCESSIBILITY_SETTINGS = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
_TAP_DISABLED = (0xFFFFFFFE, 0xFFFFFFFF)   # kCGEventTapDisabledByTimeout, kCGEventTapDisabledByUserInput
SCROLL_BEGAN, SCROLL_MAY_BEGIN = 1, 128     # kCGScrollPhaseBegan, kCGScrollPhaseMayBegin: a trackpad gesture starts
GESTURE_GAP_S = 0.3                         # mouse wheel (no phases): a pause this long starts a new gesture…
GESTURE_MOVE = 10.0                         # … and so does the pointer moving (points) since the last notch
# While a tap is on, every mouse move waits for its Python callback, which needs the GIL. Another Ukiyomi thread
# computing (hover, drawing, built-in dictionary) let it wait up to 5 ms each time it asked (Python's default
# switch interval), up to ~50 ms a move: the cursor froze, then jumped. Shorter while a tap is on.
SWITCH_INTERVAL_S = 0.0005


def _ax():
    lib = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    lib.AXIsProcessTrusted.restype = ctypes.c_bool
    lib.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
    lib.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
    return lib


def trusted() -> bool:
    """Has Ukiyomi the Accessibility permission (needed to hold the mouse back)?"""
    try:
        return bool(_ax().AXIsProcessTrusted())
    except OSError:
        return False


def permission_text() -> str:
    from ...i18n import tr
    return tr("This option needs the Accessibility permission: in System Settings › Privacy & Security › "
              "Accessibility, turn on Ukiyomi (or add it with +), then restart Ukiyomi.")


def _hide_cursor_in_background() -> bool:
    """macOS hides the cursor only for the app in front; Ukiyomi never is (it leaves the focus to the app being
    read). This connection property, used by cursor-hiding utilities, lifts that for Ukiyomi alone."""
    try:
        import objc
        from Foundation import NSNumber, NSString
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cg._CGSDefaultConnection.restype = ctypes.c_int
        cg.CGSSetConnectionProperty.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
        cg.CGSSetConnectionProperty.restype = ctypes.c_int
        cid = cg._CGSDefaultConnection()
        key, yes = NSString.stringWithString_("SetsCursorInBackground"), NSNumber.numberWithBool_(True)
        return cg.CGSSetConnectionProperty(cid, cid, objc.pyobjc_id(key), objc.pyobjc_id(yes)) == 0
    except Exception:  # noqa: BLE001
        return False


def wheel_data(event) -> int:
    """Scroll event -> Windows wheel data (notches × 120 in the high word, + = up), trackpad included."""
    import Quartz
    if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGScrollWheelEventIsContinuous):
        delta = Quartz.CGEventGetDoubleValueField(event, Quartz.kCGScrollWheelEventPointDeltaAxis1)
        delta = delta / POINTS_PER_NOTCH * WHEEL_NOTCH
    else:
        delta = Quartz.CGEventGetDoubleValueField(event, Quartz.kCGScrollWheelEventDeltaAxis1) * WHEEL_NOTCH
    return (int(round(delta)) & 0xFFFF) << 16


class MouseLayer(threading.Thread):
    """Same interface as the Windows version. The tap lives in a thread of its own with its run loop (the tap is
    called there); it is created at the first engage() and enabled only while the mouse is held.

    `notify()` is called from that thread when the pointer moves or a button is pressed: one call pending at a
    time, until `ack()` (relay it to the interface with a Qt signal)."""

    WATCHDOG_S = 3.0   # without a sign of life from the interface for that long, the mouse is given back

    def __init__(self, notify: Callable[[], None], marker: Optional[Path] = None) -> None:
        super().__init__(name="mouse-layer", daemon=True)
        self.notify = notify
        self.state = PointerState()
        self.wheel_only = False        # the scrolls are watched (watch_wheel): their notches come to the interface
        self.wheel_zone = False        # set by the interface: here, the wheel changes the word's length
        # setting "The wheel outside the word goes to the game": a gesture outside wheel_zone ends the mouse layer
        # and goes on under the pointer from its very first event (a scroll view ignores a gesture whose start it
        # did not see); decided here per gesture, not by PointerState, whose own stays off. Off: the wheel is held
        self.pass_wheel = False
        self._wheel_tap = None
        self._wheel_enabled = False
        self._latched: Optional[bool] = None   # decision of the current scroll gesture (True: held for the word)
        self._last_scroll = 0.0
        self._last_where = (0.0, 0.0)
        self.denied = False            # macOS refused the tap: no Accessibility permission
        self.denied_reason = ""        # why, for the log (in French, like the log)
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._loop = None
        self._tap = None
        self._enabled = False
        self._pending = False
        self._beat = time.monotonic()
        self._frozen: Optional[tuple[float, float]] = None   # real cursor while held (Quartz points)
        self._hidden = False
        # None: not known yet; True: macOS lets the real cursor move (Ukiyomi is not the app in front), and it
        # serves as the pointer; False: it stays frozen, and Ukiyomi draws its own (see _translate)
        self._follow: Optional[bool] = None
        self._screens = None           # displays() read when a tap is turned on: the callback never asks macOS
        self._switch_before: Optional[float] = None   # Python's switch interval, while shortened (_sync_switch)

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

    # leaving in one gesture: set by the interface, read in the tap (see PointerState)
    @property
    def pass_clicks(self) -> bool:
        return self.state.pass_clicks

    @pass_clicks.setter
    def pass_clicks(self, on: bool) -> None:
        self.state.pass_clicks = bool(on)

    def set_keep(self, rects: list[Rect]) -> None:
        """Places (physical pixels) where clicks stay with Ukiyomi: the card."""
        with self._lock:
            self.state.keep = list(rects)

    def take_left(self) -> bool:
        """True once when the mouse layer has just ended on a click or a scroll let through to the app below."""
        with self._lock:
            left, self.state.left = self.state.left, False
        return left

    @property
    def left_by_click(self) -> bool:
        """After take_left(): the overlay ended on a click (False: on the wheel)."""
        return self.state.left_click

    @property
    def follows_cursor(self) -> bool:
        """True when the real cursor is the pointer: the interface then draws none of its own (one cursor)."""
        return bool(self._follow)

    @property
    def pointer_needed(self) -> bool:
        """Should the interface draw Ukiyomi's pointer? Only once the real cursor is known to stay frozen: until
        the first move it is still where the mouse is, and in a game it then serves as the pointer."""
        return self._follow is False

    @staticmethod
    def ask_permission() -> bool:
        """The option is turned on: True if Ukiyomi may hold the mouse; else macOS's own dialog the first time,
        then System Settings at the Accessibility page."""
        if trusted():
            return True
        import subprocess
        try:
            from Foundation import NSDictionary
            import objc
            options = NSDictionary.dictionaryWithDictionary_({"AXTrustedCheckOptionPrompt": True})
            if _ax().AXIsProcessTrustedWithOptions(objc.pyobjc_id(options)):
                return True
        except Exception:  # noqa: BLE001
            pass
        subprocess.Popen(["/usr/bin/open", ACCESSIBILITY_SETTINGS])
        return False

    permission_text = staticmethod(permission_text)
    trusted = staticmethod(trusted)

    def engage(self, start: Point, bounds: Rect, hide_cursor: bool = True, timeout: float = 2.0) -> bool:
        """Holds the mouse back; the virtual pointer starts at `start` and stays in `bounds` (physical pixels)."""
        import Quartz
        if self._loop is None or not self._make_tap():
            return False
        self.beat()
        self._screens = displays()
        where = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        with self._lock:
            self.state.engage(start, bounds)
            self._frozen = (where.x, where.y)
            self._follow = None
        Quartz.CGAssociateMouseAndMouseCursorPosition(False)   # the cursor no longer follows the mouse
        if hide_cursor:
            self._hide_cursor()
        self._enable(True)
        return True

    def capture_wheel(self, on: bool) -> None:
        """Nothing: on a Mac the wheel is watched for the whole overlay (watch_wheel), where the pointer is."""

    def watch_wheel(self, on: bool) -> bool:
        """While the overlay is shown: every scroll is seen (scrolls only: the mouse itself never goes through
        Ukiyomi), held when its gesture starts in wheel_zone, let through otherwise. False without the
        Accessibility permission: nothing is held then, scrolling always reaches the page."""
        if on and (self._loop is None or not self._make_wheel_tap()):
            return False
        self.beat()
        self._latched = None
        if on:
            self._screens = displays()
        if not self.state.engaged:
            with self._lock:
                self.state.events.clear()
        self.wheel_only = on
        if not on:
            self.wheel_zone = False
        self._enable_wheel(on)
        return True

    def set_bounds(self, bounds: Rect) -> None:
        self._screens = displays()      # read again: the screens may have changed since
        with self._lock:
            self.state.set_bounds(bounds)

    def release(self, warp: Optional[Point] = None) -> None:
        """Gives the mouse back (the release of a button pressed on the overlay is still held). With `warp`, the
        real cursor comes back at that point (where Ukiyomi's pointer was) instead of where it was before."""
        import Quartz
        with self._lock:
            self.state.release()
            done = not self.state.engaged
            frozen, self._frozen = self._frozen, None
        Quartz.CGAssociateMouseAndMouseCursorPosition(True)
        target = to_points(*warp)[:2] if warp is not None else frozen
        if target is not None:
            Quartz.CGWarpMouseCursorPosition(target)
        self._show_cursor()
        if done:
            self._enable(False)

    def take_events(self) -> list[tuple]:
        with self._lock:
            out = list(self.state.events)
            self.state.events.clear()
        return out

    def ack(self) -> None:
        self._pending = False

    def beat(self) -> None:
        """Sign of life of the interface (timer): without it, the tap gives the mouse back (WATCHDOG_S)."""
        self._beat = time.monotonic()

    def stop(self) -> None:
        if self.state.engaged:
            self.release()
        self.wheel_only = False
        self._enable(False)
        self._enable_wheel(False)
        if self._loop is not None:
            from CoreFoundation import CFRunLoopStop
            CFRunLoopStop(self._loop)

    @staticmethod
    def recover(marker: Optional[Path]) -> bool:
        """Nothing to do: macOS shows the cursor again and removes the tap when Ukiyomi stops, even abruptly."""
        return False

    # ------------------------------------------------------------ cursor
    def _hide_cursor(self) -> None:
        import Quartz
        if not self._hidden and _hide_cursor_in_background():
            Quartz.CGDisplayHideCursor(Quartz.CGMainDisplayID())
            self._hidden = True

    def _show_cursor(self) -> None:
        import Quartz
        if self._hidden:
            self._hidden = False
            Quartz.CGDisplayShowCursor(Quartz.CGMainDisplayID())

    # ------------------------------------------------------------ tap thread
    def run(self) -> None:
        from CoreFoundation import (CFAbsoluteTimeGetCurrent, CFRunLoopAddTimer, CFRunLoopGetCurrent, CFRunLoopRun,
                                    CFRunLoopTimerCreate, kCFRunLoopCommonModes)
        self._loop = CFRunLoopGetCurrent()
        # a run loop with no source stops at once: a slow timer keeps it alive until the tap is added
        keep = CFRunLoopTimerCreate(None, CFAbsoluteTimeGetCurrent() + 3600, 3600, 0, 0, lambda *_: None, None)
        CFRunLoopAddTimer(self._loop, keep, kCFRunLoopCommonModes)
        self._ready.set()
        CFRunLoopRun()
        self._enable(False)

    def _create_tap(self, types, callback):
        """An event tap for these events, in the tap thread, off (None without the Accessibility permission)."""
        import Quartz
        if not trusted():
            self.denied, self.denied_reason = True, "no Accessibility permission"
            return None
        mask = 0
        for kind in types:
            mask |= Quartz.CGEventMaskBit(kind)
        tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                      Quartz.kCGEventTapOptionDefault, mask, callback, None)
        if tap is None:                                   # trusted, yet refused
            self.denied, self.denied_reason = True, "hook refused despite the permission"
            return None
        Quartz.CGEventTapEnable(tap, False)              # on only while needed
        source = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
        Quartz.CFRunLoopAddSource(self._loop, source, Quartz.kCFRunLoopCommonModes)
        Quartz.CFRunLoopWakeUp(self._loop)
        self.denied = False
        return tap

    def _make_tap(self) -> bool:
        """The tap of the mouse layer (moves, clicks, wheel), created once."""
        import Quartz
        if self._tap is None:
            self._tap = self._create_tap(
                (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDragged, Quartz.kCGEventRightMouseDragged,
                 Quartz.kCGEventOtherMouseDragged, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp,
                 Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGEventOtherMouseDown,
                 Quartz.kCGEventOtherMouseUp, Quartz.kCGEventScrollWheel), self._on_event)
        return self._tap is not None

    def _make_wheel_tap(self) -> bool:
        """The tap of the wheel alone (watch_wheel), created once."""
        import Quartz
        if self._wheel_tap is None:
            self._wheel_tap = self._create_tap((Quartz.kCGEventScrollWheel,), self._on_wheel_event)
        return self._wheel_tap is not None

    def _enable(self, on: bool) -> None:
        if self._tap is not None and on != self._enabled:
            import Quartz
            self._enabled = on
            Quartz.CGEventTapEnable(self._tap, on)
        self._sync_switch()

    def _enable_wheel(self, on: bool) -> None:
        if self._wheel_tap is not None and on != self._wheel_enabled:
            import Quartz
            self._wheel_enabled = on
            Quartz.CGEventTapEnable(self._wheel_tap, on)
        self._sync_switch()

    def _sync_switch(self) -> None:
        """Python's switch interval: short while a tap is on (SWITCH_INTERVAL_S), as before otherwise."""
        on = self._enabled or self._wheel_enabled
        if on and self._switch_before is None:
            self._switch_before = sys.getswitchinterval()
            sys.setswitchinterval(min(SWITCH_INTERVAL_S, self._switch_before))
        elif not on and self._switch_before is not None:
            sys.setswitchinterval(self._switch_before)
            self._switch_before = None

    def _signal(self) -> None:
        if not self._pending:
            self._pending = True
            try:
                self.notify()
            except Exception:  # noqa: BLE001 — never an exception in the tap
                pass

    def _give_back(self) -> None:
        """The interface no longer answers: the mouse is free again, at once."""
        import Quartz
        with self._lock:
            self.state.engaged = self.state.draining = False
            self._frozen = None
        Quartz.CGAssociateMouseAndMouseCursorPosition(True)
        self._show_cursor()
        self._enable(False)

    def _on_event(self, proxy, etype, event, refcon):
        import Quartz
        try:
            if etype in _TAP_DISABLED:                    # macOS paused the tap (too slow): on again if needed
                if self.state.engaged and self._tap is not None:
                    Quartz.CGEventTapEnable(self._tap, True)
                else:
                    self._enabled = False
                return event
            if not self.state.engaged:
                self._enable(False)
                return event
            if time.monotonic() - self._beat > self.WATCHDOG_S:
                self._give_back()
                return event
            # scrolling (setting pass_wheel): held for the word if its gesture started there; otherwise it ends the
            # mouse layer and goes to the app under the pointer, unless a button is held on the layer
            if etype == Quartz.kCGEventScrollWheel and self.pass_wheel and not self._scroll_hold(event) \
                    and not self.state.held and not self.state.draining:
                with self._lock:
                    self.state.leave()
                return self._leave_at_pointer(event)
            msg, data, pt, real = self._translate(etype, event)
            if msg is None:
                return event
            with self._lock:
                before = (self.state.pos, len(self.state.events))
                block = self.state.handle(msg, pt, data, real)
                changed = (self.state.pos, len(self.state.events)) != before
                done = not self.state.engaged
                replay, self.state.replay = self.state.replay, None
            if done and replay is not None:      # a click outside the card (pass_clicks): to the app, there
                return self._leave_at_pointer(event)
            if done:
                self._enable(False)
            elif changed:
                self._signal()
            return None if block else event
        except Exception:  # noqa: BLE001 — in case of trouble, the event goes on normally
            return event

    def _leave_at_pointer(self, event):
        """The mouse layer has ended on this click or scroll (PointerState.left): the real cursor comes back under
        Ukiyomi's pointer, free and shown, and the event goes on to the app below at that point. It is posted again
        there (held here: macOS would deliver it where the real cursor stood frozen); the release of the button,
        or the rest of the scroll gesture, comes from the mouse itself, at the same place."""
        import Quartz
        x, y = self.state.pos
        where = to_points(x, y, self._screens)[:2]
        self._frozen = None
        self._enable(False)                  # first: the event posted again must not come back into this tap
        Quartz.CGWarpMouseCursorPosition(where)
        Quartz.CGAssociateMouseAndMouseCursorPosition(True)
        self._show_cursor()
        again = Quartz.CGEventCreateCopy(event)
        Quartz.CGEventSetLocation(again, where)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, again)
        self._signal()
        return None

    def _scroll_hold(self, event) -> bool:
        """Is this scroll held for the word? Decided once per gesture, at its start, from wheel_zone; its later
        events and its inertia follow, wherever the pointer goes (no switch in the middle of a gesture)."""
        import Quartz
        now = time.monotonic()
        phase = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGScrollWheelEventScrollPhase)
        if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGScrollWheelEventMomentumPhase):
            return bool(self._latched)                   # inertia: as its gesture (unknown one: to the page)
        where = Quartz.CGEventGetLocation(event)
        moved = abs(where.x - self._last_where[0]) + abs(where.y - self._last_where[1]) > GESTURE_MOVE
        if (phase in (SCROLL_BEGAN, SCROLL_MAY_BEGIN) or self._latched is None
                or (not phase and (now - self._last_scroll > GESTURE_GAP_S or moved))):
            self._latched = bool(self.wheel_zone)
        self._last_scroll, self._last_where = now, (where.x, where.y)
        return self._latched

    def _on_wheel_event(self, proxy, etype, event, refcon):
        """The wheel tap (overlay shown, mouse not held): a gesture started on the word is held, its notches go
        to the interface; any other goes on to the page."""
        import Quartz
        try:
            if etype in _TAP_DISABLED:                    # macOS paused the tap: on again while watching
                if self.wheel_only and self._wheel_tap is not None:
                    Quartz.CGEventTapEnable(self._wheel_tap, True)
                else:
                    self._wheel_enabled = False
                return event
            if etype != Quartz.kCGEventScrollWheel or not self.wheel_only or self.state.engaged:
                return event                              # mouse layer on: its own tap decides
            if time.monotonic() - self._beat > self.WATCHDOG_S:   # the interface no longer answers
                self.wheel_only = False
                self._enable_wheel(False)
                return event
            if not self._scroll_hold(event):
                return event
            if not Quartz.CGEventGetIntegerValueField(event, Quartz.kCGScrollWheelEventMomentumPhase):
                delta = (wheel_data(event) >> 16) & 0xFFFF
                delta = delta - 0x10000 if delta >= 0x8000 else delta
                if delta:
                    where = Quartz.CGEventGetLocation(event)
                    x, y = to_physical(where.x, where.y, self._screens)
                    with self._lock:
                        self.state.events.append(("wheel", delta, x, y))
                    self._signal()
            return None
        except Exception:  # noqa: BLE001 — in case of trouble, the scroll goes on to the page
            return event

    def _translate(self, etype, event):
        """Quartz event -> (Windows message, data, where the cursor would go, where it is), in physical pixels."""
        # as few calls to macOS as possible: each one gives the GIL away, and getting it back can wait
        import Quartz
        screens = self._screens
        if etype in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDragged, Quartz.kCGEventRightMouseDragged,
                     Quartz.kCGEventOtherMouseDragged):
            where = Quartz.CGEventGetLocation(event)
            if self._follow:                              # the real cursor is the pointer: where it is is enough
                return WM_MOUSEMOVE, 0, to_physical(where.x, where.y, screens), self.state.pos
            frozen = self._frozen or (where.x, where.y)
            mx = Quartz.CGEventGetDoubleValueField(event, Quartz.kCGMouseEventDeltaX)
            my = Quartz.CGEventGetDoubleValueField(event, Quartz.kCGMouseEventDeltaY)
            if self._follow is None and (mx or my):
                # first move: macOS freezes and hides the cursor only for the app in front, which Ukiyomi is
                # not (it leaves the focus to the game). If the real cursor moved, it becomes the pointer.
                self._follow = abs(where.x - frozen[0]) > 0.5 or abs(where.y - frozen[1]) > 0.5
                if self._follow:
                    self._show_cursor()
                    return WM_MOUSEMOVE, 0, to_physical(where.x, where.y, screens), self.state.pos
            real = to_physical(*frozen, screens)
            scale = to_points(*real, screens)[2]
            return WM_MOUSEMOVE, 0, (real[0] + mx * scale, real[1] + my * scale), real
        frozen = self._frozen
        if frozen is None:
            where = Quartz.CGEventGetLocation(event)
            frozen = (where.x, where.y)
        real = to_physical(*frozen, screens)
        if etype == Quartz.kCGEventScrollWheel:
            if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGScrollWheelEventMomentumPhase):
                return WM_MOUSEWHEEL, 0, real, real      # inertia: held, counts for nothing
            return WM_MOUSEWHEEL, wheel_data(event), real, real
        buttons = {Quartz.kCGEventLeftMouseDown: WM_LDOWN, Quartz.kCGEventLeftMouseUp: WM_LUP,
                   Quartz.kCGEventRightMouseDown: WM_RDOWN, Quartz.kCGEventRightMouseUp: WM_RUP}
        if etype in buttons:
            return buttons[etype], 0, real, real
        if etype in (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp):
            down = etype == Quartz.kCGEventOtherMouseDown
            number = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGMouseEventButtonNumber)
            if number == 2:
                return (WM_MDOWN if down else WM_MUP), 0, real, real
            return (WM_XDOWN if down else WM_XUP), (1 if number == 3 else 2) << 16, real, real
        return None, 0, real, real
