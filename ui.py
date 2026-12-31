"""Dark Liquid / Frosted Glassmorphic Desktop GUI for FixDL (PySide6)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.parse import urlparse

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QDoubleSpinBox,
    QVBoxLayout,
    QWidget,
)

from engine import DownloadEngine, ProgressSnapshot
from icons import load_app_icon, load_custom_cursors, render_vector_pixmap, vector_icon
from storage import (
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_ERROR,
    STATUS_NEEDS_RELINK,
    STATUS_PAUSED,
    STATUS_QUEUED,
    AppSettings,
    DownloadRecord,
    StorageManager,
)

logger = logging.getLogger("fixdl.ui")

IS_WINDOWS = sys.platform == "win32"


def format_bytes(num_bytes: Optional[int]) -> str:
    if num_bytes is None or num_bytes < 0:
        return "Unknown"
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(num_bytes)
    for u in units:
        if val < 1024.0 or u == units[-1]:
            return f"{val:.1f} {u}" if u != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} TB"


def format_speed(bps: float) -> str:
    if bps <= 0.5:
        return "--"
    return f"{format_bytes(int(bps))}/s"


def format_eta(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "--"
    sec = int(seconds)
    if sec < 60:
        return f"{sec}s"
    mins, s = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m {s:02d}s"
    hrs, m = divmod(mins, 60)
    return f"{hrs}h {m:02d}m"


def configure_glass_popup(widget: QWidget, translucent: bool = True) -> None:
    """Apply safe translucent glass popup flags with Windows fallback so menus never glitch."""
    widget.setWindowFlags(
        widget.windowFlags()
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.NoDropShadowWindowHint
    )
    if not IS_WINDOWS and translucent:
        widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    else:
        # Solid-backed dark glass fallback on Windows prevents black-corner DWM artifacts
        widget.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)


APP_STYLESHEET = """
QWidget {
    color: #E2E8F0;
    font-family: "Segoe UI", "Inter", "SF Pro Display", "Ubuntu", sans-serif;
    font-size: 13px;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background-color: rgba(15, 23, 42, 190);
    border: 1px solid rgba(148, 163, 184, 55);
    border-radius: 10px;
    padding: 7px 12px;
    color: #F1F5F9;
    selection-background-color: rgba(56, 189, 248, 120);
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid rgba(56, 189, 248, 190);
    background-color: rgba(15, 23, 42, 225);
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #0F172A;
    border: 1px solid rgba(148, 163, 184, 70);
    border-radius: 8px;
    selection-background-color: rgba(56, 189, 248, 65);
    color: #F1F5F9;
    outline: none;
}
QPushButton {
    background-color: rgba(30, 41, 59, 175);
    border: 1px solid rgba(148, 163, 184, 55);
    border-radius: 10px;
    padding: 7px 14px;
    color: #E2E8F0;
    font-weight: 600;
}
QPushButton:hover {
    background-color: rgba(51, 65, 85, 210);
    border: 1px solid rgba(125, 211, 252, 130);
}
QPushButton:pressed {
    background-color: rgba(30, 41, 59, 235);
}
QPushButton:disabled {
    color: rgba(148, 163, 184, 110);
    border-color: rgba(148, 163, 184, 25);
}
QPushButton#primaryBtn {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 rgba(14, 165, 233, 220), stop:1 rgba(99, 102, 241, 220));
    border: 1px solid rgba(186, 230, 253, 140);
    color: #FFFFFF;
}
QPushButton#primaryBtn:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 rgba(56, 189, 248, 245), stop:1 rgba(129, 140, 248, 245));
}
QPushButton#warningBtn {
    background-color: rgba(245, 158, 11, 45);
    border: 1px solid rgba(251, 191, 36, 140);
    color: #FDE68A;
}
QPushButton#warningBtn:hover {
    background-color: rgba(245, 158, 11, 80);
}
QPushButton#dangerBtn {
    background-color: rgba(244, 63, 94, 35);
    border: 1px solid rgba(251, 113, 133, 120);
    color: #FECDD3;
}
QPushButton#dangerBtn:hover {
    background-color: rgba(244, 63, 94, 70);
}
QPushButton#iconBtn {
    padding: 6px 8px;
    border-radius: 9px;
}
QPushButton#filterPill {
    background-color: rgba(15, 23, 42, 135);
    border: 1px solid rgba(148, 163, 184, 38);
    border-radius: 14px;
    padding: 5px 12px;
    font-size: 12px;
    color: #94A3B8;
}
QPushButton#filterPill[active="true"] {
    background-color: rgba(56, 189, 248, 45);
    border: 1px solid rgba(56, 189, 248, 165);
    color: #E0F2FE;
}
QScrollArea {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: rgba(15, 23, 42, 80);
    width: 8px;
    border-radius: 4px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: rgba(148, 163, 184, 95);
    border-radius: 4px;
    min-height: 28px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(56, 189, 248, 155);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QCheckBox {
    spacing: 8px;
    color: #E2E8F0;
}
QCheckBox::indicator {
    width: 18px;
    height: 18px;
    border-radius: 5px;
    border: 1px solid rgba(148, 163, 184, 90);
    background-color: rgba(15, 23, 42, 190);
}
QCheckBox::indicator:checked {
    background-color: #0EA5E9;
    border-color: #7DD3FC;
}
"""


class _EngineSignalBridge(QObject):
    snapshot_received = Signal(object)


class GlassMenu(QMenu):
    """Translucent glass context/action menu with safe Windows solid-backed fallback."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        configure_glass_popup(self, translucent=True)
        bg = "rgba(14, 21, 36, 248)" if IS_WINDOWS else "rgba(14, 21, 36, 224)"
        self.setStyleSheet(
            f"""
            QMenu {{
                background-color: {bg};
                border: 1px solid rgba(148, 163, 184, 70);
                border-radius: 12px;
                padding: 6px;
                color: #F1F5F9;
            }}
            QMenu::item {{
                padding: 7px 16px 7px 12px;
                border-radius: 8px;
                margin: 2px 0px;
            }}
            QMenu::item:selected {{
                background-color: rgba(56, 189, 248, 52);
                color: #FFFFFF;
            }}
            QMenu::item:disabled {{
                color: rgba(148, 163, 184, 90);
            }}
            QMenu::separator {{
                height: 1px;
                background: rgba(148, 163, 184, 42);
                margin: 4px 10px;
            }}
            """
        )

    def paintEvent(self, event) -> None:  # type: ignore[override]
        if not IS_WINDOWS:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            path = QPainterPath()
            path.addRoundedRect(rect, 12.0, 12.0)
            painter.fillPath(path, QColor(14, 21, 36, 226))
            painter.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
            painter.drawPath(path)
            painter.end()
        super().paintEvent(event)


class GlassDialog(QDialog):
    """Frameless dark glass modal dialog with safe Windows fallback."""

    def __init__(self, title: str, parent: Optional[QWidget] = None, width: int = 520) -> None:
        super().__init__(parent)
        self.setModal(True)
        self.setMinimumWidth(width)
        configure_glass_popup(self, translucent=True)
        self._drag_pos: Optional[QPoint] = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        self._container = GlassPanel(radius=16, parent=self, solid_fallback=IS_WINDOWS)
        outer.addWidget(self._container)
        self.body_layout = QVBoxLayout(self._container)
        self.body_layout.setContentsMargins(20, 18, 20, 18)
        self.body_layout.setSpacing(12)

        header = QHBoxLayout()
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #F8FAFC;")
        close_btn = QPushButton()
        close_btn.setObjectName("iconBtn")
        close_btn.setIcon(vector_icon("close", 15, "#CBD5E1"))
        close_btn.setFixedSize(30, 30)
        close_btn.clicked.connect(self.reject)
        header.addWidget(self.title_lbl)
        header.addStretch(1)
        header.addWidget(close_btn)
        self.body_layout.addLayout(header)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() < 56:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        self._drag_pos = None
        super().mouseReleaseEvent(event)


class GlassPanel(QFrame):
    """Refractive glass panel with cursor-reactive radial sheen & micro-parallax highlight."""

    def __init__(
        self,
        radius: int = 16,
        parent: Optional[QWidget] = None,
        solid_fallback: bool = False,
        elevation: int = 1,
    ) -> None:
        super().__init__(parent)
        self.radius = radius
        self.solid_fallback = solid_fallback
        self.elevation = elevation
        self._sheen_pos = QPointF(-9999.0, -9999.0)
        self._sheen_enabled = True
        self._parallax = QPointF(0.0, 0.0)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

    def update_sheen(self, global_pos: QPointF, parallax: QPointF, enabled: bool) -> None:
        self._sheen_enabled = enabled
        self._parallax = parallax
        if enabled:
            local = self.mapFromGlobal(global_pos.toPoint())
            self._sheen_pos = QPointF(local)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)

        path = QPainterPath()
        path.addRoundedRect(rect, self.radius, self.radius)

        # Base translucent glass fill
        alpha_top = 242 if self.solid_fallback else (196 if self.elevation > 1 else 168)
        alpha_bot = 236 if self.solid_fallback else (164 if self.elevation > 1 else 138)
        grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        grad.setColorAt(0.0, QColor(24, 34, 54, alpha_top))
        grad.setColorAt(1.0, QColor(13, 20, 34, alpha_bot))
        painter.fillPath(path, grad)

        # Cursor-reactive radial glass sheen + micro-parallax highlight
        if self._sheen_enabled and self._sheen_pos.x() > -1000:
            sheen_center = QPointF(
                self._sheen_pos.x() + self._parallax.x() * 4.0,
                self._sheen_pos.y() + self._parallax.y() * 4.0,
            )
            radius_px = max(rect.width(), rect.height()) * 0.55
            rad = QRadialGradient(sheen_center, max(120.0, radius_px))
            rad.setColorAt(0.0, QColor(125, 211, 252, 34))
            rad.setColorAt(0.45, QColor(99, 102, 241, 14))
            rad.setColorAt(1.0, QColor(0, 0, 0, 0))
            painter.save()
            painter.setClipPath(path)
            painter.fillRect(rect, rad)
            painter.restore()

        # Subtle outer border
        painter.setPen(QPen(QColor(148, 163, 184, 52), 1.0))
        painter.drawPath(path)

        # Top specular inner highlight (micro-parallax shifted)
        spec_rect = rect.adjusted(1.5, 1.0, -1.5, -rect.height() * 0.6)
        if spec_rect.height() > 2:
            spec_grad = QLinearGradient(spec_rect.topLeft(), spec_rect.topRight())
            shift = max(0.15, min(0.85, 0.5 + self._parallax.x() * 0.12))
            spec_grad.setColorAt(0.0, QColor(255, 255, 255, 10))
            spec_grad.setColorAt(shift, QColor(255, 255, 255, 58))
            spec_grad.setColorAt(1.0, QColor(255, 255, 255, 10))
            painter.setPen(QPen(spec_grad, 1.0))
            painter.drawLine(
                QPointF(rect.left() + self.radius * 0.7, rect.top() + 1.0),
                QPointF(rect.right() - self.radius * 0.7, rect.top() + 1.0),
            )
        painter.end()


