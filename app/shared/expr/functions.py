import math
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

ERP_TIMEZONE = ZoneInfo("Asia/Jakarta")


def _today_in_tz() -> date:
    return datetime.now(ERP_TIMEZONE).date()


def _coerce_date(d: Any) -> date:
    if isinstance(d, str):
        return date.fromisoformat(d[:10])
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return _today_in_tz()


def TODAY() -> date:
    return _today_in_tz()


def DATEADD(n: int, d: Any) -> date:
    return _coerce_date(d) + timedelta(days=int(n))


def FDOM(d: Any) -> date:
    dt = _coerce_date(d)
    return date(dt.year, dt.month, 1)


def EDOM(d: Any) -> date:
    dt = _coerce_date(d)
    next_month = date(dt.year + 1, 1, 1) if dt.month == 12 else date(dt.year, dt.month + 1, 1)
    return next_month - timedelta(days=1)


def NOW() -> datetime:
    return datetime.now(ERP_TIMEZONE).replace(tzinfo=None)


def YEAR(d: Any) -> int:
    return _coerce_date(d).year


def MONTH(d: Any) -> int:
    return _coerce_date(d).month


def ISNA(x: Any, d: Any) -> Any:
    if x is None:
        return d
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return d
    if isinstance(x, str) and not x.strip():
        return d
    return x


MATH_FUNCS = {
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "max": max,
    "min": min,
}

HELPER_FUNCS = {
    "today": TODAY,
    "now": NOW,
    "dateadd": DATEADD,
    "fdom": FDOM,
    "edom": EDOM,
    "year": YEAR,
    "month": MONTH,
    "isna": ISNA,
}
