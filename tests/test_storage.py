"""Unit tests for FixDL SQLite storage layer."""

from __future__ import annotations

from pathlib import Path

from storage import (
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_ERROR,
    STATUS_NEEDS_RELINK,
    STATUS_PAUSED,
    STATUS_QUEUED,
    AppSettings,
    SegmentState,
    StorageManager,
)


def test_create_and_retrieve_download_with_segments(temp_storage: StorageManager, tmp_path: Path) -> None:
    rec = temp_storage.create_download(
        url="https://example.com/archive.tar.gz",
        filename="archive.tar.gz",
        dest_dir=str(tmp_path),
        requested_threads=8,
    )
    assert rec.requested_threads == 8
    assert rec.adjusted_threads == 8
    assert rec.status == STATUS_QUEUED

    segs = [
        SegmentState(0, 0, 999, 500),
        SegmentState(1, 1000, 1999, 1200),
    ]
    temp_storage.update_progress(rec.id, 700, segs, total_bytes=2000)

    loaded = temp_storage.get_download(rec.id)
    assert loaded is not None
    assert loaded.downloaded_bytes == 700
    assert loaded.total_bytes == 2000
    assert len(loaded.segments) == 2
    assert loaded.segments[0].current == 500
    assert loaded.segments[1].current == 1200


def test_fallback_and_error_persistence(temp_storage: StorageManager, tmp_path: Path) -> None:
    rec = temp_storage.create_download(
        url="https://upload.wikimedia.org/test.bin",
        filename="test.bin",
        dest_dir=str(tmp_path),
        requested_threads=8,
    )
    temp_storage.record_fallback(rec.id, 8, 2, "HTTP 429 rate limit")
    temp_storage.record_error(rec.id, "HTTP 429 Too Many Requests", status=STATUS_DOWNLOADING)
    temp_storage.record_error(rec.id, "HTTP 403 Expired", status=STATUS_NEEDS_RELINK)

    loaded = temp_storage.get_download(rec.id)
    assert loaded is not None
    assert loaded.requested_threads == 8
    assert loaded.adjusted_threads == 2
    assert loaded.fallback_reason == "HTTP 429 rate limit"
    assert loaded.has_fallback is True
    assert loaded.error_count == 2
    assert loaded.status == STATUS_NEEDS_RELINK

    events = temp_storage.get_events(rec.id)
    types = [e.event_type for e in events]
    assert "fallback" in types
    assert "error" in types


def test_relink_and_restart_recovery(tmp_path: Path) -> None:
    db_file = str(tmp_path / "restart.db")
    s1 = StorageManager(db_path=db_file)
    rec = s1.create_download(
        url="https://cdn.example.com/file.bin?token=old",
        filename="file.bin",
        dest_dir=str(tmp_path),
        requested_threads=4,
        status=STATUS_DOWNLOADING,
    )
    s1.update_progress(rec.id, 1024, [SegmentState(0, 0, 4095, 1024)], total_bytes=4096)
    s1.close()

    # Simulate fresh restart
    s2 = StorageManager(db_path=db_file)
    recovered = s2.mark_interrupted_on_startup()
    assert recovered == 1

    loaded = s2.get_download(rec.id)
    assert loaded is not None
    assert loaded.status == STATUS_PAUSED
    assert loaded.downloaded_bytes == 1024

    relinked = s2.relink_download(rec.id, "https://cdn.example.com/file.bin?token=fresh")
    assert relinked is not None
    assert relinked.url == "https://cdn.example.com/file.bin?token=fresh"
    assert relinked.downloaded_bytes == 1024
    assert relinked.segments[0].current == 1024
    s2.close()


def test_filters_search_and_clear_finished(temp_storage: StorageManager, tmp_path: Path) -> None:
    r1 = temp_storage.create_download("https://a.test/alpha.zip", "alpha.zip", str(tmp_path), status=STATUS_PAUSED)
    r2 = temp_storage.create_download("https://b.test/beta.iso", "beta.iso", str(tmp_path), status=STATUS_DOWNLOADING)
    r3 = temp_storage.create_download("https://c.test/gamma.pdf", "gamma.pdf", str(tmp_path), status=STATUS_ERROR)
    temp_storage.mark_completed(r1.id, str(tmp_path / "alpha.zip"), 100)

    assert len(temp_storage.list_downloads("all")) == 3
    assert len(temp_storage.list_downloads("completed")) == 1
    assert len(temp_storage.list_downloads("active")) == 1
    assert len(temp_storage.list_downloads("attention")) == 1
    assert len(temp_storage.list_downloads("all", search="beta")) == 1

    cleared = temp_storage.clear_finished()
    assert cleared == 1
    remaining_ids = {r.id for r in temp_storage.list_downloads()}
    assert remaining_ids == {r2.id, r3.id}


def test_settings_persistence(temp_storage: StorageManager, tmp_path: Path) -> None:
    custom = AppSettings(
        default_threads=8,
        default_download_dir=str(tmp_path / "dl"),
        speed_limit_kbps=512,
        reduced_motion=True,
        custom_cursor=False,
        overwrite_policy="prompt",
        stall_timeout_sec=12.5,
        max_retries=6,
        user_agent="FixDL-Test/2.0",
    )
    temp_storage.save_settings(custom)
    loaded = temp_storage.get_settings()
    assert loaded.default_threads == 8
    assert loaded.speed_limit_kbps == 512
    assert loaded.reduced_motion is True
    assert loaded.custom_cursor is False
    assert loaded.overwrite_policy == "prompt"
    assert loaded.stall_timeout_sec == 12.5
    assert loaded.user_agent == "FixDL-Test/2.0"
