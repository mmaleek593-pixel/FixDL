"""Vector icon renderer, resource locator, and custom cursor loader for FixDL."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Dict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QCursor,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)


def resource_path(relative_path: str) -> Path:
    """Resolve bundled resource paths both in dev mode and inside PyInstaller."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / relative_path
    return Path(__file__).resolve().parent / relative_path


def load_app_icon() -> QIcon:
    png = resource_path("assets/icons/fixdl.png")
    if png.exists():
        pix = QPixmap(str(png))
        if not pix.isNull():
            return QIcon(pix)
    return QIcon(render_vector_pixmap("download", size=64, color="#38BDF8"))


def load_custom_cursors() -> Dict[str, QCursor]:
    """Load bundled glass cursors with safe OS fallbacks if assets are missing."""
    fallbacks = {
        "default": QCursor(Qt.CursorShape.ArrowCursor),
        "hover": QCursor(Qt.CursorShape.PointingHandCursor),
        "active": QCursor(Qt.CursorShape.PointingHandCursor),
    }
    specs = {
        "default": ("assets/cursors/cursor_default.png", 3, 3),
        "hover": ("assets/cursors/cursor_hover.png", 4, 4),
        "active": ("assets/cursors/cursor_active.png", 4, 4),
    }
    loaded: Dict[str, QCursor] = {}
    for key, (rel, hx, hy) in specs.items():
        path = resource_path(rel)
        if path.exists():
            pix = QPixmap(str(path))
            if not pix.isNull():
                loaded[key] = QCursor(pix, hx, hy)
                continue
        loaded[key] = fallbacks[key]
    return loaded


