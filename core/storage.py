import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from ..utils.io import open_database
from ..utils.time_slot import Clock, SystemClock, iso_date
from .models import (
    LIMITS,
    MAX_ACTIVE_PLANS,
    MAX_ARCHIVED_PLANS,
    SCHEMA_VERSION,
    DailyState,
    Environment,
    GenerationContext,
    Plan,
    PlanSnapshot,
    Schedule,
    TimelineEntry,
    WeatherSlot,
    normalize_forecast_settings,
)


def _encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _decode_day(row: sqlite3.Row) -> DailyState:
    schedule = json.loads(row["schedule_json"])
    schedule["timeline"] = [TimelineEntry(**entry) for entry in schedule["timeline"]]
    environment = json.loads(row["environment_json"])
    environment["weather"] = [WeatherSlot(**item) for item in environment["weather"]]
    context = (
        json.loads(row["generation_context_json"])
        if row["generation_context_json"]
        else None
    )
    for data in (environment, context):
        if data is not None:
            data["active_plans"] = [PlanSnapshot(**p) for p in data["active_plans"]]
    return DailyState(
        row["day"],
        Schedule(**schedule),
        Environment(**environment),
        row["generated_at"],
        row["updated_at"],
        GenerationContext(**context) if context else None,
    )


class StateStore:
    def __init__(self, directory: Path, clock: Clock | None = None):
        self.clock = clock or SystemClock()
        self.path = directory / "life_state.db"
        self.db: sqlite3.Connection | None = None
        self._current: DailyState | None = None

    def open(self):
        self.close()
        self.db = open_database(self.path)

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        self._current = None

    def create_tables(self):
        self.db.execute("""CREATE TABLE daily_state (
            day TEXT PRIMARY KEY, generated_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            schedule_json TEXT NOT NULL, environment_json TEXT NOT NULL,
            generation_context_json TEXT)""")
        self.db.execute("""CREATE TABLE plans (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, detail TEXT NOT NULL,
            start_date TEXT NOT NULL, end_date TEXT NOT NULL, enabled INTEGER NOT NULL,
            status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        self.db.execute("""CREATE TABLE weather_overrides (
            day TEXT PRIMARY KEY, slots_json TEXT NOT NULL)""")
        self.db.execute("""CREATE TABLE weather_forecasts (
            day TEXT NOT NULL, place TEXT NOT NULL, captured_at TEXT NOT NULL,
            slots_json TEXT NOT NULL, summary TEXT NOT NULL, PRIMARY KEY(day, place))""")
        self.db.execute("""CREATE TABLE settings (
            key TEXT PRIMARY KEY, value_json TEXT NOT NULL)""")

    def load(self, today: str):
        self._current = self.get(today)

    def current(self) -> DailyState | None:
        return self._current

    def get(self, day: str) -> DailyState | None:
        row = self.db.execute(
            "SELECT * FROM daily_state WHERE day = ?", (day,)
        ).fetchone()
        return _decode_day(row) if row else None

    def available_dates(self) -> list[str]:
        return [
            r[0]
            for r in self.db.execute("SELECT day FROM daily_state ORDER BY day DESC")
        ]

    def recent(self, before: str, limit: int) -> list[DailyState]:
        if not limit:
            return []
        rows = self.db.execute(
            "SELECT * FROM daily_state WHERE day < ? ORDER BY day DESC LIMIT ?",
            (before, limit),
        )
        return [_decode_day(row) for row in rows]

    def prune_history(self, today: date, retention_days: int) -> None:
        if retention_days >= today.toordinal():
            return
        cutoff = (today - timedelta(days=retention_days)).isoformat()
        with self.db:
            self.db.execute("DELETE FROM daily_state WHERE day < ?", (cutoff,))
        if self._current and self._current.date < cutoff:
            self._current = None

    def save_day(self, state: DailyState):
        self.db.execute(
            "INSERT OR REPLACE INTO daily_state VALUES (?, ?, ?, ?, ?, ?)",
            (
                state.date,
                state.generated_at,
                state.updated_at,
                _encode(asdict(state.schedule)),
                _encode(asdict(state.environment)),
                _encode(asdict(state.generation_context))
                if state.generation_context
                else None,
            ),
        )

    @contextmanager
    def transaction(self, state: DailyState | None = None):
        """Commit related writes and the day before publishing it to the hook."""
        with self.db:
            yield
            if state is not None:
                self.save_day(state)
        if state is not None:
            self._current = state

    def prune_weather(self, today: str):
        with self.db:
            self.db.execute("DELETE FROM weather_overrides WHERE day < ?", (today,))
            self.db.execute("DELETE FROM weather_forecasts WHERE day < ?", (today,))

    def override(self, day: str) -> list[WeatherSlot] | None:
        row = self.db.execute(
            "SELECT slots_json FROM weather_overrides WHERE day=?", (day,)
        ).fetchone()
        return [WeatherSlot(**s) for s in json.loads(row[0])] if row else None

    def save_override(self, day: str, slots: list[WeatherSlot] | None):
        if slots is None:
            self.db.execute("DELETE FROM weather_overrides WHERE day=?", (day,))
        else:
            self.db.execute(
                "INSERT OR REPLACE INTO weather_overrides VALUES (?, ?)",
                (day, _encode([asdict(s) for s in slots])),
            )

    def forecast_settings(self) -> dict:
        return normalize_forecast_settings(
            self.setting("forecast", {"mode": "simulated"})
        )

    def forecast(self, day: str, settings: dict | None = None) -> dict:
        if settings is None:
            settings = self.forecast_settings()
        row = None
        if settings["mode"] == "forecast":
            row = self.db.execute(
                "SELECT * FROM weather_forecasts WHERE day=? AND place=?",
                (day, settings["place"]),
            ).fetchone()
            if row and row["captured_at"]:
                try:
                    offset = datetime.fromisoformat(row["captured_at"]).utcoffset()
                except ValueError:
                    offset = None
                if offset != self.clock.now().utcoffset():
                    row = None
        return {
            **settings,
            "date": day if row else "",
            "slots": [WeatherSlot(**s) for s in json.loads(row["slots_json"])]
            if row
            else [],
            "summary": row["summary"] if row else "",
            "captured_at": row["captured_at"] if row else "",
        }

    def save_forecast(self, forecast: dict):
        if forecast.get("latitude") is not None:
            current = self.forecast_settings()
            if (
                current["mode"] == "forecast"
                and current["place"] == forecast["place"]
                and current["latitude"] is None
            ):
                for key in ("latitude", "longitude", "resolved_place"):
                    current[key] = forecast[key]
                self.save_setting("forecast", current)
        self.db.execute(
            "INSERT OR REPLACE INTO weather_forecasts VALUES (?, ?, ?, ?, ?)",
            (
                forecast["date"],
                forecast["place"],
                forecast["captured_at"],
                _encode([asdict(s) for s in forecast["slots"]]),
                forecast["summary"],
            ),
        )

    def setting(self, key: str, default: dict) -> dict:
        row = self.db.execute(
            "SELECT value_json FROM settings WHERE key=?", (key,)
        ).fetchone()
        return json.loads(row[0]) if row else default

    def save_setting(self, key: str, value: dict):
        self.db.execute(
            "INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, _encode(value))
        )

    def customization(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            **self.setting(
                "customization",
                {"routine_skeleton": "", "style_preferences": "", "updated_at": ""},
            ),
        }

    def save_customization(self, data: dict, now: datetime) -> dict:
        values = {}
        for key in ("routine_skeleton", "style_preferences"):
            value = data.get(key, "")
            if not isinstance(value, str) or len(value) > LIMITS["customization"]:
                raise ValueError("每项生成定制须为不超过 2000 字的文本。")
            values[key] = value.strip()
        values["updated_at"] = now.isoformat()

        with self.db:
            self.save_setting("customization", values)
        return {"schema_version": SCHEMA_VERSION, **values}

    def load_plans(self) -> tuple[list[Plan], list[Plan]]:
        plans, archive = [], []
        for row in self.db.execute("SELECT * FROM plans ORDER BY rowid"):
            plan = Plan(**{**row, "enabled": bool(row["enabled"])})
            (archive if plan.status == "ended" else plans).append(plan)
        archive.sort(key=lambda p: p.updated_at, reverse=True)
        return plans, archive

    def save_plans(self, plans: list[Plan], archive: list[Plan]):
        existing = {p.id: p for group in self.load_plans() for p in group}
        for plan in plans + archive:
            if existing.pop(plan.id, None) != plan:
                self.db.execute(
                    """INSERT OR REPLACE INTO plans VALUES
                    (:id, :title, :detail, :start_date, :end_date, :enabled, :status, :created_at, :updated_at)""",
                    asdict(plan),
                )
        self.db.executemany(
            "DELETE FROM plans WHERE id=?", [(key,) for key in existing]
        )


class PlanStore:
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
