"""Native HTTP Range segmented download engine with auto-fallback, anti-stall, and resume verification."""

from __future__ import annotations

import logging
import os
import re
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urljoin, urlparse

import urllib3
from urllib3.util import Timeout

try:
    import certifi
except ImportError:  # pragma: no cover
    certifi = None

from storage import (
    DEFAULT_USER_AGENT,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_ERROR,
    STATUS_NEEDS_RELINK,
    STATUS_PAUSED,
    STATUS_QUEUED,
    DownloadRecord,
    SegmentState,
    StorageManager,
)

logger = logging.getLogger("fixdl.engine")

REDIRECT_STATUSES = {301, 302, 303, 307, 308}
THROTTLE_STATUSES = {429, 503}
AUTH_EXPIRED_STATUSES = {401, 403}


class DownloadEngineError(Exception):
    """Base error for FixDL engine."""


class RedirectLoopError(DownloadEngineError):
    """Raised when HTTP redirects loop or exceed max hops."""


class AuthExpiredError(DownloadEngineError):
    """Raised when server returns 401 or 403 (expired or unauthorized URL)."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class ThrottledError(DownloadEngineError):
    """Raised when server throttles or rejects concurrency (429/503)."""

    def __init__(self, status_code: int, message: str, retry_after: float = 0.0) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class RangeRejectedError(DownloadEngineError):
    """Raised on HTTP 416 or unexpected 200 when Range was required."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class ProbeResult:
    final_url: str
    total_bytes: Optional[int]
    accept_ranges: bool
    is_chunked: bool
    filename: str
    etag: str
    last_modified: str
    content_type: str


@dataclass
class ProgressSnapshot:
    download_id: str
    status: str
    downloaded_bytes: int
    total_bytes: Optional[int]
    speed_bps: float
    eta_seconds: Optional[float]
    progress_pct: float
    accept_ranges: bool
    is_chunked: bool
    requested_threads: int
    adjusted_threads: int
    fallback_reason: str
    error_count: int
    last_error: str
    filename: str
    filepath: str


class TokenBucketRateLimiter:
    """Thread-safe token bucket limiter that aborts promptly on stop_event."""

    def __init__(self, kbps: int = 0) -> None:
        self._lock = threading.Lock()
        self._kbps = max(0, int(kbps))
        self._tokens = 0.0
        self._last = time.monotonic()

    def set_rate_kbps(self, kbps: int) -> None:
        with self._lock:
            self._kbps = max(0, int(kbps))
            self._tokens = 0.0
            self._last = time.monotonic()

    def acquire(self, num_bytes: int, stop_event: threading.Event) -> bool:
        with self._lock:
            kbps = self._kbps
        if kbps <= 0 or num_bytes <= 0:
            return not stop_event.is_set()

        rate_bps = kbps * 1024.0
        remaining = float(num_bytes)
        while remaining > 0 and not stop_event.is_set():
            with self._lock:
                if self._kbps <= 0:
                    return True
                rate_bps = self._kbps * 1024.0
                now = time.monotonic()
                elapsed = max(0.0, now - self._last)
                self._last = now
                max_burst = max(rate_bps, 32768.0)
                self._tokens = min(max_burst, self._tokens + elapsed * rate_bps)
                if self._tokens >= remaining:
                    self._tokens -= remaining
                    return True
                if self._tokens > 0:
                    remaining -= self._tokens
                    self._tokens = 0.0
                wait_sec = min(0.1, remaining / rate_bps)
            stop_event.wait(wait_sec)
        return not stop_event.is_set()


def step_down_threads(current_threads: int) -> int:
    """Step down concurrency conservatively: 16 -> 8 -> 4 -> 2 -> 1."""
    if current_threads > 8:
        return 8
    if current_threads > 4:
        return 4
    if current_threads > 2:
        return 2
    return 1


def sanitize_filename(name: str, fallback: str = "download.bin") -> str:
    raw = os.path.basename(unquote(name or "").strip())
    raw = raw.split("?")[0].split("#")[0].strip()
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw).strip(" .")
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:240]


def parse_content_disposition_filename(header_value: Optional[str]) -> Optional[str]:
    if not header_value:
        return None
    # RFC 5987 filename*=UTF-8''...
    m_ext = re.search(r"filename\*\s*=\s*(?:UTF-8''|utf-8'')([^;]+)", header_value)
    if m_ext:
        return sanitize_filename(unquote(m_ext.group(1).strip().strip('"')))
    m_std = re.search(r'filename\s*=\s*"([^"]+)"|filename\s*=\s*([^;\s]+)', header_value, re.IGNORECASE)
    if m_std:
        val = m_std.group(1) or m_std.group(2)
        return sanitize_filename(val)
    return None


def infer_filename_from_url(url: str) -> str:
    parsed = urlparse(url)
    path_name = os.path.basename(parsed.path.rstrip("/"))
    if path_name:
        return sanitize_filename(path_name)
    return "download.bin"


def resolve_safe_filepath(
    filepath: str,
    overwrite_policy: str = "auto_rename",
    prompt_callback: Optional[Callable[[str], str]] = None,
) -> Optional[str]:
    """Resolve destination path safely without unintended overwrites."""
    target = Path(filepath)
    if not target.exists():
        return str(target)

    policy = (overwrite_policy or "auto_rename").lower()
    if policy == "prompt" and prompt_callback is not None:
        choice = (prompt_callback(str(target)) or "rename").lower()
        if choice == "cancel":
            return None
        if choice == "overwrite":
            return str(target)
        policy = "auto_rename"

    if policy == "overwrite":
        return str(target)

    # Default / auto_rename: name (1).ext, name (2).ext, ...
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return str(candidate)
        counter += 1


def build_segments(
    total_bytes: Optional[int],
    num_threads: int,
    accept_ranges: bool,
) -> List[SegmentState]:
    """Partition file byte range into segments."""
    if total_bytes is None or total_bytes < 0:
        return [SegmentState(index=0, start=0, end=-1, current=0)]
    if total_bytes == 0:
        return []

    threads = max(1, int(num_threads))
    if not accept_ranges or threads <= 1 or total_bytes < threads * 512:
        return [SegmentState(index=0, start=0, end=total_bytes - 1, current=0)]

    base_size = total_bytes // threads
    remainder = total_bytes % threads
    segments: List[SegmentState] = []
    cursor = 0
    for idx in range(threads):
        seg_len = base_size + (1 if idx < remainder else 0)
        start = cursor
        end = cursor + seg_len - 1
        segments.append(SegmentState(index=idx, start=start, end=end, current=start))
        cursor = end + 1
    return segments


