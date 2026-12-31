"""FixDL entry point — logging, SQLite startup recovery, and Glassmorphic GUI launch."""

from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from engine import DownloadEngine
from icons import load_app_icon
from storage import StorageManager, default_data_dir
from ui import FixDLMainWindow


def setup_logging(log_dir: Optional[Path] = None, level: int = logging.INFO) -> logging.Logger:
    target_dir = log_dir or (default_data_dir() / "logs")
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "fixdl.log"

    root_logger = logging.getLogger("fixdl")
    root_logger.setLevel(level)

    if not root_logger.handlers:
        fmt = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler = RotatingFileHandler(
            log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(fmt)
        root_logger.addHandler(file_handler)

        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(fmt)
        root_logger.addHandler(stream_handler)

    return root_logger


def run_app(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="FixDL — Resilient Multi-Segment Download Manager")
    parser.add_argument("--db", help="Optional custom SQLite database path", default=None)
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    args, qt_args = parser.parse_known_args(argv)

    logger = setup_logging(level=logging.DEBUG if args.debug else logging.INFO)
    logger.info("Starting FixDL")

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("FixDL")
    app.setOrganizationName("FixDL")
    app.setWindowIcon(load_app_icon())

    storage = StorageManager(db_path=args.db)
    recovered = storage.mark_interrupted_on_startup()
    if recovered:
        logger.info("Recovered %d interrupted download(s) to paused state", recovered)

    engine = DownloadEngine(storage)
    window = FixDLMainWindow(storage=storage, engine=engine)
    window.show()

    def _clean_shutdown() -> None:
        logger.info("Shutting down FixDL cleanly")
        engine.shutdown(timeout=5.0)
        storage.close()

    app.aboutToQuit.connect(_clean_shutdown)
    return app.exec()


if __name__ == "__main__":
    sys.exit(run_app())
