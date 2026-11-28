import pytest
from astrbot_plugin_dynamic_life_state.core.injector import (
    build_fake_tool_call,
    remove_fake_tool_call_from_context,
    select_slice_window,
)
from astrbot_plugin_dynamic_life_state.core.models import parse_timeline


@pytest.mark.parametrize(
    "scope,expected",
    [
        ("current", ["空闲"]),
        ("prev_current", ["早餐", "空闲"]),
        ("current_next", ["空闲", "实验"]),
        ("prev_current_next", ["早餐", "空闲", "实验"]),
        ("full", ["早餐", "空闲", "实验", "记录"]),
    ],
)
def test_gap_windows(day_payload, scope, expected):
    selected = select_slice_window(parse_timeline(day_payload["timeline"]), 480, scope)
    assert [s.entry.schedule for s in selected] == expected
    (current,) = [s.entry for s in selected if s.is_current]
    assert (current.start, current.end, current.outfit) == ("08:00", "09:00", "针织衫")


@pytest.mark.parametrize(
    "minute,start,end,outfit",
    [
        (0, "00:00", "06:00", ""),
        (1439, "17:00", "24:00", "针织衫"),
        (540, "09:00", "11:00", "针织衫"),
    ],
)
def test_edge_windows(day_payload, minute, start, end, outfit):
    cells = select_slice_window(
        parse_timeline(day_payload["timeline"]), minute, "prev_current_next"
    )
    (current,) = [c.entry for c in cells if c.is_current]
    assert (current.start, current.end, current.outfit) == (start, end, outfit)
    assert len(cells) == (3 if minute == 540 else 2)


async def test_transport_projection_and_hot_scope(service):
    await service.generate()
    ctx = [{"role": "user", "content": "real"}]
    rich = await service.injection("umo", ctx, lambda: False)
    guidance = "这是你当前的生活状态，可供参考；话题无关时无需主动提及。"
    assert rich.startswith(f"<life_state>\n{guidance}\n# 通用部分")
    assert "# 切片部分" in rich
    assert guidance not in await service.tool("umo")
    for command in ("show", "full"):
        replies = [reply async for reply in service.command(command)]
        assert guidance not in replies[-1] and "<life_state>" not in replies[-1]
    service.raw_config["injection_mode"] = "fake_tool_call"
    assert await service.injection("umo", ctx, lambda: False) is None
    assert ctx[-1]["content"] == rich
    assert await service.injection("umo", ctx, lambda: True) == rich and len(ctx) == 1
    service.raw_config.update(injection_content_fields=[], injection_time_scope="full")
    slim = await service.injection("umo", ctx, lambda: True)
    assert all(s in slim for s in ("2026-11-27 09:20", "上午", "早餐", "实验", "记录"))
    assert all(
        s not in slim
        for s in (
            "天气",
            "节日",
            "穿搭",
            "针织衫",
            "长期规划",
            "实验室",
            "备忘",
            "专注",
            "实验摘要",
        )
    )
    assert service.ports.complete.await_count == 1


def test_cleanup_preserves_real_calls():
    pair = build_fake_tool_call("state")
    real = {"id": "real", "type": "function"}
    pair[0]["tool_calls"].append(real)
    pair.append({"role": "tool", "tool_call_id": "real", "content": "result"})
    remove_fake_tool_call_from_context(pair)
    assert pair[0]["tool_calls"] == [real] and pair[1]["content"] == "result"


@pytest.mark.parametrize(
    "field,labels",
    [
        ("season", ["季节："]),
        ("holiday", ["节日："]),
        ("long_term_plans", ["长期规划："]),
        ("schedule_summary", ["今日概况："]),
        ("style_summary", ["穿搭风格："]),
        ("weather", ["今日天气：", "\n天气："]),
        ("outfit", ["\n穿搭："]),
        ("mood", ["状态："]),
        ("location", ["地点："]),
        ("note", ["备注："]),
    ],
)
async def test_each_field_can_be_hidden_without_regenerating(service, field, labels):
    from astrbot_plugin_dynamic_life_state.core.models import CONTENT_FIELDS

    await service.generate()
    for visible in (True, False):
        service.raw_config["injection_content_fields"] = {
            k: k != field or visible for k in CONTENT_FIELDS
        }
        for result in (
            await service.injection("umo", [], lambda: False),
            await service.tool("umo"),
        ):
            assert all((label in result) == visible for label in labels)
            assert "09:00-11:00" in result and "日程：实验" in result
    assert service.ports.complete.await_count == 1
