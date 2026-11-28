import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol, TypeVar
from zoneinfo import ZoneInfo

CHINA_TIMEZONE = ZoneInfo("Asia/Shanghai")
NATURAL_SLOT_RANGES = {
    "凌晨": (0, 360),
    "早上": (360, 540),
    "上午": (540, 720),
    "中午": (720, 840),
    "下午": (840, 1080),
    "傍晚": (1080, 1200),
    "晚上": (1200, 1380),
    "深夜": (1380, 1440),
}


class Clock(Protocol):
    def now(self) -> datetime:
        """Return the aware local time in Asia/Shanghai."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(CHINA_TIMEZONE)


class ClockRange(Protocol):
    start: str
    end: str


Range = TypeVar("Range", bound=ClockRange)


def sorted_disjoint(entries: Iterable[Range]) -> list[Range]:
    """Sort normalized HH:MM intervals and reject positive intersections.

    Args:
        entries: Entries whose endpoints have passed single-interval validation.

    Returns:
        Entries in chronological order.

    Raises:
        ValueError: Two intervals overlap.
    """
    ordered = sorted(entries, key=lambda entry: (entry.start, entry.end))
    for prev, current in zip(ordered, ordered[1:]):
        if prev.end > current.start:
            raise ValueError(
                f"时段重叠：{prev.start}-{prev.end} 与 {current.start}-{current.end}。"
            )
    return ordered


def iso_date(value: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value
    ):
        raise ValueError("日期格式错误，请使用 YYYY-MM-DD。")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("日期无效，请填写实际存在的日期。") from exc


def parse_clock_time(value: str, *, endpoint: bool = False) -> int:
    if endpoint and value == "24:00":
        return 1440
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value
    ):
        raise ValueError("时间格式错误，请使用 HH:MM（24:00 仅可作为结束时间）。")
    return int(value[:2]) * 60 + int(value[3:])


def clock_text(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


@dataclass(order=True, frozen=True, slots=True)
class TimeInterval:
    start: int
    end: int

    def __post_init__(self):
        if not 0 <= self.start < self.end <= 1440:
            raise ValueError("开始时间必须早于结束时间，时段不能跨天。")

    @classmethod
    def parse(cls, start: str, end: str) -> "TimeInterval":
        return cls(parse_clock_time(start), parse_clock_time(end, endpoint=True))

    def overlap(self, start: int, end: int) -> int:
        return max(0, min(self.end, end) - max(self.start, start))


def natural_slot_for_minute(minute: int) -> str:
    return natural_slot_for_interval(TimeInterval(minute, minute + 1))


def natural_slot_for_interval(interval: TimeInterval) -> str:
    return max(
        NATURAL_SLOT_RANGES,
        key=lambda name: interval.overlap(*NATURAL_SLOT_RANGES[name]),
    )
