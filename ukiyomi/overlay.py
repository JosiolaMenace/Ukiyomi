"""Transparent overlay laid on the screen (highlight of the hovered word) and short interactive card.

The overlay lets the mouse and keyboard through (it never takes focus). The card, however, is a
small separate window that accepts the mouse: text can be selected and copied there, and clicking
"＋" adds the word to Anki. Both can be excluded from screen captures, which allows
re-reading the screen without hiding them.

With the mouse on the overlay (mouse_layer.py), the real cursor is frozen: a small pointer drawn by
Ukiyomi replaces it, and clicks on the card are passed to it through simulated Qt events.
"""
from __future__ import annotations

import functools
import math
from typing import Optional

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSizeF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QCursor, QFontMetrics, QGuiApplication, QImage, QMouseEvent, QPainter,
                           QPainterPath, QPalette, QPen, QPolygonF, QRegion, QTextDocument)
from PySide6.QtWidgets import QApplication, QFrame, QTextBrowser, QWidget

from .model import Box, Char, Page
from .native import exclude_from_capture, keep_passive

POPUP_WIDTH = 420
POPUP_PAD = 10
POPUP_GAP = 8
# room to keep below the word for the unfolded card (kanji section): measured height × ROOM_FACTOR
# + ROOM_EXTRA pixels (× text size), for kanji with longer readings or meanings than expected
ROOM_FACTOR, ROOM_EXTRA = 1.15, 40
SPAN_FILL = QColor(255, 196, 0, 70)
SPAN_EDGE = QColor(255, 170, 0, 230)
SELECT_FILL = QColor(80, 160, 255, 70)     # selection to copy (Alt): blue, the lookup (Shift) stays yellow
SELECT_EDGE = QColor(60, 140, 255, 235)
COPIED_FILL = QColor(90, 210, 120, 80)     # brief green flash: selected text copied
COPIED_EDGE = QColor(60, 190, 100, 235)
HOVER_EDGE = QColor(80, 160, 255, 220)
POPUP_BG = QColor(26, 26, 32, 244)
POPUP_EDGE = QColor(255, 255, 255, 40)
POPUP_TEXT = QColor(236, 236, 236)
# background, border and text of the card depending on the theme ("Card theme" setting)
POPUP_THEMES = {"dark": (POPUP_BG, POPUP_EDGE, POPUP_TEXT),
                "light": (QColor(250, 250, 247, 248), QColor(0, 0, 0, 55), QColor(30, 30, 30))}
BANNER_BG = QColor(26, 26, 32, 225)        # messages: plain dark pill
BANNER_TEXT = QColor(236, 236, 236)
BANNER_WARN = QColor(255, 170, 0, 210)     # error: only an amber edge
BANNER_TOP = 12                            # below the top of the usable area of the screen (Mac menu bar…)
ICON_BACK = QColor(0x3A, 0x3D, 0x4A)       # frame of the card's buttons, the same in both themes
ICON_COLORS = {"play": QColor(0x8F, 0xC1, 0xFF), "add": QColor(0xFE, 0xFE, 0xFE), "open": QColor(0xCF, 0xE0, 0xFF)}
# ✓ (already in Anki) and … (being added), without frame: drawn on the card's background, according to its theme
ICON_MARKS = {("done", "dark"): QColor(0x7F, 0xD3, 0x8A), ("done", "light"): QColor(0x1E, 0x7B, 0x34),
              ("busy", "dark"): QColor(0x9A, 0x9A, 0x9A), ("busy", "light"): QColor(0x66, 0x66, 0x66)}


