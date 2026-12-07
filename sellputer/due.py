"""Whether the scan and the review are due. Every automatic trigger asks here (GitHub's late cron, an
external cron, or the other workflow passing the baton), so work runs whenever any trigger gets through.

    python -m sellputer.due scan     # exit 0 when the scan is due, 1 otherwise
    python -m sellputer.due review
"""

import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import tradingdays

NY = ZoneInfo("America/New_York")
HISTORY = Path("site/data/history")
SITE_DREAM = Path("site/data/dream.json")
CALENDAR = Path("site/data/calendar.json")
# GitHub's cron mostly lands late in the day for this repo, so a missed morning is made up the same
# evening on closing quotes rather than skipped. Before 8:30 the next day's scan is not due yet.
SCAN_FROM = (8, 30)


def scan_skip_reason(now: datetime) -> str | None:
    if not tradingdays.is_trading_day(now.date()):
        return f"{now.date()} is not a trading day"
    if (now.hour, now.minute) < SCAN_FROM:
        return f"{now:%H:%M} is before the {SCAN_FROM[0]}:{SCAN_FROM[1]:02d} start of the scan day"
    if (HISTORY / f"{now.date()}.json").exists():
        return "already scanned today"
    return None


def review_skip_reason(now: datetime) -> str | None:
    session = tradingdays.last_closed_session(now)
    previous = json.loads(SITE_DREAM.read_text()) if SITE_DREAM.exists() else {}
    if previous.get("date") == session.isoformat():
        return f"{session} already reviewed"
    return None


def quick_skip_reason(now: datetime) -> str | None:
    if not tradingdays.is_trading_day(now.date()):
        return f"{now.date()} is not a trading day"
    return None


def write_calendar(today: date) -> None:
    """Trading days for the page, which warns when a scan or review is missing (site/health.js)."""
    days = [d.isoformat() for d in tradingdays.sessions_from(today - timedelta(days=90))]
    CALENDAR.write_text(json.dumps({"sessions": days}))


if __name__ == "__main__":
    check = {"scan": scan_skip_reason, "review": review_skip_reason, "quick": quick_skip_reason}[sys.argv[1]]
    reason = check(datetime.now(NY))
    print(f"{sys.argv[1]}: {reason or 'due'}")
    sys.exit(1 if reason else 0)
