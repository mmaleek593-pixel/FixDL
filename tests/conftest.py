"""Shared pytest fixtures including a configurable local HTTP server for FixDL tests."""

from __future__ import annotations

import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, Optional

import pytest

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from engine import DownloadEngine
from storage import StorageManager


class MockServerState:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.lock = threading.Lock()
        self.requests: list[dict] = []
        self.active_connections = 0
        self.max_seen_connections = 0
        self.mode = "range"
        self.reject_above_threads = 99
        self.stall_count_remaining = 0
        self.abort_count_remaining = 0
        self.expire_after_bytes: Optional[int] = None
        self.bytes_served_total = 0
        self.chunk_delay = 0.0
        self.etag = '"fixdl-test-etag-v1"'


def make_handler_class(state: MockServerState):
    class MockHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args) -> None:
            return

        def _record_request(self) -> None:
            with state.lock:
                state.requests.append(
                    {
                        "method": self.command,
                        "path": self.path,
                        "range": self.headers.get("Range"),
                        "user_agent": self.headers.get("User-Agent"),
                    }
                )

        def do_HEAD(self) -> None:
            self._record_request()
            if self.path.startswith("/loop-a"):
                self.send_response(302)
                self.send_header("Location", "/loop-b")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/loop-b"):
                self.send_response(302)
                self.send_header("Location", "/loop-a")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/expired"):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/chunked"):
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                return

            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(state.payload)))
            self.send_header("Accept-Ranges", "bytes" if state.mode != "no_range" else "none")
            self.send_header("ETag", state.etag)
            self.end_headers()

        def do_GET(self) -> None:
            self._record_request()
            if self.path.startswith("/loop-a"):
                self.send_response(302)
                self.send_header("Location", "/loop-b")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/loop-b"):
                self.send_response(302)
                self.send_header("Location", "/loop-a")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path.startswith("/expired"):
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            with state.lock:
                state.active_connections += 1
                if state.active_connections > state.max_seen_connections:
                    state.max_seen_connections = state.active_connections
                cur_active = state.active_connections

            try:
                range_hdr = self.headers.get("Range")

                # 0-byte stall simulation
                if self.path.startswith("/stall"):
                    with state.lock:
                        should_stall = state.stall_count_remaining > 0
                        if should_stall:
                            state.stall_count_remaining -= 1
                    if should_stall:
                        self.send_response(206 if range_hdr else 200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.send_header("Content-Length", str(len(state.payload)))
                        self.end_headers()
                        time.sleep(1.5)
                        return

                # 429 / 503 concurrency throttling
                if self.path.startswith("/throttle429") or self.path.startswith("/throttle503"):
                    code = 429 if self.path.startswith("/throttle429") else 503
                    if range_hdr and range_hdr != "bytes=0-0" and cur_active > state.reject_above_threads:
                        self.send_response(code)
                        self.send_header("Retry-After", "0.05")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    # Also throttle first connection wave if configured via abort_count_remaining
                    with state.lock:
                        force_code = state.abort_count_remaining > 0 and range_hdr != "bytes=0-0"
                        if force_code:
                            state.abort_count_remaining -= 1
                    if force_code:
                        self.send_response(code)
                        self.send_header("Retry-After", "0.05")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return

                # HTTP 416 Range rejection
                if self.path.startswith("/reject416") and range_hdr and range_hdr != "bytes=0-0":
                    self.send_response(416)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                # Socket abort mid-stream
                if self.path.startswith("/abort"):
                    with state.lock:
                        do_abort = state.abort_count_remaining > 0 and range_hdr != "bytes=0-0"
                        if do_abort:
                            state.abort_count_remaining -= 1
                    if do_abort:
                        self.send_response(206 if range_hdr else 200)
                        self.send_header("Content-Length", str(len(state.payload)))
                        self.end_headers()
                        # Close underlying socket abruptly without sending body
                        self.close_connection = True
                        return

                # Chunked / unknown-length transfer
                if self.path.startswith("/chunked"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    offset = 0
                    step = 4096
                    while offset < len(state.payload):
                        chunk = state.payload[offset : offset + step]
                        self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii"))
                        self.wfile.write(chunk + b"\r\n")
                        self.wfile.flush()
                        offset += len(chunk)
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                    return

                # Partial expire after N bytes served on /expiring
                if self.path.startswith("/expiring") and state.expire_after_bytes is not None:
                    if range_hdr and range_hdr != "bytes=0-0":
                        spec = range_hdr.replace("bytes=", "").strip()
                        req_start = int(spec.split("-")[0] or 0)
                        if req_start >= state.expire_after_bytes:
                            time.sleep(0.08)
                            self.send_response(403)
                            self.send_header("Content-Length", "0")
                            self.end_headers()
                            return

                # Normal Range or Full GET
                if range_hdr and state.mode != "no_range":
                    spec = range_hdr.replace("bytes=", "").strip()
                    parts = spec.split("-")
                    start = int(parts[0]) if parts[0] else 0
                    end = int(parts[1]) if len(parts) > 1 and parts[1] else len(state.payload) - 1
                    end = min(end, len(state.payload) - 1)
                    if start > end or start >= len(state.payload):
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{len(state.payload)}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    data = state.payload[start : end + 1]
                    if self.path.startswith("/expiring") and state.expire_after_bytes is not None and range_hdr != "bytes=0-0":
                        max_end = state.expire_after_bytes - 1
                        if start <= max_end:
                            data = state.payload[start : min(end, max_end) + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Range", f"bytes {start}-{start + len(data) - 1}/{len(state.payload)}")
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("ETag", state.etag)
                    self.end_headers()
                    self._write_throttled(data, state.chunk_delay)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(state.payload)))
                    self.send_header("Accept-Ranges", "bytes" if state.mode != "no_range" else "none")
                    self.send_header("ETag", state.etag)
                    self.end_headers()
                    self._write_throttled(state.payload, state.chunk_delay)
            finally:
                with state.lock:
                    state.active_connections -= 1

        def _write_throttled(self, data: bytes, delay: float) -> None:
            if delay <= 0:
                try:
                    self.wfile.write(data)
                    self.wfile.flush()
                except OSError:
                    pass
                return
            pos = 0
            step = 4096
            while pos < len(data):
                try:
                    self.wfile.write(data[pos : pos + step])
                    self.wfile.flush()
                except OSError:
                    return
                pos += step
                time.sleep(delay)

    return MockHandler


@pytest.fixture
def mock_http_server():
    """Start a threaded local HTTP server and yield (base_url, state)."""
    payload = bytes((i * 37 + 13) % 256 for i in range(64 * 1024))  # 64 KB deterministic binary
    state = MockServerState(payload)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler_class(state))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}", state
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def temp_storage(tmp_path: Path):
    db_path = str(tmp_path / "test_fixdl.db")
    storage = StorageManager(db_path=db_path)
    storage.update_setting("default_download_dir", str(tmp_path / "downloads"))
    storage.update_setting("stall_timeout_sec", 0.35)
    storage.update_setting("max_retries", 3)
    try:
        yield storage
    finally:
        storage.close()


@pytest.fixture
def engine(temp_storage: StorageManager):
    eng = DownloadEngine(temp_storage, connect_timeout=3.0, read_timeout=3.0, chunk_size=4096)
    try:
        yield eng
    finally:
        eng.shutdown(timeout=3.0)
