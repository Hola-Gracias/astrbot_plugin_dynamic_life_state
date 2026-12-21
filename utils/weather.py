import calendar
import datetime
import random
import re
from dataclasses import dataclass
from typing import Protocol, TypeVar

from .time_slot import NATURAL_SLOT_RANGES, clock_text

NATURAL_SLOT_NAMES = tuple(NATURAL_SLOT_RANGES)
FORECAST_SLOT_RANGES = {
    clock_text(hour): (hour, hour + 180) for hour in range(0, 1440, 180)
}
WEATHER_SLOT_RANGES = NATURAL_SLOT_RANGES | FORECAST_SLOT_RANGES
WEATHER_LIMITS = {"temperature_min": -50, "temperature_max": 60, "wind": 40}


@dataclass(slots=True)
class WeatherSlot:
    """某个自然时段内的天气。

    time 是自然时段名称或预报的起始钟点。
    """

    time: str
    condition: str
    temperature: int
    start: str
    end: str
    precipitation: str = "无"
    precipitation_probability: int = 0
    wind: str = ""

    @classmethod
    def at(
        cls, time: str, condition: str, temperature: int, **details
    ) -> "WeatherSlot":
        start, end = WEATHER_SLOT_RANGES[time]
        return cls(
            time,
            condition,
            temperature,
            start=clock_text(start),
            end=clock_text(end),
            **details,
        )

    @classmethod
    def from_dict(cls, data: object) -> "WeatherSlot | None":
        """从持久化数据或接口数据创建天气时段。

        Args:
            data: 原始天气时段映射。

        Returns:
            规范化后的天气时段；字段无效时返回 None。
        """
        if not isinstance(data, dict):
            return None
        time = data.get("time")
        if not isinstance(time, str) or time.strip() not in WEATHER_SLOT_RANGES:
            return None
        condition = data.get("condition")
        if not isinstance(condition, str) or not condition.strip():
            return None
        raw_temperature = data.get("temperature")
        if isinstance(raw_temperature, bool):
            return None
        try:
            temperature = int(raw_temperature)
        except (TypeError, ValueError):
            return None
        if (
            not WEATHER_LIMITS["temperature_min"]
            <= temperature
            <= WEATHER_LIMITS["temperature_max"]
        ):
            return None
        precipitation = data.get("precipitation", "无")
        if not isinstance(precipitation, str):
            precipitation = "无"
        raw_probability = data.get("precipitation_probability", 0)
        if isinstance(raw_probability, bool):
            raw_probability = 0
        try:
            probability = int(raw_probability)
        except (TypeError, ValueError):
            probability = 0
        wind = data.get("wind", "")
        if not isinstance(wind, str):
            wind = ""
        return cls.at(
            time=time.strip(),
            condition=condition.strip()[:20],
            temperature=temperature,
            precipitation=precipitation.strip()[:20] or "无",
            precipitation_probability=max(0, min(100, probability)),
            wind=wind.strip()[: WEATHER_LIMITS["wind"]],
        )

    def to_dict(self) -> dict:
        """序列化为 JSON 兼容映射。

        Returns:
            扁平的天气时段映射。
        """
        return {
            "time": self.time,
            "condition": self.condition,
            "temperature": self.temperature,
            "precipitation": self.precipitation,
            "precipitation_probability": self.precipitation_probability,
            "wind": self.wind,
        }


CONDITION_ICONS: dict[str, str] = {
    "雷阵雨": "⛈️",
    "阵雨": "🌦️",
    "小雨": "🌦️",
    "中雨": "🌧️",
    "大雨": "🌧️",
    "小雪": "🌨️",
    "中雪": "❄️",
    "大雪": "❄️",
    "雾": "🌫️",
    "霾": "😷",
    "晴": "☀️",
    "多云": "⛅",
    "阴": "☁️",
}

# Interpolate daily lows and highs between the beginning and end of each month.
_MONTH_TEMPS: dict[int, tuple[int, int, int, int]] = {
    1: (-8, -6, 2, 4),
    2: (-5, -1, 5, 9),
    3: (1, 7, 11, 17),
    4: (8, 13, 19, 24),
    5: (14, 18, 25, 29),
    6: (19, 22, 30, 32),
    7: (23, 24, 33, 34),
    8: (22, 21, 33, 30),
    9: (17, 13, 27, 23),
    10: (10, 6, 20, 15),
    11: (6, 1, 15, 9),
    12: (-2, -7, 7, 3),
}

_MONTH_RAIN_CHANCE: dict[int, float] = {
    1: 0.10,
    2: 0.12,
    3: 0.20,
    4: 0.26,
    5: 0.30,
    6: 0.38,
    7: 0.44,
    8: 0.38,
    9: 0.26,
    10: 0.18,
    11: 0.14,
    12: 0.10,
}

