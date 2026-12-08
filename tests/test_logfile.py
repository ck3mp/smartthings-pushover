import logging
from datetime import UTC, date, datetime, timedelta

import pytest

from smartthings_pushover.logfile import DailyFileHandler, log_path


def ts(iso):
    return datetime.fromisoformat(iso).replace(tzinfo=UTC).timestamp()


def record(msg, iso):
    return logging.makeLogRecord({"msg": msg, "levelname": "INFO", "created": ts(iso)})


def handler(directory, now="2026-12-08T10:00:00", keep=28):
    h = DailyFileHandler(directory, keep, tz=UTC, clock=lambda: ts(now))
    h.setFormatter(logging.Formatter("%(message)s"))
    return h


def read(directory, day):
    return log_path(directory, date.fromisoformat(day)).read_text().splitlines()


def test_one_file_per_day(tmp_path):
    h = handler(tmp_path)
    h.handle(record("evening", "2026-12-08T23:59:00"))
    h.handle(record("morning", "2026-12-09T00:01:00"))
    h.close()
    assert read(tmp_path, "2026-12-08") == ["evening"]
    assert read(tmp_path, "2026-12-09") == ["morning"]


def test_day_only_moves_forward(tmp_path):
    h = handler(tmp_path)
    h.handle(record("after midnight", "2026-12-09T00:00:01"))
    h.handle(record("written late", "2026-12-08T23:59:59"))
    h.close()
    assert read(tmp_path, "2026-12-09") == ["after midnight", "written late"]


def test_appends_across_restarts(tmp_path):
    for msg in ("first run", "second run"):
        h = handler(tmp_path)
        h.handle(record(msg, "2026-12-08T12:00:00"))
        h.close()
    assert read(tmp_path, "2026-12-08") == ["first run", "second run"]


def test_janitor_keeps_four_weeks_and_nothing_else(tmp_path):
    first = date(2026, 10, 30)
    for i in range(40):  # 2026-10-30 .. 2026-12-08
        log_path(tmp_path, first + timedelta(days=i)).write_text("x\n")
    others = [
        "notes.txt",
        "smartthings-pushover.log",
        "smartthings-pushover-2026-02-30.log",
        "smartthings-pushover-2020-01-01.log.gz",
    ]
    for name in others:
        (tmp_path / name).write_text("keep\n")

    h = handler(tmp_path, now="2026-12-08T10:00:00", keep=28)
    days = sorted(p.name for p in tmp_path.iterdir() if p.name not in others)
    assert len(days) == 28  # today and the 27 days before it
    assert days[0] == "smartthings-pushover-2026-11-11.log"
    assert days[-1] == "smartthings-pushover-2026-12-08.log"
    assert len(h.pruned) == 12
    assert all((tmp_path / name).exists() for name in others)

    # Crossing midnight runs the janitor again.
    h.handle(record("next day", "2026-12-09T00:00:01"))
    h.close()
    assert not log_path(tmp_path, date(2026, 11, 11)).exists()
    assert log_path(tmp_path, date(2026, 11, 12)).exists()


def test_creates_the_directory(tmp_path):
    h = handler(tmp_path / "data" / "logs")
    h.close()
    assert log_path(tmp_path / "data" / "logs", date(2026, 12, 8)).exists()


def test_rejects_zero_retention(tmp_path):
    with pytest.raises(ValueError, match="keep_days"):
        DailyFileHandler(tmp_path, 0)
