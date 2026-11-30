import asyncio
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path

from ..utils.holiday import get_cn_holiday
from ..utils.io import commit_json_files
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
    weather_for_interval,
)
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
    MAX_HISTORY_DAYS,
    OPTIONAL_TIMELINE_FIELDS,
    Clock,
    LifeState,
    Logger,
    Plan,
    PluginConfig,
    RuntimePorts,
    WeatherSlot,
    parse_timeline,
)
from .prompt import build_prompt
from .storage import (
    CustomizationStore,
    PlanStore,
    StateStore,
    WeatherOverrideStore,
    document,
)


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
        self.overrides = WeatherOverrideStore(data_dir)
        self.plans = PlanStore(data_dir)
        self.custom = CustomizationStore(data_dir)
        self.generator = Generator(ports, clock, logger)
        self._state_lock = asyncio.Lock()
        self._generation_lock = asyncio.Lock()
        self._background: asyncio.Task | None = None

    def initialize(self) -> None:
        run_startup_migration(
            self.directory, self.raw_config, self.log, clock=self.clock
        )
        now = self.clock.now()
        self.states.load()
        self._settled_plans(now)
        self.overrides.load(now.date().isoformat())
        defaults = {
            self.plans.path: document(plans=[]),
            self.plans.archive_path: document(plans=[]),
            self.overrides.path: document(overrides={}),
            self.custom.path: self.custom.get(),
        }
        commit_json_files(
            {path: data for path, data in defaults.items() if not path.exists()}
        )
        commit_json_files(
            {
                self.states.history / f"{d}.json": None
                for d in self.states.history_dates()[MAX_HISTORY_DAYS:]
            }
        )

    async def close(self) -> None:
        if self._background:
            self._background.cancel()
            await asyncio.gather(self._background, return_exceptions=True)

    @asynccontextmanager
    async def _write(self):
        async with self._state_lock:
            if self._generation_lock.locked():
                raise ValueError("正在生成，请等待完成后再操作")
            yield self.clock.now()

    def _commit_plans(self, plans: list[Plan], archive: list[Plan], now: datetime):
        changes = self.plans.changes(plans, archive)
        today = now.date().isoformat()
        current = self.states.current()
        effective = self.plans.effective(plans, today)
        update = None
        if current and current.date == today and current.active_plans != effective:
            update = replace(current, active_plans=effective)
        self.states.commit(update, changes)

    def _settled_plans(self, now: datetime):
        plans, archive = self.plans.load()
        if self.plans.settle_expired(plans, archive, now):
            self._commit_plans(plans, archive, now)
        return plans, archive

    async def generate(self, *, force: bool = False, extra: str = "") -> LifeState:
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
                    effective = self.plans.effective(plans, today)
                    weather = self._weather(day, self.overrides.load(today))
                    dates = [d for d in self.states.available_dates() if d < today]
                    history = [
                        self.states.get(d)
                        for d in dates[: config.history_reference_days]
                    ]
                    custom = self.custom.get()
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
                    prompt, config, weather, holiday, effective
                )
                async with self._state_lock:
                    self.states.commit(state)
                return state

    async def daily_generate(self):
        try:
            await self.generate()
        except Exception as exc:
            self.log.error(f"Automatic life state generation failed: {exc}")

    @staticmethod
    def _weather(day, overrides):
        slots = [
            WeatherSlot.from_dict(raw) for raw in overrides.get(day.isoformat(), [])
        ]
        return generate_day_weather(day, [s for s in slots if s])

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
                state.timeline, now.hour * 60 + now.minute, config.injection_time_scope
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
            select_slice_window(state.timeline, now.hour * 60 + now.minute, "full")
            if today
            else [Slice(e) for e in state.timeline]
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
                    Slice(e) for e in resolve_natural_slot_query(state.timeline, arg)
                ]
            else:
                slices = select_slice_window(state.timeline, minute, "current")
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
                for key in ("season", "holiday", "schedule_summary", "style_summary"):
                    if key in fields:
                        daily[key] = getattr(state, key)
                if "weather" in fields:
                    daily["weather_summary"] = state.weather_summary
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
                "weather": [slot.to_dict() for slot in state.weather]
                if state and "weather" in fields
                else [],
                "active_plans": [asdict(plan) for plan in state.active_plans]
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
        overrides = self.overrides.load(today)
        manual = target in overrides
        source = "none"
        slots, summary, season = [], "", ""
        if manual or (target >= today and not (state and state.weather)):
            weather = self._weather(day, overrides)
            slots, summary, season = (
                weather.slots,
                weather.summary,
                weather.season.label,
            )
            source = "override" if manual else "generated"
        elif state:
            slots, summary, season = (
                state.weather,
                state.weather_summary,
                state.season,
            )
            source = "state"
        payload = self._state_with_weather(state, slots) if state else None
        plans = payload["active_plans"] if payload else []
        if not state and target >= today:
            active, _ = self._settled_plans(now)
            plans = [asdict(p) for p in self.plans.effective(active, target)]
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
        }

    @staticmethod
    def _state_with_weather(state: LifeState, slots: list[WeatherSlot]) -> dict:
        payload = state.to_dict()
        for entry, row in zip(state.timeline, payload["timeline"]):
            if slot := weather_for_interval(slots, entry.interval):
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
                timeline=entries,
                holiday=clean_singleline(data.get("holiday"), LIMITS["short_text"])
                or "无",
                schedule_summary=clean_multiline(
                    data.get("schedule_summary"), LIMITS["long_text"]
                ),
                style_summary=clean_multiline(
                    data.get("style_summary"), LIMITS["long_text"]
                ),
            )
            slots = (
                updated.weather
                or self._weather(now.date(), self.overrides.load(today)).slots
            )
            payload = self._state_with_weather(updated, slots)
            self.states.commit(updated)
            return {
                "date": today,
                "state": payload,
                "message": "日程已保存。",
            }

    async def save_weather(self, data: dict) -> dict:
        return await self._change_weather(data, reset=False)

    async def reset_weather(self, data: dict) -> dict:
        return await self._change_weather(data, reset=True)

    async def _change_weather(self, data: dict, reset: bool) -> dict:
        async with self._write() as now:
            today = now.date()
            day = iso_date(data.get("date"))
            if day not in (today, today + timedelta(days=1)):
                raise ValueError("只能编辑今天或明天的天气。")
            overrides = self.overrides.load(today.isoformat())
            target = day.isoformat()
            if reset:
                overrides.pop(target, None)
                weather = generate_day_weather(day)
            else:
                rows = data.get("weather")
                if not isinstance(rows, list) or not rows:
                    raise ValueError("天气至少需要一个时段。")
                slots = [WeatherSlot.from_dict(row) for row in rows]
                if None in slots:
                    raise ValueError("天气时段数据无效，请检查时段、天气与气温。")
                weather = generate_day_weather(day, slots)
                overrides[target] = [s.to_dict() for s in weather.slots]
            changes = {self.overrides.path: document(overrides=overrides)}
            state = self.states.current()
            update = None
            if day == today and state and state.date == target:
                update = replace(
                    state,
                    weather=weather.slots,
                    weather_summary=weather.summary,
                    season=weather.season.label,
                )
            self.states.commit(update, changes)
            result = self._schedule_state(target, now)
            result["message"] = "天气已恢复为自动生成。" if reset else "天气已保存。"
            return result

    async def list_plans(self, data: dict) -> dict:
        async with self._state_lock:
            now = self.clock.now()
            plans, archive = self._settled_plans(now)
            return {
                "active_plans": [asdict(p) for p in plans],
                "archived_plans": [asdict(p) for p in archive],
                "today": now.date().isoformat(),
            }

    async def save_plan(self, data: dict) -> dict:
        async with self._write() as now:
            plans, archive = self._settled_plans(now)
            self.plans.save(plans, data, now)
            self.plans.settle_expired(plans, archive, now)
            self._commit_plans(plans, archive, now)
            return {"message": "规划已保存。"}

    async def delete_plan(self, data: dict) -> dict:
        async with self._write() as now:
            plans, archive = self._settled_plans(now)
            target = archive if data.get("archived") is True else plans
            plan = next((p for p in target if p.id == data.get("id")), None)
            if not plan:
                raise ValueError("找不到要删除的规划。")
            target.remove(plan)
            self._commit_plans(plans, archive, now)
            return {"message": "规划已删除。"}

    async def restore_plan(self, data: dict) -> dict:
        async with self._write() as now:
            plans, archive = self._settled_plans(now)
            plan = next((p for p in archive if p.id == data.get("id")), None)
            if not plan:
                raise ValueError("找不到要恢复的归档规划。")
            end = data.get("end_date", "")
            if end != "" and iso_date(end) < now.date():
                raise ValueError("新的截止日期不能早于今天。")
            archive.remove(plan)
            plans.append(plan)
            self.plans.save(
                plans, {**asdict(plan), "end_date": end, "enabled": True}, now
            )
            self._commit_plans(plans, archive, now)
            return {"message": "规划已恢复。"}

    async def get_customization(self, data: dict) -> dict:
        async with self._state_lock:
            return self.custom.get()

    async def save_customization(self, data: dict) -> dict:
        async with self._write() as now:
            return self.custom.save(data, now)
