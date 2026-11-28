import calendar
import datetime
import random
from dataclasses import dataclass
from typing import Protocol, TypeVar

from .time_slot import NATURAL_SLOT_RANGES, TimeInterval

NATURAL_SLOT_NAMES = tuple(NATURAL_SLOT_RANGES)


@dataclass(slots=True)
class WeatherSlot:
    """某个自然时段内的天气。

    time 必须来自 NATURAL_SLOT_RANGES 的自然时段名称；天气由插件内置
    季节模型生成，不依赖 LLM。
    """

    time: str
    condition: str
    temperature: int
    precipitation: str = "无"
    precipitation_probability: int = 0
    wind: str = ""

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
        if not isinstance(time, str) or time.strip() not in NATURAL_SLOT_RANGES:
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
        if not -50 <= temperature <= 60:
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
        return cls(
            time=time.strip(),
            condition=condition.strip()[:20],
            temperature=temperature,
            precipitation=precipitation.strip()[:20] or "无",
            precipitation_probability=max(0, min(100, probability)),
            wind=wind.strip()[:40],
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
    """一个自然月的季节与穿搭约束。"""

    month: int
    key: str
    label: str
    description: str
    outfit_guidance: str
    forbidden_keywords: tuple[str, ...]
    activity_guidance: str


_MONTH_GUIDES: dict[int, SeasonProfile] = {
    1: SeasonProfile(
        1,
        "winter",
        "隆冬",
        "一年中最冷的月份，严寒干燥，北方多风雪",
        "羽绒服、厚毛衣、保暖内衣、长裤、围巾、手套、帽子",
        ("短袖", "短裤", "凉鞋", "背心", "吊带", "露脐"),
        "户外活动尽量安排在中午前后，注意防寒防滑",
    ),
    2: SeasonProfile(
        2,
        "winter",
        "冬末",
        "冬季末尾，寒意仍在，气温缓慢回升",
        "羽绒服、厚外套、毛衣、长裤、围巾、手套",
        ("短袖", "短裤", "凉鞋", "背心", "吊带", "露脐"),
        "户外活动注意保暖，路面结冰时减少外出",
    ),
    3: SeasonProfile(
        3,
        "spring",
        "初春",
        "气温回升但乍暖还寒，多风，早晚仍冷",
        "厚外套、毛衣、长裤，早晚注意保暖",
        ("短袖", "短裤", "凉鞋", "背心", "吊带", "露脐"),
        "多风，注意防风；适合踏青但要备外套",
    ),
    4: SeasonProfile(
        4,
        "spring",
        "仲春",
        "春暖花开，昼夜温差较大，偶有春雨",
        "长袖衬衫、薄毛衣、风衣或夹克，早晚加外套",
        ("短裤", "凉鞋"),
        "适合户外活动，注意早晚温差",
    ),
    5: SeasonProfile(
        5,
        "spring",
        "暮春",
        "温暖舒适，日照增强，雨水增多",
        "短袖或薄长袖、薄长裤、裙子，早晚备薄外套",
        (),
        "适合户外活动，注意防晒和补水",
    ),
    6: SeasonProfile(
        6,
        "summer",
        "初夏",
        "天气转热，雷阵雨开始增多",
        "短袖、短裤、裙子、凉鞋，注意防晒",
        ("羽绒服", "厚毛衣", "毛呢大衣", "围巾", "手套", "雪地靴"),
        "避免正午暴晒，雷雨时转室内",
    ),
    7: SeasonProfile(
        7,
        "summer",
        "盛夏",
        "全年最热，闷热潮湿，强对流和雷阵雨频繁",
        "短袖、短裤、裙子、凉鞋，注意防晒",
        ("羽绒服", "厚毛衣", "毛呢大衣", "围巾", "手套", "雪地靴"),
        "避免高温时段长时间户外活动，注意防暑补水；雷雨时转室内",
    ),
    8: SeasonProfile(
        8,
        "summer",
        "夏末",
        "暑热未退，早晚开始转凉",
        "短袖、短裤、裙子，早晚备薄外套",
        ("羽绒服", "厚毛衣", "毛呢大衣", "围巾", "手套", "雪地靴"),
        "白天防暑，早晚可安排户外活动",
    ),
    9: SeasonProfile(
        9,
        "autumn",
        "初秋",
        "白天仍热，早晚转凉，空气逐渐干燥",
        "短袖搭配薄外套或长裤，早晚加衣",
        ("羽绒服", "厚毛衣", "毛呢大衣", "围巾", "手套", "雪地靴"),
        "适合户外活动，早晚添衣",
    ),
    10: SeasonProfile(
        10,
        "autumn",
        "仲秋",
        "秋高气爽，昼夜温差明显，天气转凉",
        "长袖、卫衣、薄毛衣、风衣",
        ("短袖", "短裤", "凉鞋"),
        "适合户外活动，注意补水防燥",
    ),
    11: SeasonProfile(
        11,
        "autumn",
        "深秋",
        "气温明显下降，早晚温差大，秋燥明显",
        "长袖、毛衣、卫衣、风衣或外套，可搭配围巾",
        ("短袖", "短裤", "凉鞋", "背心", "吊带", "露脐"),
        "适合户外活动但注意保暖；雨雪天带伞或转室内",
    ),
    12: SeasonProfile(
        12,
        "winter",
        "初冬",
        "天气转冷，北方可能出现初雪，注意保暖",
        "羽绒服、厚外套、毛衣、长裤、围巾、手套",
        ("短袖", "短裤", "凉鞋", "背心", "吊带", "露脐"),
        "户外活动缩短，注意防寒保暖和路面结冰",
    ),
}


@dataclass(slots=True)
class DayWeather:
    """一天逐时段的天气及季节上下文。"""

    date: str
    season: SeasonProfile
    summary: str
    slots: list[WeatherSlot]
    low: int
    high: int


def season_profile(month: int) -> SeasonProfile:
    """返回指定自然月的季节与穿搭约束。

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


def _slot_range_text(name: str) -> str:
    start, end = NATURAL_SLOT_RANGES[name]
    return f"{start // 60:02d}:{start % 60:02d}-{end // 60:02d}:{end % 60:02d}"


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
            WeatherSlot(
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
) -> DayWeather:
    """把时段列表组装成完整的一天天气。

    Args:
        target_date: 目标自然日期。
        slots: 至少包含一个天气时段；缺失的自然时段会用默认天气补齐。

    Returns:
        带季节、摘要和温度范围的完整天气。
    """
    # Fill missing slots from the deterministic forecast in natural-slot order.
    defaults = {slot.time: slot for slot in _default_weather_slots(target_date)}
    for item in slots:
        defaults[item.time] = item
    ordered = [defaults[name] for name in NATURAL_SLOT_NAMES]
    low_actual = min(slot.temperature for slot in ordered)
    high_actual = max(slot.temperature for slot in ordered)
    morning = next(slot.condition for slot in ordered if slot.time == "早上")
    afternoon = next(slot.condition for slot in ordered if slot.time == "下午")
    transition = morning if morning == afternoon else f"{morning}转{afternoon}"
    wind = next((slot.wind for slot in ordered if slot.wind), "")
    summary = f"{transition}，{low_actual}~{high_actual}℃"
    if wind:
        summary += f"，{wind}"
    return DayWeather(
        date=target_date.isoformat(),
        season=season_profile(target_date.month),
        summary=summary,
        slots=ordered,
        low=low_actual,
        high=high_actual,
    )


def generate_day_weather(
    target_date: datetime.date,
    override_slots: list[WeatherSlot] | None = None,
) -> DayWeather:
    """生成或组装某一天的逐时段天气。

    没有手动覆写时使用内置季节模型；有覆写时优先使用覆写值，缺失的
    时段用默认天气补齐。同一天相同输入会得到相同结果。

    Args:
        target_date: 目标自然日期。
        override_slots: 可选的逐时段天气覆写。

    Returns:
        一整天的逐时段天气。
    """
    return _assemble_day_weather(target_date, override_slots or [])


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


def format_weather_prompt(weather: DayWeather) -> str:
    """格式化注入到日程生成提示词中的逐时段天气。

    Args:
        weather: 一天天气。

    Returns:
        可直接拼接到提示词中的天气文本。
    """
    lines = [
        f"今日天气概览：{weather.summary}",
        "逐时段天气（日程必须与对应时段天气一致）：",
    ]
    for slot in weather.slots:
        lines.append(
            f"- {slot.time}（{_slot_range_text(slot.time)}）："
            f"{format_weather_detail(slot)}"
        )
    return "\n".join(lines)


def format_season_prompt(weather: DayWeather) -> str:
    """格式化注入到提示词中的季节、气温和穿搭约束。

    Args:
        weather: 一天天气。

    Returns:
        可直接拼接到提示词中的季节约束文本。
    """
    season = weather.season
    lines = [
        f"当前季节：{season.label}（{season.month}月，温带季风气候）",
        f"季节特征：{season.description}",
        f"今日实际气温：{weather.low}~{weather.high}℃",
        f"穿搭要求：{season.outfit_guidance}",
    ]
    if season.forbidden_keywords:
        lines.append(
            "禁止出现以下与季节不符的穿搭："
            + "、".join(season.forbidden_keywords)
            + "。"
        )
    lines.append(f"天气与日程联动要求：{season.activity_guidance}")
    return "\n".join(lines)


def weather_for_interval(
    slots: list[WeatherSlot], interval: TimeInterval
) -> WeatherSlot | None:
    by_name = {slot.time: slot for slot in slots}
    names = [
        name
        for name, bounds in NATURAL_SLOT_RANGES.items()
        if name in by_name and interval.overlap(*bounds)
    ]
    if not names:
        return None
    return by_name[max(names, key=lambda n: interval.overlap(*NATURAL_SLOT_RANGES[n]))]


class HasOutfit(Protocol):
    @property
    def outfit(self) -> str: ...


Entry = TypeVar("Entry", bound=HasOutfit)


def find_outfit_conflicts(
    entries: list[Entry],
    season: SeasonProfile,
) -> list[tuple[Entry, str]]:
    """查找与季节明显冲突的穿搭关键词。

    Args:
        entries: 生成的时间线条目。
        season: 当前季节点。

    Returns:
        冲突条目和命中的关键词列表。
    """
    conflicts: list[tuple[Entry, str]] = []
    for entry in entries:
        for keyword in season.forbidden_keywords:
            if keyword in entry.outfit:
                conflicts.append((entry, keyword))
                break
    return conflicts