def draw_pill(p: QPainter, rect: QRectF, text: str, warn: bool = False, wrap: bool = False) -> None:
    """Message in a rounded pill (overlay banner: one line; Mac messages: `wrap`)."""
    path = QPainterPath()
    radius = min(15.0, rect.height() / 2)
    path.addRoundedRect(rect, radius, radius)
    p.fillPath(path, BANNER_BG)
    if warn:
        p.setPen(QPen(BANNER_WARN, 1.5))
        p.drawPath(path)
    p.setPen(BANNER_TEXT)
    flags = Qt.AlignmentFlag.AlignCenter | (Qt.TextFlag.TextWordWrap if wrap else Qt.TextFlag.TextSingleLine)
    p.drawText(rect.adjusted(14, 0, -14, 0), flags, text)


@functools.lru_cache(maxsize=32)
def card_icon(name: str, size: int, ratio: float = 1.0, theme: str = "dark") -> QImage:
    """Card button (card.icon_button): rounded frame `size` pixels wide, symbol in the center, drawn
    at the screen's sharpness (`ratio`: physical pixels per pixel). ▶ listen, ＋ add, ↗ open in Anki;
    without frame, in the theme's colors: ✓ already in Anki, … being added."""
    px = max(1, round(size * ratio))
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)   # no devicePixelRatio: the card draws it on `size` pixels (tag)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(px / 22.0, px / 22.0)            # drawn on a 22 × 22 grid, center at (11, 11)
    mark = ICON_MARKS.get((name, theme if theme == "light" else "dark"))
    if mark is None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(ICON_BACK)
        p.drawRoundedRect(QRectF(0, 0, 22, 22), 3, 3)
    color = mark or ICON_COLORS[name]
    if name == "done":    # ✓
        p.setPen(QPen(color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolyline(QPolygonF([QPointF(6.0, 11.5), QPointF(9.5, 15.0), QPointF(16.0, 7.5)]))
    elif name == "busy":  # …: three dots
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        for x in (6.5, 11.0, 15.5):
            p.drawEllipse(QPointF(x, 11.0), 1.4, 1.4)
    elif name == "play":    # ▶: slightly right of the middle, halfway to the center of gravity (otherwise it looks shifted left)
        h = 10.0
        w = h * 0.9
        left = 11 - w / 2 + w / 12
        p.setBrush(color)
        p.setPen(QPen(color, 1.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolygon(QPolygonF([QPointF(left, 11 - h / 2), QPointF(left, 11 + h / 2), QPointF(left + w, 11)]))
    elif name == "add":   # ＋: two bars of the same thickness
        bar, length = 2.2, 11.0
        path = QPainterPath()
        path.setFillRule(Qt.FillRule.WindingFill)
        path.addRect(QRectF(11 - length / 2, 11 - bar / 2, length, bar))
        path.addRect(QRectF(11 - bar / 2, 11 - length / 2, bar, length))
        p.fillPath(path, color)
    else:                 # ↗: line and tip, centered in the frame
        lo, hi, head = 6.5, 15.5, 5.5        # from (lo, hi) bottom left to (hi, lo) top right
        p.setPen(QPen(color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(lo, hi), QPointF(hi, lo))
        p.drawPolyline(QPolygonF([QPointF(hi - head, lo), QPointF(hi, lo), QPointF(hi, lo + head)]))
    p.end()
    return img


def place_popup(anchor: QRectF, size: QSizeF, area: QRectF, vertical: bool, room: float = 0.0) -> QPointF:
    """Position of the card: below the word (horizontal text) or beside it (vertical text), without leaving the screen.
    `room`: height to keep below the word (card with the kanji section unfolded). If it does not fit, the
    card goes above the word right away: a click on a kanji makes it grow upwards, without it jumping
    onto the word (the mouse would leave it and the card would close)."""
    w, h = size.width(), size.height()
    if vertical:
        x = anchor.left() - POPUP_GAP - w
        if x < area.left():
            x = anchor.right() + POPUP_GAP
        y = anchor.top()
    else:
        x = anchor.left()
        y = anchor.bottom() + POPUP_GAP
        if y + max(h, room) > area.bottom() - 4:
            y = anchor.top() - POPUP_GAP - h
    x = min(max(x, area.left() + 4), area.right() - w - 4)
    y = min(max(y, area.top() + 4), area.bottom() - h - 4)
    return QPointF(x, y)


def runs(chars: list[Char]) -> list[list[Char]]:
    """Splits a run of characters into contiguous pieces (one piece per line or column)."""
    out: list[list[Char]] = []
    for c in chars:
        if out:
            p = out[-1][-1]
            a, b = p.area, c.area
            size = max(a.w, a.h, b.w, b.h)
            if math.hypot(b.cx - a.cx, b.cy - a.cy) <= 1.2 * size:
                out[-1].append(c)
                continue
        out.append([c])
    return out


class CardPopup(QWidget):
    """Short card: borderless window, selectable text (Ctrl+C, right click → Copy), clickable links."""
    link_clicked = Signal(str)

    def __init__(self, exclude_capture: bool = True, parent: Optional[QWidget] = None) -> None:
        """`parent`: the card drawn inside another window (preview in the settings) instead of its own window."""
        if parent is None:
            super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                             | Qt.WindowType.Tool)
        else:
            super().__init__(parent)
            exclude_capture = False
        self.embedded = parent is not None
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)   # Mac: visible, Ukiyomi never active
        self.exclude_capture = exclude_capture
        self.excluded = False
        self.html: Optional[str] = None
        self.room = 0   # height to keep below the word (unfolded card), see set_card
        v = self.view = QTextBrowser(self)
        v.setFrameShape(QFrame.Shape.NoFrame)
        v.setOpenLinks(False)
        v.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        v.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                  | Qt.TextInteractionFlag.TextSelectableByKeyboard
                                  | Qt.TextInteractionFlag.LinksAccessibleByMouse)
        v.viewport().setAutoFillBackground(False)
        v.setStyleSheet("QTextBrowser { background: transparent; border: none; }")
        pal = v.palette()
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):  # inactive card: same blue
            pal.setColor(group, QPalette.ColorRole.Text, POPUP_TEXT)
            pal.setColor(group, QPalette.ColorRole.Highlight, QColor(74, 120, 194))
            pal.setColor(group, QPalette.ColorRole.HighlightedText, QColor(255, 255, 255))
        v.setPalette(pal)
        v.document().setDocumentMargin(0)
        v.anchorClicked.connect(lambda url: self.link_clicked.emit(url.toString()))
        self.scale, self.theme = 1.0, "dark"
        self.width_ratio, self.opacity = 1.0, 1.0
        self.max_width: Optional[int] = None      # widest card that fits on the screen (Overlay.cover)
        self.icon_ratio: Optional[float] = None   # screen of the card (Overlay.cover): sharpness of its buttons

    def _add_icons(self, doc: QTextDocument) -> None:
        """Images of the ▶ ＋ ↗ buttons and of the ✓ … marks (card.icon_image), at the text size, at the screen's
        sharpness and in the theme."""
        from .card import ICON_NAMES, ICON_SCHEME, icon_size
        size, ratio = icon_size(self.scale), self.icon_ratio or self.devicePixelRatioF() or 1.0
        for name in ICON_NAMES:
            doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(ICON_SCHEME + name),
                            card_icon(name, size, float(ratio), self.theme))

    def set_style(self, scale: float = 1.0, theme: str = "dark", width: float = 1.0, opacity: float = 1.0) -> None:
        """Text size (1.15 = 115 %), theme ("dark", "light"), width (1.2 = 120 %) and background opacity
        (0.8 = 80 %: the game shows through) of the card, chosen in the settings."""
        self.scale, self.theme = scale, theme if theme in POPUP_THEMES else "dark"
        self.width_ratio, self.opacity = width, opacity
        pal = self.view.palette()
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
            pal.setColor(group, QPalette.ColorRole.Text, POPUP_THEMES[self.theme][2])
        self.view.setPalette(pal)
        self.update()

    def set_card(self, html: Optional[str], width: Optional[int] = None, unfolded: Optional[str] = None) -> None:
        """`unfolded`: the same card with the kanji section unfolded; its height (`room`) is used to place the
        card where it will still fit once unfolded."""
        from .card import styled_card
        self.html = html
        self.room = 0
        if not html:
            self.hide()
            return
        width = width or round(POPUP_WIDTH * self.scale * self.width_ratio)
        if self.max_width:
            width = min(width, self.max_width)
        inner = width - 2 * POPUP_PAD
        if unfolded:
            doc = QTextDocument()
            doc.setDocumentMargin(0)
            self._add_icons(doc)
            doc.setHtml(styled_card(unfolded, self.scale, self.theme))
            doc.setTextWidth(inner)
            # safety margin: real kanji often have more readings or longer meanings than the
            # dummy readings measured here (one more line per kanji, or "reading of the whole word")
            measured = math.ceil(doc.size().height()) + 2 + 2 * POPUP_PAD
            self.room = int(measured * ROOM_FACTOR + ROOM_EXTRA * self.scale)
        self._add_icons(self.view.document())
        self.view.setHtml(styled_card(html, self.scale, self.theme))
        self.view.document().setTextWidth(inner)
        h = int(math.ceil(self.view.document().size().height())) + 2
        self.resize(width, h + 2 * POPUP_PAD)
        self.view.setGeometry(POPUP_PAD, POPUP_PAD, inner, h)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self.embedded:
            return
        keep_passive(int(self.winId()))   # when clicked, it does not take focus from the software being read
        if self.exclude_capture:
            self.excluded = exclude_from_capture(int(self.winId()), True)

    _MOUSE_EVENTS = {"press": QEvent.Type.MouseButtonPress, "double": QEvent.Type.MouseButtonDblClick,
                     "move": QEvent.Type.MouseMove, "release": QEvent.Type.MouseButtonRelease}

    def send_mouse(self, kind: str, global_pos: QPointF) -> None:
        """Simulated left click on the card's text (mouse on the overlay: the real cursor is frozen):
        "press", "double", "move" (button held) or "release". Links and selection work as with
        the real mouse."""
        vp = self.view.viewport()
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        button = none if kind == "move" else left
        buttons = none if kind == "release" else left
        event = QMouseEvent(self._MOUSE_EVENTS[kind], QPointF(vp.mapFromGlobal(global_pos)), global_pos,
                            button, buttons, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(vp, event)

    def selected_text(self) -> str:
        text = self.view.textCursor().selectedText().replace(" ", "\n").replace(" ", "\n")
        return text.replace("\ufffc", "")   # buttons (images): nothing to copy

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        bg, edge, _text = POPUP_THEMES[self.theme]
        if self.opacity < 1.0:
            bg = QColor(bg)
            bg.setAlpha(round(bg.alpha() * self.opacity))
        p.fillPath(path, bg)
        p.setPen(QPen(edge, 1))
        p.drawPath(path)
        p.end()


# Classic Windows arrow, tip at (0, 0), in logical pixels
ARROW = ((0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12))


class PointerWindow(QWidget):
    """Ukiyomi's pointer when the mouse is on the overlay: an arrow, where the mouse would be."""

    MARGIN = 2

    def __init__(self, exclude_capture: bool = True) -> None:
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)   # Mac: visible, Ukiyomi never active
        self.exclude_capture = exclude_capture
        self.resize(14 + 2 * self.MARGIN, 22 + 2 * self.MARGIN)

    def place(self, tip: QPoint) -> None:
        """Puts the arrow's tip on `tip` (Qt global coordinates)."""
        self.move(tip - QPoint(self.MARGIN, self.MARGIN))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        keep_passive(int(self.winId()))   # when clicked, it does not take focus from the software being read
        if self.exclude_capture:
            exclude_from_capture(int(self.winId()), True)   # neither in the reading nor in the text watch

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.translate(self.MARGIN + 0.5, self.MARGIN + 0.5)
        p.setPen(QPen(QColor(0, 0, 0), 1.2))
        p.setBrush(QColor(255, 255, 255))
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in ARROW]))
        p.end()