_MONTH_CLOUD_CHANCE: dict[int, float] = {
    1: 0.48,
    2: 0.46,
    3: 0.42,
    4: 0.38,
    5: 0.34,
    6: 0.30,
    7: 0.26,
    8: 0.28,
    9: 0.32,
    10: 0.38,
    11: 0.44,
    12: 0.48,
}

_SLOT_TEMP_FACTORS: dict[str, float] = {
    "凌晨": 0.0,
    "早上": 0.25,
    "上午": 0.65,
    "中午": 0.95,
    "下午": 1.0,
    "傍晚": 0.55,
    "晚上": 0.3,
    "深夜": 0.1,
}

_WIND_DIRECTIONS = ("北", "东北", "东", "东南", "南", "西南", "西", "西北")


@dataclass(frozen=True, slots=True)
class SeasonProfile:
    """Calendar labels for display only."""

    month: int
    key: str
    label: str


_MONTH_GUIDES = {
    1: SeasonProfile(1, "winter", "隆冬"),
    2: SeasonProfile(2, "winter", "冬末"),
    3: SeasonProfile(3, "spring", "初春"),
    4: SeasonProfile(4, "spring", "仲春"),
    5: SeasonProfile(5, "spring", "暮春"),
    6: SeasonProfile(6, "summer", "初夏"),
    7: SeasonProfile(7, "summer", "盛夏"),
    8: SeasonProfile(8, "summer", "夏末"),
    9: SeasonProfile(9, "autumn", "初秋"),
    10: SeasonProfile(10, "autumn", "仲秋"),
    11: SeasonProfile(11, "autumn", "深秋"),
    12: SeasonProfile(12, "winter", "初冬"),
}


@dataclass(slots=True)
class DayWeather:
    """一天逐时段的天气及季节上下文。"""

    date: str
    season: SeasonProfile | None
    summary: str
    slots: list[WeatherSlot]
    low: int | None
    high: int | None
    source: str
    place: str = ""
    captured_at: str = ""

    @classmethod
    def without_weather(cls, day: datetime.date) -> "DayWeather":
        return cls(day.isoformat(), None, "", [], None, None, "none")

    @property
    def season_label(self) -> str:
        return self.season.label if self.season else ""

    @property
    def is_forecast(self) -> bool:
        return self.source == "forecast"


def season_profile(month: int) -> SeasonProfile:
    """Return the display label for a calendar month.

    Args:
        month: 自然月，1 到 12。

    Returns:
        对应月份的季节点。

    Raises:
        ValueError: 月份不在 1 到 12 之间。
    """
    if not 1 <= month <= 12:
        raise ValueError("month must be between 1 and 12")
    return _MONTH_GUIDES[month]


def condition_icon(condition: str) -> str:
    """返回天气现象对应的图标。

    Args:
        condition: 天气现象文本，例如“小雨”。

    Returns:
        匹配的 emoji 图标；无法匹配时返回通用天气图标。
    """
    value = str(condition or "").strip()
    for key, icon in CONDITION_ICONS.items():
        if key in value:
            return icon
    return "🌡️"


def _lerp(start: int, end: int, ratio: float) -> float:
    return start + (end - start) * ratio


def _choose_rain_condition(rng: random.Random, month: int) -> str:
    if month in (6, 7, 8) and rng.random() < 0.18:
        return "雷阵雨"
    roll = rng.random()
    if roll < 0.55:
        return "小雨"
    if roll < 0.85:
        return "中雨"
    return "大雨"


def _choose_snow_condition(rng: random.Random) -> str:
    roll = rng.random()
    if roll < 0.6:
        return "小雪"
    if roll < 0.9:
        return "中雪"
    return "大雪"


def _daily_wind(rng: random.Random, *, wet: bool, month: int) -> str:
    direction = rng.choice(_WIND_DIRECTIONS)
    level = rng.randint(1, 3)
    if wet:
        level += 1
    if month in (11, 12, 1, 2) and rng.random() < 0.35:
        level += 1
    return f"{direction}风 {max(1, min(5, level))}级"


