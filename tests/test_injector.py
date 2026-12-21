from datetime import timedelta

from astrbot_plugin_dynamic_life_state.core.injector import select_slice_window
from astrbot_plugin_dynamic_life_state.core.models import parse_timeline


def test_half_open_window_uses_idle_gap_without_persisting_it(day):
    entries = parse_timeline(day["timeline"])
    window = select_slice_window(entries, 480, "prev_current_next")
    assert [s.entry.schedule for s in window] == ["睡觉", "空闲", "复习"]
    gap = window[1]
    assert gap.is_current and gap.is_idle
    assert (gap.entry.start, gap.entry.end, gap.entry.outfit) == (
        "08:00",
        "09:00",
        "睡衣",
    )
    assert select_slice_window(entries, 540, "current")[0].entry == entries[1]
    assert select_slice_window(entries, 720, "current")[0].entry == entries[2]


async def test_preview_follows_live_scope_but_tool_keeps_whole_day(service):
    state = await service.generate()
    service.raw_config.update(
        injection_content_fields=["location"], injection_time_scope="current"
    )
    text = await service.injection("on", [], lambda: False)
    preview = await service.get_bot_view({})
    assert preview["preview_text"] == text
    assert "复习" in text and "睡觉" not in text
    full = await service.tool("on")
    assert "睡觉" in full and "休息" in full
    for body in (text, full):
        assert "书房" in body
        assert all(
            hidden not in body
            for hidden in ("毛衣", "错题集", "专注", "休闲风", "天气")
        )
    assert "outfit" not in preview["slices"][0] and not preview["weather"]
    assert "毛衣" in [r async for r in service.command("full")][-1]
    service.clock.value += timedelta(days=1)
    past = await service.get_bot_view({"date": state.date})
    assert past["preview_text"] == await service.tool("on", state.date)
    assert "睡觉" in past["preview_text"] and "当前 ·" not in past["preview_text"]
    service.ports.complete.assert_awaited_once()


async def test_transport_switch_removes_only_synthetic_calls(service):
    await service.generate()
    service.raw_config["injection_mode"] = "fake_tool_call"
    contexts = []
    await service.injection("on", contexts, lambda: False)
    synthetic, result = contexts
    assert result["tool_call_id"] == synthetic["tool_calls"][0]["id"]
    real = {"id": "real", "type": "function"}
    synthetic["tool_calls"].append(real)
    contexts.append({"role": "tool", "tool_call_id": "real", "content": "result"})
    text = await service.injection("on", contexts, lambda: True)
    assert text == result["content"]
    assert len(contexts) == 2 and contexts[0]["tool_calls"] == [real]
    assert contexts[1]["tool_call_id"] == "real"
