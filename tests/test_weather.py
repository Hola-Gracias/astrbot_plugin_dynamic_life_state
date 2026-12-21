import asyncio
import json
import logging
from datetime import date, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientResponseError
from astrbot_plugin_dynamic_life_state.core import service as service_module
from astrbot_plugin_dynamic_life_state.core.models import parse_timeline
from astrbot_plugin_dynamic_life_state.utils import weather_forecast
from astrbot_plugin_dynamic_life_state.utils.time_slot import resolve_timezone
from astrbot_plugin_dynamic_life_state.utils.weather import (
    NATURAL_SLOT_NAMES,
    WeatherSlot,
    find_outfit_conflicts,
    format_season_prompt,
    generate_day_weather,
)
from astrbot_plugin_dynamic_life_state.utils.weather_forecast import (
    ForecastResult,
    _parse_forecast,
)


def _hourly(target, hours=range(24)):
    return {
        "time": [f"{target}T{h:02}:00" for h in hours],
        "temperature_2m": list(hours),
        "weather_code": [0] * len(hours),
        "precipitation_probability": [None] * len(hours),
        "wind_speed_10m": [0] * len(hours),
        "wind_direction_10m": [None] * len(hours),
    }


def _result(slots):
    return ForecastResult(slots, 35.68, 139.69, "东京 · 日本")


def test_forecast_aggregates_local_hours_by_significance_and_peak_wind():
    target = date(2026, 11, 27)
    hourly = _hourly(target)
    hourly["temperature_2m"][:3] = [12, None, 13]
    hourly["weather_code"][:6] = [0, 95, 65, 0, 80, 71]
    hourly["precipitation_probability"][:6] = [40, 32, 85, 0, 101, None]
    hourly["wind_speed_10m"][:3] = [11, 19.6, 6]
    hourly["wind_direction_10m"][:3] = [90, 180, 0]
    hourly["weather_code"][-3:] = [900, 901, 902]
    slots = _parse_forecast({"hourly": hourly}, target)
    assert len(slots) == 8
    assert slots[0] == WeatherSlot.at(
        "00:00",
        "雷阵雨",
        13,
        precipitation="雷阵雨",
        precipitation_probability=85,
        wind="南风 4级",
    )
    assert slots[1].condition == "小雪" and slots[1].precipitation_probability == 100
    assert slots[2] == WeatherSlot.at("06:00", "晴", 7, wind="静风")
    assert slots[-1].condition == "未知" and slots[-1].end == "24:00"
    with pytest.raises(ValueError):
        _parse_forecast({"hourly": hourly}, target + timedelta(days=1))
    hourly["temperature_2m"][:3] = [None] * 3
    with pytest.raises(ValueError, match="temperature"):
        _parse_forecast({"hourly": hourly}, target)


def test_forecast_handles_skipped_and_repeated_dst_hours_but_rejects_empty_buckets():
    for target, hours in (
        (date(2026, 3, 8), [0, 1, *range(3, 24)]),
        (date(2026, 11, 1), [0, 1, 1, *range(2, 24)]),
    ):
        hourly = _hourly(target, hours)
        hourly["temperature_2m"][1] = 10
        slots = _parse_forecast({"hourly": hourly}, target)
        assert len(slots) == 8 and slots[0].temperature == (
            5 if len(hours) == 23 else 3
        )
        assert slots[1].start == "03:00" and slots[-1].end == "24:00"
    with pytest.raises(ValueError):
        _parse_forecast({"hourly": _hourly(target, range(3, 24))}, target)


