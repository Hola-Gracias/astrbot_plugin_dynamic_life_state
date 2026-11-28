import json
from copy import deepcopy
from datetime import timedelta

import pytest
from astrbot_plugin_dynamic_life_state.core.prompt import summarize_history


@pytest.mark.parametrize(
    "problem,reason",
    [
        ("json", "JSON"),
        ("date", "date"),
        ("overlap", "重叠"),
        ("midnight", "跨天"),
        ("missing", "outfit"),
        ("natural", "HH:MM"),
        ("short", "3 条"),
        ("summary", "style_summary"),
    ],
)
async def test_hard_correction(service, day_payload, problem, reason):
    raw = deepcopy(day_payload)
    rows = raw["timeline"]
    if problem == "date":
        raw["date"] = "wrong"
    elif problem == "overlap":
        rows[1]["start"] = "07:30"
    elif problem == "midnight":
        rows[1].update(start="23:00", end="01:00")
    elif problem == "missing":
        del rows[0]["outfit"]
    elif problem == "natural":
        rows[0].update(start="凌晨")
    elif problem == "short":
        rows.pop()
    elif problem == "summary":
        del raw["style_summary"]
    service.ports.complete.side_effect = [
        "no json" if problem == "json" else json.dumps(raw),
        json.dumps(day_payload),
    ]
    state = await service.generate()
    assert reason in service.ports.complete.await_args.args[1]
    assert service.ports.complete.await_count == 2 and state == service.states.current()


async def test_combined_time_and_optional_fields(service, day_payload):
    row = day_payload["timeline"][0]
    row["time"] = row.pop("start") + "-" + row.pop("end")
    row.update(note=[], unknown=1)
    service.ports.complete.return_value = (
        "Here:\n```json\n" + json.dumps(day_payload) + "\n```"
    )
    state = await service.generate()
    assert state.timeline[0].start == "06:00" and set(
        state.timeline[0].extra_fields
    ) == {"mood", "location"}


async def test_soft_conflict_accepted_only_on_last(service, day_payload, caplog):
    day_payload["timeline"][1]["outfit"] = "短袖"
    service.ports.complete.return_value = json.dumps(day_payload)
    state = await service.generate()
    assert state.timeline[1].outfit == "短袖"
    assert service.ports.complete.await_count == 3 and "短袖" in caplog.text
    assert "09:00-11:00（短袖）" in service.ports.complete.await_args.args[1]


async def test_outer_limit_force_and_reset(service, day_payload):
    service.ports.complete.return_value = "bad"
    for _ in range(3):
        with pytest.raises(ValueError, match="JSON"):
            await service.generate()
    with pytest.raises(ValueError, match="上限"):
        await service.generate()
    assert service.ports.complete.await_count == 9 and service.states.current() is None
    service.ports.complete.return_value = json.dumps(day_payload)
    old = await service.generate(force=True)
    assert await service.generate() == old
    service.ports.complete.return_value = "bad"
    with pytest.raises(ValueError):
        await service.generate(force=True)
    assert service.states.current() == old
    service.clock.now.return_value += timedelta(days=1)
    with pytest.raises(ValueError, match="JSON"):
        await service.generate()


async def test_generation_inputs_independent_of_projection(service):
    service.raw_config.update(
        injection_time_scope="current",
        injection_content_fields=[],
        llm_provider_id="model",
        persona_id="persona",
    )
    await service.save_customization(
        {"routine_skeleton": "七点早餐", "style_preferences": "喜欢深蓝色"}
    )
    await service.save_plan(
        {
            "title": "备考",
            "detail": "刷题",
            "start_date": "2026-10-01",
            "end_date": "2026-11-29",
        }
    )
    state = await service.generate(extra="晚些回家")
    prompt = service.ports.complete.await_args.args[1]
    assert all(
        token in prompt
        for token in (
            "角色设定",
            "基础作息骨架",
            "七点早餐",
            "喜欢深蓝色",
            "晚些回家",
            "备考",
            "距截止还有 2 天",
            "逐时段天气",
            "mood",
            "00:00",
            "24:00",
        )
    )
    assert service.ports.complete.await_args.args[0] == "model"
    service.ports.persona.assert_awaited_with("persona")
    history = summarize_history(state)
    assert history.schedule == "实验摘要" and "09:00-11:00 实验" in history.activities


async def test_force_failures_do_not_consume_automatic_attempts(service):
    service.ports.complete.return_value = "bad"
    for _ in range(4):
        with pytest.raises(ValueError, match="JSON"):
            await service.generate(force=True)
    with pytest.raises(ValueError, match="JSON"):
        await service.generate()


async def test_history_and_next_day_override_enter_real_generation(
    service, day_payload
):
    first = await service.generate()
    await service.save_weather(
        {
            "date": "2026-11-28",
            "weather": [{"time": "凌晨", "temperature": -22, "condition": "小雪"}],
        }
    )
    service.clock.now.return_value += timedelta(days=1)
    day_payload["date"] = "2026-11-28"
    service.ports.complete.return_value = json.dumps(day_payload)
    next_day = await service.generate()
    prompt = service.ports.complete.await_args.args[1]
    assert "2026-11-27：实验摘要" in prompt and "-22℃" in prompt
    assert (
        service.states.get(first.date) == first
        and next_day.weather[0].temperature == -22
    )
    service.raw_config["history_reference_days"] = 0
    await service.generate(force=True)
    assert "历史摘要：\n无" in service.ports.complete.await_args.args[1]


@pytest.mark.parametrize("separator", ["-", "–", "—", "~"])
async def test_model_preamble_and_short_hours_without_retry(
    service, day_payload, separator
):
    rows = day_payload["timeline"]
    rows[0] = {"time": f" 6:00 {separator} 8:00 ", "schedule": "早餐", "outfit": "毛衣"}
    rows[1]["start"] = "9:00"
    service.ports.complete.return_value = "说明 {示例}，随后输出 {\n" + json.dumps(
        day_payload
    )
    state = await service.generate()
    assert service.ports.complete.await_count == 1
    assert [(e.start, e.end) for e in state.timeline[:2]] == [
        ("06:00", "08:00"),
        ("09:00", "11:00"),
    ]
    assert state == service.states.current()


@pytest.mark.parametrize("value", ["23:00~1:00", "8:99–9:00", "上午"])
async def test_invalid_combined_time_still_needs_correction(
    service, day_payload, value
):
    invalid = deepcopy(day_payload)
    invalid["timeline"][0] = {"time": value, "schedule": "早餐", "outfit": "毛衣"}
    service.ports.complete.side_effect = [json.dumps(invalid), json.dumps(day_payload)]
    await service.generate()
    assert service.ports.complete.await_count == 2
