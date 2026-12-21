import asyncio
import json
import sqlite3
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from astrbot_plugin_dynamic_life_state.core import service as service_module
from astrbot_plugin_dynamic_life_state.core.models import CONTENT_FIELDS, PluginConfig
from astrbot_plugin_dynamic_life_state.utils.holiday import get_holiday
from astrbot_plugin_dynamic_life_state.utils.time_slot import (
    CHINA_TIMEZONE,
    resolve_timezone,
)


def test_configured_timezones_select_national_holidays():
    holidays = {
        "Asia/Shanghai": date(2026, 10, 1),
        "Asia/Tokyo": date(2026, 2, 11),
        "Europe/London": date(2026, 5, 4),
        "America/New_York": date(2026, 7, 4),
        "America/Los_Angeles": date(2026, 7, 4),
    }
    for name, holiday in holidays.items():
        key, tz = resolve_timezone(name)
        assert (
            PluginConfig.from_mapping({"timezone": name}).timezone
            == key
            == tz.key
            == name
        )
        assert get_holiday(holiday, name) != "无"
        assert get_holiday(date(2026, 11, 27), name) == "无"
    for invalid in ("UTC", None, []):
        assert resolve_timezone(invalid) == ("Asia/Shanghai", CHINA_TIMEZONE)
        assert (
            PluginConfig.from_mapping({"timezone": invalid}).timezone == "Asia/Shanghai"
        )
    assert get_holiday(date(2026, 10, 1), "UTC") == get_holiday(date(2026, 10, 1))


async def test_generation_uses_local_date_and_holiday(service, day):
    name, tz = resolve_timezone("America/Los_Angeles")
    service.raw_config["timezone"] = name
    service.clock.value = datetime(2026, 7, 5, 8, tzinfo=CHINA_TIMEZONE).astimezone(tz)
    service.ports.complete.return_value = json.dumps({**day, "date": "2026-07-04"})
    await service.save_weather({"mode": "disabled"})
    state = await service.generate()
    assert state.date == "2026-07-04" and state.generated_at.endswith("-07:00")
    assert state.environment.holiday == get_holiday(date(2026, 7, 4), name) != "无"
    assert state.environment.holiday in service.ports.complete.await_args.args[1]
    assert (await service.get_state({}))["today"] == state.date


async def test_cold_start_is_session_scoped_and_never_waits_for_the_model(service, day):
    started, release = asyncio.Event(), asyncio.Event()

    async def blocked(*args):
        started.set()
        await release.wait()
        return json.dumps(day)

    service.ports.complete.side_effect = blocked
    service.raw_config.update(session_list_mode="whitelist", session_list=["on"])
    assert await service.injection("off", [], lambda: False) is None
    assert service._background is None
    try:
        assert (
            await asyncio.wait_for(service.injection("on", [], lambda: False), 2)
            is None
        )
        await asyncio.wait_for(started.wait(), 2)
        task = service._background
        assert (
            await asyncio.wait_for(service.injection("on", [], lambda: False), 2)
            is None
        )
        assert service._background is task and not service.states.db.in_transaction
        with pytest.raises(ValueError, match="正在生成"):
            await asyncio.wait_for(
                service.save_customization({"routine_skeleton": "早起"}), 2
            )
    finally:
        release.set()
    await asyncio.wait_for(task, 2)
    service.ports.complete.assert_awaited_once()
    assert "复习" not in await service.tool("off")
    service.states.db.set_authorizer(lambda *_: sqlite3.SQLITE_DENY)
    assert "复习" in await service.injection("on", [], lambda: False)


async def test_manual_edits_change_live_snapshot_without_rewriting_generation(
    service, day
):
    await service.save_plan({"title": "原规划", "start_date": day["date"]})
    original = await service.generate(extra="仅此次生成")
    service.clock.value += timedelta(hours=1)
    plan = (await service.list_plans({}))["active_plans"][0]
    await service.save_plan({**plan, "title": "新规划"})
    await service.save_weather(
        {
            "date": original.date,
            "weather": [dict(time="凌晨", condition="阴", temperature=1)],
        }
    )
    await service.save_schedule({**day, "schedule_summary": "新概况"})
    service.initialize()
    edited = service.states.current()
    assert edited.generated_at == original.generated_at != edited.updated_at
    assert edited.generation_context == original.generation_context
    assert edited.generation_context.active_plans[0].title == "原规划"
    assert edited.environment.weather_source == "manual"
    assert edited.schedule.schedule_summary == "新概况"
    text = await service.injection("on", [], lambda: False)
    assert "新规划" in text and "原规划" not in text
    assert "generation_context" not in (await service.get_state({}))["state"]
    dump = "\n".join(service.states.db.iterdump())
    assert "人设正文" not in dump and "仅此次生成" not in dump


