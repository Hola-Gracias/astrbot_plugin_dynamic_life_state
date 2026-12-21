import asyncio
import sqlite3
from collections.abc import Callable, MutableMapping
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from ..utils.holiday import get_holiday
from ..utils.text import clean_multiline, clean_singleline, extract_command_args
from ..utils.time_slot import (
    NATURAL_SLOT_RANGES,
    clock_text,
    iso_date,
    natural_slot_for_minute,
    parse_clock_time,
)
from ..utils.weather import (
    CONDITION_ICONS,
    FORECAST_SLOT_RANGES,
    WEATHER_LIMITS,
    condition_icon,
    generate_day_weather,
    weather_at,
)
from ..utils.weather_forecast import fetch_weather_forecast
from .compat import resolve_natural_slot_query, run_startup_migration
from .formatter import format_state_view
from .generator import Generator
from .injector import (
    Slice,
    build_bot_view,
    build_fake_tool_call,
    build_injection_text,
    format_projection,
    remove_fake_tool_call_from_context,
    select_slice_window,
)
from .models import (
    CONTENT_FIELDS,
    DEFAULT_HISTORY_RETENTION_DAYS,
    FALLBACK_POLICIES,
    INJECTION_MODES,
    LIMITS,
    MAX_ACTIVE_PLANS,
    MAX_ARCHIVED_PLANS,
    MAX_HISTORY_REFERENCE_DAYS,
    OPTIONAL_TIMELINE_FIELDS,
    SESSION_LIST_MODES,
    TIME_SCOPES,
    WEATHER_MODES,
    Clock,
    DailyState,
    DayWeather,
    Environment,
    Logger,
    Plan,
    PluginConfig,
    RuntimePorts,
    Schedule,
    WeatherSlot,
    normalize_forecast_settings,
    parse_timeline,
)
from .prompt import WEATHER_SUMMARY_INSTRUCTIONS, build_prompt
from .storage import PlanStore, StateStore


