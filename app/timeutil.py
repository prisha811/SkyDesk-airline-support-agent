from datetime import datetime, timezone


def utcnow() -> datetime:
    """Current time as a naive UTC datetime (SQLite doesn't keep tzinfo)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(value: datetime) -> str:
    return value.isoformat(timespec="minutes")