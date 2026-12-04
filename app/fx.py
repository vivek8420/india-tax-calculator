"""USD -> INR conversion using SBI TT buying rates stored locally."""
import bisect
import calendar
from datetime import date, timedelta

RULE_LAST_DAY_PREV_MONTH = "last_day_prev_month"   # Rule 115 / Rule 206 default
RULE_ON_DATE = "on_date"

MAX_LOOKBACK_DAYS = 10  # bank holidays / weekends: use the nearest earlier published rate


def to_date(s) -> date:
    if isinstance(s, date):
        return s
    return date.fromisoformat(str(s)[:10])


def last_day_prev_month(d: date) -> date:
    first = d.replace(day=1)
    return first - timedelta(days=1)


def add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


class FxTable:
    def __init__(self, rates: dict, fallback: float | None = None):
        # rates: {"YYYY-MM-DD": float}
        self._dates = sorted(rates)
        self._rates = rates
        self.fallback = fallback

    def target_date(self, d, rule: str) -> date:
        d = to_date(d)
        return last_day_prev_month(d) if rule == RULE_LAST_DAY_PREV_MONTH else d

    def lookup(self, d, rule: str = RULE_LAST_DAY_PREV_MONTH):
        """Return dict(rate, rate_date, target_date, source, warning)."""
        target = self.target_date(d, rule)
        key = target.isoformat()
        i = bisect.bisect_right(self._dates, key) - 1
        if i >= 0:
            found = self._dates[i]
            gap = (target - date.fromisoformat(found)).days
            if gap <= MAX_LOOKBACK_DAYS:
                return {"rate": self._rates[found], "rate_date": found, "target_date": key,
                        "source": "table", "warning": None}
        if self.fallback:
            return {"rate": self.fallback, "rate_date": None, "target_date": key, "source": "fallback",
                    "warning": f"No SBI TT buying rate for {key}; using fallback {self.fallback}"}
        return {"rate": 0.0, "rate_date": None, "target_date": key, "source": "missing",
                "warning": f"No SBI TT buying rate for {key} and no fallback set"}
