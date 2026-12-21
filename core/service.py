import asyncio
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from ..utils.holiday import get_cn_holiday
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
    LIMITS,
    MAX_ACTIVE_PLANS,
    MAX_ARCHIVED_PLANS,
    OPTIONAL_TIMELINE_FIELDS,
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
    parse_timeline,
)
from .prompt import WEATHER_SUMMARY_INSTRUCTIONS, build_prompt
from .storage import PlanStore, StateStore


class LifeStateService:
    def __init__(
        self,
        data_dir: Path,
        config: Mapping,
        ports: RuntimePorts,
        clock: Clock,
        logger: Logger,
    ):
        self.directory = data_dir
        self.raw_config = config
        self.clock = clock
        self.ports = ports
        self.log = logger
        self.states = StateStore(data_dir)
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
                if await self._capture_forecast(day, forecast):
                    # Keep a successful forecast even if model generation fails.
                    async with self._state_lock:
                        with self.states.transaction():
                            self.states.save_forecast(forecast)
                weather = self._weather(day, override, forecast)
                try:
                    holiday = get_cn_holiday(day)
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

    async def _capture_forecast(self, day: date, forecast: dict) -> bool:
        today = day.isoformat()
        if not forecast["enabled"] or (forecast["date"] == today and forecast["slots"]):
            return False
        try:
            slots = await fetch_weather_forecast(forecast["place"], day)
        except ValueError as exc:
            self.log.warning(f"Weather forecast failed for {today}: {exc}")
            return False
        forecast.update(
            date=today,
            slots=slots,
            summary="",
            captured_at=self.clock.now().isoformat(),
        )
        return True

    @staticmethod
    def _weather(
        day: date, override: list[WeatherSlot] | None, forecast: dict | None = None
    ) -> DayWeather:
        target = day.isoformat()
        if override is not None:
            return generate_day_weather(day, override, source="manual")
        if forecast and forecast["date"] == target:
            weather = generate_day_weather(day, forecast["slots"], source="forecast")
            weather.summary = forecast["summary"] or weather.summary
            weather.place = forecast["place"]
            weather.captured_at = forecast["captured_at"]
            return weather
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
        return {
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
            "precipitation_options": [
                "无",
                *[key for key in CONDITION_ICONS if "雨" in key or "雪" in key],
            ],
            "limits": {
                **LIMITS,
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
                    if key in fields:
                        daily[key] = value
                if "weather" in fields:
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
        slots, summary, season = [], "", ""
        if manual or (target >= today and not (state and state.environment.weather)):
            weather = self._weather(day, override, forecast)
            slots, summary, season = (
                weather.slots,
                weather.summary,
                weather.season.label,
            )
            source = "override" if manual else weather.source
        elif state:
            slots, summary, season = (
                state.environment.weather,
                state.environment.weather_summary,
                state.environment.season,
            )
            source = (
                "forecast"
                if state.environment.weather_source == "forecast"
                else "state"
            )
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
            "weather_override": manual,
            "weather_forecast": {
                "enabled": forecast["enabled"],
                "place": forecast["place"],
            },
            "weather_manual_draft": [
                slot.to_dict() for slot in self._weather(day, override).slots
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
            slots = (
                updated.environment.weather
                or self._weather(now.date(), self.states.override(today)).slots
            )
            with self.states.transaction(updated):
                return {
                    "date": today,
                    "state": self._state_with_weather(updated, slots),
                    "message": "日程已保存。",
                }

    async def save_weather(self, data: dict) -> dict:
        if "forecast" in data and "weather" not in data:
            return await self._save_forecast_settings(data)
        return await self._change_weather(data, reset=False)

    async def reset_weather(self, data: dict) -> dict:
        return await self._change_weather(data, reset=True)

    async def _save_forecast_settings(self, data: dict) -> dict:
        async with self._write() as now:
            target = iso_date(data.get("date"))
            if target not in (now.date(), now.date() + timedelta(days=1)):
                raise ValueError("只能编辑今天或明天的天气。")

        message = "真实天气设置已保存。"
        async with self._generation_lock:
            async with self._state_lock:
                day = self.clock.now().date()
                today = day.isoformat()
                state = self.states.current()
                manual = self.states.override(today) is not None
                settings = self._forecast_settings(data["forecast"])
                forecast = self.states.forecast(today, settings)
            captured = await self._capture_forecast(day, forecast)
            async with self._state_lock:
                with self.states.transaction():
                    self.states.save_setting("forecast", settings)
                    if captured:
                        self.states.save_forecast(forecast)

            if forecast["enabled"]:
                weather = self._weather(day, None, forecast)
                if not weather.is_forecast:
                    message = "设置已保存，暂未获取到今日真实天气。"
                elif state and state.date == today:
                    previous_summary = forecast["summary"]
                    try:
                        if not previous_summary:
                            config = PluginConfig.from_mapping(self.raw_config)
                            forecast[
                                "summary"
                            ] = await self.generator.summarize_weather(
                                weather, config, WEATHER_SUMMARY_INSTRUCTIONS
                            )
                    except Exception as exc:
                        self.log.warning(f"Weather summary failed for {today}: {exc}")
                        message = "已获取今日预报，天气摘要生成失败，当前天气保留。"
                    else:
                        weather.summary = forecast["summary"]
                        update = None
                        if not manual:
                            env = Environment.from_weather(
                                weather,
                                state.environment.holiday,
                                state.environment.active_plans,
                            )
                            if state.environment != env:
                                update = replace(
                                    state,
                                    environment=env,
                                    updated_at=self.clock.now().isoformat(),
                                )
                        if forecast["summary"] != previous_summary or update:
                            async with self._state_lock:
                                with self.states.transaction(update):
                                    self.states.save_forecast(forecast)
                        message = (
                            "已获取今日真实天气，当前使用手动预设。"
                            if manual
                            else "今日真实天气已就绪。"
                        )
                else:
                    message = "设置已保存，已获取今日真实天气。"
        return {
            **await self.get_state({"date": target.isoformat()}),
            "message": message,
        }

    @staticmethod
    def _forecast_settings(settings: object) -> dict:
        if not isinstance(settings, dict):
            raise ValueError("真实天气设置无效。")
        enabled = settings.get("enabled")
        place = settings.get("place")
        if not isinstance(enabled, bool) or not isinstance(place, str):
            raise ValueError("真实天气设置无效。")
        place = place.strip()
        if len(place) > 80 or (enabled and not place):
            raise ValueError("请输入有效地点，例如北京或上海，最多 80 字。")
        return {"enabled": enabled, "place": place}

    async def _change_weather(self, data: dict, reset: bool) -> dict:
        async with self._write() as now:
            today = now.date()
            day = iso_date(data.get("date"))
            if day not in (today, today + timedelta(days=1)):
                raise ValueError("只能编辑今天或明天的天气。")
            target = day.isoformat()
            settings = (
                self._forecast_settings(data["forecast"])
                if "forecast" in data and not reset
                else None
            )
            if reset:
                forecast = self.states.forecast(target)
                # A captured forecast may still be waiting for its model summary.
                weather = self._weather(
                    day, None, forecast if forecast["summary"] else None
                )
            else:
                rows = data.get("weather")
                if not isinstance(rows, list) or not rows:
                    raise ValueError("天气至少需要一个时段。")
                slots = [WeatherSlot.from_dict(row) for row in rows]
                if any(
                    slot is None or slot.time not in NATURAL_SLOT_RANGES
                    for slot in slots
                ):
                    raise ValueError("天气时段数据无效，请检查时段、天气与气温。")
                weather = generate_day_weather(day, slots, source="manual")
            state = self.states.current()
            update = None
            if day == today and state and state.date == target:
                environment = Environment.from_weather(
                    weather, state.environment.holiday, state.environment.active_plans
                )
                update = replace(
                    state, environment=environment, updated_at=now.isoformat()
                )
            with self.states.transaction(update):
                if settings:
                    self.states.save_setting("forecast", settings)
                self.states.save_override(target, None if reset else weather.slots)
            result = self._schedule_state(target, now)
            result["message"] = "天气已恢复为自动生成。" if reset else "天气已保存。"
            return result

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
