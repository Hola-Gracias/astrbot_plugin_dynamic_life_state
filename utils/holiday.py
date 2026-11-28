from datetime import date

import holidays


def get_cn_holiday(day: date) -> str:
    calendar = holidays.country_holidays(
        "CN", years=day.year, observed=False, language="zh_CN"
    )
    return str(calendar.get(day) or "无")
