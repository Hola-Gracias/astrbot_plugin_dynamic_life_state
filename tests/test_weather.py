from datetime import date
from types import SimpleNamespace

import pytest
from astrbot_plugin_dynamic_life_state.utils.holiday import get_cn_holiday
from astrbot_plugin_dynamic_life_state.utils.time_slot import (
    NATURAL_SLOT_RANGES,
    TimeInterval,
)
from astrbot_plugin_dynamic_life_state.utils.weather import (
    find_outfit_conflicts,
    format_weather_prompt,
    generate_day_weather,
    weather_for_interval,
)


@pytest.mark.parametrize("month", range(1, 13))
def test_all_seasons(month):
    target = date(2026, month, 1)
    day = generate_day_weather(target)
    assert generate_day_weather(target) == day
    assert [s.time for s in day.slots] == list(NATURAL_SLOT_RANGES)
    assert day.season.month == month
    assert all(
        day.low <= s.temperature <= day.high and s.time in format_weather_prompt(day)
        for s in day.slots
    )


def test_weather_overlap_and_conflict():
    day = generate_day_weather(date(2026, 11, 27))
    assert weather_for_interval(day.slots[::-1], TimeInterval(525, 555)).time == "早上"
    entry = SimpleNamespace(outfit="短袖")
    assert find_outfit_conflicts([entry], day.season) == [(entry, "短袖")]


def test_holiday():
    assert "国庆" in get_cn_holiday(date(2026, 10, 1))