def repartition_segments(
    segments: List[SegmentState],
    new_threads: int,
    total_bytes: Optional[int],
) -> List[SegmentState]:
    """Preserve completed byte ranges and re-split unfinished ranges across new_threads."""
    if total_bytes is None or total_bytes < 0:
        if not segments:
            return [SegmentState(index=0, start=0, end=-1, current=0)]
        return [SegmentState(index=0, start=0, end=-1, current=segments[0].current)]

    if total_bytes == 0:
        return []

    # Collect completed intervals [start, current - 1] and unfinished intervals [current, end]
    completed_intervals: List[Tuple[int, int]] = []
    unfinished_intervals: List[Tuple[int, int]] = []

    for seg in sorted(segments, key=lambda s: s.start):
        if seg.end < 0:
            continue
        clamped_cur = max(seg.start, min(seg.end + 1, seg.current))
        if clamped_cur > seg.start:
            completed_intervals.append((seg.start, clamped_cur - 1))
        if clamped_cur <= seg.end:
            unfinished_intervals.append((clamped_cur, seg.end))

    def _merge(intervals: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
        if not intervals:
            return []
        intervals.sort()
        merged: List[Tuple[int, int]] = [intervals[0]]
        for s, e in intervals[1:]:
            ps, pe = merged[-1]
            if s <= pe + 1:
                merged[-1] = (ps, max(pe, e))
            else:
                merged.append((s, e))
        return merged

    merged_done = _merge(completed_intervals)
    merged_todo = _merge(unfinished_intervals)

    new_segments: List[SegmentState] = []
    idx = 0
    for s, e in merged_done:
        new_segments.append(SegmentState(index=idx, start=s, end=e, current=e + 1))
        idx += 1

    target_threads = max(1, int(new_threads))
    if target_threads == 1 or not merged_todo:
        for s, e in merged_todo:
            new_segments.append(SegmentState(index=idx, start=s, end=e, current=s))
            idx += 1
    else:
        total_todo = sum(e - s + 1 for s, e in merged_todo)
        for s, e in merged_todo:
            span = e - s + 1
            share = max(1, round((span / max(1, total_todo)) * target_threads))
            if span < share * 512:
                share = 1
            chunk = span // share
            rem = span % share
            cur = s
            for j in range(share):
                seg_len = chunk + (1 if j < rem else 0)
                seg_end = cur + seg_len - 1
                new_segments.append(SegmentState(index=idx, start=cur, end=seg_end, current=cur))
                idx += 1
                cur = seg_end + 1

    new_segments.sort(key=lambda s: s.start)
    for i, seg in enumerate(new_segments):
        seg.index = i
    return new_segments


def verify_and_repair_segments(
    segments: List[SegmentState],
    part_path: str,
    total_bytes: Optional[int],
    accept_ranges: bool,
) -> Tuple[List[SegmentState], int]:
    """Validate saved segment offsets against the actual .part file on disk."""
    p = Path(part_path)
    if not p.exists():
        if total_bytes is not None and total_bytes >= 0:
            repaired = build_segments(total_bytes, max(1, len(segments)), accept_ranges)
            return repaired, 0
        return [SegmentState(index=0, start=0, end=-1, current=0)], 0

    disk_size = p.stat().st_size

    if total_bytes is None or total_bytes < 0:
        if not accept_ranges:
            # Non-resumable unknown-length stream must restart from 0
            try:
                with open(p, "wb"):
                    pass
            except OSError:
                pass
            return [SegmentState(index=0, start=0, end=-1, current=0)], 0
        return [SegmentState(index=0, start=0, end=-1, current=disk_size)], disk_size

    if not accept_ranges:
        # Server does not support Range; cannot safely resume mid-file
        try:
            with open(p, "wb"):
                pass
        except OSError:
            pass
        return [SegmentState(index=0, start=0, end=total_bytes - 1, current=0)], 0

    if not segments:
        return build_segments(total_bytes, 1, accept_ranges), 0

    repaired: List[SegmentState] = []
    for seg in sorted(segments, key=lambda s: s.start):
        if seg.end < 0:
            continue
        valid_max = min(seg.end + 1, disk_size)
        cur = max(seg.start, min(valid_max, seg.current))
        repaired.append(SegmentState(index=seg.index, start=seg.start, end=seg.end, current=cur))

    downloaded = sum(s.downloaded for s in repaired)
    return repaired, downloaded


class _TaskRuntime:
    def __init__(self, download_id: str) -> None:
        self.download_id = download_id
        self.pause_event = threading.Event()
        self.cancel_event = threading.Event()
        self.delete_part_on_cancel = True
        self.thread: Optional[threading.Thread] = None
        self.speed_bps: float = 0.0
        self.active_responses_lock = threading.Lock()
        self.active_responses: List[urllib3.BaseHTTPResponse] = []

    def register_response(self, resp: urllib3.BaseHTTPResponse) -> None:
        with self.active_responses_lock:
            self.active_responses.append(resp)

    def unregister_response(self, resp: urllib3.BaseHTTPResponse) -> None:
        with self.active_responses_lock:
            try:
                self.active_responses.remove(resp)
            except ValueError:
                pass

    def abort_all_responses(self) -> None:
        with self.active_responses_lock:
            resps = list(self.active_responses)
        for resp in resps:
            try:
                resp.close()
            except Exception:
                pass


class DownloadEngine:
    """Segmented HTTP download engine with SQLite persistence and auto-fallback."""

    def __init__(
        self,
        storage: StorageManager,
        max_redirects: int = 10,
        connect_timeout: float = 10.0,
        read_timeout: float = 15.0,
        chunk_size: int = 32768,
        on_update: Optional[Callable[[ProgressSnapshot], None]] = None,
        overwrite_prompt_callback: Optional[Callable[[str], str]] = None,
    ) -> None:
        self.storage = storage
        self.max_redirects = max_redirects
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.chunk_size = chunk_size
        self._listeners_lock = threading.RLock()
        self._listeners: List[Callable[[ProgressSnapshot], None]] = []
        if on_update is not None:
            self._listeners.append(on_update)
        self.overwrite_prompt_callback = overwrite_prompt_callback

        ssl_kwargs: Dict[str, object] = {}
        if certifi is not None:
            ssl_kwargs["cert_reqs"] = "CERT_REQUIRED"
            ssl_kwargs["ca_certs"] = certifi.where()
        else:
            ctx = ssl.create_default_context()
            ssl_kwargs["ssl_context"] = ctx

        self._http = urllib3.PoolManager(
            num_pools=32,
            maxsize=32,
            retries=False,
            **ssl_kwargs,
        )

        self._tasks_lock = threading.RLock()
        self._tasks: Dict[str, _TaskRuntime] = {}
        self._shutdown_event = threading.Event()
        settings = self.storage.get_settings()
        self._global_limiter = TokenBucketRateLimiter(settings.speed_limit_kbps)

    def add_listener(self, callback: Callable[[ProgressSnapshot], None]) -> None:
        with self._listeners_lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def remove_listener(self, callback: Callable[[ProgressSnapshot], None]) -> None:
        with self._listeners_lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def set_global_speed_limit(self, kbps: int) -> None:
        self._global_limiter.set_rate_kbps(kbps)
        self.storage.update_setting("speed_limit_kbps", max(0, int(kbps)))

    def _emit_snapshot(
        self,
        rec: DownloadRecord,
        speed_bps: float = 0.0,
    ) -> None:
        eta: Optional[float] = None
        if (
            rec.status == STATUS_DOWNLOADING
            and speed_bps > 1.0
            and rec.total_bytes is not None
            and rec.total_bytes > rec.downloaded_bytes
        ):
            eta = (rec.total_bytes - rec.downloaded_bytes) / speed_bps

        snap = ProgressSnapshot(
            download_id=rec.id,
            status=rec.status,
            downloaded_bytes=rec.downloaded_bytes,
            total_bytes=rec.total_bytes,
            speed_bps=speed_bps,
            eta_seconds=eta,
            progress_pct=rec.progress_pct,
            accept_ranges=rec.accept_ranges,
            is_chunked=rec.is_chunked,
            requested_threads=rec.requested_threads,
            adjusted_threads=rec.adjusted_threads,
            fallback_reason=rec.fallback_reason,
            error_count=rec.error_count,
            last_error=rec.last_error,
            filename=rec.filename,
            filepath=rec.filepath,
        )
        with self._listeners_lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(snap)
            except Exception:
                logger.exception("Error in download progress listener")

    def _request_with_redirects(
        self,
        method: str,
        url: str,
        headers: Dict[str, str],
        preload_content: bool = False,
        read_timeout: Optional[float] = None,
    ) -> Tuple[urllib3.BaseHTTPResponse, str]:
        current_url = url
        current_method = method
        visited = {current_url}
        timeout = Timeout(
            connect=self.connect_timeout,
            read=read_timeout if read_timeout is not None else self.read_timeout,
        )

        for hop in range(self.max_redirects + 1):
            resp = self._http.request(
                current_method,
                current_url,
                headers=headers,
                redirect=False,
                preload_content=preload_content,
                decode_content=False,
                timeout=timeout,
            )
            if resp.status in REDIRECT_STATUSES:
                location = resp.headers.get("Location")
                try:
                    resp.close()
                except Exception:
                    pass
                if not location:
                    raise DownloadEngineError(
                        f"Redirect HTTP {resp.status} without Location header"
                    )
                next_url = urljoin(current_url, location)
                if next_url in visited:
                    raise RedirectLoopError(
                        f"Redirect loop detected at {next_url} after {hop + 1} hop(s)"
                    )
                visited.add(next_url)
                current_url = next_url
                if resp.status == 303:
                    current_method = "GET"
                continue
            return resp, current_url

        raise RedirectLoopError(
            f"Exceeded maximum redirects ({self.max_redirects})"
        )

    @staticmethod
    def _parse_retry_after(header_val: Optional[str]) -> float:
        if not header_val:
            return 0.0
        try:
            return min(5.0, max(0.0, float(header_val.strip())))
        except ValueError:
            return 0.0

    def probe_url(
        self,
        url: str,
        user_agent: str,
        read_timeout: Optional[float] = None,
    ) -> ProbeResult:
        headers = {
            "User-Agent": user_agent,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "Connection": "keep-alive",
        }

        final_url = url
        total_bytes: Optional[int] = None
        accept_ranges = False
        is_chunked = False
        filename = infer_filename_from_url(url)
        etag = ""
        last_modified = ""
        content_type = ""

        # Step 1: Try HEAD
        head_ok = False
        resp, final_url = self._request_with_redirects(
            "HEAD",
            url,
            headers=headers,
            preload_content=False,
            read_timeout=read_timeout,
        )
        try:
            if resp.status in AUTH_EXPIRED_STATUSES:
                raise AuthExpiredError(
                    resp.status,
                    f"HTTP {resp.status}: URL expired or authorization denied",
                )
            if resp.status in THROTTLE_STATUSES:
                ra = self._parse_retry_after(resp.headers.get("Retry-After"))
                raise ThrottledError(
                    resp.status,
                    f"HTTP {resp.status}: Server throttled probe request",
                    retry_after=ra,
                )
            if 200 <= resp.status < 300:
                head_ok = True
                cd_name = parse_content_disposition_filename(resp.headers.get("Content-Disposition"))
                filename = cd_name or infer_filename_from_url(final_url)
                etag = (resp.headers.get("ETag") or "").strip()
                last_modified = (resp.headers.get("Last-Modified") or "").strip()
                content_type = (resp.headers.get("Content-Type") or "").strip()
                te = (resp.headers.get("Transfer-Encoding") or "").lower()
                is_chunked = "chunked" in te
                cl = resp.headers.get("Content-Length")
                if cl is not None and cl.isdigit():
                    total_bytes = int(cl)
                ar = (resp.headers.get("Accept-Ranges") or "").lower()
                accept_ranges = "bytes" in ar
            elif resp.status not in (405, 501, 400):
                raise DownloadEngineError(f"HTTP {resp.status} during HEAD probe")
        finally:
            try:
                resp.close()
            except Exception:
                pass

        # Step 2: Confirm Range capability with lightweight Range GET 0-0 if needed
        if not head_ok or (not accept_ranges and total_bytes is None and not is_chunked):
            range_headers = dict(headers)
            range_headers["Range"] = "bytes=0-0"
            r_resp, final_url = self._request_with_redirects(
                "GET",
                final_url,
                headers=range_headers,
                preload_content=False,
                read_timeout=read_timeout,
            )
            try:
                if r_resp.status in AUTH_EXPIRED_STATUSES:
                    raise AuthExpiredError(
                        r_resp.status,
                        f"HTTP {r_resp.status}: URL expired or authorization denied",
                    )
                if r_resp.status in THROTTLE_STATUSES:
                    ra = self._parse_retry_after(r_resp.headers.get("Retry-After"))
                    raise ThrottledError(
                        r_resp.status,
                        f"HTTP {r_resp.status}: Server throttled Range probe",
                        retry_after=ra,
                    )
                cd_name = parse_content_disposition_filename(r_resp.headers.get("Content-Disposition"))
                if cd_name:
                    filename = cd_name
                else:
                    filename = infer_filename_from_url(final_url)
                etag = (r_resp.headers.get("ETag") or etag).strip()
                last_modified = (r_resp.headers.get("Last-Modified") or last_modified).strip()
                content_type = (r_resp.headers.get("Content-Type") or content_type).strip()

                if r_resp.status == 206:
                    accept_ranges = True
                    cr = r_resp.headers.get("Content-Range") or ""
                    m_cr = re.search(r"bytes\s+\d+-\d+/(\d+|\*)", cr, re.IGNORECASE)
                    if m_cr and m_cr.group(1).isdigit():
                        total_bytes = int(m_cr.group(1))
                elif r_resp.status == 200:
                    ar = (r_resp.headers.get("Accept-Ranges") or "").lower()
                    accept_ranges = "bytes" in ar
                    te = (r_resp.headers.get("Transfer-Encoding") or "").lower()
                    is_chunked = "chunked" in te
                    cl = r_resp.headers.get("Content-Length")
                    if cl is not None and cl.isdigit() and not is_chunked:
                        total_bytes = int(cl)
                elif r_resp.status == 416:
                    cr = r_resp.headers.get("Content-Range") or ""
                    if "*/0" in cr:
                        total_bytes = 0
                        accept_ranges = True
                    else:
                        accept_ranges = False
                else:
                    raise DownloadEngineError(f"HTTP {r_resp.status} during GET probe")
            finally:
                try:
                    r_resp.close()
                except Exception:
                    pass

        return ProbeResult(
            final_url=final_url,
            total_bytes=total_bytes,
            accept_ranges=accept_ranges,
            is_chunked=is_chunked,
            filename=filename,
            etag=etag,
            last_modified=last_modified,
            content_type=content_type,
        )

    def add_download(
        self,
        url: str,
        dest_dir: Optional[str] = None,
        filename: Optional[str] = None,
        requested_threads: Optional[int] = None,
        speed_limit_kbps: Optional[int] = None,
        start_immediately: bool = True,
    ) -> DownloadRecord:
        clean_url = url.strip()
        if not clean_url or not re.match(r"^https?://", clean_url, re.IGNORECASE):
            raise ValueError("URL must start with http:// or https://")

        settings = self.storage.get_settings()
        target_dir = dest_dir or settings.default_download_dir
        Path(target_dir).mkdir(parents=True, exist_ok=True)
        fname = sanitize_filename(filename or infer_filename_from_url(clean_url))
        threads = requested_threads if requested_threads is not None else settings.default_threads
        limit = speed_limit_kbps if speed_limit_kbps is not None else settings.speed_limit_kbps

        rec = self.storage.create_download(
            url=clean_url,
            filename=fname,
            dest_dir=target_dir,
            requested_threads=threads,
            speed_limit_kbps=limit,
            status=STATUS_QUEUED,
        )
        self._emit_snapshot(rec)
        if start_immediately:
            self.start_download(rec.id)
        return self.storage.get_download(rec.id) or rec

    def start_download(self, download_id: str) -> None:
        with self._tasks_lock:
            existing = self._tasks.get(download_id)
            if existing and existing.thread and existing.thread.is_alive():
                return
            rec = self.storage.get_download(download_id)
            if not rec or rec.status == STATUS_COMPLETED:
                return
            runtime = _TaskRuntime(download_id)
            self._tasks[download_id] = runtime
            t = threading.Thread(
                target=self._run_download_task,
                args=(download_id, runtime),
                name=f"FixDL-Task-{download_id}",
                daemon=True,
            )
            runtime.thread = t
            t.start()

    def pause_download(self, download_id: str, wait: bool = False, timeout: float = 5.0) -> None:
        with self._tasks_lock:
            runtime = self._tasks.get(download_id)
        if runtime:
            runtime.pause_event.set()
            runtime.abort_all_responses()
            if wait and runtime.thread and runtime.thread.is_alive():
                runtime.thread.join(timeout=timeout)
        else:
            rec = self.storage.get_download(download_id)
            if rec and rec.status in {STATUS_QUEUED, STATUS_DOWNLOADING}:
                updated = self.storage.update_download(download_id, status=STATUS_PAUSED)
                if updated:
                    self._emit_snapshot(updated)

    def resume_download(self, download_id: str) -> None:
        rec = self.storage.get_download(download_id)
        if not rec:
            return
        if rec.status in {STATUS_PAUSED, STATUS_ERROR, STATUS_QUEUED, STATUS_NEEDS_RELINK}:
            self.start_download(download_id)

    def cancel_download(self, download_id: str, delete_part: bool = True, wait: bool = False) -> None:
        with self._tasks_lock:
            runtime = self._tasks.get(download_id)
        if runtime:
            runtime.delete_part_on_cancel = delete_part
            runtime.cancel_event.set()
            runtime.abort_all_responses()
            if wait and runtime.thread and runtime.thread.is_alive():
                runtime.thread.join(timeout=5.0)
        else:
            rec = self.storage.get_download(download_id)
            if rec:
                if delete_part:
                    try:
                        Path(rec.part_path).unlink(missing_ok=True)
                    except OSError:
                        pass
                updated = self.storage.update_download(download_id, status=STATUS_CANCELLED)
                if updated:
                    self._emit_snapshot(updated)

    def relink_download(self, download_id: str, new_url: str, auto_resume: bool = True) -> Optional[DownloadRecord]:
        clean = new_url.strip()
        if not clean or not re.match(r"^https?://", clean, re.IGNORECASE):
            raise ValueError("New URL must start with http:// or https://")
        self.pause_download(download_id, wait=True)
        rec = self.storage.relink_download(download_id, clean)
        if rec:
            self._emit_snapshot(rec)
            if auto_resume:
                self.start_download(download_id)
        return rec

    def pause_all(self, wait: bool = False) -> None:
        for rec in self.storage.list_downloads():
            if rec.status in {STATUS_DOWNLOADING, STATUS_QUEUED}:
                self.pause_download(rec.id, wait=wait)

    def resume_all(self) -> None:
        for rec in self.storage.list_downloads():
            if rec.status in {STATUS_PAUSED, STATUS_ERROR, STATUS_QUEUED}:
                self.start_download(rec.id)

    def wait_for_download(self, download_id: str, timeout: float = 30.0) -> Optional[DownloadRecord]:
        with self._tasks_lock:
            runtime = self._tasks.get(download_id)
        if runtime and runtime.thread:
            runtime.thread.join(timeout=timeout)
        return self.storage.get_download(download_id)

    def shutdown(self, timeout: float = 5.0) -> None:
        self._shutdown_event.set()
        with self._tasks_lock:
            runtimes = list(self._tasks.values())
        for rt in runtimes:
            rt.pause_event.set()
            rt.abort_all_responses()
        deadline = time.monotonic() + timeout
        for rt in runtimes:
            if rt.thread and rt.thread.is_alive():
                rem = max(0.05, deadline - time.monotonic())
                rt.thread.join(timeout=rem)
        try:
            self._http.clear()
        except Exception:
            pass

    def _run_download_task(self, download_id: str, runtime: _TaskRuntime) -> None:
        try:
            self._execute_download(download_id, runtime)
        except Exception as exc:  # pragma: no cover - safety net
            logger.exception("Unhandled engine error for %s", download_id)
            rec = self.storage.record_error(download_id, f"Internal engine error: {exc}", STATUS_ERROR)
            if rec:
                self._emit_snapshot(rec)
        finally:
            with self._tasks_lock:
                if self._tasks.get(download_id) is runtime:
                    self._tasks.pop(download_id, None)

    def _execute_download(self, download_id: str, runtime: _TaskRuntime) -> None:
        rec = self.storage.get_download(download_id)
        if not rec:
            return

        settings = self.storage.get_settings()
        user_agent = settings.user_agent or DEFAULT_USER_AGENT
        stall_timeout = max(0.2, float(settings.stall_timeout_sec))
        max_retries = max(1, int(settings.max_retries))
        per_dl_limiter = TokenBucketRateLimiter(rec.speed_limit_kbps)

        rec = self.storage.update_download(download_id, status=STATUS_DOWNLOADING, last_error="") or rec
        self._emit_snapshot(rec)

        active_threads = max(1, rec.adjusted_threads or rec.requested_threads)
        probe_read_timeout = min(self.read_timeout, max(stall_timeout, 1.0))

        # Phase 1: Probe URL with redirect loop / auth / throttle handling
        probe: Optional[ProbeResult] = None
        probe_attempt = 0
        while not runtime.pause_event.is_set() and not runtime.cancel_event.is_set() and not self._shutdown_event.is_set():
            try:
                probe = self.probe_url(rec.url, user_agent=user_agent, read_timeout=probe_read_timeout)
                break
            except RedirectLoopError as exc:
                rec = self.storage.record_error(download_id, str(exc), STATUS_ERROR) or rec
                self._emit_snapshot(rec)
                return
            except AuthExpiredError as exc:
                rec = self.storage.record_error(download_id, str(exc), STATUS_NEEDS_RELINK) or rec
                self._emit_snapshot(rec)
                return
            except ThrottledError as exc:
                probe_attempt += 1
                if active_threads > 1:
                    old = active_threads
                    active_threads = step_down_threads(active_threads)
                    reason = f"HTTP {exc.status_code} during probe (stepped down {old} -> {active_threads})"
                    rec = self.storage.record_fallback(download_id, rec.requested_threads, active_threads, reason) or rec
                    self._emit_snapshot(rec)
                else:
                    rec = self.storage.record_error(download_id, str(exc), status=None) or rec
                    self._emit_snapshot(rec)
                if probe_attempt > max_retries:
                    rec = self.storage.record_error(download_id, str(exc), STATUS_ERROR, increment_errors=False) or rec
                    self._emit_snapshot(rec)
                    return
                wait_s = exc.retry_after if exc.retry_after > 0 else min(1.5, 0.25 * probe_attempt)
                if self._interruptible_sleep(wait_s, runtime):
                    break
            except (urllib3.exceptions.HTTPError, OSError, DownloadEngineError) as exc:
                probe_attempt += 1
                if active_threads > 1:
                    old = active_threads
                    active_threads = step_down_threads(active_threads)
                    reason = f"Probe connection issue ({exc}) (stepped down {old} -> {active_threads})"
                    rec = self.storage.record_fallback(download_id, rec.requested_threads, active_threads, reason) or rec
                else:
                    rec = self.storage.record_error(download_id, f"Probe failed: {exc}", status=None) or rec
                self._emit_snapshot(rec)
                if probe_attempt > max_retries:
                    rec = self.storage.record_error(download_id, f"Probe failed after retries: {exc}", STATUS_ERROR, increment_errors=False) or rec
                    self._emit_snapshot(rec)
                    return
                if self._interruptible_sleep(min(1.5, 0.2 * probe_attempt), runtime):
                    break

        if runtime.cancel_event.is_set():
            self._handle_cancel(download_id, rec, runtime)
            return
        if runtime.pause_event.is_set() or self._shutdown_event.is_set() or probe is None:
            rec = self.storage.update_download(download_id, status=STATUS_PAUSED) or rec
            self._emit_snapshot(rec)
            return

        # Reconcile filename & filepath if we haven't downloaded anything yet
        updated_fields: Dict[str, object] = {
            "final_url": probe.final_url,
            "accept_ranges": probe.accept_ranges,
            "is_chunked": probe.is_chunked,
            "etag": probe.etag,
            "last_modified": probe.last_modified,
            "content_type": probe.content_type,
        }
        if rec.downloaded_bytes == 0 and probe.filename and rec.filename == infer_filename_from_url(rec.url):
            updated_fields["filename"] = probe.filename
            updated_fields["filepath"] = str(Path(rec.dest_dir) / probe.filename)

        # Check compatibility when resuming existing partial download (including after Re-link)
        incompatible = False
        if rec.downloaded_bytes > 0:
            if rec.total_bytes is not None and probe.total_bytes is not None and rec.total_bytes != probe.total_bytes:
                incompatible = True
            elif rec.etag and probe.etag and rec.etag != probe.etag:
                incompatible = True

        if incompatible:
            try:
                Path(rec.part_path).unlink(missing_ok=True)
            except OSError:
                pass
            updated_fields["downloaded_bytes"] = 0
            updated_fields["segments"] = []
            self.storage.add_event(
                download_id,
                "reset",
                "Remote resource changed (size/ETag mismatch); restarting download from byte 0",
            )

        updated_fields["total_bytes"] = probe.total_bytes
        if not probe.accept_ranges or probe.total_bytes is None:
            if active_threads > 1:
                old = active_threads
                active_threads = 1
                reason = (
                    "Unknown content length / chunked stream (stepped down to 1 thread)"
                    if probe.total_bytes is None
                    else f"Server does not advertise Range support (stepped down {old} -> 1)"
                )
                updated_fields["adjusted_threads"] = 1
                updated_fields["fallback_reason"] = reason
                self.storage.add_event(download_id, "fallback", reason)

        rec = self.storage.update_download(download_id, **updated_fields) or rec
        Path(rec.dest_dir).mkdir(parents=True, exist_ok=True)

        # Verify & build/repair segments
        if rec.segments and not incompatible:
            segments, verified_bytes = verify_and_repair_segments(
                rec.segments,
                rec.part_path,
                rec.total_bytes,
                rec.accept_ranges,
            )
            if len(segments) > active_threads and rec.total_bytes and rec.accept_ranges:
                segments = repartition_segments(segments, active_threads, rec.total_bytes)
                verified_bytes = sum(s.downloaded for s in segments)
        else:
            segments = build_segments(rec.total_bytes, active_threads, rec.accept_ranges)
            verified_bytes = 0

        rec = self.storage.update_download(
            download_id,
            segments=segments,
            downloaded_bytes=verified_bytes,
            adjusted_threads=active_threads,
        ) or rec

        # Zero-byte file special case
        if rec.total_bytes == 0:
            with open(rec.part_path, "wb"):
                pass
            self._finalize_file(download_id, rec, settings.overwrite_policy)
            return

        # Phase 2: Segmented / Stream download loop with auto-fallback & stall monitor
        force_no_range = not rec.accept_ranges or rec.total_bytes is None
        retries_at_single = 0
        eof_clean = False

        while not runtime.pause_event.is_set() and not runtime.cancel_event.is_set() and not self._shutdown_event.is_set():
            # Check if already completed
            if rec.total_bytes is not None and segments and all(s.completed for s in segments):
                eof_clean = True
                break

            part_file = Path(rec.part_path)
            mode = "r+b" if part_file.exists() else "w+b"
            file_handle = open(part_file, mode)
            file_lock = threading.Lock()
            seg_lock = threading.Lock()
            wave_abort = threading.Event()
            wave_errors: List[Tuple[str, object]] = []

            # Pre-size only if empty? No, seek+write avoids slow pre-allocation of GB files,
            # while verifying final byte count at completion.
            unfinished = [s for s in segments if (s.end < 0 or not s.completed)]
            if not unfinished:
                file_handle.close()
                eof_clean = True
                break

            # Prepare queue of unfinished segments
            seg_queue: List[SegmentState] = list(unfinished)
            last_progress_time = time.monotonic()
            last_db_flush = time.monotonic()
            speed_window_start = time.monotonic()
            speed_window_bytes = 0
            wave_bytes_received = 0
            progress_lock = threading.Lock()

            def _record_bytes(n: int) -> None:
                nonlocal last_progress_time, speed_window_bytes, wave_bytes_received
                with progress_lock:
                    last_progress_time = time.monotonic()
                    speed_window_bytes += n
                    wave_bytes_received += n

            def _worker(worker_idx: int) -> None:
                nonlocal eof_clean
                while not wave_abort.is_set() and not runtime.pause_event.is_set() and not runtime.cancel_event.is_set() and not self._shutdown_event.is_set():
                    with seg_lock:
                        if not seg_queue:
                            return
                        seg = seg_queue.pop(0)

                    use_range = (not force_no_range) and rec.accept_ranges and (seg.end >= 0)
                    req_headers = {
                        "User-Agent": user_agent,
                        "Accept": "*/*",
                        "Accept-Encoding": "identity",
                        "Connection": "keep-alive",
                    }
                    if use_range:
                        req_headers["Range"] = f"bytes={seg.current}-{seg.end}"

                    resp = None
                    try:
                        resp, _ = self._request_with_redirects(
                            "GET",
                            rec.final_url or rec.url,
                            headers=req_headers,
                            preload_content=False,
                            read_timeout=min(self.read_timeout, max(stall_timeout * 1.25, 1.0)),
                        )
                        runtime.register_response(resp)

                        if resp.status in AUTH_EXPIRED_STATUSES:
                            wave_errors.append(("auth", (resp.status, f"HTTP {resp.status}: URL expired or unauthorized")))
                            wave_abort.set()
                            return
                        if resp.status in THROTTLE_STATUSES:
                            ra = self._parse_retry_after(resp.headers.get("Retry-After"))
                            wave_errors.append(("throttle", (resp.status, ra, f"HTTP {resp.status} received on segment {seg.index}")))
                            wave_abort.set()
                            return
                        if resp.status == 416:
                            wave_errors.append(("416", (resp.status, f"HTTP 416 Range Not Satisfiable on segment {seg.index}")))
                            wave_abort.set()
                            return
                        if use_range and resp.status == 200:
                            # Server ignored Range header and sent full entity
                            if active_threads > 1 or seg.current > 0:
                                wave_errors.append(("range_ignored", (200, "Server returned HTTP 200 instead of 206 Partial Content")))
                                wave_abort.set()
                                return
                        elif not (200 <= resp.status < 300):
                            wave_errors.append(("http", (resp.status, f"Unexpected HTTP {resp.status}")))
                            wave_abort.set()
                            return

                        # Stream body chunks (supports both Content-Length and Transfer-Encoding: chunked)
                        for raw_chunk in resp.stream(self.chunk_size, decode_content=False):
                            if wave_abort.is_set() or runtime.pause_event.is_set() or runtime.cancel_event.is_set() or self._shutdown_event.is_set():
                                break
                            if not raw_chunk:
                                continue
                            if seg.end >= 0:
                                remaining_for_seg = (seg.end - seg.current) + 1
                                if remaining_for_seg <= 0:
                                    break
                                if len(raw_chunk) > remaining_for_seg:
                                    raw_chunk = raw_chunk[:remaining_for_seg]

                            if not self._global_limiter.acquire(len(raw_chunk), wave_abort):
                                break
                            if not per_dl_limiter.acquire(len(raw_chunk), wave_abort):
                                break
                            if runtime.pause_event.is_set() or runtime.cancel_event.is_set():
                                break

                            with file_lock:
                                file_handle.seek(seg.current)
                                file_handle.write(raw_chunk)
                                file_handle.flush()

                            with seg_lock:
                                seg.current += len(raw_chunk)
                            _record_bytes(len(raw_chunk))

                            if seg.end >= 0 and seg.current > seg.end:
                                break

                        # Check whether stream ended cleanly or prematurely
                        if not wave_abort.is_set() and not runtime.pause_event.is_set() and not runtime.cancel_event.is_set():
                            if seg.end < 0:
                                # Unknown-length stream reached EOF cleanly
                                eof_clean = True
                            elif seg.current <= seg.end:
                                # Premature EOF before segment end
                                wave_errors.append(("socket", f"Premature EOF on segment {seg.index} at offset {seg.current}/{seg.end}"))
                                wave_abort.set()
                                return

                    except RedirectLoopError as exc:
                        wave_errors.append(("redirect_loop", str(exc)))
                        wave_abort.set()
                        return
                    except (urllib3.exceptions.HTTPError, OSError) as exc:
                        if not runtime.pause_event.is_set() and not runtime.cancel_event.is_set() and not wave_abort.is_set():
                            wave_errors.append(("socket", f"Connection error on segment {seg.index}: {exc}"))
                            wave_abort.set()
                        return
                    finally:
                        if resp is not None:
                            runtime.unregister_response(resp)
                            try:
                                resp.close()
                            except Exception:
                                pass

            worker_count = min(active_threads, max(1, len(seg_queue)))
            executor = ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix=f"FixDL-W-{download_id}")
            futures = [executor.submit(_worker, i) for i in range(worker_count)]

            try:
                while any(not f.done() for f in futures):
                    if runtime.pause_event.is_set() or runtime.cancel_event.is_set() or self._shutdown_event.is_set():
                        wave_abort.set()
                        runtime.abort_all_responses()
                        break

                    now = time.monotonic()
                    with progress_lock:
                        stalled_for = now - last_progress_time
                        bytes_in_win = speed_window_bytes
                        win_elapsed = now - speed_window_start

                    if stalled_for >= stall_timeout and not wave_abort.is_set():
                        wave_errors.append(("stall", f"0-byte stall timeout ({stalled_for:.2f}s >= {stall_timeout:.2f}s)"))
                        wave_abort.set()
                        runtime.abort_all_responses()
                        break

                    if win_elapsed >= 0.15:
                        inst_speed = bytes_in_win / max(0.05, win_elapsed)
                        runtime.speed_bps = (runtime.speed_bps * 0.45 + inst_speed * 0.55) if runtime.speed_bps > 0 else inst_speed
                        with progress_lock:
                            speed_window_bytes = 0
                            speed_window_start = now

                        with seg_lock:
                            total_dl = sum(s.downloaded for s in segments)
                            seg_copy = [SegmentState(s.index, s.start, s.end, s.current) for s in segments]

                        if now - last_db_flush >= 0.15:
                            self.storage.update_progress(download_id, total_dl, seg_copy)
                            last_db_flush = now
                        rec_view = self.storage.get_download(download_id)
                        if rec_view:
                            rec_view.downloaded_bytes = total_dl
                            rec_view.segments = seg_copy
                            self._emit_snapshot(rec_view, speed_bps=runtime.speed_bps)

                    time.sleep(0.05)

                for f in futures:
                    f.result()
            finally:
                executor.shutdown(wait=True)
                try:
                    file_handle.flush()
                    os.fsync(file_handle.fileno())
                except OSError:
                    pass
                file_handle.close()

            # Persist exact progress after wave
            with seg_lock:
                total_dl = sum(s.downloaded for s in segments)
            self.storage.update_progress(download_id, total_dl, segments)
            rec = self.storage.get_download(download_id) or rec

            if runtime.cancel_event.is_set():
                self._handle_cancel(download_id, rec, runtime)
                return
            if runtime.pause_event.is_set() or self._shutdown_event.is_set():
                rec = self.storage.update_download(download_id, status=STATUS_PAUSED) or rec
                self._emit_snapshot(rec, speed_bps=0.0)
                return

            if not wave_errors:
                # Wave finished cleanly!
                if rec.total_bytes is not None and all(s.completed for s in segments):
                    eof_clean = True
                if eof_clean:
                    break
                continue

            # Analyze wave error & execute auto-fallback step-down
            err_kind, err_data = wave_errors[0]
            if err_kind == "auth":
                _, msg = err_data  # type: ignore[misc]
                rec = self.storage.record_error(download_id, str(msg), STATUS_NEEDS_RELINK) or rec
                self._emit_snapshot(rec, speed_bps=0.0)
                return

            if err_kind == "redirect_loop":
                rec = self.storage.record_error(download_id, str(err_data), STATUS_ERROR) or rec
                self._emit_snapshot(rec, speed_bps=0.0)
                return

            if err_kind in ("throttle", "416", "range_ignored", "stall", "socket", "http"):
                if err_kind == "throttle":
                    status_code, retry_after, msg = err_data  # type: ignore[misc]
                elif err_kind in ("416", "range_ignored", "http"):
                    status_code, msg = err_data  # type: ignore[misc]
                    retry_after = 0.0
                else:
                    msg = str(err_data)
                    retry_after = 0.0

                if active_threads > 1:
                    old_threads = active_threads
                    active_threads = step_down_threads(active_threads)
                    reason = f"{msg} (stepped down {old_threads} -> {active_threads})"
                    if rec.total_bytes is not None and rec.accept_ranges:
                        segments = repartition_segments(segments, active_threads, rec.total_bytes)
                    self.storage.update_download(download_id, segments=segments)
                    rec = self.storage.record_fallback(download_id, rec.requested_threads, active_threads, reason) or rec
                    rec = self.storage.record_error(download_id, msg, status=STATUS_DOWNLOADING) or rec
                    self._emit_snapshot(rec, speed_bps=0.0)
                    wait_s = retry_after if retry_after > 0 else 0.15
                    if self._interruptible_sleep(wait_s, runtime):
                        continue
                    continue

                # Already at 1 thread!
                if err_kind in ("416", "range_ignored") and not force_no_range:
                    # Fallback from broken Range single-stream to plain GET from offset 0
                    force_no_range = True
                    reason = f"{msg} (switched to plain single-stream GET)"
                    try:
                        with open(rec.part_path, "wb"):
                            pass
                    except OSError:
                        pass
                    segments = [
                        SegmentState(
                            index=0,
                            start=0,
                            end=(rec.total_bytes - 1 if rec.total_bytes is not None else -1),
                            current=0,
                        )
                    ]
                    self.storage.update_download(
                        download_id,
                        accept_ranges=False,
                        segments=segments,
                        downloaded_bytes=0,
                    )
                    rec = self.storage.record_fallback(download_id, rec.requested_threads, 1, reason) or rec
                    rec = self.storage.record_error(download_id, msg, status=STATUS_DOWNLOADING) or rec
                    self._emit_snapshot(rec, speed_bps=0.0)
                    continue

                retries_at_single += 1
                rec = self.storage.record_error(download_id, msg, status=STATUS_DOWNLOADING) or rec
                self._emit_snapshot(rec, speed_bps=0.0)
                if retries_at_single > max_retries:
                    rec = self.storage.record_error(
                        download_id,
                        f"Download failed after {max_retries} single-thread retries: {msg}",
                        STATUS_ERROR,
                        increment_errors=False,
                    ) or rec
                    self._emit_snapshot(rec, speed_bps=0.0)
                    return

                backoff = retry_after if retry_after > 0 else min(2.0, 0.2 * (2 ** (retries_at_single - 1)))
                if self._interruptible_sleep(backoff, runtime):
                    continue

        # Handle pause/cancel after loop exit
        if runtime.cancel_event.is_set():
            self._handle_cancel(download_id, rec, runtime)
            return
        if runtime.pause_event.is_set() or self._shutdown_event.is_set():
            rec = self.storage.update_download(download_id, status=STATUS_PAUSED) or rec
            self._emit_snapshot(rec, speed_bps=0.0)
            return

        # Phase 3: Integrity check & atomic finalize
        self._finalize_file(download_id, rec, settings.overwrite_policy)

    def _finalize_file(self, download_id: str, rec: DownloadRecord, overwrite_policy: str) -> None:
        part_path = Path(rec.part_path)
        if not part_path.exists():
            updated = self.storage.record_error(download_id, "Temporary .part file missing before finalization", STATUS_ERROR)
            if updated:
                self._emit_snapshot(updated)
            return

        actual_size = part_path.stat().st_size
        if rec.total_bytes is not None and rec.total_bytes >= 0:
            if actual_size != rec.total_bytes:
                updated = self.storage.record_error(
                    download_id,
                    f"Integrity verification failed: expected {rec.total_bytes} bytes, got {actual_size} bytes",
                    STATUS_ERROR,
                )
                if updated:
                    self._emit_snapshot(updated)
                return

        safe_target = resolve_safe_filepath(
            rec.filepath,
            overwrite_policy=overwrite_policy,
            prompt_callback=self.overwrite_prompt_callback,
        )
        if safe_target is None:
            updated = self.storage.update_download(download_id, status=STATUS_PAUSED, last_error="Save cancelled by overwrite prompt")
            if updated:
                self._emit_snapshot(updated)
            return

        os.replace(part_path, safe_target)
        completed = self.storage.mark_completed(download_id, safe_target, actual_size)
        if completed:
            self._emit_snapshot(completed, speed_bps=0.0)

    def _handle_cancel(self, download_id: str, rec: DownloadRecord, runtime: _TaskRuntime) -> None:
        if runtime.delete_part_on_cancel:
            try:
                Path(rec.part_path).unlink(missing_ok=True)
            except OSError:
                pass
        updated = self.storage.update_download(download_id, status=STATUS_CANCELLED)
        if updated:
            self._emit_snapshot(updated, speed_bps=0.0)

    def _interruptible_sleep(self, seconds: float, runtime: _TaskRuntime) -> bool:
        deadline = time.monotonic() + max(0.0, seconds)
        while time.monotonic() < deadline:
            if runtime.pause_event.is_set() or runtime.cancel_event.is_set() or self._shutdown_event.is_set():
                return True
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        return False