def _default_weather_slots(target_date: datetime.date) -> list[WeatherSlot]:
    """按日期和自然月生成确定性的默认天气时段。

    Args:
        target_date: 目标自然日期。

    Returns:
        8 个自然时段的默认天气。
    """
    month = target_date.month
    days_in_month = calendar.monthrange(target_date.year, month)[1]
    ratio = (target_date.day - 1) / max(1, days_in_month - 1)
    low_start, low_end, high_start, high_end = _MONTH_TEMPS[month]
    base_low = _lerp(low_start, low_end, ratio)
    base_high = _lerp(high_start, high_end, ratio)

    rng = random.Random(target_date.toordinal() * 2654435761 + 1013904223)
    anomaly = rng.uniform(-2.5, 2.5)
    low = round(base_low + anomaly)
    high = round(base_high + anomaly)
    if high - low < 4:
        high = low + 4

    wet = rng.random() < _MONTH_RAIN_CHANCE[month]
    snow = wet and (high <= 3 or (low <= 0 and month in (11, 12, 1, 2, 3)))
    wet_condition = ""
    if wet:
        wet_condition = (
            _choose_snow_condition(rng) if snow else _choose_rain_condition(rng, month)
        )

    wet_slots: set[str] = set()
    if wet:
        if wet_condition == "雷阵雨":
            start = rng.randint(3, 5)
            length = rng.randint(1, 3)
        else:
            start = rng.randint(0, 4)
            length = rng.randint(2, 5)
            if wet_condition in ("大雨", "大雪"):
                length = min(7, length + 2)
        for index in range(start, min(len(NATURAL_SLOT_NAMES), start + length)):
            wet_slots.add(NATURAL_SLOT_NAMES[index])

    cloud_roll = rng.random()
    if cloud_roll < _MONTH_CLOUD_CHANCE[month]:
        dry_condition = "阴" if rng.random() < 0.35 else "多云"
    else:
        dry_condition = "晴"

    fog_slots: set[str] = set()
    if not wet and month in (9, 10, 11, 12, 1, 2) and rng.random() < 0.12:
        fog_slots = {"凌晨", "早上"}

    wind = _daily_wind(rng, wet=wet, month=month)
    slots: list[WeatherSlot] = []
    for name in NATURAL_SLOT_NAMES:
        if name in wet_slots:
            condition = wet_condition
        elif name in fog_slots:
            condition = "雾"
        else:
            condition = dry_condition

        temperature = round(low + (high - low) * _SLOT_TEMP_FACTORS[name])
        if name in wet_slots:
            temperature -= 1
        if name in fog_slots:
            temperature -= 1

        if name in wet_slots:
            precipitation = wet_condition
            probability = rng.randint(65, 95)
        elif name in fog_slots:
            precipitation = "无"
            probability = 10
        elif condition in ("阴", "多云"):
            precipitation = "无"
            probability = rng.randint(10, 35)
        else:
            precipitation = "无"
            probability = rng.randint(0, 10)

        slots.append(
            WeatherSlot.at(
                time=name,
                condition=condition,
                temperature=temperature,
                precipitation=precipitation,
                precipitation_probability=probability,
                wind=wind,
            )
        )

    return slots


def _assemble_day_weather(
    target_date: datetime.date,
    slots: list[WeatherSlot],
    source: str,
    latitude: float | None = None,
) -> DayWeather:
    """把时段列表组装成完整的一天天气。

    Args:
        target_date: 目标自然日期。
        slots: 至少包含一个天气时段；缺失的自然时段会用默认天气补齐。

    Returns:
        带季节、摘要和温度范围的完整天气。
    """
    if source == "forecast":
        ordered = sorted(slots, key=lambda slot: slot.time)
    else:
        defaults = {slot.time: slot for slot in _default_weather_slots(target_date)}
        defaults.update((slot.time, slot) for slot in slots)
        ordered = [defaults[name] for name in NATURAL_SLOT_NAMES]
    low_actual = min(slot.temperature for slot in ordered)
    high_actual = max(slot.temperature for slot in ordered)
    morning = weather_at(ordered, 6 * 60)
    afternoon = weather_at(ordered, 14 * 60)
    morning = morning.condition if morning else ordered[0].condition
    afternoon = afternoon.condition if afternoon else ordered[-1].condition
    transition = morning if morning == afternoon else f"{morning}转{afternoon}"
    wind = next((slot.wind for slot in ordered if slot.wind), "")
    summary = f"{transition}，{low_actual}~{high_actual}℃"
    if wind:
        summary += f"，{wind}"
    month = target_date.month
    if latitude is not None and latitude < 0:
        month = (month + 5) % 12 + 1
    return DayWeather(
        date=target_date.isoformat(),
        season=season_profile(month),
        summary=summary,
        slots=ordered,
        low=low_actual,
        high=high_actual,
        source=source,
    )


def generate_day_weather(
    target_date: datetime.date,
    override_slots: list[WeatherSlot] | None = None,
    *,
    source: str = "generated",
    latitude: float | None = None,
) -> DayWeather:
    """生成或组装某一天的逐时段天气。

    没有手动覆写时使用内置季节模型；有覆写时优先使用覆写值，缺失的
    时段用默认天气补齐。同一天相同输入会得到相同结果。

    Args:
        target_date: 目标自然日期。
        override_slots: 手动天气覆写或完整的三小时预报。

    Returns:
        一整天的逐时段天气。
    """
    return _assemble_day_weather(target_date, override_slots or [], source, latitude)


