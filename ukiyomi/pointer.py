"""Ukiyomi's pointer when the mouse is "on the overlay": what the system hook holds back (movements,
clicks, wheel) and where the virtual pointer goes. Shared by the mouse layers of Windows (low-level hook) and
Mac (Quartz event tap), with nothing system-specific: testable everywhere.

Events there carry the codes of Windows' mouse messages (WM_MOUSEMOVE…), a common vocabulary: the Mac
translates its own before passing them to PointerState.handle().
"""
from __future__ import annotations

import collections
from typing import Callable, Optional

WM_MOUSEMOVE, WM_MOUSEWHEEL, WM_MOUSEHWHEEL = 0x0200, 0x020A, 0x020E
BUTTON_MSGS = {0x0201: ("left", True), 0x0202: ("left", False), 0x0204: ("right", True),
               0x0205: ("right", False), 0x0207: ("middle", True), 0x0208: ("middle", False),
               0x020B: ("x", True), 0x020C: ("x", False)}
Rect = tuple[int, int, int, int]   # left, top, width, height in physical pixels
Point = tuple[int, int]
Edge = Callable[[Point, int, int], bool]


def _sign(v: float) -> int:
    return (v > 0) - (v < 0)


class PointerState:
    """The hook's decisions, without Windows (testable): what is held and where the virtual pointer goes."""

    def __init__(self) -> None:
        self.engaged = False       # the hook holds the mouse
        self.draining = False      # overlay closed: the release of buttons pressed on it is still held
        self.x = self.y = 0.0
        self.bounds: Rect = (0, 0, 1, 1)
        self.gain = 1.0            # pixels per raw mouse unit (at the screen edge)
        self.held: set[str] = set()                                  # buttons pressed on the overlay
        self.events: collections.deque = collections.deque(maxlen=64)  # ("down"/"up", button, x, y)
        # Natural exit: a click outside the card, or the wheel outside the word, ends the overlay and goes to the software
        # underneath, where the pointer is. Disabled by default. Mac: `pass_wheel` stays off here, the wheel is
        # decided by gesture in the hook there (native/macos/mouse_layer.py).
        self.pass_clicks = False
        self.pass_wheel = False
        self.keep: list[Rect] = []    # areas where clicks stay with Ukiyomi (the card)
        self.wheel_zone = False       # here, the wheel acts on the word (lengthen, shorten)
        self.left = False             # overlay ended by a click or a wheel notch that was let through
        self.left_click = False       # … and it was a click
        # exit click to replay under the pointer (message, mouseData): Windows would send the original where the
        # real cursor was frozen, so it is held then sent again once the cursor has moved
        self.replay: Optional[tuple[int, int]] = None

    def engage(self, start: Point, bounds: Rect, gain: float = 1.0) -> None:
        self.engaged, self.draining, self.left, self.replay = True, False, False, None
        self.held.clear()
        self.events.clear()
        self.bounds, self.gain = bounds, gain
        l, t, w, h = bounds
        if not (l <= start[0] < l + w and t <= start[1] < t + h):   # mouse on another screen: in the middle
            start = (l + w // 2, t + h // 2)
        self.x, self.y = float(start[0]), float(start[1])

    def set_bounds(self, bounds: Rect) -> None:
        self.bounds = bounds
        self._clamp()

    def release(self) -> None:
        """End of the overlay: everything goes through again, except the release of buttons pressed during the overlay."""
        self.events.clear()
        if self.held and self.engaged:
            self.draining = True
        else:
            self.engaged = self.draining = False

    @property
    def active(self) -> bool:
        return self.engaged and not self.draining

    @property
    def pos(self) -> Point:
        return int(round(self.x)), int(round(self.y))

    def handle(self, msg: int, pt: Point, data: int = 0, real: Optional[Point] = None,
               raw: Optional[tuple[int, int, bool]] = None, edge: Optional[Edge] = None) -> bool:
        """A mouse event seen by the hook; true if it must be held.
        `pt`: where Windows would put the cursor; `real`: where it is (frozen); `raw`: raw movement
        (dx, dy, absolute) received since the last movement; `edge(point, sx, sy)`: true if the cursor
        cannot go further in that direction (screen edge or area imposed by the game)."""
        if not self.engaged:
            return False
        if msg == WM_MOUSEMOVE:
            if self.draining:
                return False
            self._move(pt, real if real is not None else pt, raw, edge)
            return True
        if msg in (WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            if self.draining:
                return False
            if self.pass_wheel and not self.held and (msg == WM_MOUSEHWHEEL or not self.wheel_zone):
                return self.leave()
            if msg == WM_MOUSEWHEEL:   # vertical wheel: reported (+120 per notch upwards)
                delta = (data >> 16) & 0xFFFF
                self.events.append(("wheel", delta - 0x10000 if delta >= 0x8000 else delta, *self.pos))
            return True
        kind = BUTTON_MSGS.get(msg)
        if kind is None:
            return False
        button, down = kind
        if button == "x":
            button = "x1" if (data >> 16) & 0xFFFF == 1 else "x2"
        if down:
            if self.draining:
                return False
            if self.pass_clicks and not self.held and not self._kept():
                self.leave(click=True)
                self.replay = (msg, data)
                return True
            self.held.add(button)
        elif button in self.held:
            self.held.discard(button)
            if self.draining:
                if not self.held:
                    self.engaged = self.draining = False
                return True
        else:
            return False   # release of a press started before Alt+S: it goes back to the software underneath
        self.events.append(("down" if down else "up", button, *self.pos))
        return True

    def _kept(self) -> bool:
        x, y = self.pos
        return any(l <= x < l + w and t <= y < t + h for l, t, w, h in self.keep)

    def leave(self, click: bool = False) -> bool:
        """The overlay ends on this event, which goes to the software underneath (a click: through `replay`). Mac: also
        called by the hook for a wheel gesture outside the word (decided by gesture, see native/macos)."""
        self.engaged = self.draining = False
        self.left, self.left_click = True, click
        self.events.clear()
        return False

    def _move(self, pt: Point, real: Point, raw, edge: Optional[Edge]) -> None:
        if raw is not None and raw[2]:   # absolute device (tablet, remote desktop): direct position
            self.x, self.y = float(pt[0]), float(pt[1])
            self._clamp()
            return
        dx, dy = pt[0] - real[0], pt[1] - real[1]
        rx, ry = (raw[0], raw[1]) if raw is not None else (0, 0)
        # cursor frozen against the screen edge: Windows no longer counts the movement towards that edge,
        # so the raw mouse movement is used instead (at the speed set in Windows)
        if dx == 0 and rx and edge is not None and edge(real, _sign(rx), 0):
            dx = rx * self.gain
        if dy == 0 and ry and edge is not None and edge(real, 0, _sign(ry)):
            dy = ry * self.gain
        self.x += dx
        self.y += dy
        self._clamp()

    def _clamp(self) -> None:
        l, t, w, h = self.bounds
        self.x = min(max(self.x, float(l)), float(l + w - 1))
        self.y = min(max(self.y, float(t)), float(t + h - 1))
