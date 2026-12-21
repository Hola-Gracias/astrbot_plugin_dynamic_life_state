from datetime import date

from ..utils.time_slot import iso_date
from ..utils.weather import format_season_prompt, format_weather_prompt
from .models import (
    OPTIONAL_TIMELINE_FIELDS,
    DailyState,
    DayWeather,
    HistorySummary,
    PlanSnapshot,
)

WEATHER_SUMMARY_INSTRUCTIONS = (
    "仅根据以上三小时预报简短总结全天天气、最低与最高气温及代表性风向和风力，"
    "写成一行，如“晴，-3~7℃，南风 2级”。示例只用于说明格式，缺少的数据直接省略。"
)


def summarize_history(state: DailyState) -> HistorySummary:
    """Derive continuity from the existing daily summaries and concrete activities.

    Args:
        state: A previously generated day.

    Returns:
        A reference for the next prompt, independent of projection settings.
    """
    return HistorySummary(
        state.date,
        state.schedule.schedule_summary,
        state.schedule.style_summary,
        tuple(f"{e.start}-{e.end} {e.schedule}" for e in state.schedule.timeline),
    )


def build_prompt(
    day: date,
    holiday: str,
    weather: DayWeather,
    plans: list[PlanSnapshot],
    persona: str,
    customization: dict,
    history: list[DailyState],
    extra: str,
) -> str:
    plan_lines = []
    for p in plans:
        duration = (
            f"距截止还有 {(iso_date(p.end_date) - day).days} 天"
            if p.end_date
            else "长期有效"
        )
        plan_lines.append(f"{p.title}（{p.start_date} 起，{duration}）：{p.detail}")
    blocks = [f"日期：{day.isoformat()}\n节日：{holiday}"]
    outfit_rule = "穿搭须符合人设与日程。"
    if weather.slots:
        blocks.extend([format_season_prompt(weather), format_weather_prompt(weather)])
        outfit_rule = "日程须呼应各时段天气，穿搭须符合实际气温。"
    blocks.append("生效长期规划：\n" + ("\n".join(plan_lines) or "无"))
    blocks.append("人设：\n" + (persona or "无"))
    for key, label in (
        ("routine_skeleton", "基础作息骨架"),
        ("style_preferences", "风格与额外习惯要求"),
    ):
        if customization.get(key):
            blocks.append(f"{label}：\n{customization[key]}")
    summaries = [summarize_history(state) for state in history]
    history_text = "\n".join(
        f"{s.date}：{s.schedule}\n穿搭：{s.style}\n活动：{'；'.join(s.activities)}"
        for s in summaries
    )
    blocks.append("历史摘要：\n" + (history_text or "无"))
    if extra:
        blocks.append("本次额外要求：\n" + extra)
    fields = "、".join(
        f"{k}（{v['label']}）" for k, v in OPTIONAL_TIMELINE_FIELDS.items()
    )
    blocks.append(f"""输出协议：
只输出单个 JSON 对象。顶层包含 date（严格等于 "{day}"）、schedule_summary、style_summary、timeline。
timeline 至少 3 条，按时间升序，尽量覆盖全天。每项包含 start、end、schedule、outfit，均为非空字符串。
start/end 使用 HH:MM，00:00 <= start < end <= 24:00，24:00 仅作结束时间。时段不可跨天或重叠。
按需附加 {fields}，与 schedule 同级。{outfit_rule}""")
    if weather.is_forecast:
        blocks.append("顶层还必须包含 weather_summary。" + WEATHER_SUMMARY_INSTRUCTIONS)
    return "\n\n".join(blocks)
