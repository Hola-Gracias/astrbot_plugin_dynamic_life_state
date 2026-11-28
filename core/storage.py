from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from ..utils.io import commit_json_files, read_json_object
from ..utils.time_slot import iso_date
from .models import (
    LIMITS,
    MAX_ACTIVE_PLANS,
    MAX_ARCHIVED_PLANS,
    MAX_HISTORY_DAYS,
    SCHEMA_VERSION,
    LifeState,
    Plan,
    PlanSnapshot,
)


def document(**fields) -> dict:
    return {"schema_version": SCHEMA_VERSION, **fields}


def load_document(path: Path, **defaults) -> dict:
    if not path.exists():
        return document(**defaults)
    data = read_json_object(path)
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"{path.name} 的文件版本不受支持。")
    return data


class StateStore:
    def __init__(self, directory: Path):
        self.path = directory / "life_state.json"
        self.history = directory / "history"
        self._current: LifeState | None = None

    def load(self) -> None:
        self._current = (
            LifeState.from_dict(read_json_object(self.path))
            if self.path.exists()
            else None
        )

    def current(self) -> LifeState | None:
        return self._current

    def get(self, day: str) -> LifeState | None:
        iso_date(day)
        state = self.current()
        if state and state.date == day:
            return state
        path = self.history / f"{day}.json"
        if path.exists():
            state = LifeState.from_dict(read_json_object(path))
            if state.date == day:
                return state
        return None

    def history_dates(self) -> list[str]:
        dates = []
        for path in self.history.glob("*.json"):
            try:
                iso_date(path.stem)
                state = LifeState.from_dict(read_json_object(path))
                if state.date == path.stem:
                    dates.append(state.date)
            except (ValueError, TypeError, KeyError):
                continue
        return sorted(dates, reverse=True)

    def available_dates(self) -> list[str]:
        dates = set(self.history_dates())
        current = self.current()
        if current:
            dates.add(current.date)
        return sorted(dates, reverse=True)

    def commit(self, state: LifeState | None, related: dict | None = None) -> None:
        """Publish related documents and update the in-memory state only after success.

        Args:
            state: Replacement daily state, or None to commit only related documents.
            related: Weather or plan documents participating in the same operation.
        """
        changes = dict(related or {})
        if state is None:
            commit_json_files(changes)
            return
        current = self._current
        if current and current.date != state.date:
            dates = set(self.history_dates())
            dates.add(current.date)
            dates.discard(state.date)
            changes[self.history / f"{current.date}.json"] = current.to_dict()
            for day in sorted(dates, reverse=True)[MAX_HISTORY_DAYS:]:
                changes[self.history / f"{day}.json"] = None
        same = self.history / f"{state.date}.json"
        if same.exists():
            changes[same] = None
        changes[self.path] = state.to_dict()
        commit_json_files(changes)
        self._current = state


class WeatherOverrideStore:
    def __init__(self, directory: Path):
        self.path = directory / "weather_overrides.json"

    def load(self, today: str) -> dict:
        raw = load_document(self.path, overrides={})["overrides"]
        current = {day: slots for day, slots in raw.items() if day >= today}
        if len(current) != len(raw):
            commit_json_files({self.path: document(overrides=current)})
        return current


class PlanStore:
    def __init__(self, directory: Path):
        self.path = directory / "plans.json"
        self.archive_path = directory / "plans_archive.json"

    def load(self) -> tuple[list[Plan], list[Plan]]:
        return tuple(
            [Plan(**p) for p in load_document(path, plans=[])["plans"]]
            for path in (self.path, self.archive_path)
        )

    @staticmethod
    def settle_expired(plans: list[Plan], archive: list[Plan], now: datetime) -> bool:
        today = now.date().isoformat()
        expired = [p for p in plans if p.end_date and p.end_date < today]
        for plan in expired:
            plans.remove(plan)
            archive.append(replace(plan, status="ended", updated_at=now.isoformat()))
        archive.sort(key=lambda p: p.updated_at, reverse=True)
        trimmed = len(archive) > MAX_ARCHIVED_PLANS
        del archive[MAX_ARCHIVED_PLANS:]
        return bool(expired or trimmed)

    @staticmethod
    def effective(plans: list[Plan], day: str) -> list[PlanSnapshot]:
        return [p.snapshot() for p in plans if p.effective(day)][:MAX_ACTIVE_PLANS]

    def changes(self, plans: list[Plan], archive: list[Plan]) -> dict:
        return {
            self.path: document(plans=[asdict(p) for p in plans]),
            self.archive_path: document(plans=[asdict(p) for p in archive]),
        }

    @staticmethod
    def save(plans: list[Plan], data: dict, now: datetime) -> None:
        old = next((p for p in plans if p.id == data.get("id")), None)
        if data.get("id") and not old:
            raise ValueError("找不到要编辑的规划，请刷新。")
        title = data.get("title")
        detail = data.get("detail", "")
        if not isinstance(title, str) or not 0 < len(title.strip()) <= LIMITS["title"]:
            raise ValueError("规划标题须为 1 至 50 字。")
        if not isinstance(detail, str) or len(detail.strip()) > LIMITS["detail"]:
            raise ValueError("规划详情最多 300 字。")
        start = iso_date(data.get("start_date")).isoformat()
        end = data.get("end_date", "")
        if end != "" and iso_date(end).isoformat() < start:
            raise ValueError("截止日期不能早于开始日期。")
        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("启用状态必须是布尔值。")
        stamp = now.isoformat()
        plan = Plan(
            old.id if old else "plan_" + uuid4().hex[:12],
            title.strip(),
            detail.strip(),
            start,
            end,
            enabled,
            "active",
            old.created_at if old else stamp,
            stamp,
        )
        updated = [p for p in plans if p != old] + [plan]
        # A new peak can only begin on an enabled plan's start date.
        if any(
            sum(p.effective(day) for p in updated) > MAX_ACTIVE_PLANS
            for day in {p.start_date for p in updated if p.enabled}
        ):
            raise ValueError(f"同日生效的规划最多 {MAX_ACTIVE_PLANS} 条。")
        plans[:] = updated


class CustomizationStore:
    def __init__(self, directory: Path):
        self.path = directory / "customization.json"

    def get(self) -> dict:
        return load_document(
            self.path, routine_skeleton="", style_preferences="", updated_at=""
        )

    def save(self, data: dict, now: datetime) -> dict:
        values = {}
        for key in ("routine_skeleton", "style_preferences"):
            value = data.get(key, "")
            if not isinstance(value, str) or len(value) > LIMITS["customization"]:
                raise ValueError("每项生成定制须为不超过 2000 字的文本。")
            values[key] = value.strip()
        result = document(**values, updated_at=now.isoformat())
        commit_json_files({self.path: result})
        return result