class LifeStateService:
    def __init__(
        self,
        data_dir: Path,
        config: MutableMapping,
        ports: RuntimePorts,
        clock: Clock,
        logger: Logger,
    ):
        self.directory = data_dir
        self.raw_config = config
        self.clock = clock
        self.ports = ports
        self.log = logger
        self.states = StateStore(data_dir, clock)
        self.generator = Generator(ports, clock, logger)
        self._state_lock = asyncio.Lock()
        self._generation_lock = asyncio.Lock()
        self._background: asyncio.Task | None = None

    def initialize(self) -> None:
        self.states.open()
        try:
            run_startup_migration(
                self.states, self.raw_config, self.log, clock=self.clock
            )
            now = self.clock.now()
            today = now.date().isoformat()
            self.states.load(today)
            self._settled_plans(now)
            self.states.prune_weather(today)
        except Exception:
            self.states.close()
            raise

    async def close(self) -> None:
        if self._background:
            self._background.cancel()
            await asyncio.gather(self._background, return_exceptions=True)
        self.states.close()

    @asynccontextmanager
    async def _write(self):
        async with self._state_lock:
            if self._generation_lock.locked():
                raise ValueError("正在生成，请等待完成后再操作")
            yield self.clock.now()

    def _commit_plans(self, plans: list[Plan], archive: list[Plan], now: datetime):
        today = now.date().isoformat()
        current = self.states.current()
        effective = PlanStore.effective(plans, today)
        update = None
        if (
            current
            and current.date == today
            and current.environment.active_plans != effective
        ):
            update = replace(
                current,
                environment=replace(current.environment, active_plans=effective),
                updated_at=now.isoformat(),
            )
        with self.states.transaction(update):
            self.states.save_plans(plans, archive)

    def _settled_plans(self, now: datetime, *, persist=True):
        plans, archive = self.states.load_plans()
        if PlanStore.settle_expired(plans, archive, now) and persist:
            self._commit_plans(plans, archive, now)
        return plans, archive

    async def generate(self, *, force: bool = False, extra: str = "") -> DailyState:
        """Capture inputs under the short state lock and serialize all model calls.

        Args:
            force: Regenerate even if today's state exists or automatic retries stopped.
            extra: Administrator instructions for this generation.

        Returns:
            New or previously generated state for the captured date.
        """
        async with self._generation_lock:
            async with self._state_lock:
                now = self.clock.now()
                day = now.date()
                today = day.isoformat()
                current = self.states.current()
                if current and current.date == today and not force:
                    self._settled_plans(now)
                    return self.states.current()
            with self.generator.attempt(day, force):
                async with self._state_lock:
                    plans, _ = self._settled_plans(now)
                    config = PluginConfig.from_mapping(self.raw_config)
                    effective = PlanStore.effective(plans, today)
                    override = self.states.override(today)
                    forecast = self.states.forecast(today)
                    history = self.states.recent(today, config.history_reference_days)
                    custom = self.states.customization()
                if override is None and await self._capture_forecast(day, forecast):
                    # Keep a successful forecast even if model generation fails.
                    async with self._state_lock:
                        with self.states.transaction():
                            self.states.save_forecast(forecast)
                weather = self._weather(day, override, forecast)
                try:
                    holiday = get_holiday(day, config.timezone)
                except Exception as exc:
                    self.log.warning(f"Holiday lookup failed for {today}: {exc}")
                    holiday = "无"
                persona = await self.ports.persona(config.persona_id)
                prompt = build_prompt(
                    day,
                    holiday,
                    weather,
                    effective,
                    persona,
                    custom,
                    history,
                    extra,
                )
                state = await self.generator.generate(
                    prompt,
                    config,
                    weather,
                    holiday,
                    effective,
                    [s.date for s in history],
                )
                async with self._state_lock:
                    with self.states.transaction(state):
                        if weather.is_forecast:
                            self.states.save_forecast(
                                {
                                    **forecast,
                                    "summary": state.environment.weather_summary,
                                }
                            )
                return state

    async def midnight_generate(self) -> None:
        """Prune history before the scheduled daily generation."""
        async with self._generation_lock, self._state_lock:
            now = self.clock.now()
            try:
                self.states.prune_weather(now.date().isoformat())
            except sqlite3.Error as exc:
                self.log.error(f"Weather cleanup failed: {exc}")
            retention = PluginConfig.from_mapping(
                self.raw_config
            ).history_retention_days
            if retention is None:
                self.log.warning(
                    "Invalid history_retention_days. Skipping history cleanup."
                )
            elif retention >= 0:
                try:
                    self.states.prune_history(now.date(), retention)
                except sqlite3.Error as exc:
                    self.log.error(f"History cleanup failed: {exc}")
        await self.daily_generate()

    async def daily_generate(self):
        try:
            await self.generate()
        except Exception as exc:
            self.log.error(f"Automatic life state generation failed: {exc}")

    async def _capture_forecast(
        self, day: date, forecast: dict, *, refresh: bool = False
    ) -> bool:
        today = day.isoformat()
        cached = forecast["date"] == today and bool(forecast["slots"])
        if forecast["mode"] != "forecast" or (cached and not refresh):
            return False
        try:
            result = await fetch_weather_forecast(
                forecast["place"],
                day,
                timezone_name=PluginConfig.from_mapping(self.raw_config).timezone,
                latitude=forecast["latitude"],
                longitude=forecast["longitude"],
                resolved_place=forecast["resolved_place"],
            )
        except ValueError as exc:
            self.log.warning(
                f"Weather forecast failed for {today} at {forecast['place']}: "
                f"{exc}. Fallback: {'keep cached forecast' if cached else forecast['fallback_policy']}"
            )
            return False
        forecast.update(
            date=today,
            slots=result.slots,
            latitude=result.latitude,
            longitude=result.longitude,
            resolved_place=result.resolved_place,
            summary="",
            captured_at=self.clock.now().isoformat(),
        )
        return True

    @staticmethod
    def _weather(
        day: date, override: list[WeatherSlot] | None, forecast: dict
    ) -> DayWeather:
        target = day.isoformat()
        if override is not None:
            return generate_day_weather(day, override, source="manual")
        if forecast["mode"] == "disabled":
            return DayWeather.without_weather(day)
        if forecast["mode"] == "forecast":
            if forecast["date"] == target and forecast["slots"]:
                weather = generate_day_weather(
                    day,
                    forecast["slots"],
                    source="forecast",
                    latitude=forecast.get("latitude"),
                )
                weather.summary = forecast["summary"] or weather.summary
                weather.place = forecast["place"]
                weather.captured_at = forecast["captured_at"]
                return weather
            if forecast["fallback_policy"] == "none":
                return DayWeather.without_weather(day)
        return generate_day_weather(day)

    async def injection(
        self, origin: str, contexts: list, is_gemini: Callable[[], bool]
    ) -> str | None:
        """Apply fake messages or return temporary text without waiting for generation.

        Args:
            origin: Unified message origin used only for session filtering.
            contexts: Mutable provider history for removal/replacement of synthetic calls.
            is_gemini: Adapter lookup needed only for the fake tool transport.

        Returns:
            Text for the temporary user part, or None when no part is needed.
        """
        remove_fake_tool_call_from_context(contexts)
        config = PluginConfig.from_mapping(self.raw_config)
        if not config.session_enabled(origin):
            return None
        async with self._state_lock:
            now = self.clock.now()
            state = self.states.current()
            if not state or state.date != now.date().isoformat():
                if (
                    not self.generator.exhausted(now.date())
                    and not self._generation_lock.locked()
                    and (not self._background or self._background.done())
                ):
                    self._background = asyncio.create_task(self.daily_generate())
                return None
            slices = select_slice_window(
                state.schedule.timeline,
                now.hour * 60 + now.minute,
                config.injection_time_scope,
            )
            text = build_injection_text(
                state, slices, now, config.injection_content_fields
            )
        if config.debug_mode:
            self.log.debug(f"Life state projection: {text}")
        if config.injection_mode == "fake_tool_call" and not is_gemini():
            contexts.extend(build_fake_tool_call(text))
            return None
        return text

    async def tool(self, origin: str, date: str = "") -> str:
        config = PluginConfig.from_mapping(self.raw_config)
        if not config.session_enabled(origin):
            return "当前会话未启用动态生活状态功能。"
        now = self.clock.now()
        day = (
            iso_date(date.strip()).isoformat()
            if date.strip()
            else now.date().isoformat()
        )
        async with self._state_lock:
            state = self.states.get(day)
        if not state:
            return f"{day} 的生活状态尚未生成。"
        return self._full_view(state, now, config.injection_content_fields)

    @staticmethod
    def _full_view(state, now, fields):
        today = state.date == now.date().isoformat()
        slices = (
            select_slice_window(
                state.schedule.timeline, now.hour * 60 + now.minute, "full"
            )
            if today
            else [Slice(e) for e in state.schedule.timeline]
        )
        return format_state_view(
            format_projection(state, slices, now if today else None, fields),
            state.generated_at,
        )

    async def command(self, action: str, argument: str = ""):
        now = self.clock.now()
        arg = argument.strip()
        minute = now.hour * 60 + now.minute
        if action == "show" and arg and arg not in NATURAL_SLOT_RANGES:
            minute = parse_clock_time(arg)
        day = (
            iso_date(arg).isoformat()
            if action == "full" and arg
            else now.date().isoformat()
        )
        async with self._state_lock:
            state = self.states.get(day)
        if action == "regen":
            extra = extract_command_args(arg, "dls regen")
            yield (
                f"正在根据附加要求重新生成今日状态：{extra}"
                if extra
                else "正在强制重新生成今日状态…"
            )
            try:
                state = await self.generate(force=True, extra=extra)
            except Exception as exc:
                self.log.error(f"Manual regeneration failed: {exc}")
                if state:
                    yield "重新生成失败，已保留原状态。\n" + self._full_view(
                        state, now, frozenset(CONTENT_FIELDS)
                    )
                else:
                    yield "状态生成失败，请稍后再试。"
                return
            yield "全局生活状态重新生成完成。\n" + self._full_view(
                state, now, frozenset(CONTENT_FIELDS)
            )
            return
        if not state:
            if action == "full" and arg:
                yield f"{day} 的状态不存在。"
                return
            yield "今天的状态尚未生成，正在生成…"
            state = await self.generate()
        if action == "full":
            yield self._full_view(state, now, frozenset(CONTENT_FIELDS))
        else:
            if arg in NATURAL_SLOT_RANGES:
                slices = [
                    Slice(e)
                    for e in resolve_natural_slot_query(state.schedule.timeline, arg)
                ]
            else:
                slices = select_slice_window(state.schedule.timeline, minute, "current")
                if arg:
                    now = now.replace(hour=minute // 60, minute=minute % 60)
            yield format_state_view(
                format_projection(state, slices, now, frozenset(CONTENT_FIELDS)),
                state.generated_at,
            )

    async def meta(self, data: dict) -> dict:
        scopes = (
            "当前",
            "上一段和当前",
            "当前和下一段",
            "上一段、当前和下一段",
            "全天",
        )
        fields = (
            "季节",
            "节日",
            "长期规划",
            "日程概况",
            "穿搭风格",
            "天气",
            "穿搭",
            *(spec["label"] for spec in OPTIONAL_TIMELINE_FIELDS.values()),
        )
        options = {
            "session_list_modes": SESSION_LIST_MODES,
            "injection_modes": INJECTION_MODES,
            "injection_time_scopes": dict(zip(TIME_SCOPES, scopes, strict=True)),
            "injection_content_fields": dict(zip(CONTENT_FIELDS, fields, strict=True)),
            "weather_modes": WEATHER_MODES,
            "weather_fallback_policies": FALLBACK_POLICIES,
        }
        return {
            "config_options": {
                key: [
                    {"value": value, "label": label} for value, label in items.items()
                ]
                for key, items in options.items()
            },
            "forecast_slots": [
                dict(name=name, start=clock_text(start), end=clock_text(end))
                for name, (start, end) in FORECAST_SLOT_RANGES.items()
            ],
            "natural_slots": [
                dict(
                    name=name,
                    start_minute=s,
                    end_minute=e,
                    start=clock_text(s),
                    end=clock_text(e),
                )
                for name, (s, e) in NATURAL_SLOT_RANGES.items()
            ],
            "optional_fields": [
                {"key": key, **spec} for key, spec in OPTIONAL_TIMELINE_FIELDS.items()
            ],
            "weather_conditions": list(CONDITION_ICONS),
            "weather_icons": CONDITION_ICONS,
            "weather_default": {
                "condition": "晴",
                "temperature": 20,
                "precipitation": "无",
                "precipitation_probability": 0,
                "wind": "",
            },
            "weather_default_icon": condition_icon(""),
            "precipitation_options": [
                "无",
                *[key for key in CONDITION_ICONS if "雨" in key or "雪" in key],
            ],
            "limits": {
                **LIMITS,
                **WEATHER_LIMITS,
                "history_reference_days": MAX_HISTORY_REFERENCE_DAYS,
                "active_plans": MAX_ACTIVE_PLANS,
                "archived_plans": MAX_ARCHIVED_PLANS,
            },
        }

    async def get_bot_view(self, data: dict) -> dict:
        """Read the bot-visible snapshot without starting generation or settling stores.

        Args:
            data: Bridge query with an optional ISO date, defaulting to today.

        Returns:
            Live injection for today or the full, field-filtered historical tool view.
        """
        async with self._state_lock:
            now = self.clock.now()
            today = now.date()
            day = iso_date(data.get("date") or today.isoformat())
            if day > today + timedelta(days=1):
                raise ValueError("最多只能查看到明天。")
            target = day.isoformat()
            is_today = day == today
            if is_today:
                state = self.states.current()
                if state and state.date != target:
                    state = None
            else:
                state = self.states.get(target) if day < today else None

            config = PluginConfig.from_mapping(self.raw_config)
            fields = config.injection_content_fields
            view = build_bot_view(state, None if day < today else now, config)
            if state and day < today:
                view["preview_text"] = format_state_view(
                    view["preview_text"], state.generated_at
                )
            daily = {}
            if state:
                for key, value in (
                    ("season", state.environment.season),
                    ("holiday", state.environment.holiday),
                    ("schedule_summary", state.schedule.schedule_summary),
                    ("style_summary", state.schedule.style_summary),
                ):
                    if key in fields and (key != "season" or value):
                        daily[key] = value
                if "weather" in fields and state.environment.weather_summary:
                    daily["weather_summary"] = state.environment.weather_summary
            return {
                **view,
                "date": target,
                "today": today.isoformat(),
                "is_today": is_today,
                "has_state": state is not None,
                "current_time": now.strftime("%H:%M") if is_today else "",
                "current_natural_slot": natural_slot_for_minute(
                    now.hour * 60 + now.minute
                )
                if is_today
                else "",
                "daily": daily,
                "weather": [slot.to_dict() for slot in state.environment.weather]
                if state and "weather" in fields
                else [],
                "active_plans": [
                    asdict(plan) for plan in state.environment.active_plans
                ]
                if state and "long_term_plans" in fields
                else [],
            }

    async def get_state(self, data: dict) -> dict:
        async with self._state_lock:
            return self._schedule_state(data.get("date"), self.clock.now())

    def _schedule_state(self, requested_date: str | None, now: datetime) -> dict:
        today = now.date().isoformat()
        tomorrow = (now.date() + timedelta(days=1)).isoformat()
        day = iso_date(requested_date or today)
        target = day.isoformat()
        if target > tomorrow:
            raise ValueError("最多只能查看到明天。")
        state = self.states.get(target)
        override = self.states.override(target) if target >= today else None
        forecast = self.states.forecast(target)
        manual = override is not None
        source = "none"
        place = ""
        slots, summary, season = [], "", ""
        if manual or (
            target >= today
            and (state is None or state.environment.needs_weather_preview)
        ):
            weather = self._weather(day, override, forecast)
            slots, summary, season = (
                weather.slots,
                weather.summary,
                weather.season_label,
            )
            source = "override" if manual else weather.source
            place = weather.place
        elif state:
            slots, summary, season = (
                state.environment.weather,
                state.environment.weather_summary,
                state.environment.season,
            )
            source = state.environment.weather_source
            place = state.environment.place
            if source not in ("forecast", "none", "generated"):
                source = "state"
        payload = self._state_with_weather(state, slots) if state else None
        plans = payload["active_plans"] if payload else []
        if not state and target >= today:
            active, _ = self._settled_plans(now, persist=False)
            plans = [asdict(p) for p in PlanStore.effective(active, target)]
        current = self.states.current()
        return {
            "bot_view": build_bot_view(
                current
                if target == today and current and current.date == today
                else None,
                now,
                PluginConfig.from_mapping(self.raw_config),
            ),
            "date": target,
            "today": today,
            "tomorrow": tomorrow,
            "is_today": target == today,
            "is_tomorrow": target == tomorrow,
            "is_history": target < today,
            "editable": target == today
            and state is not None
            and not self._generation_lock.locked(),
            "weather_editable": target >= today and not self._generation_lock.locked(),
            "generating": self._generation_lock.locked(),
            "available_dates": self.states.available_dates(),
            "state": payload,
            "active_plans": plans,
            "weather": [s.to_dict() for s in slots],
            "weather_summary": summary,
            "season": season,
            "weather_source": source,
            "weather_place": place if source == "forecast" else "",
            "weather_override": manual,
            "weather_forecast": self._forecast_view(forecast),
            "weather_manual_draft": [
                slot.to_dict() for slot in generate_day_weather(day).slots
            ]
            if source == "forecast" and target >= today
            else None,
        }

    @staticmethod
    def _state_with_weather(state: DailyState, slots: list[WeatherSlot]) -> dict:
        payload = state.to_dict()
        for entry, row in zip(state.schedule.timeline, payload["timeline"]):
            if slot := weather_at(slots, entry.interval.start):
                row["weather"] = {
                    **slot.to_dict(),
                    "icon": condition_icon(slot.condition),
                }
        return payload

    async def save_schedule(self, data: dict) -> dict:
        async with self._write() as now:
            today = now.date().isoformat()
            if data.get("date") != today:
                raise ValueError("仅支持修改今天的日程。")
            state = self.states.current()
            if not state or state.date != today:
                raise ValueError("今天还没有可编辑的日程。")
            entries = parse_timeline(data.get("timeline"))
            for entry in entries:
                entry.schedule = clean_multiline(entry.schedule, LIMITS["long_text"])
                entry.outfit = clean_multiline(entry.outfit, LIMITS["long_text"])
                entry.extra_fields = {
                    k: clean_multiline(v, LIMITS["long_text"])
                    for k, v in entry.extra_fields.items()
                }
            updated = replace(
                state,
                schedule=Schedule(
                    entries,
                    clean_multiline(data.get("schedule_summary"), LIMITS["long_text"]),
                    clean_multiline(data.get("style_summary"), LIMITS["long_text"]),
                ),
                environment=replace(
                    state.environment,
                    holiday=clean_singleline(data.get("holiday"), LIMITS["short_text"])
                    or "无",
                ),
                updated_at=now.isoformat(),
            )
            slots = updated.environment.weather
            if updated.environment.needs_weather_preview:
                slots = self._weather(
                    now.date(), self.states.override(today), self.states.forecast(today)
                ).slots
            with self.states.transaction(updated):
                return {
                    "date": today,
                    "state": self._state_with_weather(updated, slots),
                    "message": "日程已保存。",
                }

    @staticmethod
    def _forecast_view(forecast: dict) -> dict:
        return {
            key: forecast[key]
            for key in ("enabled", "place", "mode", "fallback_policy")
        }

    def _config_view(self) -> dict:
        config = PluginConfig.from_mapping(self.raw_config)
        return {
            "session_list_mode": config.session_list_mode,
            "session_list": list(config.session_list),
            "history_reference_days": config.history_reference_days,
            "history_retention_days": self.raw_config.get(
                "history_retention_days", DEFAULT_HISTORY_RETENTION_DAYS
            ),
            "injection_mode": config.injection_mode,
            "injection_time_scope": config.injection_time_scope,
            "injection_content_fields": [
                key for key in CONTENT_FIELDS if key in config.injection_content_fields
            ],
            "weather_forecast": self._forecast_view(self.states.forecast_settings()),
        }

    async def get_config(self, data: dict) -> dict:
        async with self._state_lock:
            return self._config_view()

    @staticmethod
    def _validate_config(data: dict) -> dict:
        mode = data.get("session_list_mode")
        if not isinstance(mode, str) or mode not in SESSION_LIST_MODES:
            raise ValueError("会话名单模式无效。")
        sessions = data.get("session_list")
        if not isinstance(sessions, list) or not all(
            isinstance(s, str) for s in sessions
        ):
            raise ValueError("会话名单必须是字符串列表。")
        reference = data.get("history_reference_days")
        retention = data.get("history_retention_days")
        if (
            type(reference) is not int
            or not 0 <= reference <= MAX_HISTORY_REFERENCE_DAYS
        ):
            raise ValueError(
                f"历史日程参考天数须为 0 到 {MAX_HISTORY_REFERENCE_DAYS} 的整数。"
            )
        if type(retention) is not int or retention < -1:
            raise ValueError("历史日程保存天数须为非负整数或 -1。")
        injection = data.get("injection_mode")
        if not isinstance(injection, str) or injection not in INJECTION_MODES:
            raise ValueError("状态注入方式无效。")
        scope = data.get("injection_time_scope")
        if scope not in TIME_SCOPES:
            raise ValueError("注入时间范围无效。")
        fields = data.get("injection_content_fields")
        if not isinstance(fields, list) or any(
            key not in CONTENT_FIELDS for key in fields
        ):
            raise ValueError("注入内容范围无效。")
        return {
            "session_list_mode": mode,
            "session_list": list(
                dict.fromkeys(s.strip() for s in sessions if s.strip())
            ),
            "history_reference_days": reference,
            "history_retention_days": retention,
            "injection_mode": injection,
            "injection_time_scope": scope,
            "injection_content_fields": [
                key for key in CONTENT_FIELDS if key in fields
            ],
        }

    async def save_config(self, data: dict) -> dict:
        async with self._write():
            values = self._validate_config(data)
            current = self.states.forecast_settings()
            settings = current
            if "weather_forecast" in data:
                settings = normalize_forecast_settings(
                    data["weather_forecast"], current
                )
            previous = dict(self.raw_config)
            self.raw_config.update(values)
            try:
                self.ports.save_config()
            except Exception:
                self.raw_config.clear()
                self.raw_config.update(previous)
                raise
            if settings == current:
                return {**self._config_view(), "message": "配置已保存。"}

        try:
            return await self._change_weather({}, config_settings=settings)
        except (Exception, asyncio.CancelledError):
            # Compensate the host write if weather preparation or the SQLite commit failed.
            async with self._state_lock:
                self.raw_config.clear()
                self.raw_config.update(previous)
                self.ports.save_config()
            raise

    async def save_weather(self, data: dict) -> dict:
        return await self._change_weather(data)

    async def reset_weather(self, data: dict) -> dict:
        return await self._change_weather(data, reset=True)

    async def refresh_weather(self, data: dict) -> dict:
        return await self._change_weather(data, refresh=True)

    def _forecast_settings(self, data: dict) -> dict | None:
        if not ("forecast" in data or "mode" in data or "enabled" in data):
            return None
        return normalize_forecast_settings(
            data.get("forecast", data),
            self.states.forecast_settings(),
        )

    @staticmethod
    def _manual_weather(day: date, rows: object) -> DayWeather:
        if not isinstance(rows, list) or not rows:
            raise ValueError("天气至少需要一个时段。")
        slots = []
        for row in rows:
            slot = WeatherSlot.from_dict(row)
            if slot is None or slot.time not in NATURAL_SLOT_RANGES:
                raise ValueError("天气时段数据无效，请检查时段、天气与气温。")
            slots.append(slot)
        return generate_day_weather(day, slots, source="manual")

    async def _change_weather(
        self,
        data: dict,
        *,
        reset: bool = False,
        refresh: bool = False,
        config_settings: dict | None = None,
    ) -> dict:
        async with self._write():
            try:
                target = iso_date(data["date"]) if "date" in data else None
            except ValueError as exc:
                if refresh:
                    raise ValueError("只能刷新今天或明天的天气预报。") from exc
                raise

        message = "已清除当日手动天气。" if reset else "天气已保存。"
        if refresh:
            message = "天气预报已刷新。"
        elif config_settings is not None:
            message = "配置已保存。"
        async with self._generation_lock:
            async with self._state_lock:
                today = self.clock.now().date()
                if config_settings is not None:
                    settings = config_settings
                elif reset or refresh:
                    settings = None
                else:
                    settings = self._forecast_settings(data)
                if target is None and (settings or refresh):
                    target = today
                if target not in (today, today + timedelta(days=1)):
                    if refresh:
                        raise ValueError("只能刷新今天或明天的天气预报。")
                    raise ValueError("只能编辑今天或明天的天气。")
                manual = None
                if (
                    not reset
                    and not refresh
                    and ("weather" in data or settings is None)
                ):
                    manual = self._manual_weather(target, data.get("weather"))

                # Global settings apply today even when edited from tomorrow's tab.
                day = today if settings else target
                key = day.isoformat()
                override = None if reset else self.states.override(key)
                forecast = self.states.forecast(key, settings)
                if refresh:
                    if forecast["mode"] != "forecast":
                        raise ValueError("当前未启用真实天气模式。")
                    if override is not None:
                        raise ValueError(
                            "当前日期存在手动覆写，请先清除覆写后再刷新预报。"
                        )
                current = self.states.current()
                previous_source = (
                    current.environment.weather_source
                    if current and current.date == key
                    else None
                )

            if manual and target == day:
                weather, save_forecast = manual, False
            else:
                weather, save_forecast, notice = await self._prepare_weather(
                    day,
                    override,
                    forecast,
                    refresh=refresh,
                    summarize=bool(settings or refresh) and previous_source is not None,
                    previous_source=previous_source,
                )
                message = notice or message

            async with self._state_lock:
                update = None
                now = self.clock.now()
                state = self.states.current()
                if (
                    weather is not None
                    and state
                    and state.date == key
                    and day == now.date()
                ):
                    env = Environment.from_weather(
                        weather,
                        state.environment.holiday,
                        state.environment.active_plans,
                    )
                    if env != state.environment:
                        update = replace(
                            state,
                            environment=env,
                            updated_at=now.isoformat(),
                        )
                with self.states.transaction(update):
                    if settings:
                        self.states.save_setting("forecast", settings)
                    if save_forecast:
                        self.states.save_forecast(forecast)
                    if reset or manual is not None:
                        self.states.save_override(
                            target.isoformat(), manual.slots if manual else None
                        )
                if config_settings is not None:
                    return {**self._config_view(), "message": message}
        return {
            **await self.get_state({"date": target.isoformat()}),
            "message": message,
        }

    async def _prepare_weather(
        self,
        day: date,
        override: list[WeatherSlot] | None,
        forecast: dict,
        *,
        refresh: bool,
        summarize: bool,
        previous_source: str | None,
    ) -> tuple[DayWeather | None, bool, str]:
        """Prepare a weather edit without holding a state lock or transaction."""
        captured = override is None and await self._capture_forecast(
            day, forecast, refresh=refresh
        )
        if refresh and not captured and forecast["slots"]:
            return None, False, "刷新预报失败，已保留当前预报。"

        weather = self._weather(day, override, forecast)
        if (
            forecast["mode"] == "forecast"
            and override is None
            and not weather.is_forecast
        ):
            notice = (
                "未能获取真实天气，已使用模拟天气。"
                if weather.source == "generated"
                else "未能获取真实天气，当天不使用天气。"
            )
            return weather, False, notice
        if not summarize or not weather.is_forecast or forecast["summary"]:
            return weather, captured, ""

        try:
            weather.summary = await self.generator.summarize_weather(
                weather,
                PluginConfig.from_mapping(self.raw_config),
                WEATHER_SUMMARY_INSTRUCTIONS,
            )
        except Exception as exc:
            self.log.warning(f"Weather summary failed for {day}: {exc}")
            if refresh:
                return weather, captured, "预报已刷新，摘要生成失败，已使用预报概览。"
            if previous_source == "forecast":
                return None, captured, "已获取预报，摘要生成失败，已保留当前预报。"
            return weather, captured, "已获取预报，摘要生成失败，已使用预报概览。"
        forecast["summary"] = weather.summary
        return weather, True, ""

    async def list_plans(self, data: dict) -> dict:
        async with self._state_lock:
            now = self.clock.now()
            plans, archive = self._settled_plans(now, persist=False)
            return {
                "active_plans": [asdict(p) for p in plans],
                "archived_plans": [asdict(p) for p in archive],
                "today": now.date().isoformat(),
            }

    async def save_plan(self, data: dict) -> dict:
        async with self._write() as now:
            plans, archive = self._settled_plans(now, persist=False)
            PlanStore.save(plans, data, now)
            PlanStore.settle_expired(plans, archive, now)
            self._commit_plans(plans, archive, now)
            return {"message": "规划已保存。"}

    async def delete_plan(self, data: dict) -> dict:
        async with self._write() as now:
            plans, archive = self._settled_plans(now, persist=False)
            target = archive if data.get("archived") is True else plans
            plan = next((p for p in target if p.id == data.get("id")), None)
            if not plan:
                raise ValueError("找不到要删除的规划。")
            target.remove(plan)
            self._commit_plans(plans, archive, now)
            return {"message": "规划已删除。"}

    async def restore_plan(self, data: dict) -> dict:
        async with self._write() as now:
            plans, archive = self._settled_plans(now, persist=False)
            plan = next((p for p in archive if p.id == data.get("id")), None)
            if not plan:
                raise ValueError("找不到要恢复的归档规划。")
            end = data.get("end_date", "")
            if end != "" and iso_date(end) < now.date():
                raise ValueError("新的截止日期不能早于今天。")
            archive.remove(plan)
            plans.append(plan)
            PlanStore.save(
                plans, {**asdict(plan), "end_date": end, "enabled": True}, now
            )
            self._commit_plans(plans, archive, now)
            return {"message": "规划已恢复。"}

    async def get_customization(self, data: dict) -> dict:
        async with self._state_lock:
            return self.states.customization()

    async def save_customization(self, data: dict) -> dict:
        async with self._write() as now:
            return self.states.save_customization(data, now)