class GlassProgressBar(QWidget):
    """Sleek rounded glass progress bar with cyan-to-indigo refractive fill."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._progress = 0.0
        self._status = STATUS_QUEUED
        self.setFixedHeight(8)

    def set_state(self, progress_pct: float, status: str) -> None:
        self._progress = max(0.0, min(100.0, float(progress_pct)))
        self._status = status
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        track = QPainterPath()
        track.addRoundedRect(rect, 4.0, 4.0)
        painter.fillPath(track, QColor(15, 23, 42, 190))

        if self._progress > 0.0:
            fill_w = max(8.0, rect.width() * (self._progress / 100.0))
            fill_rect = QRectF(rect.left(), rect.top(), min(rect.width(), fill_w), rect.height())
            fill_path = QPainterPath()
            fill_path.addRoundedRect(fill_rect, 4.0, 4.0)

            grad = QLinearGradient(fill_rect.topLeft(), fill_rect.topRight())
            if self._status == STATUS_COMPLETED:
                grad.setColorAt(0.0, QColor("#10B981"))
                grad.setColorAt(1.0, QColor("#34D399"))
            elif self._status in (STATUS_ERROR, STATUS_NEEDS_RELINK):
                grad.setColorAt(0.0, QColor("#F59E0B"))
                grad.setColorAt(1.0, QColor("#F43F5E"))
            elif self._status == STATUS_PAUSED:
                grad.setColorAt(0.0, QColor("#64748B"))
                grad.setColorAt(1.0, QColor("#94A3B8"))
            else:
                grad.setColorAt(0.0, QColor("#0EA5E9"))
                grad.setColorAt(1.0, QColor("#818CF8"))

            painter.fillPath(fill_path, grad)
        painter.end()


def _make_badge(text: str, bg: str, border: str, fg: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet(
        f"""
        QLabel {{
            background-color: {bg};
            border: 1px solid {border};
            border-radius: 8px;
            padding: 2px 8px;
            font-size: 11px;
            font-weight: 600;
            color: {fg};
        }}
        """
    )
    return lbl


class DownloadRowCard(GlassPanel):
    """Glassmorphic card representing a single download with live status, badges, and actions."""

    pause_requested = Signal(str)
    resume_requested = Signal(str)
    relink_requested = Signal(str)
    details_requested = Signal(str)
    delete_requested = Signal(str)
    open_folder_requested = Signal(str)
    context_menu_requested = Signal(str, QPoint)

    def __init__(self, record: DownloadRecord, parent: Optional[QWidget] = None) -> None:
        super().__init__(radius=14, parent=parent, elevation=1)
        self.download_id = record.id
        self.record = record
        self.speed_bps = 0.0
        self.eta_seconds: Optional[float] = None
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        # Row 1: Icon + Filename + URL host + Status badge + Action buttons
        top = QHBoxLayout()
        top.setSpacing(10)

        self.file_icon_lbl = QLabel()
        self.file_icon_lbl.setPixmap(render_vector_pixmap("file", 22, "#38BDF8"))
        self.file_icon_lbl.setFixedSize(26, 26)
        top.addWidget(self.file_icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.name_lbl = QLabel(record.filename)
        self.name_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #F8FAFC;")
        self.url_lbl = QLabel(self._short_url(record.url))
        self.url_lbl.setStyleSheet("font-size: 11px; color: #94A3B8;")
        title_col.addWidget(self.name_lbl)
        title_col.addWidget(self.url_lbl)
        top.addLayout(title_col, 1)

        self.status_badge = _make_badge("Queued", "rgba(56,189,248,30)", "rgba(56,189,248,90)", "#BAE6FD")
        top.addWidget(self.status_badge)

        self.primary_action_btn = QPushButton()
        self.primary_action_btn.setObjectName("iconBtn")
        self.primary_action_btn.setFixedSize(32, 32)
        self.primary_action_btn.clicked.connect(self._on_primary_action)
        top.addWidget(self.primary_action_btn)

        self.relink_btn = QPushButton("Re-link")
        self.relink_btn.setObjectName("warningBtn")
        self.relink_btn.setIcon(vector_icon("relink", 14, "#FDE68A"))
        self.relink_btn.setToolTip("Update expired/401/403 URL while keeping downloaded bytes")
        self.relink_btn.clicked.connect(lambda: self.relink_requested.emit(self.download_id))
        top.addWidget(self.relink_btn)

        self.details_btn = QPushButton()
        self.details_btn.setObjectName("iconBtn")
        self.details_btn.setIcon(vector_icon("info", 15, "#CBD5E1"))
        self.details_btn.setToolTip("Inspect segments, fallback history, and errors")
        self.details_btn.setFixedSize(32, 32)
        self.details_btn.clicked.connect(lambda: self.details_requested.emit(self.download_id))
        top.addWidget(self.details_btn)

        self.folder_btn = QPushButton()
        self.folder_btn.setObjectName("iconBtn")
        self.folder_btn.setIcon(vector_icon("folder", 15, "#CBD5E1"))
        self.folder_btn.setToolTip("Open destination folder")
        self.folder_btn.setFixedSize(32, 32)
        self.folder_btn.clicked.connect(lambda: self.open_folder_requested.emit(self.download_id))
        top.addWidget(self.folder_btn)

        self.delete_btn = QPushButton()
        self.delete_btn.setObjectName("iconBtn")
        self.delete_btn.setIcon(vector_icon("trash", 15, "#FDA4AF"))
        self.delete_btn.setToolTip("Remove download")
        self.delete_btn.setFixedSize(32, 32)
        self.delete_btn.clicked.connect(lambda: self.delete_requested.emit(self.download_id))
        top.addWidget(self.delete_btn)

        layout.addLayout(top)

        # Row 2: Progress bar
        self.progress_bar = GlassProgressBar(self)
        layout.addWidget(self.progress_bar)

        # Row 3: Metrics + Range badge + Threads/Fallback badge + Errors counter
        bottom = QHBoxLayout()
        bottom.setSpacing(8)

        self.metrics_lbl = QLabel("0 B / Unknown • 0.0% • -- • ETA --")
        self.metrics_lbl.setStyleSheet("font-size: 12px; color: #CBD5E1;")
        bottom.addWidget(self.metrics_lbl, 1)

        self.range_badge = _make_badge("Range: Probe", "rgba(30,41,59,180)", "rgba(148,163,184,70)", "#CBD5E1")
        self.threads_badge = _make_badge("4 threads", "rgba(99,102,241,35)", "rgba(129,140,248,95)", "#C7D2FE")
        self.errors_badge = _make_badge("0 errors", "rgba(30,41,59,160)", "rgba(148,163,184,55)", "#94A3B8")

        bottom.addWidget(self.range_badge)
        bottom.addWidget(self.threads_badge)
        bottom.addWidget(self.errors_badge)
        layout.addLayout(bottom)

        self.apply_record(record)

    @staticmethod
    def _short_url(url: str) -> str:
        parsed = urlparse(url)
        host = parsed.netloc or url
        path = parsed.path or ""
        if len(path) > 42:
            path = path[:18] + "..." + path[-20:]
        return f"{host}{path}"

    def _on_primary_action(self) -> None:
        if self.record.status in (STATUS_DOWNLOADING, STATUS_QUEUED):
            self.pause_requested.emit(self.download_id)
        elif self.record.status != STATUS_COMPLETED:
            self.resume_requested.emit(self.download_id)

    def _on_context_menu(self, pos: QPoint) -> None:
        self.context_menu_requested.emit(self.download_id, self.mapToGlobal(pos))

    def apply_record(self, rec: DownloadRecord, speed_bps: float = 0.0, eta_seconds: Optional[float] = None) -> None:
        self.record = rec
        self.speed_bps = speed_bps
        self.eta_seconds = eta_seconds

        self.name_lbl.setText(rec.filename)
        self.url_lbl.setText(self._short_url(rec.url))

        pct = rec.progress_pct
        self.progress_bar.set_state(pct, rec.status)

        total_str = format_bytes(rec.total_bytes) if rec.total_bytes is not None else "Stream"
        dl_str = format_bytes(rec.downloaded_bytes)
        pct_str = f"{pct:.1f}%" if rec.total_bytes is not None else ("100%" if rec.status == STATUS_COMPLETED else "Chunked")
        spd_str = format_speed(speed_bps) if rec.status == STATUS_DOWNLOADING else "--"
        eta_str = format_eta(eta_seconds) if rec.status == STATUS_DOWNLOADING else "--"
        self.metrics_lbl.setText(f"{dl_str} / {total_str}  •  {pct_str}  •  {spd_str}  •  ETA {eta_str}")

        # Status badge & primary button
        status_map = {
            STATUS_QUEUED: ("Queued", "rgba(56,189,248,30)", "rgba(56,189,248,95)", "#BAE6FD"),
            STATUS_DOWNLOADING: ("Downloading", "rgba(14,165,233,45)", "rgba(56,189,248,140)", "#E0F2FE"),
            STATUS_PAUSED: ("Paused", "rgba(100,116,139,40)", "rgba(148,163,184,90)", "#CBD5E1"),
            STATUS_COMPLETED: ("Completed", "rgba(16,185,129,40)", "rgba(52,211,153,130)", "#A7F3D0"),
            STATUS_ERROR: ("Error", "rgba(244,63,94,45)", "rgba(251,113,133,135)", "#FECDD3"),
            STATUS_NEEDS_RELINK: ("Re-link Required", "rgba(245,158,11,50)", "rgba(251,191,36,150)", "#FDE68A"),
            STATUS_CANCELLED: ("Cancelled", "rgba(100,116,139,35)", "rgba(148,163,184,70)", "#94A3B8"),
        }
        st_label, s_bg, s_bd, s_fg = status_map.get(
            rec.status,
            (rec.status.title(), "rgba(30,41,59,160)", "rgba(148,163,184,70)", "#E2E8F0"),
        )
        self.status_badge.setText(st_label)
        self.status_badge.setStyleSheet(
            f"background-color:{s_bg};border:1px solid {s_bd};border-radius:8px;padding:2px 8px;font-size:11px;font-weight:700;color:{s_fg};"
        )

        if rec.status in (STATUS_DOWNLOADING, STATUS_QUEUED):
            self.primary_action_btn.setEnabled(True)
            self.primary_action_btn.setIcon(vector_icon("pause", 15, "#E2E8F0"))
            self.primary_action_btn.setToolTip("Pause download")
        elif rec.status == STATUS_COMPLETED:
            self.primary_action_btn.setEnabled(False)
            self.primary_action_btn.setIcon(vector_icon("check", 15, "#34D399"))
            self.primary_action_btn.setToolTip("Completed")
        else:
            self.primary_action_btn.setEnabled(True)
            self.primary_action_btn.setIcon(vector_icon("play", 15, "#38BDF8"))
            self.primary_action_btn.setToolTip("Resume download")

        # Show prominent Re-link button when expired/error or hide clutter when healthy
        self.relink_btn.setVisible(rec.status in (STATUS_NEEDS_RELINK, STATUS_ERROR))

        # Range badge
        if rec.is_chunked or rec.total_bytes is None:
            self.range_badge.setText("Stream / Chunked")
            self.range_badge.setStyleSheet(
                "background-color:rgba(245,158,11,30);border:1px solid rgba(251,191,36,90);border-radius:8px;padding:2px 8px;font-size:11px;font-weight:600;color:#FDE68A;"
            )
        elif rec.accept_ranges:
            self.range_badge.setText("Range: Supported")
            self.range_badge.setStyleSheet(
                "background-color:rgba(16,185,129,30);border:1px solid rgba(52,211,153,90);border-radius:8px;padding:2px 8px;font-size:11px;font-weight:600;color:#A7F3D0;"
            )
        else:
            self.range_badge.setText("Range: Single")
            self.range_badge.setStyleSheet(
                "background-color:rgba(100,116,139,35);border:1px solid rgba(148,163,184,75);border-radius:8px;padding:2px 8px;font-size:11px;font-weight:600;color:#CBD5E1;"
            )

        # Threads + Fallback badge
        if rec.adjusted_threads < rec.requested_threads or rec.fallback_reason:
            self.threads_badge.setText(
                f"{rec.adjusted_threads}/{rec.requested_threads}T • Auto-Fallback"
            )
            self.threads_badge.setToolTip(rec.fallback_reason or "Concurrency adjusted automatically")
            self.threads_badge.setStyleSheet(
                "background-color:rgba(245,158,11,38);border:1px solid rgba(251,191,36,120);border-radius:8px;padding:2px 8px;font-size:11px;font-weight:700;color:#FDE68A;"
            )
        else:
            self.threads_badge.setText(f"{rec.adjusted_threads} threads")
            self.threads_badge.setToolTip(f"Requested {rec.requested_threads} threads, active {rec.adjusted_threads}")
            self.threads_badge.setStyleSheet(
                "background-color:rgba(99,102,241,35);border:1px solid rgba(129,140,248,95);border-radius:8px;padding:2px 8px;font-size:11px;font-weight:600;color:#C7D2FE;"
            )

        # Errors counter badge
        err_word = "error" if rec.error_count == 1 else "errors"
        self.errors_badge.setText(f"{rec.error_count} {err_word}")
        if rec.error_count > 0:
            self.errors_badge.setToolTip(rec.last_error or "View details for error log")
            self.errors_badge.setStyleSheet(
                "background-color:rgba(244,63,94,35);border:1px solid rgba(251,113,133,110);border-radius:8px;padding:2px 8px;font-size:11px;font-weight:700;color:#FECDD3;"
            )
        else:
            self.errors_badge.setToolTip("No errors recorded")
            self.errors_badge.setStyleSheet(
                "background-color:rgba(30,41,59,160);border:1px solid rgba(148,163,184,55);border-radius:8px;padding:2px 8px;font-size:11px;font-weight:600;color:#94A3B8;"
            )


class SettingsDialog(GlassDialog):
    """Glass settings modal with Reduced Motion / Glass Sheen toggle and engine preferences."""

    def __init__(self, settings: AppSettings, parent: Optional[QWidget] = None) -> None:
        super().__init__("FixDL Settings & Glass Preferences", parent=parent, width=540)
        self.settings = settings

        form = QVBoxLayout()
        form.setSpacing(10)

        # Default Download Directory
        dir_lbl = QLabel("Default Download Folder")
        dir_lbl.setStyleSheet("font-weight: 600; color: #CBD5E1;")
        dir_row = QHBoxLayout()
        self.dir_edit = QLineEdit(settings.default_download_dir)
        browse_btn = QPushButton("Browse")
        browse_btn.setIcon(vector_icon("folder", 15, "#E2E8F0"))
        browse_btn.clicked.connect(self._browse_dir)
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(browse_btn)
        form.addWidget(dir_lbl)
        form.addLayout(dir_row)

        # Concurrency & Speed Limit
        row2 = QHBoxLayout()
        col_t = QVBoxLayout()
        col_t.addWidget(QLabel("Default Threads"))
        self.threads_combo = QComboBox()
        for t in (1, 2, 4, 8, 16):
            self.threads_combo.addItem(f"{t} threads", t)
        idx = self.threads_combo.findData(settings.default_threads)
        self.threads_combo.setCurrentIndex(max(0, idx))
        col_t.addWidget(self.threads_combo)

        col_s = QVBoxLayout()
        col_s.addWidget(QLabel("Global Speed Limit (KB/s, 0 = Unlimited)"))
        self.speed_spin = QSpinBox()
        self.speed_spin.setRange(0, 1_000_000)
        self.speed_spin.setValue(settings.speed_limit_kbps)
        col_s.addWidget(self.speed_spin)

        row2.addLayout(col_t, 1)
        row2.addLayout(col_s, 1)
        form.addLayout(row2)

        # Stall Timeout & Overwrite Policy
        row3 = QHBoxLayout()
        col_stall = QVBoxLayout()
        col_stall.addWidget(QLabel("0-Byte Stall Timeout (seconds)"))
        self.stall_spin = QDoubleSpinBox()
        self.stall_spin.setRange(0.5, 120.0)
        self.stall_spin.setSingleStep(0.5)
        self.stall_spin.setValue(settings.stall_timeout_sec)
        col_stall.addWidget(self.stall_spin)

        col_ow = QVBoxLayout()
        col_ow.addWidget(QLabel("Existing File Overwrite Safety"))
        self.overwrite_combo = QComboBox()
        self.overwrite_combo.addItem("Auto-Rename Safely (Recommended)", "auto_rename")
        self.overwrite_combo.addItem("Prompt Before Overwriting", "prompt")
        self.overwrite_combo.addItem("Overwrite Existing File", "overwrite")
        ow_idx = self.overwrite_combo.findData(settings.overwrite_policy)
        self.overwrite_combo.setCurrentIndex(max(0, ow_idx))
        col_ow.addWidget(self.overwrite_combo)

        row3.addLayout(col_stall, 1)
        row3.addLayout(col_ow, 1)
        form.addLayout(row3)

        # User-Agent
        form.addWidget(QLabel("HTTP User-Agent"))
        self.ua_edit = QLineEdit(settings.user_agent)
        form.addWidget(self.ua_edit)

        # Interactive Glass UI toggles
        self.reduced_motion_chk = QCheckBox("Reduced Motion / Disable Animated Glass Sheen (for lower-spec hardware)")
        self.reduced_motion_chk.setChecked(settings.reduced_motion)
        self.custom_cursor_chk = QCheckBox("Enable Custom Themed Glass Cursor inside window")
        self.custom_cursor_chk.setChecked(settings.custom_cursor)
        form.addWidget(self.reduced_motion_chk)
        form.addWidget(self.custom_cursor_chk)

        self.body_layout.addLayout(form)

        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Settings")
        save_btn.setObjectName("primaryBtn")
        save_btn.setIcon(vector_icon("check", 15, "#FFFFFF"))
        save_btn.clicked.connect(self.accept)
        actions.addWidget(cancel_btn)
        actions.addWidget(save_btn)
        self.body_layout.addLayout(actions)

    def _browse_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Choose Download Directory", self.dir_edit.text())
        if chosen:
            self.dir_edit.setText(chosen)

    def result_settings(self) -> AppSettings:
        return AppSettings(
            default_threads=int(self.threads_combo.currentData()),
            default_download_dir=self.dir_edit.text().strip() or self.settings.default_download_dir,
            speed_limit_kbps=int(self.speed_spin.value()),
            reduced_motion=self.reduced_motion_chk.isChecked(),
            custom_cursor=self.custom_cursor_chk.isChecked(),
            overwrite_policy=str(self.overwrite_combo.currentData()),
            stall_timeout_sec=float(self.stall_spin.value()),
            max_retries=self.settings.max_retries,
            user_agent=self.ua_edit.text().strip() or self.settings.user_agent,
        )


class RelinkDialog(GlassDialog):
    """Modal to replace an expired (401/403) URL while preserving downloaded offsets."""

    def __init__(self, record: DownloadRecord, parent: Optional[QWidget] = None) -> None:
        super().__init__(f"Re-link URL — {record.filename}", parent=parent, width=540)

        info = QLabel(
            f"Progress preserved: {format_bytes(record.downloaded_bytes)} / "
            f"{format_bytes(record.total_bytes)} ({record.progress_pct:.1f}%).\n"
            "Paste a refreshed download URL to resume from the exact saved byte offsets."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #CBD5E1;")
        self.body_layout.addWidget(info)

        self.body_layout.addWidget(QLabel("Previous URL"))
        old_lbl = QLineEdit(record.url)
        old_lbl.setReadOnly(True)
        self.body_layout.addWidget(old_lbl)

        self.body_layout.addWidget(QLabel("New Refreshed URL"))
        row = QHBoxLayout()
        self.new_url_edit = QLineEdit()
        self.new_url_edit.setPlaceholderText("https://example.com/fresh-signed-url...")
        paste_btn = QPushButton("Paste")
        paste_btn.setIcon(vector_icon("paste", 15, "#E2E8F0"))
        paste_btn.clicked.connect(lambda: self.new_url_edit.setText(QApplication.clipboard().text().strip()))
        row.addWidget(self.new_url_edit, 1)
        row.addWidget(paste_btn)
        self.body_layout.addLayout(row)

        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        ok_btn = QPushButton("Re-link & Resume")
        ok_btn.setObjectName("primaryBtn")
        ok_btn.setIcon(vector_icon("relink", 15, "#FFFFFF"))
        ok_btn.clicked.connect(self._validate_and_accept)
        actions.addWidget(cancel_btn)
        actions.addWidget(ok_btn)
        self.body_layout.addLayout(actions)

    def _validate_and_accept(self) -> None:
        val = self.new_url_edit.text().strip()
        if not val.startswith(("http://", "https://")):
            QMessageBox.warning(self, "Invalid URL", "Please enter a valid http:// or https:// URL.")
            return
        self.accept()

    def new_url(self) -> str:
        return self.new_url_edit.text().strip()


class DetailsDialog(GlassDialog):
    """Detailed glass inspector showing threads, fallback status, segments, and SQLite events."""

    def __init__(self, record: DownloadRecord, storage: StorageManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(f"Download Inspector — {record.filename}", parent=parent, width=620)

        lines = [
            ("Status", record.status),
            ("Original URL", record.original_url),
            ("Active URL", record.url),
            ("Final URL", record.final_url),
            ("Save Path", record.filepath),
            ("Size", f"{format_bytes(record.downloaded_bytes)} / {format_bytes(record.total_bytes)}"),
            ("Range Support", "Yes (HTTP 206)" if record.accept_ranges else ("Chunked Stream" if record.is_chunked else "No / Single Stream")),
            ("Requested Threads", str(record.requested_threads)),
            ("Active / Adjusted Threads", str(record.adjusted_threads)),
            ("Fallback Status", record.fallback_reason or "None (running at requested concurrency)"),
            ("Errors Count", str(record.error_count)),
            ("Last Error", record.last_error or "None"),
            ("ETag", record.etag or "N/A"),
            ("Segments", f"{len(record.segments)} segment(s)"),
        ]

        info_panel = GlassPanel(radius=12, parent=self, solid_fallback=IS_WINDOWS, elevation=2)
        info_layout = QVBoxLayout(info_panel)
        info_layout.setContentsMargins(14, 12, 14, 12)
        info_layout.setSpacing(6)

        for key, val in lines:
            row = QHBoxLayout()
            k_lbl = QLabel(f"{key}:")
            k_lbl.setFixedWidth(175)
            k_lbl.setStyleSheet("color: #94A3B8; font-weight: 600;")
            v_lbl = QLabel(val)
            v_lbl.setWordWrap(True)
            v_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            v_lbl.setStyleSheet("color: #F1F5F9;")
            row.addWidget(k_lbl)
            row.addWidget(v_lbl, 1)
            info_layout.addLayout(row)

        self.body_layout.addWidget(info_panel)

        events = storage.get_events(record.id, limit=15)
        ev_lbl = QLabel("Recent Activity & Fallback Log")
        ev_lbl.setStyleSheet("font-weight: 700; color: #CBD5E1;")
        self.body_layout.addWidget(ev_lbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(150)
        ev_widget = QWidget()
        ev_layout = QVBoxLayout(ev_widget)
        ev_layout.setContentsMargins(4, 4, 4, 4)
        ev_layout.setSpacing(4)
        for ev in events:
            lbl = QLabel(f"[{ev.event_type.upper()}] {ev.message}")
            lbl.setWordWrap(True)
            lbl.setStyleSheet("font-size: 12px; color: #CBD5E1; background: rgba(15,23,42,140); padding: 6px 8px; border-radius: 8px;")
            ev_layout.addWidget(lbl)
        ev_layout.addStretch(1)
        scroll.setWidget(ev_widget)
        self.body_layout.addWidget(scroll)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.setObjectName("primaryBtn")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        self.body_layout.addLayout(btn_row)


class FixDLMainWindow(QMainWindow):
    """Main glassmorphic desktop window for FixDL."""

    def __init__(
        self,
        storage: Optional[StorageManager] = None,
        engine: Optional[DownloadEngine] = None,
    ) -> None:
        super().__init__()
        self.storage = storage or StorageManager()
        self.settings = self.storage.get_settings()
        self._owns_storage = storage is None
        self._owns_engine = engine is None

        self._bridge = _EngineSignalBridge()
        self._bridge.snapshot_received.connect(self._on_snapshot)

        self.engine = engine or DownloadEngine(
            self.storage,
            on_update=self._threadsafe_snapshot,
            overwrite_prompt_callback=self._prompt_overwrite_from_worker,
        )
        if engine is not None:
            self.engine.add_listener(self._threadsafe_snapshot)

        self.setWindowTitle("FixDL — Liquid Glass Download Manager")
        self.setWindowIcon(load_app_icon())
        self.resize(1080, 720)
        self.setMinimumSize(860, 560)
        self.setStyleSheet(APP_STYLESHEET)

        self._cursors = load_custom_cursors()
        self._cursor_state = "default"
        self._cards: Dict[str, DownloadRowCard] = {}
        self._speeds: Dict[str, float] = {}
        self._etas: Dict[str, Optional[float]] = {}
        self._status_filter = "all"
        self._search_query = ""

        # Cursor-reactive lerped sheen state (~60 FPS when active, 0% CPU at rest)
        self._target_mouse = QPointF(540.0, 360.0)
        self._lerped_mouse = QPointF(540.0, 360.0)
        self._sheen_timer = QTimer(self)
        self._sheen_timer.setInterval(16)
        self._sheen_timer.timeout.connect(self._tick_glass_sheen)

        self._glass_panels: List[GlassPanel] = []
        self._build_ui()
        self._apply_cursor_mode()
        self.refresh_list()

        # Install event filter for custom cursor states & smooth mouse tracking
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _threadsafe_snapshot(self, snap: ProgressSnapshot) -> None:
        self._bridge.snapshot_received.emit(snap)

    def _prompt_overwrite_from_worker(self, filepath: str) -> str:
        # Safely fall back to auto-rename when called off the GUI thread
        return "rename"

    def _build_ui(self) -> None:
        central = QWidget()
        central.setMouseTracking(True)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        # Header Glass Bar
        self.header_panel = GlassPanel(radius=16, parent=central, elevation=2)
        self._glass_panels.append(self.header_panel)
        h_layout = QHBoxLayout(self.header_panel)
        h_layout.setContentsMargins(16, 12, 16, 12)
        h_layout.setSpacing(12)

        logo_lbl = QLabel()
        logo_lbl.setPixmap(load_app_icon().pixmap(34, 34))
        h_layout.addWidget(logo_lbl)

        brand_col = QVBoxLayout()
        brand_col.setSpacing(1)
        title_lbl = QLabel("FixDL")
        title_lbl.setStyleSheet("font-size: 19px; font-weight: 800; color: #F8FAFC; letter-spacing: 0.4px;")
        sub_lbl = QLabel("Resilient Multi-Segment HTTP Downloader")
        sub_lbl.setStyleSheet("font-size: 11px; color: #94A3B8;")
        brand_col.addWidget(title_lbl)
        brand_col.addWidget(sub_lbl)
        h_layout.addLayout(brand_col)

        h_layout.addStretch(1)

        self.summary_badge = _make_badge(
            "0 active • 0 B/s",
            "rgba(15, 23, 42, 170)",
            "rgba(56, 189, 248, 70)",
            "#BAE6FD",
        )
        h_layout.addWidget(self.summary_badge)

        self.dir_btn = QPushButton(f"Save: {Path(self.settings.default_download_dir).name or self.settings.default_download_dir}")
        self.dir_btn.setIcon(vector_icon("folder", 15, "#7DD3FC"))
        self.dir_btn.setToolTip(f"Default folder: {self.settings.default_download_dir}")
        self.dir_btn.clicked.connect(self._choose_download_dir)
        h_layout.addWidget(self.dir_btn)

        self.settings_btn = QPushButton("Settings")
        self.settings_btn.setIcon(vector_icon("settings", 15, "#E2E8F0"))
        self.settings_btn.clicked.connect(self.open_settings_dialog)
        h_layout.addWidget(self.settings_btn)

        root.addWidget(self.header_panel)

        # Add URL Glass Bar
        self.add_panel = GlassPanel(radius=16, parent=central, elevation=2)
        self._glass_panels.append(self.add_panel)
        a_layout = QHBoxLayout(self.add_panel)
        a_layout.setContentsMargins(14, 12, 14, 12)
        a_layout.setSpacing(10)

        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("Paste direct download URL (https://...) — supports HTTP Range, redirects & auto-fallback")
        self.url_input.returnPressed.connect(self.add_download_from_input)
        a_layout.addWidget(self.url_input, 1)

        self.paste_btn = QPushButton("Paste")
        self.paste_btn.setIcon(vector_icon("paste", 15, "#CBD5E1"))
        self.paste_btn.clicked.connect(self._paste_url)
        a_layout.addWidget(self.paste_btn)

        self.thread_selector = QComboBox()
        for t in (1, 2, 4, 8, 16):
            self.thread_selector.addItem(f"{t} Threads", t)
        idx = self.thread_selector.findData(self.settings.default_threads)
        self.thread_selector.setCurrentIndex(max(0, idx))
        self.thread_selector.setToolTip("Requested parallel Range threads (auto-steps down if throttled)")
        a_layout.addWidget(self.thread_selector)

        self.add_btn = QPushButton("Add Download")
        self.add_btn.setObjectName("primaryBtn")
        self.add_btn.setIcon(vector_icon("plus", 15, "#FFFFFF"))
        self.add_btn.clicked.connect(self.add_download_from_input)
        a_layout.addWidget(self.add_btn)

        root.addWidget(self.add_panel)

        # Controls & Filter Strip
        self.toolbar_panel = GlassPanel(radius=14, parent=central, elevation=1)
        self._glass_panels.append(self.toolbar_panel)
        t_layout = QHBoxLayout(self.toolbar_panel)
        t_layout.setContentsMargins(12, 9, 12, 9)
        t_layout.setSpacing(8)

        self.pause_all_btn = QPushButton("Pause All")
        self.pause_all_btn.setIcon(vector_icon("pause", 14, "#E2E8F0"))
        self.pause_all_btn.clicked.connect(self.pause_all_downloads)
        t_layout.addWidget(self.pause_all_btn)

        self.resume_all_btn = QPushButton("Resume All")
        self.resume_all_btn.setIcon(vector_icon("play", 14, "#38BDF8"))
        self.resume_all_btn.clicked.connect(self.resume_all_downloads)
        t_layout.addWidget(self.resume_all_btn)

        self.clear_finished_btn = QPushButton("Clear Finished")
        self.clear_finished_btn.setIcon(vector_icon("trash", 14, "#CBD5E1"))
        self.clear_finished_btn.clicked.connect(self.clear_finished_downloads)
        t_layout.addWidget(self.clear_finished_btn)

        t_layout.addSpacing(8)

        self._filter_buttons: Dict[str, QPushButton] = {}
        for key, label in (
            ("all", "All"),
            ("active", "Active"),
            ("paused", "Paused"),
            ("completed", "Completed"),
            ("attention", "Attention"),
        ):
            pill = QPushButton(label)
            pill.setObjectName("filterPill")
            pill.setProperty("active", "true" if key == "all" else "false")
            pill.clicked.connect(lambda _=False, k=key: self.set_filter(k))
            self._filter_buttons[key] = pill
            t_layout.addWidget(pill)

        t_layout.addStretch(1)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter by filename, URL, or fallback...")
        self.search_input.setFixedWidth(230)
        self.search_input.textChanged.connect(self.set_search_query)
        t_layout.addWidget(self.search_input)

        root.addWidget(self.toolbar_panel)

        # Download List Scroll Area
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.list_container = QWidget()
        self.list_container.setStyleSheet("background: transparent;")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 2, 4, 2)
        self.list_layout.setSpacing(10)

        self.empty_panel = GlassPanel(radius=16, parent=self.list_container, elevation=1)
        self._glass_panels.append(self.empty_panel)
        e_layout = QVBoxLayout(self.empty_panel)
        e_layout.setContentsMargins(32, 44, 32, 44)
        e_layout.setSpacing(10)
        e_icon = QLabel()
        e_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_icon.setPixmap(render_vector_pixmap("download", 42, "#38BDF8"))
        e_title = QLabel("No downloads yet")
        e_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_title.setStyleSheet("font-size: 16px; font-weight: 700; color: #E2E8F0;")
        e_sub = QLabel(
            "Paste a URL above and click Add Download. FixDL verifies Range support, persists\n"
            "byte offsets in SQLite, and automatically steps down threads on throttling or stalls."
        )
        e_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_sub.setStyleSheet("font-size: 12px; color: #94A3B8;")
        e_layout.addWidget(e_icon)
        e_layout.addWidget(e_title)
        e_layout.addWidget(e_sub)

        self.list_layout.addWidget(self.empty_panel)
        self.list_layout.addStretch(1)
        self.scroll_area.setWidget(self.list_container)
        root.addWidget(self.scroll_area, 1)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())

        # Deep Obsidian / Midnight backdrop
        bg = QLinearGradient(0, 0, w, h)
        bg.setColorAt(0.0, QColor("#070B13"))
        bg.setColorAt(0.55, QColor("#0D1526"))
        bg.setColorAt(1.0, QColor("#090E19"))
        painter.fillRect(self.rect(), bg)

        # Ambient liquid glass aurora blobs (subtle micro-parallax when motion is enabled)
        px = (self._lerped_mouse.x() - w / 2.0) / max(1.0, w) * -18.0 if not self.settings.reduced_motion else 0.0
        py = (self._lerped_mouse.y() - h / 2.0) / max(1.0, h) * -18.0 if not self.settings.reduced_motion else 0.0

        blob1 = QRadialGradient(QPointF(w * 0.18 + px, h * 0.15 + py), max(w, h) * 0.45)
        blob1.setColorAt(0.0, QColor(14, 165, 233, 38))
        blob1.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(self.rect(), blob1)

        blob2 = QRadialGradient(QPointF(w * 0.84 - px * 0.8, h * 0.78 - py * 0.8), max(w, h) * 0.48)
        blob2.setColorAt(0.0, QColor(99, 102, 241, 34))
        blob2.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.fillRect(self.rect(), blob2)

        # Interactive cursor-reactive global sheen
        if not self.settings.reduced_motion:
            cursor_glow = QRadialGradient(self._lerped_mouse, 280.0)
            cursor_glow.setColorAt(0.0, QColor(56, 189, 248, 22))
            cursor_glow.setColorAt(1.0, QColor(0, 0, 0, 0))
            painter.fillRect(self.rect(), cursor_glow)

        painter.end()

    def _tick_glass_sheen(self) -> None:
        if self.settings.reduced_motion:
            self._sheen_timer.stop()
            return
        alpha = 0.22
        nx = self._lerped_mouse.x() + (self._target_mouse.x() - self._lerped_mouse.x()) * alpha
        ny = self._lerped_mouse.y() + (self._target_mouse.y() - self._lerped_mouse.y()) * alpha
        self._lerped_mouse = QPointF(nx, ny)

        global_pos = self.mapToGlobal(self._lerped_mouse.toPoint())
        w = max(1.0, float(self.width()))
        h = max(1.0, float(self.height()))
        parallax = QPointF(
            (self._lerped_mouse.x() - w / 2.0) / (w / 2.0),
            (self._lerped_mouse.y() - h / 2.0) / (h / 2.0),
        )

        for panel in self._glass_panels:
            panel.update_sheen(QPointF(global_pos), parallax, True)
        for card in self._cards.values():
            card.update_sheen(QPointF(global_pos), parallax, True)
        self.update()

        if (
            abs(self._target_mouse.x() - self._lerped_mouse.x()) < 0.4
            and abs(self._target_mouse.y() - self._lerped_mouse.y()) < 0.4
        ):
            self._sheen_timer.stop()

    def _apply_cursor_mode(self) -> None:
        if not self.settings.custom_cursor:
            self.unsetCursor()
            return
        self.setCursor(self._cursors.get("default", QCursor(Qt.CursorShape.ArrowCursor)))

    def _set_cursor_state(self, state: str) -> None:
        if not self.settings.custom_cursor:
            return
        if state != self._cursor_state:
            self._cursor_state = state
            self.setCursor(self._cursors.get(state, self._cursors["default"]))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        etype = event.type()
        if etype in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            if self.isVisible():
                local_pos = self.mapFromGlobal(QCursor.pos())
                self._target_mouse = QPointF(local_pos)
                if not self.settings.reduced_motion and not self._sheen_timer.isActive():
                    self._sheen_timer.start()
                if self.settings.custom_cursor:
                    w = QApplication.widgetAt(QCursor.pos())
                    interactive = isinstance(
                        w,
                        (QPushButton, QComboBox, QCheckBox, QSpinBox, QDoubleSpinBox),
                    )
                    self._set_cursor_state("hover" if interactive else "default")
        elif etype == QEvent.Type.MouseButtonPress and self.settings.custom_cursor:
            self._set_cursor_state("active")
        elif etype == QEvent.Type.MouseButtonRelease and self.settings.custom_cursor:
            w = QApplication.widgetAt(QCursor.pos())
            interactive = isinstance(w, (QPushButton, QComboBox, QCheckBox))
            self._set_cursor_state("hover" if interactive else "default")
        return super().eventFilter(watched, event)

    def _paste_url(self) -> None:
        text = QApplication.clipboard().text().strip()
        if text:
            self.url_input.setText(text)
            self.url_input.setFocus()

    def _choose_download_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(
            self,
            "Select Default Download Folder",
            self.settings.default_download_dir,
        )
        if chosen:
            self.settings = self.storage.update_setting("default_download_dir", chosen)
            self.dir_btn.setText(f"Save: {Path(chosen).name or chosen}")
            self.dir_btn.setToolTip(f"Default folder: {chosen}")

    def add_download_from_input(self) -> Optional[DownloadRecord]:
        url = self.url_input.text().strip()
        if not url:
            return None
        threads = int(self.thread_selector.currentData() or self.settings.default_threads)
        try:
            rec = self.engine.add_download(
                url=url,
                dest_dir=self.settings.default_download_dir,
                requested_threads=threads,
            )
            self.url_input.clear()
            self.refresh_list()
            return rec
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid URL", str(exc))
            return None

    def set_filter(self, filter_key: str) -> None:
        self._status_filter = filter_key
        for k, btn in self._filter_buttons.items():
            btn.setProperty("active", "true" if k == filter_key else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.refresh_list()

    def set_search_query(self, query: str) -> None:
        self._search_query = query
        self.refresh_list()

    def pause_all_downloads(self) -> None:
        self.engine.pause_all()
        self.refresh_list()

    def resume_all_downloads(self) -> None:
        self.engine.resume_all()
        self.refresh_list()

    def clear_finished_downloads(self) -> None:
        self.storage.clear_finished()
        self.refresh_list()

    def open_settings_dialog(self) -> None:
        dlg = SettingsDialog(self.storage.get_settings(), parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            updated = dlg.result_settings()
            self.storage.save_settings(updated)
            self.settings = self.storage.get_settings()
            self.engine.set_global_speed_limit(self.settings.speed_limit_kbps)
            self.dir_btn.setText(f"Save: {Path(self.settings.default_download_dir).name or self.settings.default_download_dir}")
            idx = self.thread_selector.findData(self.settings.default_threads)
            if idx >= 0:
                self.thread_selector.setCurrentIndex(idx)
            self._apply_cursor_mode()
            if self.settings.reduced_motion:
                self._sheen_timer.stop()
                for p in self._glass_panels:
                    p.update_sheen(QPointF(-9999, -9999), QPointF(0, 0), False)
                for c in self._cards.values():
                    c.update_sheen(QPointF(-9999, -9999), QPointF(0, 0), False)
            self.update()

    def open_relink_dialog(self, download_id: str) -> None:
        rec = self.storage.get_download(download_id)
        if not rec:
            return
        dlg = RelinkDialog(rec, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.engine.relink_download(download_id, dlg.new_url(), auto_resume=True)
            self.refresh_list()

    def open_details_dialog(self, download_id: str) -> None:
        rec = self.storage.get_download(download_id)
        if not rec:
            return
        dlg = DetailsDialog(rec, self.storage, parent=self)
        dlg.exec()

    def delete_download_item(self, download_id: str) -> None:
        self.engine.cancel_download(download_id, delete_part=True, wait=True)
        self.storage.delete_download(download_id)
        self._speeds.pop(download_id, None)
        self._etas.pop(download_id, None)
        self.refresh_list()

    def open_download_folder(self, download_id: str) -> None:
        rec = self.storage.get_download(download_id)
        if not rec:
            return
        folder = rec.dest_dir
        if not os.path.isdir(folder):
            return
        try:
            if sys.platform == "win32":
                os.startfile(folder)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
        except Exception:
            logger.exception("Could not open folder %s", folder)

    def _show_row_context_menu(self, download_id: str, global_pos: QPoint) -> None:
        rec = self.storage.get_download(download_id)
        if not rec:
            return
        menu = GlassMenu(self)

        if rec.status in (STATUS_DOWNLOADING, STATUS_QUEUED):
            act_pause = menu.addAction(vector_icon("pause", 14, "#E2E8F0"), "Pause Download")
            act_pause.triggered.connect(lambda: self.engine.pause_download(download_id))
        elif rec.status != STATUS_COMPLETED:
            act_resume = menu.addAction(vector_icon("play", 14, "#38BDF8"), "Resume Download")
            act_resume.triggered.connect(lambda: self.engine.resume_download(download_id))

        act_relink = menu.addAction(vector_icon("relink", 14, "#FDE68A"), "Re-link / Update URL...")
        act_relink.triggered.connect(lambda: self.open_relink_dialog(download_id))

        act_details = menu.addAction(vector_icon("info", 14, "#CBD5E1"), "Inspect Details & Logs")
        act_details.triggered.connect(lambda: self.open_details_dialog(download_id))

        act_copy = menu.addAction(vector_icon("copy", 14, "#CBD5E1"), "Copy URL")
        act_copy.triggered.connect(lambda: QApplication.clipboard().setText(rec.url))

        act_folder = menu.addAction(vector_icon("folder", 14, "#CBD5E1"), "Open Save Folder")
        act_folder.triggered.connect(lambda: self.open_download_folder(download_id))

        menu.addSeparator()
        act_del = menu.addAction(vector_icon("trash", 14, "#FDA4AF"), "Remove Download")
        act_del.triggered.connect(lambda: self.delete_download_item(download_id))

        menu.exec(global_pos)

    def _on_snapshot(self, snap: ProgressSnapshot) -> None:
        self._speeds[snap.download_id] = snap.speed_bps if snap.status == STATUS_DOWNLOADING else 0.0
        self._etas[snap.download_id] = snap.eta_seconds
        card = self._cards.get(snap.download_id)
        rec = self.storage.get_download(snap.download_id)
        if card and rec:
            card.apply_record(rec, speed_bps=self._speeds.get(rec.id, 0.0), eta_seconds=self._etas.get(rec.id))
            self._update_summary_badge()
        else:
            self.refresh_list()

    def _update_summary_badge(self) -> None:
        all_recs = self.storage.list_downloads()
        active = sum(1 for r in all_recs if r.status in (STATUS_DOWNLOADING, STATUS_QUEUED))
        total_speed = sum(
            self._speeds.get(r.id, 0.0)
            for r in all_recs
            if r.status == STATUS_DOWNLOADING
        )
        self.summary_badge.setText(f"{active} active • {format_speed(total_speed)}")

    def refresh_list(self) -> None:
        records = self.storage.list_downloads(
            status_filter=self._status_filter,
            search=self._search_query,
        )
        wanted_ids = [r.id for r in records]
        wanted_set = set(wanted_ids)

        # Remove cards no longer matching filter
        for existing_id in list(self._cards.keys()):
            if existing_id not in wanted_set:
                card = self._cards.pop(existing_id)
                self.list_layout.removeWidget(card)
                card.deleteLater()

        # Re-insert / update cards in order (before trailing stretch)
        for idx, rec in enumerate(records):
            card = self._cards.get(rec.id)
            if card is None:
                card = DownloadRowCard(rec, parent=self.list_container)
                card.pause_requested.connect(self.engine.pause_download)
                card.resume_requested.connect(self.engine.resume_download)
                card.relink_requested.connect(self.open_relink_dialog)
                card.details_requested.connect(self.open_details_dialog)
                card.delete_requested.connect(self.delete_download_item)
                card.open_folder_requested.connect(self.open_download_folder)
                card.context_menu_requested.connect(self._show_row_context_menu)
                self._cards[rec.id] = card
                self.list_layout.insertWidget(idx, card)
            else:
                card.apply_record(
                    rec,
                    speed_bps=self._speeds.get(rec.id, 0.0),
                    eta_seconds=self._etas.get(rec.id),
                )

        self.empty_panel.setVisible(len(records) == 0)
        self._update_summary_badge()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._sheen_timer.stop()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if self._owns_engine:
            self.engine.shutdown(timeout=4.0)
        if self._owns_storage:
            self.storage.close()
        super().closeEvent(event)
