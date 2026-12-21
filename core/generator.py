import re
from contextlib import contextmanager
from datetime import date

from ..utils.text import clean_singleline, extract_first_json_object
from ..utils.weather import find_outfit_conflicts, format_weather_slots
from .models import (
    Clock,
    DailyState,
    DayWeather,
    Environment,
    GenerationContext,
    Logger,
    PlanSnapshot,
    PluginConfig,
    RuntimePorts,
    Schedule,
    parse_timeline,
)

MAX_GENERATION_ATTEMPTS = 3
MAX_AUTO_RETRIES_PER_DAY = 3
MAX_WEATHER_SUMMARY_LENGTH = 80


class Generator:
    def __init__(self, ports: RuntimePorts, clock: Clock, logger: Logger):
        self.ports = ports
        self.clock = clock
        self.logger = logger
        self._failure_day = None
        self._failures = 0

    def exhausted(self, day: date) -> bool:
        return self._failure_day == day and self._failures >= MAX_AUTO_RETRIES_PER_DAY

    @contextmanager
    def attempt(self, day: date, force: bool):
        """Count one automatic failure across preparation, inference and persistence.

        Args:
            day: Local date captured under the generation lock.
            force: Whether this is an administrator's regeneration.
        """
        if day != self._failure_day:
            self._failure_day, self._failures = day, 0
        if not force and self.exhausted(day):
            raise ValueError("今日自动生成次数已达上限，请使用 /dls regen 手动重试。")
        try:
            yield
        except Exception:
            if not force:
                self._failures += 1
            raise

    async def generate(
        self,
        prompt: str,
        config: PluginConfig,
        weather: DayWeather,
        holiday: str,
        plans: list[PlanSnapshot],
        history_dates: list[str],
    ) -> DailyState:
        correction = ""
        for attempt in range(1, MAX_GENERATION_ATTEMPTS + 1):
            request = prompt + correction
            if config.debug_mode:
                self.logger.debug(f"Life state generation prompt: {request}")
            text = await self.ports.complete(
                config.llm_provider_id,
                request,
                f"dynamic_life_state_gen_{weather.date}_{attempt}",
            )
            if config.debug_mode:
                self.logger.debug(f"Life state model response: {text}")
            try:
                raw = extract_first_json_object(text)
                if raw.get("date") != weather.date:
                    raise ValueError(f"date 必须等于 {weather.date}。")
                for key in ("schedule_summary", "style_summary"):
                    if not isinstance(raw.get(key), str):
                        raise ValueError(f"缺少字符串字段 {key}。")
                weather_summary = weather.summary
                if weather.is_forecast:
                    weather_summary = clean_singleline(
                        raw.get("weather_summary"), MAX_WEATHER_SUMMARY_LENGTH
                    )
                    if not weather_summary:
                        raise ValueError("weather_summary 必须是非空的简短天气摘要。")
                rows = raw.get("timeline")
                if not isinstance(rows, list) or len(rows) < 3:
                    raise ValueError("timeline 至少需要 3 条时段。")
                for row in rows:
                    if not isinstance(row, dict):
                        raise ValueError("时间线条目必须是对象。")
                    if (
                        "start" not in row
                        and "end" not in row
                        and isinstance(row.get("time"), str)
                    ):
                        bounds = re.split(r"[-–—~]", row["time"], maxsplit=1)
                        if len(bounds) != 2:
                            raise ValueError("time 须为 HH:MM-HH:MM 的具体区间。")
                        row["start"], row["end"] = bounds
                    for key in ("start", "end"):
                        value = row.get(key)
                        if isinstance(value, str) and re.fullmatch(
                            r"[0-9]:[0-9]{2}", value.strip()
                        ):
                            row[key] = "0" + value.strip()
                entries = parse_timeline(rows)
            except ValueError as exc:
                if attempt == MAX_GENERATION_ATTEMPTS:
                    raise
                correction = f"\n\n上次输出无效：{exc} 请修正并重新输出完整 JSON。"
                continue
            conflicts = find_outfit_conflicts(entries, weather) if weather.slots else []
            if conflicts:
                details = "、".join(
                    f"{e.start}-{e.end}（{word}）" for e, word in conflicts
                )
                if attempt < MAX_GENERATION_ATTEMPTS:
                    correction = (
                        f"\n\n以下穿搭与今日气温（{weather.low}~{weather.high}℃）冲突："
                        f"{details}。请修正后重新输出完整 JSON。"
                    )
                    continue
                self.logger.warning(
                    f"Temperature-related outfit conflicts accepted after {attempt} attempts: {details}"
                )
            stamp = self.clock.now().isoformat()
            environment = Environment.from_weather(weather, holiday, plans)
            environment.weather_summary = weather_summary
            return DailyState(
                date=weather.date,
                schedule=Schedule(
                    entries, raw["schedule_summary"], raw["style_summary"]
                ),
                environment=environment,
                generated_at=stamp,
                updated_at=stamp,
                generation_context=GenerationContext(
                    weather.source, weather_summary, weather.place, plans, history_dates
                ),
            )
        raise AssertionError("Unreachable generation attempt")

    async def summarize_weather(
        self, weather: DayWeather, config: PluginConfig, instructions: str
    ) -> str:
        """Summarize a new forecast for an already generated day.

        Args:
            weather: The captured forecast for that date.
            config: Plugin configuration with the generation provider.
            instructions: The formatting requirements for the summary.

        Returns:
            A short, single-line weather summary.

        Raises:
            ValueError: The model did not return a usable summary.
        """
        text = await self.ports.complete(
            config.llm_provider_id,
            f"{format_weather_slots(weather)}\n\n{instructions}\n"
            "只输出包含 weather_summary 字段的 JSON 对象。",
            f"dynamic_life_state_weather_{weather.date}",
        )
        raw = extract_first_json_object(text)
        summary = clean_singleline(
            raw.get("weather_summary"), MAX_WEATHER_SUMMARY_LENGTH
        )
        if not summary:
            raise ValueError("weather_summary 必须是非空的简短天气摘要。")
        return summary
