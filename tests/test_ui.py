"""Headless PySide6 UI tests for FixDL glassmorphic widgets, settings, and download actions."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from engine import DownloadEngine
from icons import load_custom_cursors, render_vector_pixmap
from storage import (
    STATUS_COMPLETED,
    STATUS_NEEDS_RELINK,
    STATUS_PAUSED,
    StorageManager,
)
from ui import (
    DetailsDialog,
    FixDLMainWindow,
    GlassMenu,
    RelinkDialog,
    SettingsDialog,
)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_custom_cursors_and_missing_asset_fallback(qapp, tmp_path: Path) -> None:
    cursors = load_custom_cursors()
    assert set(cursors.keys()) == {"default", "hover", "active"}

    # Verify safe OS fallback if asset files do not exist
    with patch("icons.resource_path", return_value=tmp_path / "nonexistent.png"):
        fallback = load_custom_cursors()
        assert fallback["default"].shape() == Qt.CursorShape.ArrowCursor
        assert fallback["hover"].shape() == Qt.CursorShape.PointingHandCursor

    # Verify vector icons render non-null pixmaps
    pix = render_vector_pixmap("relink", size=18, color="#38BDF8")
    assert not pix.isNull()


def test_main_window_add_filter_search_and_badges(qapp, mock_http_server, temp_storage: StorageManager, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, _ = mock_http_server
    win = FixDLMainWindow(storage=temp_storage, engine=engine)
    win.show()

    # Add a download via URL input and thread selector
    win.url_input.setText(f"{base_url}/ui-test.bin")
    idx_8 = win.thread_selector.findData(8)
    win.thread_selector.setCurrentIndex(idx_8)
    rec = win.add_download_from_input()
    assert rec is not None
    assert rec.id in win._cards

    done = engine.wait_for_download(rec.id, timeout=15.0)
    qapp.processEvents()
    assert done is not None
    assert done.status == STATUS_COMPLETED

    card = win._cards[rec.id]
    card.apply_record(done)
    assert "Range: Supported" in card.range_badge.text()
    assert "8 threads" in card.threads_badge.text()
    assert "0 errors" in card.errors_badge.text()

    # Create a needs_relink record with fallback + error count to verify badges & filter
    r2 = temp_storage.create_download(
        "https://example.com/expired.zip",
        "expired.zip",
        str(tmp_path),
        requested_threads=8,
        status=STATUS_NEEDS_RELINK,
    )
    temp_storage.record_fallback(r2.id, 8, 2, "HTTP 429")
    temp_storage.record_error(r2.id, "HTTP 403", status=STATUS_NEEDS_RELINK)
    win.refresh_list()
    qapp.processEvents()

    c2 = win._cards[r2.id]
    assert "2/8T" in c2.threads_badge.text()
    assert "1 error" in c2.errors_badge.text()
    assert not c2.relink_btn.isHidden()

    # Filter & search
    win.set_filter("attention")
    assert set(win._cards.keys()) == {r2.id}

    win.set_filter("all")
    win.set_search_query("ui-test")
    assert set(win._cards.keys()) == {rec.id}

    win.set_search_query("")
    win.clear_finished_downloads()
    assert rec.id not in win._cards
    assert r2.id in win._cards
    win.close()


def test_settings_reduced_motion_and_dialogs(qapp, temp_storage: StorageManager, engine: DownloadEngine, tmp_path: Path) -> None:
    win = FixDLMainWindow(storage=temp_storage, engine=engine)

    # Reduced Motion / Glass Sheen settings round-trip
    settings_dlg = SettingsDialog(temp_storage.get_settings(), parent=win)
    settings_dlg.reduced_motion_chk.setChecked(True)
    settings_dlg.custom_cursor_chk.setChecked(False)
    settings_dlg.speed_spin.setValue(256)
    updated = settings_dlg.result_settings()
    temp_storage.save_settings(updated)

    reloaded = temp_storage.get_settings()
    assert reloaded.reduced_motion is True
    assert reloaded.custom_cursor is False
    assert reloaded.speed_limit_kbps == 256

    # GlassMenu, RelinkDialog, DetailsDialog instantiate cleanly
    menu = GlassMenu(win)
    menu.addAction("Test Action")

    rec = temp_storage.create_download(
        "https://example.com/signed.iso",
        "signed.iso",
        str(tmp_path),
        requested_threads=8,
        status=STATUS_PAUSED,
    )
    relink_dlg = RelinkDialog(rec, parent=win)
    relink_dlg.new_url_edit.setText("https://example.com/signed.iso?token=new")
    assert relink_dlg.new_url().endswith("token=new")

    details_dlg = DetailsDialog(rec, temp_storage, parent=win)
    assert "signed.iso" in details_dlg.title_lbl.text()
    win.close()
