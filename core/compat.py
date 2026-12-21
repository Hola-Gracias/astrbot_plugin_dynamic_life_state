import re
from collections.abc import Mapping
from datetime import timezone
from pathlib import Path
from shutil import copyfile

from ..utils.io import atomic_write_text, read_json_object
from ..utils.time_slot import (
    NATURAL_SLOT_RANGES,
    SystemClock,
    clock_text,
    iso_date,
    parse_clock_time,
)
from ..utils.weather import FORECAST_SLOT_RANGES, WeatherSlot
from .models import (
    SCHEMA_VERSION,
    Clock,
    DailyState,
    Environment,
    Logger,
    Plan,
    PlanSnapshot,
    Schedule,
    TimelineEntry,
    parse_timeline,
)
from .storage import StateStore


def resolve_natural_slot_query(
    timeline: list[TimelineEntry], slot_name: str
) -> list[TimelineEntry]:
    start, end = NATURAL_SLOT_RANGES[slot_name]
    matches = [e for e in timeline if e.interval.overlap(start, end)]
    if matches:
        return matches
    outfit = next(
        (e.outfit for e in reversed(timeline) if e.end <= clock_text(start)), ""
    )
    return [TimelineEntry(clock_text(start), clock_text(end), "空闲", outfit)]


def _convert_timeline(raw: dict) -> list[TimelineEntry]:
    """Keep the old first-match precedence for every minute of the day.

    Args:
        raw: Unversioned daily state.

    Returns:
        Sorted, disjoint slices, including both remnants of a split entry.

    Raises:
        ValueError: No valid timeline could be recovered.
    """
    candidates = []
    rows = raw.get("timeline")
    if not isinstance(rows, list):
        raise ValueError("缺少时间线。")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(label := row.get("time"), str):
            continue
        match = re.fullmatch(
            r"\s*(\d{1,2}):(\d{2})\s*[-–—~]\s*(\d{1,2}):(\d{2})\s*", label
        )
        if match:
            sh, sm, eh, em = match.groups()
            try:
                start = parse_clock_time(f"{sh.zfill(2)}:{sm}")
                end = parse_clock_time(f"{eh.zfill(2)}:{em}", endpoint=True)
            except ValueError:
                continue
            if end <= start:
                end = 1440
        else:
            bounds = next(
                (v for k, v in NATURAL_SLOT_RANGES.items() if k in label), None
            )
            if not bounds:
                continue
            start, end = bounds
        try:
            entry = TimelineEntry.from_dict(
                {**row, "start": clock_text(start), "end": clock_text(end)}
            )
        except ValueError:
            continue
        candidates.append((not bool(match), start, end, entry))

    # Stable priority order preserves file order for equally specific entries.
    minutes = [None] * 1440
    for _, start, end, entry in sorted(candidates, key=lambda item: item[0]):
        for minute in range(start, end):
            if minutes[minute] is None:
                minutes[minute] = entry
    timeline = []
    start = 0
    while start < 1440:
        entry = minutes[start]
        end = start + 1
        while end < 1440 and minutes[end] is entry:
            end += 1
        if entry:
            timeline.append(
                {**entry.to_dict(), "start": clock_text(start), "end": clock_text(end)}
            )
        start = end
    return parse_timeline(timeline)


def _legacy_slots(rows: list) -> list[WeatherSlot]:
    if not isinstance(rows, list):
        raise ValueError("天气时段格式无效。")
    slots = [WeatherSlot.from_dict(row) for row in rows]
    if None in slots:
        raise ValueError("天气时段数据无效。")
    return slots


def _legacy_day(raw: dict, store: StateStore) -> DailyState:
    day = iso_date(raw["date"]).isoformat()
    legacy = not raw.get("schema_version")
    entries = _convert_timeline(raw) if legacy else parse_timeline(raw["timeline"])
    # Older daily records tolerated invalid individual weather samples.
    slots = [
        slot
        for row in raw.get("weather", [])
        if (slot := WeatherSlot.from_dict(row)) is not None
    ]
    source, place = "unknown", ""
    if slots and slots[0].time in FORECAST_SLOT_RANGES:
        source = "forecast"
        forecast = store.forecast(day)
        if forecast["slots"] == slots:
            place = forecast["place"]
    elif slots and slots == store.override(day):
        source = "manual"
    stamp = raw.get("generated_at") or ""
    if not isinstance(stamp, str):
        raise ValueError("日程生成时间格式无效。")
    return DailyState(
        date=day,
        generated_at=stamp,
        updated_at=stamp,
        schedule=Schedule(
            entries, raw.get("schedule_summary", ""), raw.get("style_summary", "")
        ),
        environment=Environment(
            holiday=raw.get("holiday") or "无",
            season=raw.get("season", ""),
            weather_summary=raw.get("weather_summary", ""),
            weather=slots,
            weather_source=source,
            place=place,
            active_plans=[]
            if legacy
            else [PlanSnapshot(**p) for p in raw.get("active_plans", [])],
        ),
    )