def format_weather_detail(slot: WeatherSlot) -> str:
    """格式化单个天气时段的详情。

    Args:
        slot: 天气时段。

    Returns:
        人类可读的天气详情。
    """
    parts = [slot.condition, f"{slot.temperature}℃"]
    if slot.precipitation and slot.precipitation != "无":
        parts.append(f"降水 {slot.precipitation} {slot.precipitation_probability}%")
    elif slot.precipitation_probability > 0:
        parts.append(f"降水概率 {slot.precipitation_probability}%")
    if slot.wind:
        parts.append(slot.wind)
    return "，".join(parts)


def format_weather_slots(weather: DayWeather) -> str:
    """Render observations without the daily summary or scheduling instructions."""
    lines = []
    for slot in weather.slots:
        time_range = f"{slot.start}-{slot.end}"
        label = time_range if weather.is_forecast else f"{slot.time}（{time_range}）"
        lines.append(f"- {label}：{format_weather_detail(slot)}")
    return "\n".join(lines)


def format_weather_prompt(weather: DayWeather) -> str:
    return (
        f"今日天气概览：{weather.summary}\n"
        "逐时段天气（日程必须与对应时段天气一致）：\n" + format_weather_slots(weather)
    )


def _outfit_rules(weather: DayWeather) -> tuple[str, tuple[str, ...]]:
    if weather.high is None or weather.low is None:
        return "", ()
    if weather.high <= 8:
        return "注意保暖，可选羽绒服、厚外套、毛衣和长裤。", (
            "短袖",
            "短裤",
            "凉鞋",
            "背心",
            "吊带",
            "露脐",
        )
    if weather.high <= 16:
        return "可选外套、毛衣、卫衣和长裤，早晚注意保暖。", ()
    if weather.low >= 22 or weather.high >= 28:
        return "穿着清爽透气，注意防晒。", (
            "羽绒服",
            "厚毛衣",
            "毛呢大衣",
            "围巾",
            "手套",
            "雪地靴",
        )
    return "按各时段气温灵活叠穿，可选长袖或短袖搭薄外套。", ()


def format_season_prompt(weather: DayWeather) -> str:
    """Derive clothing and activity guidance from the day's observations."""
    if weather.low is None or weather.high is None:
        return ""
    guidance, forbidden = _outfit_rules(weather)
    lines = [
        f"今日实际气温：{weather.low}~{weather.high}℃",
        f"穿搭要求：{guidance}",
    ]
    if forbidden:
        lines.append("禁止出现以下与气温不符的穿搭：" + "、".join(forbidden) + "。")
    conditions = " ".join(f"{s.condition} {s.precipitation}" for s in weather.slots)
    activities = []
    if "雨" in conditions:
        activities.append("下雨时外出带伞")
    if "雷" in conditions:
        activities.append("雷雨时优先安排室内活动")
    if "雪" in conditions:
        activities.append("降雪时注意防滑")
    if weather.high >= 32:
        activities.append("高温时段注意防暑补水")
    if weather.low <= 0:
        activities.append("低温时段注意防寒防滑")
    if any(
        int(level) >= 5
        for s in weather.slots
        for level in re.findall(r"(\d+)\s*级", s.wind)
    ):
        activities.append("大风时减少户外活动")
    if activities:
        lines.append("活动建议：" + "；".join(activities) + "。")
    return "\n".join(lines)


def weather_at(slots: list[WeatherSlot], minute: int) -> WeatherSlot | None:
    """Find the weather covering a minute of the local day.

    Args:
        slots: A daily weather snapshot in either supported time grid.
        minute: The minute of the local day.

    Returns:
        The weather covering that minute, if present.
    """
    current = clock_text(minute)
    for slot in slots:
        if slot.start <= current < slot.end:
            return slot
    return None


class HasOutfit(Protocol):
    @property
    def outfit(self) -> str: ...


Entry = TypeVar("Entry", bound=HasOutfit)


def find_outfit_conflicts(
    entries: list[Entry],
    weather: DayWeather,
) -> list[tuple[Entry, str]]:
    """Use the same temperature restrictions as the generation prompt."""
    _, forbidden = _outfit_rules(weather)
    conflicts: list[tuple[Entry, str]] = []
    for entry in entries:
        for keyword in forbidden:
            if keyword in entry.outfit:
                conflicts.append((entry, keyword))
                break
    return conflicts
