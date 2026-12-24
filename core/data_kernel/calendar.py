# -*- coding: utf-8 -*-
"""独立 A 股交易日历：交易日定义不依赖任何待验收行情缓存。"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta
import json
from pathlib import Path


class CalendarError(ValueError):
    pass


class TradingCalendar:
    def __init__(self, config_path: Path | None = None):
        self.config_path = Path(config_path or Path(__file__).with_name("trading_calendar.json"))
        try:
            payload = json.loads(self.config_path.read_text(encoding="utf-8"))
            if int(payload.get("schema") or 0) != 1 or payload.get("market") != "SSE":
                raise ValueError("unsupported_calendar")
            self.closed = {date.fromisoformat(str(x)) for x in payload.get("closed_weekdays") or []}
            self.years = {int(x) for x in payload.get("years") or []}
            if not self.years:
                raise ValueError("calendar_years_missing")
            self.source = str(payload["source"])
            self.verified_at = str(payload["verified_at"])
        except Exception as exc:
            raise CalendarError(f"trading_calendar_unavailable:{exc}") from exc

    def is_trading_day(self, day) -> bool:
        d = self._date(day)
        if d.year not in self.years:
            raise CalendarError(f"calendar_year_unverified:{d.year}")
        return d.weekday() < 5 and d not in self.closed

    def require_trading_day(self, day) -> date:
        d = self._date(day)
        if not self.is_trading_day(d):
            raise CalendarError(f"not_trading_day:{d.isoformat()}")
        return d

    def previous(self, day, include: bool = False) -> date:
        d = self._date(day) if include else self._date(day) - timedelta(days=1)
        for _ in range(45):
            if self.is_trading_day(d):
                return d
            d -= timedelta(days=1)
        raise CalendarError("no_trading_day_in_45_day_window")

    def latest_completed(self, now=None, close_time: dtime = dtime(15, 0)) -> date:
        now = now or datetime.now()
        candidate = now.date()
        if self.is_trading_day(candidate) and now.time() >= close_time:
            return candidate
        return self.previous(candidate, include=False)

    def resolve(self, as_of=None, now=None, require_eod: bool = True) -> dict:
        """显式日期只接受已登记交易日；生产默认日来自独立日历而非行情文件。"""
        try:
            if as_of:
                d = self.require_trading_day(str(as_of)[:10])
                source = "explicit_date+sse_calendar"
            elif require_eod:
                d = self.latest_completed(now)
                source = "sse_calendar:latest_completed"
            else:
                now = now or datetime.now()
                d = now.date() if self.is_trading_day(now.date()) else self.previous(now.date())
                source = "sse_calendar:latest_session"
            return {"as_of": d, "calendar_verified": True,
                    "calendar_source": source, "calendar_path": str(self.config_path),
                    "calendar_reason": None}
        except Exception as exc:
            fallback = self._date(as_of) if as_of else (now or datetime.now()).date()
            return {"as_of": fallback, "calendar_verified": False,
                    "calendar_source": "calendar_unverified",
                    "calendar_path": str(self.config_path),
                    "calendar_reason": str(exc)[:300]}

    @staticmethod
    def _date(day) -> date:
        if isinstance(day, datetime):
            return day.date()
        if isinstance(day, date):
            return day
        return date.fromisoformat(str(day)[:10])


_DEFAULT = None


def get_calendar() -> TradingCalendar:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = TradingCalendar()
    return _DEFAULT