def _import_document(store: StateStore, path: Path, raw: dict):
    version = raw.get("schema_version", 0)
    if version not in (0, 1, 2):
        raise ValueError("未知版本。")
    if path.name == "weather_overrides.json":
        overrides = raw["overrides"] if "schema_version" in raw else raw
        if not isinstance(overrides, dict):
            raise ValueError("天气覆写格式无效。")
        parsed = [
            (iso_date(day).isoformat(), _legacy_slots(rows))
            for day, rows in overrides.items()
        ]
        for day, slots in parsed:
            store.save_override(day, slots)
    elif path.name == "weather_forecast.json":
        settings = {"enabled": raw["enabled"], "place": raw["place"]}
        if not isinstance(settings["enabled"], bool) or not isinstance(
            settings["place"], str
        ):
            raise ValueError("天气设置格式无效。")
        if not isinstance(raw.get("summary", ""), str):
            raise ValueError("预报摘要格式无效。")
        if raw.get("slots"):
            iso_date(raw["date"])
            slots = _legacy_slots(raw["slots"])
            if [s.time for s in slots] != list(FORECAST_SLOT_RANGES):
                raise ValueError("预报时段不完整。")
            store.save_forecast(
                {
                    **raw,
                    "slots": slots,
                    "captured_at": "",
                    "summary": raw.get("summary") or "",
                }
            )
        store.save_setting("forecast", settings)
    elif path.name == "customization.json":
        values = {
            k: raw.get(k, "")
            for k in ("routine_skeleton", "style_preferences", "updated_at")
        }
        if not all(isinstance(v, str) for v in values.values()):
            raise ValueError("生成定制格式无效。")
        store.save_setting("customization", values)
    elif path.name in ("plans.json", "plans_archive.json"):
        plans, archive = store.load_plans()
        ids = {p.id for p in plans + archive}
        for item in raw["plans"]:
            plan = Plan(**item)
            if not isinstance(plan.enabled, bool) or not all(
                isinstance(value, str)
                for key, value in item.items()
                if key != "enabled"
            ):
                raise ValueError("规划字段格式无效。")
            iso_date(plan.start_date)
            if plan.end_date:
                iso_date(plan.end_date)
            if plan.id in ids or plan.status not in ("active", "ended"):
                raise ValueError("规划重复或状态无效。")
            ids.add(plan.id)
            (archive if plan.status == "ended" else plans).append(plan)
        store.save_plans(plans, archive)
    else:
        if not version and raw.get("status") == "failed":
            return
        state = _legacy_day(raw, store)
        if path.name != "life_state.json":
            day = path.stem.removeprefix("life_state_").replace(".", "-")
            if day != state.date or store.get(day) is not None:
                raise ValueError("历史日程日期冲突。")
        store.save_day(state)
        if store.get(state.date) != state:
            raise RuntimeError("日程导入校验失败。")


def run_startup_migration(
    store: StateStore,
    raw_config: Mapping,
    logger: Logger,
    *,
    clock: Clock | None = None,
) -> None:
    """Import legacy documents once. Keep originals intact even if SQLite rolls back."""
    data_dir = store.path.parent
    template = raw_config.get("prompt_template")
    dest = data_dir / "legacy_prompt_template_backup.txt"
    if isinstance(template, str) and template.strip() and not dest.exists():
        atomic_write_text(dest, template)
        logger.warning(
            "Legacy prompt_template backed up. 请将个人习惯迁移到 WebUI「生成定制」。"
        )

    db = store.db
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    if version != 0:
        raise ValueError(f"不支持的数据库版本：{version}。")
    sources = [
        data_dir / name
        for name in (
            "weather_overrides.json",
            "weather_forecast.json",
            "customization.json",
            "plans.json",
            "plans_archive.json",
            "life_state.json",
        )
    ]
    sources.extend(
        sorted(
            p
            for p in (data_dir / "history").glob("*.json")
            if re.fullmatch(
                r"(?:life_state_\d{4}\.\d{2}\.\d{2}|\d{4}-\d{2}-\d{2})\.json", p.name
            )
        )
    )
    stamp = (
        (clock or SystemClock())
        .now()
        .astimezone(timezone.utc)
        .strftime("%Y%m%dT%H%M%S%fZ")
    )
    backup = data_dir / f"legacy_backup_{stamp}"
    with db:
        db.execute("BEGIN")
        store.create_tables()
        for path in sources:
            if not path.exists():
                continue
            try:
                _import_document(store, path, read_json_object(path))
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                dest = backup / path.relative_to(data_dir)
                dest.parent.mkdir(parents=True, exist_ok=True)
                copyfile(path, dest)
                logger.warning(
                    f"Invalid or conflicting file backed up to {dest}: {exc}"
                )
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