class Overlay(QWidget):
    def __init__(self, exclude_capture: bool = True) -> None:
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)   # Mac: visible, Ukiyomi never active
        self.exclude_capture = exclude_capture
        self.excluded = False          # true if Windows did exclude the overlay from captures
        self.show_boxes = False        # debugging: draws all the OCR boxes
        self.page: Optional[Page] = None
        self._origin = (0, 0)          # physical origin of the covered screen
        self._dpr = 1.0
        self._top_inset = 0             # top of the screen taken by the system (see cover)
        self.hover: Optional[Char] = None
        self.span: list[Char] = []
        self.vertical = False
        self.copied = False            # green highlight: the selection has just been copied
        self.selecting = False         # blue highlight: selection in progress
        self.popup = CardPopup(exclude_capture)
        self.pointer = PointerWindow(exclude_capture)
        self._banner: Optional[str] = None
        self._banner_timer = QTimer(self, singleShot=True, timeout=self._end_banner)

    # ------------------------------------------------------------ placement
    def cover(self, geometry, dpr: float, phys_origin: tuple[int, int]) -> None:
        """Covers the given screen (logical Qt geometry) whose physical origin is phys_origin."""
        screen = QGuiApplication.screenAt(geometry.center())
        if screen is not None:
            for window in (self, self.popup, self.pointer):
                window.setScreen(screen)
        self.setGeometry(geometry)
        self._dpr, self._origin = dpr or 1.0, phys_origin
        self.popup.icon_ratio = self._dpr   # the card shows on this screen: its buttons at its sharpness
        # top of the screen taken by the system (Mac menu bar, taskbar at the top): the banner
        # goes below it, otherwise it would be hidden
        self._top_inset = max(0, screen.availableGeometry().top() - geometry.top()) if screen else 0
        # part of the screen the card may take: without the taskbar (or the Mac menu bar),
        # which would hide it. In the overlay's frame.
        avail = screen.availableGeometry().intersected(geometry) if screen else geometry
        self._usable = QRectF(avail.translated(-geometry.topLeft())) if not avail.isEmpty() else None
        self.popup.max_width = (avail if self._usable is not None else geometry).width() - 16

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        keep_passive(int(self.winId()))   # when clicked, it does not take focus from the software being read
        if self.exclude_capture:
            self.excluded = exclude_from_capture(int(self.winId()), True)
        self._sync_popup()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.popup.hide()
        self.pointer.hide()
        super().hideEvent(event)

    def to_widget(self, x: float, y: float) -> QPointF:
        return QPointF((x - self._origin[0]) / self._dpr, (y - self._origin[1]) / self._dpr)

    def global_point(self, x: float, y: float) -> QPointF:
        """Physical screen point -> Qt global coordinates."""
        return QPointF(self.geometry().topLeft()) + self.to_widget(x, y)

    # ------------------------------------------------------------ pointer (mouse on the overlay)
    def show_pointer(self, x: float, y: float) -> None:
        if not self.isVisible():
            return
        self.pointer.place(self.global_point(x, y).toPoint())
        if not self.pointer.isVisible():
            self.pointer.show()
            self.pointer.raise_()

    def hide_pointer(self) -> None:
        self.pointer.hide()

    def on_popup(self, x: float, y: float) -> bool:
        """True if the physical point is on the displayed card."""
        r = self.popup_rect()
        return bool(r is not None and self.popup.isVisible() and r.contains(self.to_widget(x, y)))

    def _poly(self, box: Box, grow: float = 0.0) -> QPolygonF:
        g = Box(box.cx, box.cy, box.w + 2 * grow, box.h + 2 * grow, box.rot)
        return QPolygonF([self.to_widget(x, y) for x, y in g.corners()])

    def _rect(self, chars: list[Char], grow: float = 2.0) -> QRectF:
        xs0, ys0, xs1, ys1 = zip(*(c.area.bounds() for c in chars))
        a = self.to_widget(min(xs0) - grow, min(ys0) - grow)
        b = self.to_widget(max(xs1) + grow, max(ys1) + grow)
        return QRectF(a, b)

    # ------------------------------------------------------------ state
    def set_page(self, page: Optional[Page]) -> None:
        self.page = page
        self.clear_hover()

    def clear_hover(self) -> None:
        self.hover, self.span, self.copied, self.selecting = None, [], False, False
        self.popup.set_card(None)
        self.update()

    def set_hover(self, hover: Optional[Char], span: list[Char], card: Optional[str], vertical: bool,
                  unfolded: Optional[str] = None) -> None:
        """`unfolded`: the card with the kanji section unfolded (see CardPopup.set_card)."""
        self.hover, self.span, self.vertical = hover, span, vertical
        self.copied = self.selecting = False
        self.popup.set_card(card, unfolded=unfolded)
        self._sync_popup()
        self.update()

    def _sync_popup(self) -> None:
        """Places the card window beside the word (only if the overlay is shown)."""
        r = self.popup_rect()
        if r is None or not self.isVisible():
            self.popup.hide()
            return
        self.popup.move(self.mapToGlobal(r.topLeft().toPoint()))
        if not self.popup.isVisible():
            self.popup.show()
        self.popup.raise_()
        if self.pointer.isVisible():
            self.pointer.raise_()   # the pointer stays above the card

    def show_selection(self, span: list[Char], vertical: bool) -> None:
        """Highlights in blue the text being selected (without card)."""
        self.set_hover(None, span, None, vertical)
        self.selecting = True
        self.update()

    def flash_copied(self, span: list[Char], vertical: bool) -> None:
        """Highlights in green the text that was just copied (without card)."""
        self.set_hover(None, span, None, vertical)
        self.copied = True
        self.update()

    @property
    def has_popup(self) -> bool:
        return self.popup.html is not None

    def near_hover(self, x: float, y: float, margin_chars: float = 1.0) -> bool:
        """True if the physical point is on the highlighted word (or very close) or on the card."""
        chars = self.span or ([self.hover] if self.hover else [])
        p = self.to_widget(x, y)
        if chars:
            size = max(max(c.box.w, c.box.h) for c in chars) / self._dpr
            if self._rect(chars).adjusted(-size * margin_chars, -size * margin_chars,
                                          size * margin_chars, size * margin_chars).contains(p):
                return True
        r = self.popup_rect()
        return bool(r and r.adjusted(-6, -6, 6, 6).contains(p))

    def show_banner(self, text: Optional[str], ms: int = 0) -> None:
        self._banner = text
        self._banner_timer.stop()
        if text and ms:
            self._banner_timer.start(ms)
        self.update()

    def _end_banner(self) -> None:
        self._banner = None
        self.update()

    # ------------------------------------------------------------ drawing
    def popup_zone(self, margin: float = 6.0) -> Optional[tuple[int, int, int, int]]:
        """The displayed card in physical screen pixels (left, top, width, height), slightly enlarged."""
        r = self.popup_rect()
        if r is None or not self.popup.isVisible():
            return None
        r = r.adjusted(-margin, -margin, margin, margin)
        x, y = self._origin[0] + r.left() * self._dpr, self._origin[1] + r.top() * self._dpr
        return int(x), int(y), int(round(r.width() * self._dpr)), int(round(r.height() * self._dpr))

    def popup_rect(self) -> Optional[QRectF]:
        """Position of the card in the overlay's frame."""
        if self.popup.html is None:
            return None
        anchor_chars = self.span or ([self.hover] if self.hover else [])
        if not anchor_chars:
            return None
        size = QSizeF(self.popup.size())
        area = QRectF(self.rect())
        usable = getattr(self, "_usable", None)
        if usable is not None and usable.width() >= size.width() + 8 and usable.height() >= size.height() + 8:
            area = usable
        pos = place_popup(self._rect(anchor_chars), size, area, self.vertical, self.popup.room)
        return QRectF(pos, size)

    def render_all(self, painter: QPainter) -> None:
        """Rendering of the overlay and the card on a QPainter (demo mode, tests)."""
        flags = QWidget.RenderFlag.DrawChildren
        self.render(painter, QPoint(), QRegion(), flags)
        r = self.popup_rect()
        if r is not None:
            self.popup.render(painter, r.topLeft().toPoint(), QRegion(), flags)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.show_boxes and self.page:
            p.setPen(QPen(QColor(0, 200, 255, 90), 1))
            for b in self.page.blocks:
                for line in b.lines:
                    p.drawPolygon(self._poly(line.box))
        if self.span:
            for run in runs(self.span):
                r = self._rect(run)
                path = QPainterPath()
                path.addRoundedRect(r, 4, 4)
                fill, edge = ((COPIED_FILL, COPIED_EDGE) if self.copied else
                              (SELECT_FILL, SELECT_EDGE) if self.selecting else (SPAN_FILL, SPAN_EDGE))
                p.fillPath(path, fill)
                p.setPen(QPen(edge, 2))
                p.drawPath(path)
        elif self.hover:
            p.setPen(QPen(HOVER_EDGE, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolygon(self._poly(self.hover.area, grow=2))
        if self._banner:
            f = p.font()
            f.setPointSizeF(11)
            p.setFont(f)
            tw = p.fontMetrics().horizontalAdvance(self._banner)
            draw_pill(p, QRectF((self.width() - tw) / 2 - 15, BANNER_TOP + self._top_inset, tw + 30, 30),
                      self._banner)
        p.end()


class NoticeWindow(QWidget):
    """Brief, discreet message at the top of the screen where the mouse is, below the menu bar: the same pill as
    the overlay banner, which fades by itself. Used for Ukiyomi's messages where the system's notifications do not
    carry its name (Mac). Takes neither the mouse nor the focus, absent from screen captures."""

    MAX_WIDTH = 560

    def __init__(self) -> None:
        flags = (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
                 | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(None, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.text, self.warn = "", False
        self._timer = QTimer(self, singleShot=True, timeout=self.hide)
        f = self.font()
        f.setPointSizeF(11)
        self.setFont(f)

    def show_text(self, text: str, warn: bool = False, ms: int = 3500) -> None:
        self.text, self.warn = text, warn
        fm = QFontMetrics(self.font())
        lines = fm.boundingRect(0, 0, self.MAX_WIDTH - 28, 10_000,
                                int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap), text)
        w, h = min(lines.width() + 30, self.MAX_WIDTH), max(lines.height() + 14, 30)   # +2: never cut
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        self.setGeometry(area.left() + (area.width() - w) // 2, area.top() + BANNER_TOP, w, h)
        self.show()
        self.raise_()
        self.update()
        self._timer.start(ms)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        keep_passive(int(self.winId()))   # when clicked, it does not take focus from the software being read
        exclude_from_capture(int(self.winId()), True)   # never read by the OCR, nor taken for changed text

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_pill(p, QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), self.text, self.warn, wrap=True)
        p.end()


_NOTICE: Optional[NoticeWindow] = None


def show_notice(text: str, warn: bool = False, ms: int = 3500) -> None:
    """Shows a brief message (a single window: the new message replaces the old one)."""
    global _NOTICE
    if _NOTICE is None:
        _NOTICE = NoticeWindow()
    _NOTICE.show_text(text, warn, ms)