async def test_open_meteo_location_lookup_and_cache_lifecycle(service, monkeypatch):
    target = date(2026, 12, 21)
    name, tz = resolve_timezone("Asia/Tokyo")
    service.raw_config["timezone"] = name
    service.clock.value = service.clock.now().replace(month=12, day=21, tzinfo=tz)
    get = MagicMock()
    monkeypatch.setattr(weather_forecast.ClientSession, "get", get)
    forecast = {"hourly": _hourly(target)}
    result = AsyncMock(
        side_effect=[
            {},
            {
                "results": [
                    dict(
                        name="重庆",
                        admin1="重庆市",
                        country="中国",
                        latitude=29.56,
                        longitude=106.55,
                    )
                ]
            },
            forecast,
            forecast,
            {
                "results": [
                    dict(
                        name="悉尼",
                        country="澳大利亚",
                        latitude=-33.87,
                        longitude=151.21,
                    )
                ]
            },
            forecast,
            {},
            {"results": [dict(latitude=91, longitude=1)]},
        ]
    )
    get.return_value.__aenter__.return_value = MagicMock(json=result)
    north = await service.save_weather({"mode": "forecast", "place": "重庆市"})
    assert north["season"] == "初冬"
    assert [c.kwargs["params"]["name"] for c in get.call_args_list[:2]] == [
        "重庆市",
        "重庆",
    ]
    assert (
        get.call_args_list[0].args[0]
        == "https://geocoding-api.open-meteo.com/v1/search"
    )
    assert get.call_args.args[0] == "https://api.open-meteo.com/v1/forecast"
    params = get.call_args.kwargs["params"]
    assert params["timezone"] == name
    assert "precipitation" not in params["hourly"].split(",")
    assert params["start_date"] == params["end_date"] == target.isoformat()
    assert (params["latitude"], params["longitude"]) == (29.56, 106.55)
    assert service.states.forecast_settings()["resolved_place"] == "重庆 · 中国"
    service.initialize()
    config = await service.get_config({})
    config["weather_forecast"].update(
        place=" 重庆市 ", fallback_policy="simulated", latitude=1, longitude=2
    )
    await service.save_config(config)
    await service.refresh_weather({})
    assert get.call_count == 4 and get.call_args.kwargs["params"] == params
    south = await service.save_weather({"mode": "forecast", "place": "悉尼"})
    assert get.call_args_list[4].kwargs["params"]["name"] == "悉尼"
    assert south["season"] == "初夏"
    assert service.states.forecast_settings()["latitude"] == -33.87
    await service.save_weather({"mode": "disabled", "place": "悉尼"})
    cached = service.states.setting("forecast", {})
    assert (
        cached["latitude"] is cached["longitude"] is None
        and cached["resolved_place"] == ""
    )
    for place in ("无结果", "无效坐标"):
        with pytest.raises(ValueError, match="Unknown forecast location"):
            await weather_forecast.fetch_weather_forecast(place, target)


async def test_timezone_change_discards_forecast_but_reuses_coordinates(
    service, day, monkeypatch
):
    slots = _parse_forecast(
        {"hourly": _hourly(day["date"])}, service.clock.now().date()
    )
    fetch = AsyncMock(return_value=_result(slots))
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    await service.save_weather({"mode": "forecast", "place": "东京"})
    name, tz = resolve_timezone("Asia/Tokyo")
    service.raw_config["timezone"] = name
    service.clock.value = service.clock.now().astimezone(tz)
    service.initialize()
    assert not (await service.get_state({}))["weather"]
    service.ports.complete.return_value = json.dumps({**day, "weather_summary": "晴"})
    generated = await service.generate()
    assert fetch.await_count == 2
    assert fetch.await_args.kwargs["latitude"] == 35.68
    assert fetch.await_args.kwargs["timezone_name"] == name
    assert generated.environment.captured_at.endswith("+09:00")
    with service.states.transaction():
        service.states.db.execute("UPDATE weather_forecasts SET captured_at='invalid'")
        assert not service.states.forecast(day["date"])["slots"]
        service.states.db.execute("UPDATE weather_forecasts SET captured_at=''")
        assert service.states.forecast(day["date"])["slots"] == slots


