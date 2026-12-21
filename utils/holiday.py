from datetime import date

import holidays

from .time_slot import DEFAULT_TIMEZONE

_COUNTRIES = {
    DEFAULT_TIMEZONE: "CN",
    "Asia/Tokyo": "JP",
    "Europe/London": "GB",
    "America/New_York": "US",
    "America/Los_Angeles": "US",
}


def get_holiday(day: date, timezone_name: str = DEFAULT_TIMEZONE) -> str:
    calendar = holidays.country_holidays(
        _COUNTRIES.get(timezone_name, "CN"),
        years=day.year,
        observed=False,
        language="zh_CN",
    )
    return str(calendar.get(day) or "无")


def get_cn_holiday(day: date) -> str:
    return get_holiday(day)
