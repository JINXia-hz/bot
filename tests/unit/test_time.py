"""时间工具与配置的单测。"""

from datetime import UTC, datetime

from src.core.time import now, parse_iso, to_iso


def test_now_is_utc_aware():
    assert now().tzinfo is UTC


def test_iso_roundtrip():
    dt = now()
    assert parse_iso(to_iso(dt)) == dt


def test_parse_naive_as_utc():
    dt = parse_iso("2026-01-01T12:00:00")
    assert dt.tzinfo is UTC
    assert dt == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_parse_z_suffix():
    dt = parse_iso("2026-01-01T12:00:00+00:00")
    assert dt.tzinfo is UTC