async def test_forecast_transport_errors_are_reported_as_unavailable(monkeypatch):
    get = MagicMock()
    monkeypatch.setattr(weather_forecast.ClientSession, "get", get)
    response = MagicMock()
    get.return_value.__aenter__.return_value = response
    response.raise_for_status.side_effect = ClientResponseError(None, (), status=503)
    with pytest.raises(ValueError, match="HTTP 503"):
        await weather_forecast.fetch_weather_forecast("香港", date(2026, 11, 27))
    response.raise_for_status.side_effect = None
    response.json = AsyncMock(side_effect=json.JSONDecodeError("bad JSON", "", 0))
    with pytest.raises(ValueError, match="JSONDecodeError"):
        await weather_forecast.fetch_weather_forecast("东京", date(2026, 11, 27))
    get.return_value.__aenter__.side_effect = asyncio.TimeoutError()
    with pytest.raises(ValueError, match="TimeoutError"):
        await weather_forecast.fetch_weather_forecast("东京", date(2026, 11, 27))


async def test_cached_forecast_survives_failed_generation_and_manual_override(
    service, day, monkeypatch
):
    slots = [WeatherSlot.at(f"{h:02}:00", "晴", h) for h in range(0, 24, 3)]
    fetch = AsyncMock(return_value=_result(slots))
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    date = day["date"]
    await service.save_weather(
        {"date": date, "forecast": {"enabled": True, "place": "北京"}}
    )
    service.ports.complete.side_effect = [
        RuntimeError("unavailable"),
        json.dumps({**day, "weather_summary": "全天晴"}),
    ]
    with pytest.raises(RuntimeError):
        await service.generate()
    service.initialize()
    generated = await service.generate()
    assert (
        generated.generation_context.weather_summary
        == generated.environment.weather_summary
        == "全天晴"
    )
    service.clock.value += timedelta(hours=6)
    assert "15℃" in await service.injection("on", [], lambda: False)
    view = await service.get_state({})
    assert view["state"]["timeline"][-1]["weather"]["temperature"] == 12
    await service.save_weather(
        {"date": date, "weather": [dict(time="下午", condition="阴", temperature=6)]}
    )
    assert "阴，6℃" in await service.injection("on", [], lambda: False)
    restored = await service.reset_weather({"date": date})
    assert (
        restored["weather_summary"] == "全天晴"
        and restored["weather_source"] == "forecast"
    )
    fetch.assert_awaited_once()


async def test_new_location_keeps_published_weather_until_summary_succeeds(
    service, monkeypatch
):
    original = await service.generate()
    fetch = AsyncMock(
        side_effect=[
            _result([WeatherSlot.at(f"{h:02}:00", "晴", temp) for h in range(0, 24, 3)])
            for temp in (7, 18)
        ]
    )
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    service.ports.complete.side_effect = [
        json.dumps({"weather_summary": "北京晴"}),
        RuntimeError("model"),
        json.dumps({"weather_summary": "上海晴"}),
    ]
    settings = {"date": original.date, "forecast": {"place": "北京", "enabled": True}}
    await service.save_weather(settings)
    prompt = service.ports.complete.await_args.args[1]
    assert "00:00-03:00" in prompt and "21:00-24:00" in prompt
    assert "今日天气概览" not in prompt and "日程" not in prompt
    settings["forecast"]["place"] = "上海"
    config = await service.get_config({})
    result = await service.save_config(
        {**config, "weather_forecast": settings["forecast"]}
    )
    assert "摘要生成失败" in result["message"]
    service.initialize()
    assert service.states.current().environment.place == "北京"
    await service.save_weather(settings)
    state = service.states.current()
    assert (
        state.environment.weather[0].temperature == 18
        and state.environment.place == "上海"
    )
    assert (
        state.generated_at == original.generated_at
        and state.schedule == original.schedule
    )
    assert [call.args[0] for call in fetch.await_args_list] == ["北京", "上海"]


