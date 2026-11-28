import re
from collections.abc import Mapping
from datetime import timezone
from pathlib import Path

from ..utils.io import atomic_write_text, commit_json_files, read_json_object
from ..utils.time_slot import (
    NATURAL_SLOT_RANGES,
    SystemClock,
    clock_text,
    iso_date,
    parse_clock_time,
)
from .models import SCHEMA_VERSION, Clock, LifeState, Logger, TimelineEntry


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


def _convert_state(raw: dict) -> LifeState:
    """Keep the old first-match precedence for every minute of the day.

    Args:
        raw: Unversioned daily state.

    Returns:
        Sorted, disjoint slices, including both remnants of a split entry.

    Raises:
        ValueError: No valid timeline or date could be recovered.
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
    return LifeState.from_dict(
        {
            **raw,
            "schema_version": SCHEMA_VERSION,
            "timeline": timeline,
            "active_plans": [],
        }
    )


def run_startup_migration(
    data_dir: Path, raw_config: Mapping, logger: Logger, *, clock: Clock | None = None
) -> None:
    """Migrate recognized documents and quarantine unreadable or conflicting originals.

    Args:
        data_dir: Plugin-owned data directory.
        raw_config: AstrBot configuration before conversion to PluginConfig.
        logger: Runtime log port.
        clock: Clock for UTC backup directory names.

    Raises:
        OSError: Files could not be moved or committed.
    """
    history = data_dir / "history"
    sources = [data_dir / "life_state.json"]
    sources.extend(
        sorted(
            p
            for p in history.glob("*.json")
            if re.fullmatch(
                r"(?:life_state_\d{4}\.\d{2}\.\d{2}|\d{4}-\d{2}-\d{2})\.json", p.name
            )
        )
    )
    changes = {}
    unreadable = []
    for path in sources:
        if not path.exists():
            continue
        try:
            raw = read_json_object(path)
            if raw.get("schema_version") == SCHEMA_VERSION:
                LifeState.from_dict(raw)
                continue
            if "schema_version" in raw and raw["schema_version"] != 0:
                raise ValueError("未知版本。")
            if raw.get("status") == "failed":
                changes[path] = None
                continue
            state = _convert_state(raw)
            dest = path
            if path.parent == history:
                name_date = path.stem.removeprefix("life_state_").replace(".", "-")
                if iso_date(name_date).isoformat() != state.date:
                    raise ValueError("历史文件日期不一致。")
                dest = history / f"{state.date}.json"
                if dest != path:
                    if (
                        dest.exists()
                        and dest not in unreadable
                        and changes.get(dest, True) is not None
                    ):
                        unreadable.append(path)
                        continue
            changes[dest] = state.to_dict()
            if path != dest:
                changes[path] = None
        except (ValueError, TypeError, KeyError, OverflowError):
            unreadable.append(path)
    weather_path = data_dir / "weather_overrides.json"
    if weather_path.exists():
        try:
            raw = read_json_object(weather_path)
            if "schema_version" not in raw:
                changes[weather_path] = {
                    "schema_version": SCHEMA_VERSION,
                    "overrides": raw,
                }
            elif raw["schema_version"] == SCHEMA_VERSION:
                overrides = raw.get("overrides")
                if not isinstance(overrides, dict):
                    raise ValueError("天气覆写必须是按日期索引的对象。")
                for day, slots in overrides.items():
                    iso_date(day)
                    if not isinstance(slots, list) or any(
                        not isinstance(slot, dict) for slot in slots
                    ):
                        raise ValueError(f"{day} 的天气时段格式无效。")
        except ValueError:
            unreadable.append(weather_path)

    if clock is None:
        clock = SystemClock()
    stamp = clock.now().astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = data_dir / f"legacy_backup_{stamp}"
    moved = []
    try:
        for path in unreadable:
            dest = backup / path.relative_to(data_dir)
            dest.parent.mkdir(parents=True, exist_ok=True)
            path.replace(dest)
            moved.append((path, dest))
        commit_json_files(changes)
    except OSError:
        rollback_error = None
        for path, dest in reversed(moved):
            try:
                dest.replace(path)
            except OSError as exc:
                rollback_error = exc
        if rollback_error:
            logger.error(
                f"Legacy rollback incomplete. Recovery files remain in {backup}"
            )
            raise OSError(f"备份回滚未完成，恢复文件位于 {backup}") from rollback_error
        for directory in (backup / "history", backup):
            if directory.exists():
                directory.rmdir()
        raise
    if moved:
        logger.warning(f"Invalid or conflicting life state files backed up to {backup}")
    template = raw_config.get("prompt_template")
    dest = data_dir / "legacy_prompt_template_backup.txt"
    if isinstance(template, str) and template.strip() and not dest.exists():
        atomic_write_text(dest, template)
        logger.warning(
            "Legacy prompt_template backed up. 请将个人习惯迁移到 WebUI「生成定制」。"
        )
