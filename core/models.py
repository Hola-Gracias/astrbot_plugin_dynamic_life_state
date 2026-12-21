from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from typing import Protocol

from ..utils.time_slot import Clock as Clock
from ..utils.time_slot import TimeInterval, resolve_timezone, sorted_disjoint
from ..utils.weather import DayWeather as DayWeather
from ..utils.weather import SeasonProfile as SeasonProfile
from ..utils.weather import WeatherSlot
from ..utils.weather_forecast import valid_coordinates

SCHEMA_VERSION = 2
MAX_HISTORY_REFERENCE_DAYS = 7
DEFAULT_HISTORY_RETENTION_DAYS = 7
MAX_ACTIVE_PLANS = 5
MAX_ARCHIVED_PLANS = 50
LIMITS = {
    "weather_place": 80,
    "title": 50,
    "detail": 300,
    "customization": 2000,
    "short_text": 200,
    "long_text": 4000,
}
OPTIONAL_TIMELINE_FIELDS = {
    "location": {"label": "地点", "icon": "📍"},
    "mood": {"label": "状态", "icon": "🙂"},
    "note": {"label": "备注", "icon": "🗒️"},
}
TIME_SCOPES = ("current", "prev_current", "current_next", "prev_current_next", "full")
CONTENT_FIELDS = (
    "season",
    "holiday",
    "long_term_plans",
    "schedule_summary",
    "style_summary",
    "weather",
    "outfit",
    *OPTIONAL_TIMELINE_FIELDS,
)
ContentScope = frozenset[str]
SESSION_LIST_MODES = {"whitelist": "白名单", "blacklist": "黑名单", "none": "全部启用"}
INJECTION_MODES = {
    "extra_user_content_parts": "临时用户上下文",
    "fake_tool_call": "伪造工具调用",
}
WEATHER_MODES = {
    "simulated": "自动模拟",
    "forecast": "真实城市",
    "disabled": "不使用天气",
}
FALLBACK_POLICIES = {"none": "不使用天气", "simulated": "回退模拟天气"}


def normalize_forecast_settings(settings: object, previous: dict | None = None) -> dict:
    """Validate the shared settings format used by the API and stored documents."""
    if not isinstance(settings, dict):
        raise ValueError("天气设置无效。")
    if "mode" in settings:
        mode = settings["mode"]
    elif isinstance(settings.get("enabled"), bool):
        mode = "forecast" if settings["enabled"] else "simulated"
    else:
        raise ValueError("请选择天气模式。")
    if not isinstance(mode, str) or mode not in WEATHER_MODES:
        raise ValueError("天气模式无效。")
    policy = settings.get(
        "fallback_policy", previous["fallback_policy"] if previous else "none"
    )
    if not isinstance(policy, str) or policy not in FALLBACK_POLICIES:
        raise ValueError("真实天气获取失败时的处理方式无效。")
    place = settings.get("place", "")
    if not isinstance(place, str) or len(place.strip()) > LIMITS["weather_place"]:
        raise ValueError(f"地点须为不超过 {LIMITS['weather_place']} 字的文本。")
    place = place.strip()
    if mode == "forecast" and not place:
        raise ValueError("使用真实天气时请输入地点，例如重庆或东京。")
    # API clients may change the query, but only persisted coordinates are trusted.
    cache = settings if previous is None else previous
    lat, lon = cache.get("latitude"), cache.get("longitude")
    resolved = cache.get("resolved_place", "")
    if (
        mode != "forecast"
        or cache.get("place", "").strip() != place
        or not valid_coordinates(lat, lon)
    ):
        lat, lon, resolved = None, None, ""
    return {
        "enabled": mode == "forecast",
        "place": place,
        "mode": mode,
        "fallback_policy": policy,
        "latitude": lat,
        "longitude": lon,
        "resolved_place": resolved if isinstance(resolved, str) else "",
    }


class RuntimePorts(Protocol):
    def save_config(self) -> None: ...
    async def complete(self, provider_id: str, prompt: str, session_id: str) -> str: ...
    async def persona(self, persona_id: str) -> str: ...


class Logger(Protocol):
    def warning(self, message: str) -> None: ...
    def error(self, message: str) -> None: ...
    def debug(self, message: str) -> None: ...


