"""Daily log files with a retention janitor.

The container's own log is discarded whenever the container is recreated
(every upgrade), so the bridge also writes one file per local day under
`LOG_DIR` (default `<STATE_DIR>/logs`, `/data/logs` in the image):

    smartthings-pushover-2026-12-08.log

On start-up and whenever the day changes, files of that name older than
the retention period are deleted. Nothing else in the directory is
touched.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import TextIO

__all__ = ["DailyFileHandler", "log_path"]

_PREFIX = "smartthings-pushover-"
_NAME_RE = re.compile(r"^smartthings-pushover-(\d{4}-\d{2}-\d{2})\.log$")


def log_path(directory: str | os.PathLike[str], day: date) -> Path:
    return Path(directory) / f"{_PREFIX}{day.isoformat()}.log"


class DailyFileHandler(logging.Handler):
    """Appends each record to the file for its local day. The day only
    moves forward: a record stamped just before midnight that is written
    just after it goes into the new day's file rather than reopening the
    old one."""

    def __init__(
        self,
        directory: str | os.PathLike[str],
        keep_days: int,
        *,
        tz: tzinfo | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if keep_days < 1:
            raise ValueError("keep_days must be at least 1")
        super().__init__()
        self.directory = Path(directory)
        self.keep_days = keep_days
        self._tz = tz
        self._day: date | None = None
        self._stream: TextIO | None = None
        self.directory.mkdir(parents=True, exist_ok=True)
        # Open today's file now, so an unwritable directory fails here
        # (where the caller can report it) rather than on the first record.
        self.pruned = self._roll(self._day_of(clock()))

    def _day_of(self, ts: float) -> date:
        return datetime.fromtimestamp(ts, self._tz).date()

    def _roll(self, day: date) -> list[Path]:
        if self._stream is not None:
            self._stream.close()
            self._stream = None
        self._stream = open(log_path(self.directory, day), "a", encoding="utf-8")  # noqa: SIM115
        self._day = day
        return self.prune(day)

    def prune(self, today: date) -> list[Path]:
        """Delete this handler's files older than `keep_days` (today counts
        as one day). Returns what was removed. Errors are skipped; the next
        day change tries again."""
        oldest_kept = today - timedelta(days=self.keep_days - 1)
        removed: list[Path] = []
        try:
            entries = list(self.directory.iterdir())
        except OSError:
            return removed
        for entry in entries:
            m = _NAME_RE.match(entry.name)
            if not m:
                continue
            try:
                day = date.fromisoformat(m.group(1))
            except ValueError:
                continue
            if day < oldest_kept:
                try:
                    entry.unlink()
                except OSError:
                    continue
                removed.append(entry)
        return removed

    def emit(self, record: logging.LogRecord) -> None:
        try:
            day = self._day_of(record.created)
            if self._day is None or day > self._day:
                self._roll(day)
            msg = self.format(record)
            if self._stream is not None:
                self._stream.write(msg + "\n")
                self._stream.flush()
        except Exception:  # noqa: BLE001 - logging must never take the bridge down
            self.handleError(record)

    def close(self) -> None:
        self.acquire()
        try:
            if self._stream is not None:
                self._stream.close()
                self._stream = None
        finally:
            self.release()
        super().close()
