"""SQLite persistence layer for FixDL downloads, segments, history, and UI settings."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


STATUS_QUEUED = "queued"
STATUS_DOWNLOADING = "downloading"
STATUS_PAUSED = "paused"
STATUS_COMPLETED = "completed"
STATUS_ERROR = "error"
STATUS_NEEDS_RELINK = "needs_relink"
STATUS_CANCELLED = "cancelled"

ACTIVE_STATUSES = {STATUS_QUEUED, STATUS_DOWNLOADING}
FINISHED_STATUSES = {STATUS_COMPLETED, STATUS_CANCELLED}

DEFAULT_USER_AGENT = (
    "FixDL/1.0 (Cross-Platform Desktop Download Manager; +https://github.com/fixdl/fixdl)"
)


def default_download_dir() -> str:
    home = Path.home()
    downloads = home / "Downloads"
    if downloads.exists() and downloads.is_dir():
        return str(downloads)
    return str(home)


def default_data_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or Path.home())
        target = base / "FixDL"
    elif os.name == "posix":
        xdg = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg else Path.home() / ".local" / "share"
        target = base / "FixDL"
    else:
        target = Path.home() / ".fixdl"
    target.mkdir(parents=True, exist_ok=True)
    return target


def default_db_path() -> str:
    return str(default_data_dir() / "fixdl.db")


@dataclass
class SegmentState:
    index: int
    start: int
    end: int  # inclusive byte offset, or -1 for unknown-length single stream
    current: int  # next byte offset to write (starts at `start`, completed when current > end)

    @property
    def completed(self) -> bool:
        if self.end < 0:
            return False
        return self.current > self.end

    @property
    def downloaded(self) -> int:
        if self.end < 0:
            return max(0, self.current - self.start)
        total_seg = max(0, self.end - self.start + 1)
        return min(total_seg, max(0, self.current - self.start))

    def to_dict(self) -> Dict[str, int]:
        return {
            "index": int(self.index),
            "start": int(self.start),
            "end": int(self.end),
            "current": int(self.current),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SegmentState":
        return cls(
            index=int(data["index"]),
            start=int(data["start"]),
            end=int(data["end"]),
            current=int(data["current"]),
        )


@dataclass
class DownloadRecord:
    id: str
    url: str
    original_url: str
    final_url: str
    filename: str
    dest_dir: str
    filepath: str
    status: str = STATUS_QUEUED
    total_bytes: Optional[int] = None
    downloaded_bytes: int = 0
    accept_ranges: bool = False
    is_chunked: bool = False
    requested_threads: int = 4
    adjusted_threads: int = 4
    fallback_reason: str = ""
    error_count: int = 0
    last_error: str = ""
    etag: str = ""
    last_modified: str = ""
    content_type: str = ""
    speed_limit_kbps: int = 0
    segments: List[SegmentState] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    completed_at: Optional[float] = None

    @property
    def part_path(self) -> str:
        return f"{self.filepath}.fixdl.part"

    @property
    def progress_pct(self) -> float:
        if self.total_bytes and self.total_bytes > 0:
            return min(100.0, max(0.0, (self.downloaded_bytes / self.total_bytes) * 100.0))
        if self.status == STATUS_COMPLETED:
            return 100.0
        return 0.0

    @property
    def has_fallback(self) -> bool:
        return (
            self.adjusted_threads < self.requested_threads
            and bool(self.fallback_reason)
        )


@dataclass
class DownloadEvent:
    id: int
    download_id: str
    event_type: str
    message: str
    created_at: float


@dataclass
class AppSettings:
    default_threads: int = 4
    default_download_dir: str = field(default_factory=default_download_dir)
    speed_limit_kbps: int = 0
    reduced_motion: bool = False
    custom_cursor: bool = True
    overwrite_policy: str = "auto_rename"  # "auto_rename" | "overwrite" | "prompt"
    stall_timeout_sec: float = 8.0
    max_retries: int = 4
    user_agent: str = DEFAULT_USER_AGENT

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class StorageManager:
    """Thread-safe SQLite storage backend for FixDL."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self.db_path = db_path or default_db_path()
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=30.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_connection()
        self.init_db()

    def _configure_connection(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            if self.db_path != ":memory:":
                cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    def init_db(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS downloads (
                    id TEXT PRIMARY KEY,
                    url TEXT NOT NULL,
                    original_url TEXT NOT NULL,
                    final_url TEXT NOT NULL DEFAULT '',
                    filename TEXT NOT NULL,
                    dest_dir TEXT NOT NULL,
                    filepath TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    total_bytes INTEGER,
                    downloaded_bytes INTEGER NOT NULL DEFAULT 0,
                    accept_ranges INTEGER NOT NULL DEFAULT 0,
                    is_chunked INTEGER NOT NULL DEFAULT 0,
                    requested_threads INTEGER NOT NULL DEFAULT 4,
                    adjusted_threads INTEGER NOT NULL DEFAULT 4,
                    fallback_reason TEXT NOT NULL DEFAULT '',
                    error_count INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    etag TEXT NOT NULL DEFAULT '',
                    last_modified TEXT NOT NULL DEFAULT '',
                    content_type TEXT NOT NULL DEFAULT '',
                    speed_limit_kbps INTEGER NOT NULL DEFAULT 0,
                    segments_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    completed_at REAL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS download_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    download_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    FOREIGN KEY (download_id) REFERENCES downloads(id) ON DELETE CASCADE
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_downloads_status ON downloads(status);"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created_at DESC);"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_download ON download_events(download_id, created_at DESC);"
            )
            self._conn.commit()
            self._ensure_default_settings()

    def _ensure_default_settings(self) -> None:
        defaults = AppSettings().to_dict()
        with self._lock:
            cur = self._conn.cursor()
            for key, val in defaults.items():
                cur.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?);",
                    (key, json.dumps(val)),
                )
            self._conn.commit()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> DownloadRecord:
        raw_segments = json.loads(row["segments_json"] or "[]")
        segments = [SegmentState.from_dict(s) for s in raw_segments]
        return DownloadRecord(
            id=row["id"],
            url=row["url"],
            original_url=row["original_url"],
            final_url=row["final_url"] or row["url"],
            filename=row["filename"],
            dest_dir=row["dest_dir"],
            filepath=row["filepath"],
            status=row["status"],
            total_bytes=row["total_bytes"],
            downloaded_bytes=int(row["downloaded_bytes"] or 0),
            accept_ranges=bool(row["accept_ranges"]),
            is_chunked=bool(row["is_chunked"]),
            requested_threads=int(row["requested_threads"]),
            adjusted_threads=int(row["adjusted_threads"]),
            fallback_reason=row["fallback_reason"] or "",
            error_count=int(row["error_count"] or 0),
            last_error=row["last_error"] or "",
            etag=row["etag"] or "",
            last_modified=row["last_modified"] or "",
            content_type=row["content_type"] or "",
            speed_limit_kbps=int(row["speed_limit_kbps"] or 0),
            segments=segments,
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            completed_at=float(row["completed_at"]) if row["completed_at"] is not None else None,
        )

    def create_download(
        self,
        url: str,
        filename: str,
        dest_dir: str,
        requested_threads: int = 4,
        speed_limit_kbps: int = 0,
        status: str = STATUS_QUEUED,
        download_id: Optional[str] = None,
    ) -> DownloadRecord:
        now = time.time()
        dl_id = download_id or uuid.uuid4().hex[:12]
        req_threads = max(1, min(16, int(requested_threads)))
        filepath = str(Path(dest_dir) / filename)
        record = DownloadRecord(
            id=dl_id,
            url=url,
            original_url=url,
            final_url=url,
            filename=filename,
            dest_dir=dest_dir,
            filepath=filepath,
            status=status,
            requested_threads=req_threads,
            adjusted_threads=req_threads,
            speed_limit_kbps=max(0, int(speed_limit_kbps)),
            created_at=now,
            updated_at=now,
        )
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                INSERT INTO downloads (
                    id, url, original_url, final_url, filename, dest_dir, filepath,
                    status, total_bytes, downloaded_bytes, accept_ranges, is_chunked,
                    requested_threads, adjusted_threads, fallback_reason,
                    error_count, last_error, etag, last_modified, content_type,
                    speed_limit_kbps, segments_json, created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    record.id,
                    record.url,
                    record.original_url,
                    record.final_url,
                    record.filename,
                    record.dest_dir,
                    record.filepath,
                    record.status,
                    record.total_bytes,
                    record.downloaded_bytes,
                    int(record.accept_ranges),
                    int(record.is_chunked),
                    record.requested_threads,
                    record.adjusted_threads,
                    record.fallback_reason,
                    record.error_count,
                    record.last_error,
                    record.etag,
                    record.last_modified,
                    record.content_type,
                    record.speed_limit_kbps,
                    json.dumps([s.to_dict() for s in record.segments]),
                    record.created_at,
                    record.updated_at,
                    record.completed_at,
                ),
            )
            self._conn.commit()
        self.add_event(record.id, "created", f"Added {record.filename} ({req_threads} threads requested)")
        return record

    def get_download(self, download_id: str) -> Optional[DownloadRecord]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("SELECT * FROM downloads WHERE id = ?;", (download_id,))
            row = cur.fetchone()
            return self._row_to_record(row) if row else None

    def list_downloads(
        self,
        status_filter: Optional[str] = None,
        search: Optional[str] = None,
    ) -> List[DownloadRecord]:
        query = "SELECT * FROM downloads"
        conditions: List[str] = []
        params: List[Any] = []

        if status_filter and status_filter.lower() != "all":
            sf = status_filter.lower()
            if sf == "active":
                conditions.append("status IN (?, ?)")
                params.extend([STATUS_QUEUED, STATUS_DOWNLOADING])
            elif sf == "attention":
                conditions.append("status IN (?, ?)")
                params.extend([STATUS_ERROR, STATUS_NEEDS_RELINK])
            else:
                conditions.append("status = ?")
                params.append(sf)

        if search and search.strip():
            like = f"%{search.strip()}%"
            conditions.append("(filename LIKE ? OR url LIKE ? OR fallback_reason LIKE ?)")
            params.extend([like, like, like])

        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += " ORDER BY created_at DESC;"

        with self._lock:
            cur = self._conn.cursor()
            cur.execute(query, params)
            rows = cur.fetchall()
            return [self._row_to_record(r) for r in rows]

    def update_download(self, download_id: str, **fields: Any) -> Optional[DownloadRecord]:
        if not fields:
            return self.get_download(download_id)

        allowed = {
            "url",
            "original_url",
            "final_url",
            "filename",
            "dest_dir",
            "filepath",
            "status",
            "total_bytes",
            "downloaded_bytes",
            "accept_ranges",
            "is_chunked",
            "requested_threads",
            "adjusted_threads",
            "fallback_reason",
            "error_count",
            "last_error",
            "etag",
            "last_modified",
            "content_type",
            "speed_limit_kbps",
            "segments",
            "completed_at",
        }

        assignments: List[str] = []
        values: List[Any] = []

        for key, value in fields.items():
            if key not in allowed:
                raise ValueError(f"Unsupported download field: {key}")
            if key == "segments":
                assignments.append("segments_json = ?")
                seg_dicts = [
                    s.to_dict() if isinstance(s, SegmentState) else dict(s)
                    for s in (value or [])
                ]
                values.append(json.dumps(seg_dicts))
            elif key in {"accept_ranges", "is_chunked"}:
                assignments.append(f"{key} = ?")
                values.append(int(bool(value)))
            else:
                assignments.append(f"{key} = ?")
                values.append(value)

        assignments.append("updated_at = ?")
        values.append(time.time())
        values.append(download_id)

        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                f"UPDATE downloads SET {', '.join(assignments)} WHERE id = ?;",
                values,
            )
            self._conn.commit()
        return self.get_download(download_id)

    def update_progress(
        self,
        download_id: str,
        downloaded_bytes: int,
        segments: List[SegmentState],
        total_bytes: Optional[int] = None,
    ) -> None:
        now = time.time()
        seg_json = json.dumps([s.to_dict() for s in segments])
        with self._lock:
            cur = self._conn.cursor()
            if total_bytes is not None:
                cur.execute(
                    """
                    UPDATE downloads
                    SET downloaded_bytes = ?, segments_json = ?, total_bytes = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (int(downloaded_bytes), seg_json, total_bytes, now, download_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE downloads
                    SET downloaded_bytes = ?, segments_json = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (int(downloaded_bytes), seg_json, now, download_id),
                )
            self._conn.commit()

    def record_fallback(
        self,
        download_id: str,
        requested_threads: int,
        adjusted_threads: int,
        reason: str,
    ) -> Optional[DownloadRecord]:
        rec = self.update_download(
            download_id,
            requested_threads=int(requested_threads),
            adjusted_threads=max(1, int(adjusted_threads)),
            fallback_reason=reason,
        )
        self.add_event(
            download_id,
            "fallback",
            f"Concurrency adjusted {requested_threads} -> {adjusted_threads}: {reason}",
        )
        return rec

    def record_error(
        self,
        download_id: str,
        error_msg: str,
        status: Optional[str] = STATUS_ERROR,
        increment_errors: bool = True,
    ) -> Optional[DownloadRecord]:
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            if status is not None:
                if increment_errors:
                    cur.execute(
                        """
                        UPDATE downloads
                        SET error_count = error_count + 1, last_error = ?, status = ?, updated_at = ?
                        WHERE id = ?;
                        """,
                        (error_msg, status, now, download_id),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE downloads
                        SET last_error = ?, status = ?, updated_at = ?
                        WHERE id = ?;
                        """,
                        (error_msg, status, now, download_id),
                    )
            else:
                if increment_errors:
                    cur.execute(
                        """
                        UPDATE downloads
                        SET error_count = error_count + 1, last_error = ?, updated_at = ?
                        WHERE id = ?;
                        """,
                        (error_msg, now, download_id),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE downloads
                        SET last_error = ?, updated_at = ?
                        WHERE id = ?;
                        """,
                        (error_msg, now, download_id),
                    )
            self._conn.commit()
        self.add_event(download_id, "error", error_msg)
        return self.get_download(download_id)

    def relink_download(self, download_id: str, new_url: str) -> Optional[DownloadRecord]:
        existing = self.get_download(download_id)
        if not existing:
            return None
        new_url = new_url.strip()
        rec = self.update_download(
            download_id,
            url=new_url,
            final_url=new_url,
            status=STATUS_PAUSED if existing.downloaded_bytes > 0 else STATUS_QUEUED,
            last_error="",
        )
        self.add_event(download_id, "relink", f"URL updated for resume: {new_url}")
        return rec

    def mark_completed(self, download_id: str, final_filepath: str, final_size: int) -> Optional[DownloadRecord]:
        now = time.time()
        rec = self.update_download(
            download_id,
            filepath=final_filepath,
            filename=Path(final_filepath).name,
            status=STATUS_COMPLETED,
            total_bytes=final_size,
            downloaded_bytes=final_size,
            last_error="",
            completed_at=now,
        )
        self.add_event(download_id, "completed", f"Verified and saved {Path(final_filepath).name} ({final_size} bytes)")
        return rec

    def delete_download(self, download_id: str) -> bool:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("DELETE FROM downloads WHERE id = ?;", (download_id,))
            deleted = cur.rowcount > 0
            self._conn.commit()
            return deleted

    def clear_finished(self) -> int:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "DELETE FROM downloads WHERE status IN (?, ?);",
                (STATUS_COMPLETED, STATUS_CANCELLED),
            )
            count = cur.rowcount
            self._conn.commit()
            return count

    def mark_interrupted_on_startup(self) -> int:
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                UPDATE downloads
                SET status = ?, updated_at = ?
                WHERE status IN (?, ?);
                """,
                (STATUS_PAUSED, now, STATUS_DOWNLOADING, STATUS_QUEUED),
            )
            count = cur.rowcount
            self._conn.commit()
            return count

    def add_event(self, download_id: str, event_type: str, message: str) -> None:
        now = time.time()
        with self._lock:
            cur = self._conn.cursor()
            try:
                cur.execute(
                    """
                    INSERT INTO download_events (download_id, event_type, message, created_at)
                    VALUES (?, ?, ?, ?);
                    """,
                    (download_id, event_type, message, now),
                )
                self._conn.commit()
            except sqlite3.IntegrityError:
                pass

    def get_events(self, download_id: str, limit: int = 100) -> List[DownloadEvent]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                SELECT * FROM download_events
                WHERE download_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT ?;
                """,
                (download_id, limit),
            )
            rows = cur.fetchall()
            return [
                DownloadEvent(
                    id=int(r["id"]),
                    download_id=r["download_id"],
                    event_type=r["event_type"],
                    message=r["message"],
                    created_at=float(r["created_at"]),
                )
                for r in rows
            ]

    def get_settings(self) -> AppSettings:
        defaults = AppSettings().to_dict()
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("SELECT key, value FROM settings;")
            rows = cur.fetchall()
            for r in rows:
                k = r["key"]
                if k in defaults:
                    try:
                        defaults[k] = json.loads(r["value"])
                    except (json.JSONDecodeError, TypeError):
                        pass
        return AppSettings(
            default_threads=max(1, min(16, int(defaults["default_threads"]))),
            default_download_dir=str(defaults["default_download_dir"] or default_download_dir()),
            speed_limit_kbps=max(0, int(defaults["speed_limit_kbps"])),
            reduced_motion=bool(defaults["reduced_motion"]),
            custom_cursor=bool(defaults["custom_cursor"]),
            overwrite_policy=str(defaults["overwrite_policy"] or "auto_rename"),
            stall_timeout_sec=max(0.2, float(defaults["stall_timeout_sec"])),
            max_retries=max(1, int(defaults["max_retries"])),
            user_agent=str(defaults["user_agent"] or DEFAULT_USER_AGENT),
        )

    def save_settings(self, settings: AppSettings) -> None:
        data = settings.to_dict()
        with self._lock:
            cur = self._conn.cursor()
            for key, val in data.items():
                cur.execute(
                    """
                    INSERT INTO settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                    """,
                    (key, json.dumps(val)),
                )
            self._conn.commit()

    def update_setting(self, key: str, value: Any) -> AppSettings:
        current = self.get_settings()
        if not hasattr(current, key):
            raise ValueError(f"Unknown setting key: {key}")
        setattr(current, key, value)
        self.save_settings(current)
        return self.get_settings()