async def test_disabled_weather_stays_empty_through_edit_restart_and_delivery(
    service, day, monkeypatch
):
    fetch = AsyncMock()
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    view = await service.save_weather({"mode": "disabled", "enabled": True})
    assert view["weather"] == [] and view["weather_source"] == "none"
    day["timeline"][0]["outfit"] = "短袖、凉鞋"
    service.ports.complete.return_value = json.dumps(day)
    state = await service.generate()
    service.ports.complete.assert_awaited_once()
    prompt = service.ports.complete.await_args.args[1]
    assert "人设与日程" in prompt and "节日" in prompt
    assert all(
        word not in prompt for word in ("天气", "季节", "气温", "weather_summary")
    )
    env = state.environment
    assert env.weather_source == "none" and env.weather == []
    assert env.weather_summary == env.season == env.place == env.captured_at == ""
    context = state.generation_context
    assert (
        context.weather_source == "none"
        and context.weather_summary == context.place == ""
    )

    # A saved snapshot remains authoritative even if preview defaults differ.
    with service.states.transaction():
        service.states.save_setting("forecast", {"enabled": False, "place": ""})
    service.initialize()
    saved = await service.save_schedule(day)
    view = await service.get_state({})
    assert view["weather_source"] == "none" and not view["weather"]
    bot = await service.get_bot_view({})
    assert {"season", "weather_summary"}.isdisjoint(bot["daily"])
    for rows in (saved["state"]["timeline"], view["state"]["timeline"], bot["slices"]):
        assert all("weather" not in row for row in rows)
    for text in (
        bot["preview_text"],
        await service.injection("on", [], lambda: False),
        await service.tool("on"),
        *[reply async for reply in service.command("full")],
    ):
        assert "季节" not in text and "天气" not in text
    fetch.assert_not_awaited()


@pytest.mark.parametrize(
    "mode, source", [("simulated", "generated"), ("disabled", "none")]
)
async def test_switch_away_from_forecast_is_immediate_and_ignores_cache(
    service, day, monkeypatch, mode, source
):
    slots = [WeatherSlot.at(f"{h:02}:00", "晴", 21) for h in range(0, 24, 3)]
    fetch = AsyncMock(return_value=_result(slots))
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    await service.save_weather({"enabled": True, "place": " 重庆 "})
    service.ports.complete.return_value = json.dumps(
        {**day, "weather_summary": "晴，21℃"}
    )
    original = await service.generate()
    assert original.environment.weather_source == "forecast"
    changed = await service.save_weather(
        {
            "date": day["date"],
            "forecast": {"mode": mode, "enabled": True, "place": "重庆"},
        }
    )
    assert changed["weather_source"] == source
    assert not changed["weather_forecast"]["enabled"]
    assert not service.states.forecast(day["date"])["slots"]
    assert service.states.current().schedule == original.schedule
    assert service.states.current().environment.weather_source == source
    assert (await service.generate(force=True)).environment.weather_source == source
    await service.save_weather(
        {
            "date": day["date"],
            "weather": [dict(time="上午", condition="小雨", temperature=7)],
        }
    )
    assert service.states.current().environment.weather_source == "manual"
    restored = await service.reset_weather({"date": day["date"]})
    assert restored["weather_source"] == source
    assert restored["weather"] == changed["weather"]
    await service.save_weather({"mode": "forecast", "place": "重庆"})
    assert service.states.current().environment.weather == slots
    fetch.assert_awaited_once()


@pytest.mark.parametrize(
    "policy, source", [("none", "none"), ("simulated", "generated")]
)
async def test_forecast_failure_policy_applies_on_save_and_generation(
    service, day, monkeypatch, caplog, policy, source
):
    fetch = AsyncMock(side_effect=ValueError("timeout"))
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    await service.generate()
    settings = {"mode": "forecast", "place": "伦敦"}
    if policy == "simulated":
        settings["fallback_policy"] = policy
    saved = await service.save_weather({"date": day["date"], "forecast": settings})
    assert saved["weather_source"] == source
    assert saved["weather_forecast"]["fallback_policy"] == policy
    caplog.clear()
    state = await service.generate(force=True)
    assert state.environment.weather_source == source
    assert bool(state.environment.weather) == (policy == "simulated")
    assert ("今日天气概览" in service.ports.complete.await_args.args[1]) == (
        policy == "simulated"
    )
    assert any(
        record.levelno == logging.WARNING
        and all(
            word in record.message for word in (day["date"], "伦敦", "timeout", policy)
        )
        for record in caplog.records
    )
    assert (await service.get_state({}))["weather"] == saved["weather"]
    assert fetch.await_count == 2


