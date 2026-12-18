"""Time helpers. The DB stores naive-looking UTC strings; humans see APP_TZ."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config

TZ = ZoneInfo(config.APP_TZ)
FMT = "%Y-%m-%dT%H:%M:%S"


def utcnow() -> datetime:  # tests monkeypatch this
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_str(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(FMT)


def parse(s: str) -> datetime:
    return datetime.strptime(s, FMT).replace(tzinfo=timezone.utc)


def now_str() -> str:
    return to_str(utcnow())


def from_local_input(value: str) -> str:
    """'2027-01-20T10:00' typed in APP_TZ (datetime-local input) -> stored UTC string."""
    return to_str(datetime.strptime(value, "%Y-%m-%dT%H:%M").replace(tzinfo=TZ))


def to_local_input(s: str) -> str:
    return parse(s).astimezone(TZ).strftime("%Y-%m-%dT%H:%M")


def fmt_local(s: str | None) -> str:
    return parse(s).astimezone(TZ).strftime("%d %b %Y, %I:%M %p") if s else "—"


def plus_minutes(dt: datetime, minutes: int) -> datetime:
    return dt + timedelta(minutes=minutes)
