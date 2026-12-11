"""Reminder repetitions (pure logic, no OVOS): computation of the next occurrence in Madrid local time.

A repetition (`rep`) is a dictionary:
  {"freq": "once"}                                             a single time
  {"freq": "daily|weekly|monthly|yearly", "interval": 1, "until": "2027-01-31"|None}
  {"freq": "custom", "unit": "days|weeks|months", "interval": 3, "days": [0, 2], "until": None}
     (days = weekdays, Monday = 0; only meaningful with unit = weeks)

The time is kept as wall-clock time in Europe/Madrid: a 09:00 reminder keeps sounding at 09:00 after
the daylight-saving change (summer/winter). If the time does not exist that day (March jump, 02:30), it moves to the next
valid time (03:30); if it repeats (October), the first one is used.
Day 31 in a shorter month -> last day of the month; February 29 in a non-leap year -> February 28."""
import datetime as dt
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Madrid")
FREQS = ("once", "daily", "weekly", "monthly", "yearly", "custom")
UNITS = ("days", "weeks", "months")
MAX_ITER = 40000                       # protection (≈ 100 years of daily repetition)


def local_dt(d, t):
    """Date + wall-clock time -> valid datetime in Madrid (normalizes the daylight-saving jumps)."""
    naive = dt.datetime.combine(d, t)
    aware = naive.replace(tzinfo=TZ)
    return aware.astimezone(dt.timezone.utc).astimezone(TZ)


def norm_rep(rep):
    """Validates and normalizes a repetition. Raises ValueError if it is not valid."""
    rep = rep or {}
    freq = rep.get("freq", "once")
    if freq not in FREQS:
        raise ValueError("freq")
    if freq == "once":
        return {"freq": "once"}
    try:
        interval = int(rep.get("interval", 1))
    except Exception:
        raise ValueError("interval")
    if not 1 <= interval <= 365:
        raise ValueError("interval")
    until = rep.get("until") or None
    if until is not None:
        try:
            until = dt.date.fromisoformat(str(until)[:10]).isoformat()
        except Exception:
            raise ValueError("until")
    out = {"freq": freq, "interval": interval, "until": until}
    if freq == "custom":
        unit = rep.get("unit", "days")
        if unit not in UNITS:
            raise ValueError("unit")
        out["unit"] = unit
        if unit == "weeks":
            days = sorted({int(d) for d in (rep.get("days") or []) if 0 <= int(d) <= 6})
            out["days"] = days
    return out


def _add_months(d, n):
    m = d.month - 1 + n
    y, m = d.year + m // 12, m % 12 + 1
    last = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, m, min(d.day, last))


def occurrences(start, rep):
    """Generates, in order, the occurrences (tz-aware datetimes) of a reminder starting at `start` (aware, Madrid)."""
    rep = norm_rep(rep)
    freq, t = rep["freq"], start.timetz().replace(tzinfo=None)
    d0 = start.astimezone(TZ).date()
    until = dt.date.fromisoformat(rep["until"]) if rep.get("until") else None
    if freq == "once":
        yield local_dt(d0, t) if start.tzinfo is None else start
        return
    n = rep["interval"]
    unit = {"daily": "days", "weekly": "weeks", "monthly": "months", "yearly": "years"}.get(freq) or rep["unit"]
    days = rep.get("days") if freq == "custom" else None
    for k in range(MAX_ITER):
        if unit == "days":
            cands = [d0 + dt.timedelta(days=k * n)]
        elif unit == "weeks":
            monday = d0 - dt.timedelta(days=d0.weekday()) + dt.timedelta(weeks=k * n)
            cands = [monday + dt.timedelta(days=w) for w in (days or [d0.weekday()])]
        elif unit == "months":
            cands = [_add_months(d0, k * n)]
        else:   # years
            y = d0.year + k * n
            last = (dt.date(y + (d0.month == 12), d0.month % 12 + 1, 1) - dt.timedelta(days=1)).day
            cands = [dt.date(y, d0.month, min(d0.day, last))]
        for d in cands:
            if d < d0:
                continue
            if until and d > until:
                return
            yield local_dt(d, t)


def next_after(start, rep, after, inclusive=False):
    """First occurrence after `after` (or equal if inclusive). None if there are no more."""
    ref = after.astimezone(dt.timezone.utc)          # comparison in UTC: also correct inside the repeated October hour
    for o in occurrences(start, rep):
        ou = o.astimezone(dt.timezone.utc)
        if ou > ref or (inclusive and ou == ref):
            return o
    return None


def describe(rep):
    """Short text in Catalan: "Cada 2 dies · fins al 31/12/2026"."""
    rep = norm_rep(rep)
    f = rep["freq"]
    if f == "once":
        return "Una sola vegada"
    n = rep["interval"]
    if f == "custom":
        unit = rep["unit"]
        base = {"days": ("Cada dia", "Cada %d dies"), "weeks": ("Cada setmana", "Cada %d setmanes"), "months": ("Cada mes", "Cada %d mesos")}[unit]
        s = base[0] if n == 1 else base[1] % n
        if unit == "weeks" and rep.get("days"):
            nm = ["dl", "dt", "dc", "dj", "dv", "ds", "dg"]
            s += " (" + ", ".join(nm[d] for d in rep["days"]) + ")"
    else:
        s = {"daily": ("Cada dia", "Cada %d dies"), "weekly": ("Cada setmana", "Cada %d setmanes"),
             "monthly": ("Cada mes", "Cada %d mesos"), "yearly": ("Cada any", "Cada %d anys")}[f]
        s = s[0] if n == 1 else s[1] % n
    if rep.get("until"):
        y, m, d = rep["until"].split("-")
        s += " · fins al %s/%s/%s" % (d, m, y)
    return s