async def test_legacy_settings_and_reset_restore_unsummarized_forecast(
    service, day, monkeypatch
):
    slots = [WeatherSlot.at(f"{h:02}:00", "多云", 19) for h in range(0, 24, 3)]
    fetch = AsyncMock(return_value=_result(slots))
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    for enabled, mode in ((False, "simulated"), (True, "forecast")):
        with service.states.transaction():
            service.states.save_setting(
                "forecast", {"enabled": enabled, "place": " 东京 "}
            )
        assert (await service.get_state({}))["weather_forecast"] == {
            "enabled": enabled,
            "mode": mode,
            "place": "东京",
            "fallback_policy": "none",
        }
    fetch.assert_not_awaited()
    await service.save_weather(
        {"mode": "forecast", "place": "东京", "fallback_policy": "simulated"}
    )
    saved = await service.save_weather(
        {"date": day["date"], "forecast": {"enabled": True, "place": "东京"}}
    )
    assert saved["weather_forecast"]["fallback_policy"] == "simulated"
    assert service.states.forecast(day["date"])["summary"] == ""
    manual = await service.save_weather(
        {
            "date": day["date"],
            "weather": [dict(time="上午", condition="晴", temperature=10)],
        }
    )
    assert manual["weather_forecast"] == saved["weather_forecast"]
    assert (await service.generate()).environment.weather_source == "manual"
    restored = await service.reset_weather({"date": day["date"]})
    assert (
        restored["weather_source"] == "forecast"
        and restored["weather_summary"] == "多云，19~19℃"
    )
    assert service.states.current().environment.weather == slots
    fetch.assert_awaited_once()


async def test_invalid_settings_do_not_overwrite_saved_mode(service):
    await service.save_weather({"mode": "disabled"})
    for settings in (
        {"mode": "unknown"},
        {"mode": "forecast", "place": "  "},
        {"mode": "simulated", "place": "城" * 81},
        {"enabled": "false"},
        {"mode": "disabled", "fallback_policy": "forecast"},
    ):
        with pytest.raises(ValueError):
            await service.save_weather({"forecast": settings})
    assert (await service.get_state({}))["weather_forecast"]["mode"] == "disabled"


def test_temperature_and_observed_conditions_drive_guidance(day):
    entries = parse_timeline(day["timeline"])
    for month, low, high, outfit in (
        (1, 20, 27, "短袖"),
        (6, 3, 9, "羽绒服"),
        (1, 7, 12, "外套"),
    ):
        entries[0].outfit = outfit
        weather = generate_day_weather(
            date(2026, month, 1),
            [
                WeatherSlot.at("00:00", "晴", low),
                WeatherSlot.at("12:00", "晴", high),
            ],
            source="forecast",
        )
        assert not find_outfit_conflicts(entries, weather)
        guidance = format_season_prompt(weather)
        assert f"{low}~{high}℃" in guidance
        assert all(
            word not in guidance
            for word in ("温带季风气候", "北方", "结冰", "活动建议", "禁止")
        )
    wet = generate_day_weather(
        date(2026, 1, 1),
        [
            WeatherSlot.at("00:00", "雷阵雨", 25, wind="西风 5级"),
            WeatherSlot.at("12:00", "晴", 33),
        ],
        source="forecast",
    )
    guidance = format_season_prompt(wet)
    assert all(word in guidance for word in ("带伞", "室内", "防暑", "大风"))
    assert "防滑" not in guidance


@pytest.mark.parametrize(
    "low,high,items", [(-2, 5, ("短袖", "凉鞋")), (25, 33, ("羽绒服", "厚毛衣"))]
)
async def test_outfit_correction_uses_measured_temperatures(
    service, day, low, high, items
):
    await service.save_weather(
        {
            "date": day["date"],
            "weather": [
                dict(time=name, condition="晴", temperature=low if i == 0 else high)
                for i, name in enumerate(NATURAL_SLOT_NAMES)
            ],
        }
    )
    invalid = [
        dict(row, outfit=item) for row, item in zip(day["timeline"], (*items, "长裤"))
    ]
    service.ports.complete.side_effect = [
        json.dumps({**day, "timeline": invalid}),
        json.dumps(day),
    ]
    await service.generate()
    correction = service.ports.complete.await_args.args[1].split("以下穿搭")[-1]
    assert f"今日气温（{low}~{high}℃）" in correction and all(
        item in correction for item in items
    )


