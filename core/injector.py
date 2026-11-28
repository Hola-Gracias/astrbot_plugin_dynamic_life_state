from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from ..utils.time_slot import (
    clock_text,
    natural_slot_for_interval,
    natural_slot_for_minute,
)
from ..utils.weather import condition_icon, format_weather_detail, weather_for_interval
from .models import OPTIONAL_TIMELINE_FIELDS, ContentScope, LifeState, TimelineEntry

FAKE_TOOL_CALL_ID_PREFIX = "fake_dynamic_life_state_"


@dataclass(frozen=True)
class Slice:
    entry: TimelineEntry
    is_current: bool = False


def select_slice_window(
    timeline: list[TimelineEntry], current_minute: int, scope: str
) -> list[Slice]:
    """Select neighbors around the hit, inserting the entire idle gap when needed.

    Args:
        timeline: Sorted, disjoint real entries.
        current_minute: Minute on this local date.
        scope: Configured time window.

    Returns:
        Selected slices in chronological order.
    """
    entries = list(timeline)
    minute = clock_text(current_minute)
    index = next((i for i, e in enumerate(entries) if e.end > minute), len(entries))
    if index == len(entries) or entries[index].start > minute:
        prev = entries[index - 1] if index else None
        end = entries[index].start if index < len(entries) else "24:00"
        entries.insert(
            index,
            TimelineEntry(
                prev.end if prev else "00:00", end, "空闲", prev.outfit if prev else ""
            ),
        )
    slices = [Slice(entry, i == index) for i, entry in enumerate(entries)]
    if scope == "full":
        return slices
    return slices[
        max(0, index - int(scope.startswith("prev_"))) : index
        + 1
        + int(scope.endswith("_next"))
    ]


def build_injection_text(
    state: LifeState, slices: list[Slice], when: datetime | None, fields: ContentScope
) -> str:
    body = format_projection(state, slices, when, fields)
    return f"<life_state>\n这是你当前的生活状态，可供参考；话题无关时无需主动提及。\n{body}\n</life_state>"


def format_projection(
    state: LifeState, slices: list[Slice], when: datetime | None, fields: ContentScope
) -> str:
    day_time = state.date
    if when:
        day_time = f"{when:%Y-%m-%d %H:%M}（{natural_slot_for_minute(when.hour * 60 + when.minute)}）"
    lines = ["# 通用部分", f"日期时间：{day_time}"]
    daily = {
        "season": ("季节", state.season),
        "holiday": ("节日", state.holiday),
        "schedule_summary": ("今日概况", state.schedule_summary),
        "style_summary": ("穿搭风格", state.style_summary),
        "weather": ("今日天气", state.weather_summary),
    }
    for key, (label, value) in daily.items():
        if key in fields:
            lines.append(f"{label}：{value or '无'}")
    if "long_term_plans" in fields:
        plans = "；".join(
            f"{p.title}（{p.start_date} 至 {p.end_date or '长期'}） {p.detail}".rstrip()
            for p in state.active_plans
        )
        lines.append(f"长期规划：{plans or '无'}")
    lines.append("# 切片部分")
    for part in slices:
        e = part.entry
        interval = e.interval
        lines.append(
            f"{'当前 · ' if part.is_current else ''}{e.start}-{e.end}（{natural_slot_for_interval(interval)}）"
        )
        lines.append("日程：" + e.schedule)
        if "weather" in fields and (
            slot := weather_for_interval(state.weather, interval)
        ):
            lines.append(
                f"天气：{condition_icon(slot.condition)} {format_weather_detail(slot)}"
            )
        if "outfit" in fields:
            lines.append("穿搭：" + (e.outfit or "无"))
        for key, spec in OPTIONAL_TIMELINE_FIELDS.items():
            if key in fields and key in e.extra_fields:
                lines.append(f"{spec['icon']} {spec['label']}：{e.extra_fields[key]}")
    return "\n".join(lines)


def build_fake_tool_call(text: str) -> list[dict]:
    call_id = FAKE_TOOL_CALL_ID_PREFIX + uuid4().hex[:12]
    name = "get_current_life_state"
    return [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "name": name, "tool_call_id": call_id, "content": text},
    ]


def remove_fake_tool_call_from_context(contexts: list) -> None:
    kept = []
    for msg in contexts:
        if isinstance(msg, dict):
            if msg.get("role") == "tool" and str(
                msg.get("tool_call_id", "")
            ).startswith(FAKE_TOOL_CALL_ID_PREFIX):
                continue
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                calls = [
                    c
                    for c in msg["tool_calls"]
                    if not isinstance(c, dict)
                    or not str(c.get("id", "")).startswith(FAKE_TOOL_CALL_ID_PREFIX)
                ]
                if not calls and not msg.get("content"):
                    continue
                msg = {**msg, "tool_calls": calls}
        kept.append(msg)
    contexts[:] = kept
