import re
from contextlib import contextmanager
from datetime import date

from ..utils.text import extract_first_json_object
from ..utils.weather import find_outfit_conflicts
from .models import (
    Clock,
    DayWeather,
    LifeState,
    Logger,
    PlanSnapshot,
    PluginConfig,
    RuntimePorts,
    parse_timeline,
)

MAX_GENERATION_ATTEMPTS = 3
MAX_AUTO_RETRIES_PER_DAY = 3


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
    ) -> LifeState:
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
            conflicts = find_outfit_conflicts(entries, weather.season)
            if conflicts:
                details = "、".join(
                    f"{e.start}-{e.end}（{word}）" for e, word in conflicts
                )
                if attempt < MAX_GENERATION_ATTEMPTS:
                    correction = f"\n\n以下穿搭与{weather.season.label}冲突：{details}。请修正后重新输出完整 JSON。"
                    continue
                self.logger.warning(
                    f"Seasonal outfit conflicts accepted after {attempt} attempts: {details}"
                )
            return LifeState(
                date=weather.date,
                timeline=entries,
                holiday=holiday,
                season=weather.season.label,
                schedule_summary=raw["schedule_summary"],
                style_summary=raw["style_summary"],
                weather_summary=weather.summary,
                weather=weather.slots,
                active_plans=plans,
                generated_at=self.clock.now().isoformat(),
            )
        raise AssertionError("Unreachable generation attempt")
