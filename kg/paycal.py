"""Pay calendar rules, shared by the API action and the data generator."""
from __future__ import annotations

import calendar as _cal
import datetime as dt


def _prev_business_day(d: dt.date) -> dt.date:
    while d.weekday() >= 5:  # Sat/Sun -> Friday
        d -= dt.timedelta(days=1)
    return d


def periods(paygroup_id: str, frequency: str, year: int) -> list[dict]:
    """All periods whose check date falls in `year`."""
    rows: list[dict] = []
    if frequency == "BIWEEKLY":
        check = dt.date(year, 1, 1)
        while check.weekday() != 4:          # first Friday of the year
            check += dt.timedelta(days=1)
        while check.year == year:
            end = check - dt.timedelta(days=6)   # period ends the Saturday before the check Friday
            begin = end - dt.timedelta(days=13)
            rows.append((begin, end, check))
            check += dt.timedelta(days=14)
    elif frequency == "SEMIMONTHLY":
        for m in range(1, 13):
            last = _cal.monthrange(year, m)[1]
            for begin, end in ((dt.date(year, m, 1), dt.date(year, m, 15)),
                               (dt.date(year, m, 16), dt.date(year, m, last))):
                rows.append((begin, end, _prev_business_day(end)))
    elif frequency == "MONTHLY":
        # calendar month; paid on the last business day of the month
        for m in range(1, 13):
            begin = dt.date(year, m, 1)
            end = dt.date(year, m, _cal.monthrange(year, m)[1])
            rows.append((begin, end, _prev_business_day(end)))
    else:
        raise ValueError(f"unsupported frequency {frequency}")
    return [
        {"period_id": f"{paygroup_id}-{year}-{i:02d}", "paygroup_id": paygroup_id,
         "period_begin": b.isoformat(), "period_end": e.isoformat(), "check_date": c.isoformat()}
        for i, (b, e, c) in enumerate(rows, start=1)
    ]