@dataclass(frozen=True)
class PluginConfig:
    timezone: str
    session_list_mode: str
    session_list: tuple[str, ...]
    history_reference_days: int
    history_retention_days: int | None
    llm_provider_id: str
    persona_id: str
    injection_mode: str
    injection_time_scope: str
    injection_content_fields: ContentScope
    debug_mode: bool

    @classmethod
    def from_mapping(cls, config: Mapping) -> PluginConfig:
        fields = config.get("injection_content_fields", list(CONTENT_FIELDS))
        if isinstance(fields, dict):
            fields = [k for k, enabled in fields.items() if enabled is True]
        if not isinstance(fields, list):
            fields = list(CONTENT_FIELDS)
        sessions = config.get("session_list")
        try:
            history_days = int(config.get("history_reference_days", 3))
        except (TypeError, ValueError, OverflowError):
            history_days = 3
        history_days = max(0, min(MAX_HISTORY_REFERENCE_DAYS, history_days))
        retention_days = config.get(
            "history_retention_days", DEFAULT_HISTORY_RETENTION_DAYS
        )
        if type(retention_days) is not int or retention_days < -1:
            retention_days = None
        elif retention_days >= 0:
            retention_days = max(retention_days, history_days)
        scope = config.get("injection_time_scope")
        return cls(
            resolve_timezone(config.get("timezone"))[0],
            config.get("session_list_mode", "whitelist"),
            tuple(sessions) if isinstance(sessions, (list, tuple)) else (),
            history_days,
            retention_days,
            config.get("llm_provider_id", ""),
            config.get("persona_id", ""),
            config.get("injection_mode", "extra_user_content_parts"),
            scope if scope in TIME_SCOPES else "current",
            frozenset(k for k in CONTENT_FIELDS if k in fields),
            bool(config.get("debug_mode")),
        )

    def session_enabled(self, origin: str) -> bool:
        if self.session_list_mode == "none":
            return True
        if self.session_list_mode == "blacklist":
            return origin not in self.session_list
        return origin in self.session_list


@dataclass(slots=True)
class TimelineEntry:
    start: str
    end: str
    schedule: str
    outfit: str
    extra_fields: dict[str, str] = field(default_factory=dict)

    @property
    def interval(self) -> TimeInterval:
        return TimeInterval.parse(self.start, self.end)

    @classmethod
    def from_dict(cls, data: dict) -> TimelineEntry:
        if not isinstance(data, dict):
            raise ValueError("时间线条目必须是对象。")
        values = []
        for key in ("start", "end", "schedule", "outfit"):
            value = data.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"时间线缺少非空字符串 {key}。")
            values.append(value.strip())
        TimeInterval.parse(*values[:2])
        return cls(*values, data)

    def __post_init__(self):
        self.extra_fields = {
            key: value.strip()
            for key in OPTIONAL_TIMELINE_FIELDS
            if isinstance(value := self.extra_fields.get(key), str) and value.strip()
        }

    def to_dict(self) -> dict:
        return {
            "start": self.start,
            "end": self.end,
            "schedule": self.schedule,
            "outfit": self.outfit,
            **self.extra_fields,
        }


def parse_timeline(rows: list) -> list[TimelineEntry]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("时间线至少需要一个时段。")
    return sorted_disjoint(TimelineEntry.from_dict(item) for item in rows)


@dataclass(slots=True)
class PlanSnapshot:
    id: str
    title: str
    detail: str
    start_date: str
    end_date: str


@dataclass(slots=True)
class Plan(PlanSnapshot):
    enabled: bool
    status: str
    created_at: str
    updated_at: str

    def effective(self, day: str) -> bool:
        return (
            self.enabled
            and self.status == "active"
            and self.start_date <= day
            and (not self.end_date or day <= self.end_date)
        )

    def snapshot(self) -> PlanSnapshot:
        return PlanSnapshot(
            self.id, self.title, self.detail, self.start_date, self.end_date
        )


@dataclass(frozen=True, slots=True)
class HistorySummary:
    """Derived input for future generations, independent of the persisted LLM schema."""

    date: str
    schedule: str
    style: str
    activities: tuple[str, ...]


@dataclass(slots=True)
class Schedule:
    timeline: list[TimelineEntry]
    schedule_summary: str = ""
    style_summary: str = ""


@dataclass(slots=True)
class Environment:
    holiday: str = "无"
    season: str = ""
    weather_summary: str = ""
    weather: list[WeatherSlot] = field(default_factory=list)
    weather_source: str = "unknown"
    place: str = ""
    captured_at: str = ""
    active_plans: list[PlanSnapshot] = field(default_factory=list)

    @property
    def needs_weather_preview(self) -> bool:
        return self.weather_source == "unknown" and not self.weather

    @classmethod
    def from_weather(
        cls, weather: DayWeather, holiday: str, plans: list[PlanSnapshot]
    ) -> Environment:
        return cls(
            holiday=holiday,
            season=weather.season_label,
            weather_summary=weather.summary,
            weather=weather.slots,
            weather_source=weather.source,
            place=weather.place,
            captured_at=weather.captured_at,
            active_plans=plans,
        )


@dataclass(slots=True)
class GenerationContext:
    weather_source: str
    weather_summary: str
    place: str
    active_plans: list[PlanSnapshot]
    history_dates: list[str]


@dataclass(slots=True)
class DailyState:
    date: str
    schedule: Schedule
    environment: Environment = field(default_factory=Environment)
    generated_at: str = ""
    updated_at: str = ""
    generation_context: GenerationContext | None = None

    def to_dict(self) -> dict:
        """Return the flat management view without private generation inputs."""
        return {
            "schema_version": SCHEMA_VERSION,
            "date": self.date,
            "holiday": self.environment.holiday,
            "season": self.environment.season,
            "schedule_summary": self.schedule.schedule_summary,
            "style_summary": self.schedule.style_summary,
            "weather_summary": self.environment.weather_summary,
            "weather": [s.to_dict() for s in self.environment.weather],
            "active_plans": [asdict(p) for p in self.environment.active_plans],
            "timeline": [e.to_dict() for e in self.schedule.timeline],
            "generated_at": self.generated_at,
            "updated_at": self.updated_at,
        }
