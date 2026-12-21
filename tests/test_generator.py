import json
from datetime import timedelta

import pytest


async def test_only_valid_corrected_day_is_published(service, day):
    bad = day["timeline"].copy()
    bad[1] = {**bad[1], "start": "07:59"}
    service.ports.complete.side_effect = [
        json.dumps({**day, "date": "2026-11-26"}),
        json.dumps({**day, "timeline": bad}),
        json.dumps(day),
    ]
    state = await service.generate()
    first, second, third = service.ports.complete.await_args_list
    assert second.args[1] != first.args[1] and "重叠" in third.args[1]
    assert service.states.get(day["date"]) == state
    assert state.to_dict()["timeline"] == day["timeline"]


async def test_manual_failure_preserves_day_and_auto_budget_resets_at_midnight(
    service, day
):
    original = await service.generate()
    service.ports.complete.return_value = "invalid"
    reply = [s async for s in service.command("regen", "/dls regen 晚点回家")]
    assert "晚点回家" in service.ports.complete.await_args.args[1]
    assert "保留" in reply[-1]
    assert service.states.current() == service.states.get(original.date) == original
    service.clock.value += timedelta(days=1)
    service.ports.complete.reset_mock()
    for _ in range(3):
        await service.daily_generate()
    assert service.ports.complete.await_count == 9
    with pytest.raises(ValueError, match="上限"):
        await service.generate()
    service.clock.value += timedelta(days=1)
    today = service.clock.value.date().isoformat()
    service.ports.complete.return_value = json.dumps({**day, "date": today})
    assert (await service.generate()).date == today


async def test_hidden_fields_still_drive_next_day_generation(service, day):
    service.raw_config.update(injection_content_fields=[], history_reference_days=1)
    await service.save_customization({"routine_skeleton": "七点起床"})
    await service.save_plan({"title": "备考", "start_date": day["date"]})
    await service.generate()
    tomorrow = "2026-11-28"
    await service.save_weather(
        {
            "date": tomorrow,
            "weather": [dict(time="凌晨", condition="小雪", temperature=-22)],
        }
    )
    service.clock.value += timedelta(days=1)
    service.ports.complete.return_value = json.dumps({**day, "date": tomorrow})
    state = await service.generate()
    prompt = service.ports.complete.await_args.args[1]
    assert state.generation_context.history_dates == [day["date"]]
    for text in (
        "人设正文",
        "七点起床",
        "备考",
        "-22℃",
        "复习日",
        "休闲风",
        "09:00-12:00 复习",
    ):
        assert text in prompt
