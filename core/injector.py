from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from ..utils.time_slot import (
    clock_text,
    natural_slot_for_interval,
    natural_slot_for_minute,
)
from ..utils.weather import condition_icon, format_weather_detail, weather_at
from .models import (
    CONTENT_FIELDS,
    OPTIONAL_TIMELINE_FIELDS,
    ContentScope,
    DailyState,
    PluginConfig,
    TimelineEntry,
)

FAKE_TOOL_CALL_ID_PREFIX = "fake_dynamic_life_state_"


@dataclass(frozen=True)
class Slice:
    entry: TimelineEntry
    is_current: bool = False
    is_idle: bool = False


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
    in_gap = index == len(entries) or entries[index].start > minute
    if in_gap:
        prev = entries[index - 1] if index else None
        end = entries[index].start if index < len(entries) else "24:00"
        entries.insert(
            index,
            TimelineEntry(
                prev.end if prev else "00:00", end, "空闲", prev.outfit if prev else ""
            ),
        )
    slices = [
        Slice(entry, i == index, in_gap and i == index)
        for i, entry in enumerate(entries)
    ]
    if scope == "full":
        return slices
    return slices[
        max(0, index - int(scope.startswith("prev_"))) : index
        + 1
        + int(scope.endswith("_next"))
    ]


def build_injection_text(
    state: DailyState, slices: list[Slice], when: datetime | None, fields: ContentScope
) -> str:
    body = format_projection(state, slices, when, fields, injection=True)
    return f"<life_state>\n这是你当前的生活状态，可供参考；话题无关时无需主动提及。\n\n{body}\n</life_state>"


def format_projection(
    state: DailyState,
    slices: list[Slice],
    when: datetime | None,
    fields: ContentScope,
    *,
    injection: bool = False,
) -> str:
    local_time = ""
    if when:
        slot_name = natural_slot_for_minute(when.hour * 60 + when.minute)
        local_time = f"{when:%H:%M}（{slot_name}）"
    if injection:
        lines = [f"日期：{state.date}"]
    else:
        day_time = f"{state.date} {local_time}" if when else state.date
        lines = ["# 通用部分", f"日期时间：{day_time}"]
    daily = {
        "season": ("季节", state.environment.season),
        "holiday": ("节日", state.environment.holiday),
        "schedule_summary": ("今日概况", state.schedule.schedule_summary),
        "style_summary": ("穿搭风格", state.schedule.style_summary),
        "weather": ("今日天气", state.environment.weather_summary),
    }
    for key, (label, value) in daily.items():
        if key in fields and (value or key not in ("weather", "season")):
            lines.append(f"{label}：{value or '无'}")
    if "long_term_plans" in fields:
        plans = "；".join(
            f"{p.title}（{p.start_date} 至 {p.end_date or '长期'}） {p.detail}".rstrip()
            for p in state.environment.active_plans
        )
        lines.append(f"长期规划：{plans or '无'}")
    lines.extend(["", "# 当前状态"] if injection else ["# 切片部分"])
    for part in slices:
        e = part.entry
        interval = e.interval
        if injection and part.is_current and when:
            lines.append(f"时间：{local_time}")
        else:
            prefix = "当前 · " if part.is_current else ""
            lines.append(
                f"{prefix}{e.start}-{e.end}（{natural_slot_for_interval(interval)}）"
            )
        lines.append("日程：" + e.schedule)
        weather_minute = (
            when.hour * 60 + when.minute if when and part.is_current else interval.start
        )
        if "weather" in fields and (
            slot := weather_at(state.environment.weather, weather_minute)
        ):
            lines.append(
                f"天气：{condition_icon(slot.condition)} {format_weather_detail(slot)}"
            )
        if "outfit" in fields:
            lines.append("穿搭：" + (e.outfit or "无"))
        for key, spec in OPTIONAL_TIMELINE_FIELDS.items():
            if key in fields and key in e.extra_fields:
                prefix = "" if injection else f"{spec['icon']} "
                lines.append(f"{prefix}{spec['label']}：{e.extra_fields[key]}")
    return "\n".join(lines)


def build_bot_view(
    state: DailyState | None, now: datetime | None, config: PluginConfig
) -> dict:
    """Preview the configured injection for the management page.

    Args:
        state: Snapshot for the requested date, if available.
        now: Configured local time for live injection, or None for a historical tool query.
        config: Effective plugin configuration.

    Returns:
        The window, visible fields, chronological slices and injection text.
    """
    scope = config.injection_time_scope if now else "full"
    fields = config.injection_content_fields
    view = {
        "time_scope": scope,
        "content_fields": [key for key in CONTENT_FIELDS if key in fields],
        "slices": [],
        "preview_text": "",
    }
    if state is None:
        return view
    if now:
        minute = now.hour * 60 + now.minute
        slices = select_slice_window(state.schedule.timeline, minute, scope)
    else:
        slices = [Slice(entry) for entry in state.schedule.timeline]
    for part in slices:
        entry = part.entry
        interval = entry.interval
        row = {
            "start": entry.start,
            "end": entry.end,
            "schedule": entry.schedule,
            "is_current": part.is_current,
            "natural_slot": natural_slot_for_interval(interval),
            "is_idle": part.is_idle,
        }
        if now:
            if part.is_current:
                row["role"] = "current"
            else:
                row["role"] = "prev" if interval.end <= minute else "next"
        if "outfit" in fields:
            row["outfit"] = entry.outfit
        row.update({k: v for k, v in entry.extra_fields.items() if k in fields})
        weather_minute = minute if now and part.is_current else interval.start
        if "weather" in fields and (
            slot := weather_at(state.environment.weather, weather_minute)
        ):
            row["weather"] = {**slot.to_dict(), "icon": condition_icon(slot.condition)}
        view["slices"].append(row)
    view["preview_text"] = (
        build_injection_text(state, slices, now, fields)
        if now
        else format_projection(state, slices, None, fields)
    )
    return view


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