async def test_weather_save_preserves_regeneration_queued_ahead_of_it(service, day):
    await service.generate()
    service.ports.complete.return_value = json.dumps(
        {**day, "schedule_summary": "新日程"}
    )
    async with service._generation_lock:
        queued = asyncio.create_task(service.generate(force=True))
        # Let regeneration queue first, then save during the lock handoff.
        await asyncio.sleep(0)

    await service.save_weather({"mode": "disabled"})
    regenerated = await queued
    current = service.states.current()
    assert current == service.states.get(day["date"])
    assert current.schedule == regenerated.schedule
    assert current.schedule.schedule_summary == "新日程"
    assert current.environment.weather_source == "none"


async def test_forecast_finishing_after_midnight_preserves_yesterday(
    service, day, monkeypatch
):
    original = await service.generate()

    async def fetch(place, target, **kwargs):
        service.clock.value += timedelta(days=1)
        return _result(
            [WeatherSlot.at(f"{h:02}:00", "晴", 19) for h in range(0, 24, 3)]
        )

    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    service.ports.complete.return_value = json.dumps({"weather_summary": "晴，19℃"})
    await service.save_weather({"mode": "forecast", "place": "香港"})
    assert service.states.get(day["date"]) == original
    today = await service.get_state({})
    assert today["weather_forecast"]["mode"] == "forecast"
    assert not today["weather"] and today["state"] is None


async def test_manual_override_defers_fetch_until_reset_and_keeps_reads_available(
    service, day, monkeypatch
):
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(place, target, **kwargs):
        started.set()
        await release.wait()
        return _result(
            [WeatherSlot.at(f"{h:02}:00", "晴", 19) for h in range(0, 24, 3)]
        )

    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    await service.save_weather(
        {
            "date": day["date"],
            "forecast": {"enabled": False, "place": ""},
            "weather": [dict(time="上午", temperature=16, condition="阴")],
        }
    )
    assert (await service.generate()).environment.weather_source == "manual"
    await asyncio.wait_for(
        service.save_weather({"mode": "forecast", "place": "香港"}), 2
    )
    assert (
        await asyncio.wait_for(service.generate(force=True), 2)
    ).environment.weather_source == "manual"
    assert not started.is_set()
    task = asyncio.create_task(service.reset_weather({"date": day["date"]}))
    try:
        await asyncio.wait_for(started.wait(), 2)
        assert (await asyncio.wait_for(service.get_state({}), 2))["weather_override"]
        with pytest.raises(ValueError, match="正在生成"):
            await asyncio.wait_for(service.save_schedule(day), 2)
    finally:
        release.set()
        result = await asyncio.wait_for(task, 2)
    assert not result["weather_override"] and result["weather_source"] == "forecast"
    assert service.states.current().environment.place == "香港"


