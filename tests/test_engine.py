"""Integration and unit tests for FixDL download engine."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

from engine import (
    DownloadEngine,
    build_segments,
    repartition_segments,
    resolve_safe_filepath,
    step_down_threads,
    verify_and_repair_segments,
)
from storage import (
    STATUS_COMPLETED,
    STATUS_ERROR,
    STATUS_NEEDS_RELINK,
    STATUS_PAUSED,
    SegmentState,
    StorageManager,
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_range_segmented_download_8_threads(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    rec = engine.add_download(
        f"{base_url}/file.bin",
        dest_dir=str(tmp_path / "dl"),
        requested_threads=8,
    )
    done = engine.wait_for_download(rec.id, timeout=15.0)
    assert done is not None
    assert done.status == STATUS_COMPLETED
    assert done.accept_ranges is True
    assert done.requested_threads == 8
    assert done.adjusted_threads == 8
    assert done.total_bytes == len(state.payload)
    assert done.downloaded_bytes == len(state.payload)

    saved = Path(done.filepath).read_bytes()
    assert _sha256(saved) == _sha256(state.payload)
    assert not Path(done.part_path).exists()

    # Verify descriptive User-Agent header was sent
    uas = {req["user_agent"] for req in state.requests}
    assert any("FixDL" in (ua or "") for ua in uas)
    # Verify Range 206 requests were actually issued
    ranges = [req["range"] for req in state.requests if req["method"] == "GET" and req["range"]]
    assert len(ranges) >= 8


def test_pause_and_resume_persistence_across_restart(mock_http_server, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    state.chunk_delay = 0.08  # Slow down chunks so pause occurs cleanly mid-transfer

    db_path = str(tmp_path / "persist.db")
    dl_dir = str(tmp_path / "dl")

    s1 = StorageManager(db_path=db_path)
    s1.update_setting("default_download_dir", dl_dir)
    e1 = DownloadEngine(s1, chunk_size=4096)

    rec = e1.add_download(f"{base_url}/slow.bin", dest_dir=dl_dir, requested_threads=2)
    # Wait until some bytes have been flushed
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        cur = s1.get_download(rec.id)
        if cur and cur.downloaded_bytes >= 8192:
            break
        time.sleep(0.03)

    e1.pause_download(rec.id, wait=True)
    paused = s1.get_download(rec.id)
    assert paused is not None
    assert paused.status == STATUS_PAUSED
    assert 0 < paused.downloaded_bytes < len(state.payload)
    assert Path(paused.part_path).exists()
    e1.shutdown()
    s1.close()

    # Simulate app restart with fresh StorageManager + DownloadEngine
    state.chunk_delay = 0.0
    s2 = StorageManager(db_path=db_path)
    s2.mark_interrupted_on_startup()
    e2 = DownloadEngine(s2, chunk_size=4096)

    reloaded = s2.get_download(rec.id)
    assert reloaded is not None
    assert reloaded.downloaded_bytes == paused.downloaded_bytes

    e2.resume_download(rec.id)
    finished = e2.wait_for_download(rec.id, timeout=15.0)
    assert finished is not None
    assert finished.status == STATUS_COMPLETED
    assert _sha256(Path(finished.filepath).read_bytes()) == _sha256(state.payload)
    e2.shutdown()
    s2.close()


def test_http_429_auto_fallback_step_down(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    state.reject_above_threads = 2
    state.chunk_delay = 0.015  # Ensure concurrent connections overlap when > 2

    rec = engine.add_download(
        f"{base_url}/throttle429",
        dest_dir=str(tmp_path / "dl"),
        requested_threads=8,
    )
    done = engine.wait_for_download(rec.id, timeout=20.0)
    assert done is not None
    assert done.status == STATUS_COMPLETED
    assert done.requested_threads == 8
    assert done.adjusted_threads <= 2
    assert "429" in done.fallback_reason
    assert _sha256(Path(done.filepath).read_bytes()) == _sha256(state.payload)


def test_http_503_auto_fallback_step_down(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    state.reject_above_threads = 1
    state.chunk_delay = 0.015

    rec = engine.add_download(
        f"{base_url}/throttle503",
        dest_dir=str(tmp_path / "dl"),
        requested_threads=4,
    )
    done = engine.wait_for_download(rec.id, timeout=20.0)
    assert done is not None
    assert done.status == STATUS_COMPLETED
    assert done.requested_threads == 4
    assert done.adjusted_threads == 1
    assert "503" in done.fallback_reason
    assert _sha256(Path(done.filepath).read_bytes()) == _sha256(state.payload)


def test_http_416_range_rejection_fallback(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    rec = engine.add_download(
        f"{base_url}/reject416",
        dest_dir=str(tmp_path / "dl"),
        requested_threads=4,
    )
    done = engine.wait_for_download(rec.id, timeout=15.0)
    assert done is not None
    assert done.status == STATUS_COMPLETED
    assert done.requested_threads == 4
    assert done.adjusted_threads == 1
    assert "416" in done.fallback_reason or "plain single-stream" in done.fallback_reason
    assert _sha256(Path(done.filepath).read_bytes()) == _sha256(state.payload)


def test_socket_abort_auto_fallback_and_recovery(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    state.abort_count_remaining = 4  # First 4 Range connections abort immediately

    rec = engine.add_download(
        f"{base_url}/abort",
        dest_dir=str(tmp_path / "dl"),
        requested_threads=8,
    )
    done = engine.wait_for_download(rec.id, timeout=15.0)
    assert done is not None
    assert done.status == STATUS_COMPLETED
    assert done.adjusted_threads < 8
    assert done.error_count >= 1
    assert _sha256(Path(done.filepath).read_bytes()) == _sha256(state.payload)


def test_zero_byte_stall_detection_and_fallback(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    # First 4 connections hang at 0 bytes; stall_timeout_sec is 0.35s in fixture
    state.stall_count_remaining = 4

    rec = engine.add_download(
        f"{base_url}/stall",
        dest_dir=str(tmp_path / "dl"),
        requested_threads=4,
    )
    done = engine.wait_for_download(rec.id, timeout=15.0)
    assert done is not None
    assert done.status == STATUS_COMPLETED
    assert done.adjusted_threads < 4
    assert "stall" in done.fallback_reason.lower()
    assert _sha256(Path(done.filepath).read_bytes()) == _sha256(state.payload)


def test_expired_403_relink_preserves_progress(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    half = len(state.payload) // 2
    state.expire_after_bytes = half

    rec = engine.add_download(
        f"{base_url}/expiring",
        dest_dir=str(tmp_path / "dl"),
        filename="signed.bin",
        requested_threads=4,
    )
    stopped = engine.wait_for_download(rec.id, timeout=15.0)
    assert stopped is not None
    assert stopped.status == STATUS_NEEDS_RELINK
    assert stopped.downloaded_bytes > 0
    assert stopped.downloaded_bytes <= half
    saved_partial = stopped.downloaded_bytes
    assert Path(stopped.part_path).exists()

    # Re-link to fresh non-expired URL
    engine.relink_download(rec.id, f"{base_url}/fresh.bin", auto_resume=True)
    completed = engine.wait_for_download(rec.id, timeout=15.0)
    assert completed is not None
    assert completed.status == STATUS_COMPLETED
    assert completed.downloaded_bytes == len(state.payload)
    assert _sha256(Path(completed.filepath).read_bytes()) == _sha256(state.payload)
    events = engine.storage.get_events(rec.id)
    assert any(e.event_type == "relink" for e in events)
    assert saved_partial > 0


def test_chunked_unknown_length_download(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    rec = engine.add_download(
        f"{base_url}/chunked",
        dest_dir=str(tmp_path / "dl"),
        filename="stream.bin",
        requested_threads=8,
    )
    done = engine.wait_for_download(rec.id, timeout=15.0)
    assert done is not None
    assert done.status == STATUS_COMPLETED
    assert done.adjusted_threads == 1
    assert done.accept_ranges is False
    assert _sha256(Path(done.filepath).read_bytes()) == _sha256(state.payload)


def test_redirect_loop_detection(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, _ = mock_http_server
    rec = engine.add_download(
        f"{base_url}/loop-a",
        dest_dir=str(tmp_path / "dl"),
        requested_threads=4,
    )
    done = engine.wait_for_download(rec.id, timeout=10.0)
    assert done is not None
    assert done.status == STATUS_ERROR
    assert done.error_count >= 1
    assert "redirect loop" in done.last_error.lower()


def test_final_size_integrity_check_rejects_corruption(engine: DownloadEngine, tmp_path: Path) -> None:
    dl_dir = tmp_path / "dl"
    dl_dir.mkdir(parents=True, exist_ok=True)
    rec = engine.storage.create_download(
        url="https://example.com/bad.bin",
        filename="bad.bin",
        dest_dir=str(dl_dir),
        requested_threads=1,
    )
    engine.storage.update_download(rec.id, total_bytes=5000)
    rec = engine.storage.get_download(rec.id)
    assert rec is not None
    Path(rec.part_path).write_bytes(b"too short")

    engine._finalize_file(rec.id, rec, "auto_rename")
    checked = engine.storage.get_download(rec.id)
    assert checked is not None
    assert checked.status == STATUS_ERROR
    assert "integrity verification failed" in checked.last_error.lower()
    assert not Path(rec.filepath).exists()


def test_overwrite_safety_auto_rename(mock_http_server, engine: DownloadEngine, tmp_path: Path) -> None:
    base_url, state = mock_http_server
    dl_dir = tmp_path / "dl"
    dl_dir.mkdir(parents=True, exist_ok=True)
    existing = dl_dir / "file.bin"
    existing.write_bytes(b"PREEXISTING_USER_DATA")

    rec = engine.add_download(
        f"{base_url}/file.bin",
        dest_dir=str(dl_dir),
        filename="file.bin",
        requested_threads=4,
    )
    done = engine.wait_for_download(rec.id, timeout=15.0)
    assert done is not None
    assert done.status == STATUS_COMPLETED
    assert existing.read_bytes() == b"PREEXISTING_USER_DATA"
    assert Path(done.filepath).name == "file (1).bin"
    assert _sha256(Path(done.filepath).read_bytes()) == _sha256(state.payload)


def test_segment_repartition_and_offset_repair(tmp_path: Path) -> None:
    assert step_down_threads(16) == 8
    assert step_down_threads(8) == 4
    assert step_down_threads(4) == 2
    assert step_down_threads(2) == 1
    assert step_down_threads(1) == 1

    segs = build_segments(10000, 8, True)
    assert len(segs) == 8
    # Simulate partial progress across segments
    segs[0].current = segs[0].end + 1  # finished
    segs[1].current = segs[1].start + 300
    repart = repartition_segments(segs, 2, 10000)
    assert sum(s.downloaded for s in repart) == segs[0].downloaded + 300
    assert sum((s.end - s.start + 1) for s in repart) == 10000

    # Offset repair clamps beyond disk file size
    part = tmp_path / "x.fixdl.part"
    part.write_bytes(b"\x00" * 500)
    broken = [SegmentState(0, 0, 999, 900)]
    repaired, dl_bytes = verify_and_repair_segments(broken, str(part), 1000, True)
    assert repaired[0].current == 500
    assert dl_bytes == 500

    # resolve_safe_filepath prompt fallback
    existing = tmp_path / "dup.zip"
    existing.write_bytes(b"1")
    assert Path(resolve_safe_filepath(str(existing), "prompt", lambda _: "rename") or "").name == "dup (1).zip"
    assert resolve_safe_filepath(str(existing), "prompt", lambda _: "cancel") is None