def render_vector_pixmap(
    name: str,
    size: int = 18,
    color: str = "#E2E8F0",
    stroke_width: float = 1.8,
) -> QPixmap:
    """Render crisp vector UI icons using QPainter (zero emoji clutter)."""
    dpr = 2
    px_size = size * dpr
    pix = QPixmap(px_size, px_size)
    pix.fill(Qt.GlobalColor.transparent)
    pix.setDevicePixelRatio(dpr)

    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color), stroke_width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    s = float(size)
    m = s * 0.18
    cx, cy = s / 2.0, s / 2.0

    if name == "download":
        painter.drawLine(QPointF(cx, m), QPointF(cx, s * 0.64))
        painter.drawLine(QPointF(cx - s * 0.22, s * 0.44), QPointF(cx, s * 0.66))
        painter.drawLine(QPointF(cx + s * 0.22, s * 0.44), QPointF(cx, s * 0.66))
        path = QPainterPath()
        path.moveTo(m, s * 0.68)
        path.lineTo(m, s - m)
        path.lineTo(s - m, s - m)
        path.lineTo(s - m, s * 0.68)
        painter.drawPath(path)

    elif name == "pause":
        w = s * 0.14
        h = s * 0.56
        top = s * 0.22
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(QRectF(cx - s * 0.22, top, w, h), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(cx + s * 0.08, top, w, h), 1.5, 1.5)

    elif name == "play":
        path = QPainterPath()
        path.moveTo(s * 0.30, s * 0.22)
        path.lineTo(s * 0.78, cy)
        path.lineTo(s * 0.30, s * 0.78)
        path.closeSubpath()
        painter.setBrush(QColor(color))
        painter.drawPath(path)

    elif name == "plus":
        painter.drawLine(QPointF(cx, m), QPointF(cx, s - m))
        painter.drawLine(QPointF(m, cy), QPointF(s - m, cy))

    elif name == "paste":
        painter.drawRoundedRect(QRectF(s * 0.26, s * 0.26, s * 0.52, s * 0.58), 2.5, 2.5)
        painter.drawRoundedRect(QRectF(s * 0.38, s * 0.15, s * 0.28, s * 0.14), 1.5, 1.5)

    elif name == "relink":
        # Broken/linked chain + refresh arc
        painter.drawArc(QRectF(m, m, s - 2 * m, s - 2 * m), 40 * 16, 250 * 16)
        painter.drawLine(QPointF(s * 0.66, s * 0.18), QPointF(s * 0.80, s * 0.30))
        painter.drawLine(QPointF(s * 0.80, s * 0.16), QPointF(s * 0.80, s * 0.30))
        painter.drawLine(QPointF(cx - s * 0.12, cy + s * 0.08), QPointF(cx + s * 0.12, cy - s * 0.08))

    elif name == "trash":
        painter.drawLine(QPointF(m, s * 0.28), QPointF(s - m, s * 0.28))
        painter.drawLine(QPointF(s * 0.38, s * 0.18), QPointF(s * 0.62, s * 0.18))
        painter.drawRoundedRect(QRectF(s * 0.26, s * 0.28, s * 0.48, s * 0.56), 2.0, 2.0)
        painter.drawLine(QPointF(s * 0.42, s * 0.42), QPointF(s * 0.42, s * 0.70))
        painter.drawLine(QPointF(s * 0.58, s * 0.42), QPointF(s * 0.58, s * 0.70))

    elif name == "settings":
        painter.drawEllipse(QPointF(cx, cy), s * 0.16, s * 0.16)
        painter.drawEllipse(QPointF(cx, cy), s * 0.33, s * 0.33)
        for angle_deg in (0, 60, 120, 180, 240, 300):
            import math
            rad = math.radians(angle_deg)
            x1 = cx + math.cos(rad) * (s * 0.30)
            y1 = cy + math.sin(rad) * (s * 0.30)
            x2 = cx + math.cos(rad) * (s * 0.42)
            y2 = cy + math.sin(rad) * (s * 0.42)
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    elif name == "folder":
        path = QPainterPath()
        path.moveTo(m, s * 0.26)
        path.lineTo(s * 0.42, s * 0.26)
        path.lineTo(s * 0.50, s * 0.36)
        path.lineTo(s - m, s * 0.36)
        path.lineTo(s - m, s * 0.80)
        path.lineTo(m, s * 0.80)
        path.closeSubpath()
        painter.drawPath(path)

    elif name == "search":
        painter.drawEllipse(QPointF(s * 0.42, s * 0.42), s * 0.24, s * 0.24)
        painter.drawLine(QPointF(s * 0.60, s * 0.60), QPointF(s * 0.82, s * 0.82))

    elif name == "shield":
        path = QPainterPath()
        path.moveTo(cx, m)
        path.lineTo(s - m, s * 0.30)
        path.lineTo(s - m, s * 0.56)
        path.quadTo(s - m, s * 0.78, cx, s - m)
        path.quadTo(m, s * 0.78, m, s * 0.56)
        path.lineTo(m, s * 0.30)
        path.closeSubpath()
        painter.drawPath(path)

    elif name == "alert":
        path = QPainterPath()
        path.moveTo(cx, m)
        path.lineTo(s - m, s - m)
        path.lineTo(m, s - m)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(cx, s * 0.42), QPointF(cx, s * 0.62))
        painter.drawPoint(QPointF(cx, s * 0.73))

    elif name == "info":
        painter.drawEllipse(QPointF(cx, cy), s * 0.34, s * 0.34)
        painter.drawLine(QPointF(cx, s * 0.46), QPointF(cx, s * 0.70))
        painter.drawPoint(QPointF(cx, s * 0.33))

    elif name == "check":
        painter.drawLine(QPointF(s * 0.22, s * 0.52), QPointF(s * 0.42, s * 0.72))
        painter.drawLine(QPointF(s * 0.42, s * 0.72), QPointF(s * 0.80, s * 0.30))

    elif name == "close":
        painter.drawLine(QPointF(s * 0.26, s * 0.26), QPointF(s * 0.74, s * 0.74))
        painter.drawLine(QPointF(s * 0.74, s * 0.26), QPointF(s * 0.26, s * 0.74))

    elif name == "copy":
        painter.drawRoundedRect(QRectF(s * 0.34, s * 0.34, s * 0.46, s * 0.46), 2.0, 2.0)
        path = QPainterPath()
        path.moveTo(s * 0.64, s * 0.34)
        path.lineTo(s * 0.64, s * 0.20)
        path.lineTo(s * 0.20, s * 0.20)
        path.lineTo(s * 0.20, s * 0.64)
        path.lineTo(s * 0.34, s * 0.64)
        painter.drawPath(path)

    elif name == "layers":
        painter.drawLine(QPointF(cx, s * 0.20), QPointF(s * 0.82, s * 0.36))
        painter.drawLine(QPointF(s * 0.82, s * 0.36), QPointF(cx, s * 0.52))
        painter.drawLine(QPointF(cx, s * 0.52), QPointF(s * 0.18, s * 0.36))
        painter.drawLine(QPointF(s * 0.18, s * 0.36), QPointF(cx, s * 0.20))
        painter.drawLine(QPointF(s * 0.18, s * 0.54), QPointF(cx, s * 0.70))
        painter.drawLine(QPointF(cx, s * 0.70), QPointF(s * 0.82, s * 0.54))
        painter.drawLine(QPointF(s * 0.18, s * 0.68), QPointF(cx, s * 0.84))
        painter.drawLine(QPointF(cx, s * 0.84), QPointF(s * 0.82, s * 0.68))

    elif name == "bolt":
        path = QPainterPath()
        path.moveTo(s * 0.56, s * 0.16)
        path.lineTo(s * 0.26, s * 0.54)
        path.lineTo(s * 0.50, s * 0.54)
        path.lineTo(s * 0.44, s * 0.84)
        path.lineTo(s * 0.74, s * 0.46)
        path.lineTo(s * 0.50, s * 0.46)
        path.closeSubpath()
        painter.drawPath(path)

    elif name == "file":
        path = QPainterPath()
        path.moveTo(s * 0.26, m)
        path.lineTo(s * 0.58, m)
        path.lineTo(s * 0.76, s * 0.36)
        path.lineTo(s * 0.76, s - m)
        path.lineTo(s * 0.26, s - m)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(s * 0.58, m), QPointF(s * 0.58, s * 0.36))
        painter.drawLine(QPointF(s * 0.58, s * 0.36), QPointF(s * 0.76, s * 0.36))

    painter.end()
    return pix


def vector_icon(name: str, size: int = 18, color: str = "#E2E8F0") -> QIcon:
    return QIcon(render_vector_pixmap(name, size=size, color=color))