async def test_config_and_refresh_update_snapshots_and_preserve_cached_forecast_on_failure(
    service, day, monkeypatch, caplog
):
    original = await service.generate()
    first = [WeatherSlot.at(f"{h:02}:00", "晴", 21) for h in range(0, 24, 3)]
    second = [WeatherSlot.at(f"{h:02}:00", "阴", 16) for h in range(0, 24, 3)]
    fetch = AsyncMock(
        side_effect=[
            _result(first),
            _result(second),
            ValueError("offline"),
            _result(first),
            _result(second),
        ]
    )
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    service.ports.complete.side_effect = [
        json.dumps({"weather_summary": "全天晴"}),
        json.dumps({"weather_summary": "全天阴"}),
        RuntimeError("model unavailable"),
    ]
    config = await service.get_config({})
    config["weather_forecast"] = {"mode": "forecast", "place": "东京"}
    saved = await service.save_config(config)
    assert saved["message"] == "配置已保存。"
    assert (
        saved["weather_forecast"] == (await service.get_state({}))["weather_forecast"]
    )
    assert service.states.current().environment.weather == first
    assert (await service.get_state({}))["weather_place"] == "东京"
    service.clock.value += timedelta(minutes=5)
    result = await service.refresh_weather({})
    assert result["message"] == "天气预报已刷新。"
    assert result["weather_summary"] == "全天阴"
    cache = service.states.forecast(day["date"])
    assert (
        cache["slots"] == second
        and cache["captured_at"] == service.clock.now().isoformat()
    )
    state = service.states.current()
    assert state.environment.weather == second and state.schedule == original.schedule
    assert state.generation_context == original.generation_context

    failed = await service.refresh_weather({"date": day["date"]})
    assert failed["message"] == "刷新预报失败，已保留当前预报。"
    assert service.states.forecast(day["date"]) == cache
    assert service.states.get(day["date"]) == state == service.states.current()
    assert all(value in caplog.text for value in ("东京", day["date"], "offline"))

    refreshed = await service.refresh_weather({})
    assert refreshed["message"] == "预报已刷新，摘要生成失败，已使用预报概览。"
    assert refreshed["weather_summary"] == "晴，21~21℃"
    assert service.states.forecast(day["date"])["summary"] == ""
    assert "model unavailable" in caplog.text

    tomorrow = await service.refresh_weather({"date": "2026-11-28"})
    assert tomorrow["weather_place"] == "东京" and tomorrow["state"] is None
    assert service.states.current().environment.weather == first
    assert service.ports.complete.await_count == 4
    assert fetch.await_count == 5
    service.clock.value += timedelta(days=1)
    await service.save_weather({"mode": "disabled"})
    past = await service.get_state({"date": day["date"]})
    assert past["weather_place"] == "东京" and past["is_history"]


@pytest.mark.parametrize(
    "policy,source", [("none", "none"), ("simulated", "generated")]
)
async def test_config_and_refresh_without_cache_apply_policy(
    service, monkeypatch, caplog, policy, source
):
    await service.generate()
    fetch = AsyncMock(side_effect=ValueError("network error"))
    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    data = await service.get_config({})
    data["weather_forecast"] = {
        "mode": "forecast",
        "place": "伦敦",
        "fallback_policy": policy,
    }
    saved = await service.save_config(data)
    assert saved["message"] == (
        "未能获取真实天气，当天不使用天气。"
        if policy == "none"
        else "未能获取真实天气，已使用模拟天气。"
    )
    caplog.clear()
    refreshed = await service.refresh_weather({})
    assert refreshed["message"] == saved["message"]
    assert (
        refreshed["weather_source"]
        == service.states.current().environment.weather_source
        == source
    )
    assert not refreshed["weather_place"]
    assert "network error" in caplog.text and "伦敦" in caplog.text
    assert fetch.await_count == 2


async def test_refresh_rejects_invalid_targets_and_does_not_block_readers(
    service, day, monkeypatch
):
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(place, target, **kwargs):
        started.set()
        await release.wait()
        return _result(
            [WeatherSlot.at(f"{h:02}:00", "晴", 16) for h in range(0, 24, 3)]
        )

    monkeypatch.setattr(service_module, "fetch_weather_forecast", fetch)
    with pytest.raises(ValueError, match="只能刷新今天或明天"):
        await service.refresh_weather({"date": "2026-11-26"})
    with pytest.raises(ValueError, match="未启用真实天气"):
        await service.refresh_weather({})
    await service.save_weather(
        {
            "date": day["date"],
            "weather": [dict(time="凌晨", condition="阴", temperature=2)],
        }
    )
    await service.save_weather({"mode": "forecast", "place": "东京"})
    with pytest.raises(ValueError, match="请先清除覆写"):
        await service.refresh_weather({})
    task = asyncio.create_task(service.refresh_weather({"date": "2026-11-28"}))
    try:
        await asyncio.wait_for(started.wait(), 2)
        config = await asyncio.wait_for(service.get_config({}), 2)
        assert (await asyncio.wait_for(service.get_state({}), 2))["weather_override"]
        with pytest.raises(ValueError, match="正在生成"):
            await asyncio.wait_for(service.save_config(config), 2)
    finally:
        release.set()
        await asyncio.wait_for(task, 2)
