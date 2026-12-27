"""Date parsing and reporting use UTC storage and an IST business day."""

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def today():
    return datetime.now(IST).date()


def purchase_date(value):
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value).isoformat()
        return parsed if parsed == value else None
    except ValueError:
        return None


def days_since_purchase(value):
    return (today() - date.fromisoformat(value)).days


def display_timestamp(value, local=True):
    zone = IST if local else timezone.utc
    label = "IST" if local else "UTC"
    return datetime.fromisoformat(value).astimezone(zone).strftime(f"%Y-%m-%d %H:%M:%S {label}")


def in_date_range(rows, start=None, end=None, field="created_at"):
    def matches(row):
        day = datetime.fromisoformat(row[field]).astimezone(IST).date()
        return (start is None or day >= start) and (end is None or day <= end)

    return [row for row in rows if matches(row)]


def demo_purchase_date(days_ago):
    return (today() - timedelta(days=days_ago)).isoformat()