async def test_plan_expiry_and_restore_do_not_change_yesterday(service, day):
    date = day["date"]
    await service.save_plan({"title": "考试", "start_date": date, "end_date": date})
    yesterday = await service.generate()
    service.clock.value += timedelta(days=1)
    before = service.states.db.total_changes
    assert (await service.get_state({}))["state"] is None
    (archived,) = (await service.list_plans({}))["archived_plans"]
    assert service.states.db.total_changes == before
    service.ports.complete.return_value = json.dumps({**day, "date": "2026-11-28"})
    assert not (await service.generate()).environment.active_plans
    await service.restore_plan({"id": archived["id"], "end_date": ""})
    assert "考试" in await service.tool("on")
    await service.delete_plan({"id": archived["id"]})
    assert "考试" not in await service.tool("on")
    assert service.states.get(date) == yesterday
    assert "考试" in await service.tool("on", date)


async def test_config_validation_and_persistence_are_all_or_nothing(
    service, monkeypatch
):
    original = dict(service.raw_config)
    initial = await service.get_config({})
    valid = {**initial, "session_list_mode": "whitelist", "session_list": ["group"]}
    for key, bad in (
        ("session_list_mode", "invalid"),
        ("session_list", [123]),
        ("history_reference_days", True),
        ("history_reference_days", 8),
        ("history_retention_days", False),
        ("history_retention_days", -2),
        ("injection_mode", []),
        ("injection_time_scope", "yesterday"),
        ("injection_content_fields", ["invalid"]),
        ("weather_forecast", {"mode": "forecast", "place": " "}),
    ):
        with pytest.raises(ValueError):
            await service.save_config({**valid, key: bad})
    service.ports.save_config.assert_not_called()
    assert service.raw_config == original and not service.states.db.total_changes

    fetch = AsyncMock()
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    service.ports.save_config.side_effect = OSError("disk full")
    with pytest.raises(OSError):
        await service.save_config(
            {**valid, "weather_forecast": {"mode": "forecast", "place": "东京"}}
        )
    fetch.assert_not_awaited()
    assert service.raw_config == original
    assert await service.get_config({}) == initial
    assert not service.states.db.total_changes


async def test_failed_weather_commit_restores_host_config(service):
    original = dict(service.raw_config)
    data = await service.get_config({})
    data.update(session_list=["new"], weather_forecast={"mode": "disabled"})
    service.states.db.execute("""CREATE TEMP TRIGGER reject_settings BEFORE INSERT ON settings
        BEGIN SELECT RAISE(ABORT, 'quota'); END""")
    snapshots = []
    service.ports.save_config.side_effect = lambda: snapshots.append(
        dict(service.raw_config)
    )
    with pytest.raises(sqlite3.IntegrityError):
        await service.save_config(data)
    assert snapshots[-1] == service.raw_config == original
    assert service.states.forecast_settings()["mode"] == "simulated"


async def test_config_normalizes_lists_and_updates_bot_view_without_weather_request(
    service, monkeypatch
):
    await service.generate()
    service.raw_config.update(history_retention_days=-1, persona_id="persona")
    with service.states.transaction():
        service.states.save_setting("forecast", {"enabled": True, "place": "重庆"})
    fetch = AsyncMock()
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    config = await service.get_config({})
    assert config == {
        "session_list_mode": "none",
        "session_list": [],
        "history_reference_days": 3,
        "history_retention_days": -1,
        "injection_mode": "extra_user_content_parts",
        "injection_time_scope": "current",
        "injection_content_fields": list(CONTENT_FIELDS),
        "weather_forecast": {
            "enabled": True,
            "mode": "forecast",
            "place": "重庆",
            "fallback_policy": "none",
        },
    }
    config.update(
        session_list_mode="whitelist",
        session_list=[" A ", "", "B", "A"],
        history_retention_days=1,
        injection_mode="fake_tool_call",
        injection_time_scope="full",
        injection_content_fields=["note", "outfit", "note"],
    )
    config["weather_forecast"]["place"] = " 重庆 "
    result = await service.save_config(config)
    assert result["session_list"] == ["A", "B"]
    assert result["injection_content_fields"] == ["outfit", "note"]
    assert result["history_retention_days"] == 1
    assert result["message"] == "配置已保存。"
    assert service.raw_config["persona_id"] == "persona"
    service.ports.save_config.assert_called_once_with()
    assert await service.injection("excluded", [], lambda: False) is None
    preview = await service.get_bot_view({})
    assert preview["time_scope"] == "full" and preview["content_fields"] == [
        "outfit",
        "note",
    ]
    fetch.assert_not_awaited()
    service.ports.complete.assert_awaited_once()
