import logging
import sqlite3

import pytest
from astrbot_plugin_dynamic_life_state.core.compat import run_startup_migration
from astrbot_plugin_dynamic_life_state.core.storage import StateStore
from astrbot_plugin_dynamic_life_state.utils.io import atomic_write_json

LOG = logging.getLogger("migration")


@pytest.fixture
def store(tmp_path):
    db = StateStore(tmp_path)
    db.open()
    try:
        yield db
    finally:
        db.close()


def test_legacy_intervals_split_around_specific_times_and_stop_at_midnight(
    tmp_path, store
):
    date = "2026-11-25"
    atomic_write_json(
        tmp_path / "history/life_state_2026.11.25.json",
        {
            "date": date,
            "timeline": [
                dict(time=t, schedule=t, outfit="毛衣")
                for t in ("上午", "10:00-11:00", "23:00-01:00")
            ],
        },
    )
    run_startup_migration(store, {}, LOG)
    entries = store.get(date).schedule.timeline
    assert [(e.start, e.end, e.schedule) for e in entries] == [
        ("09:00", "10:00", "上午"),
        ("10:00", "11:00", "10:00-11:00"),
        ("11:00", "12:00", "上午"),
        ("23:00", "24:00", "23:00-01:00"),
    ]


def test_mixed_upgrade_preserves_originals_and_never_reimports_deleted_data(
    tmp_path, store, day
):
    date, past = day["date"], "2026-11-26"
    slots = [
        dict(time=f"{h:02}:00", temperature=h, condition="晴") for h in range(0, 24, 3)
    ]
    plan = dict(
        id="p",
        title="考试",
        detail="",
        enabled=True,
        status="active",
        start_date=date,
        end_date="",
        created_at=date,
        updated_at=date,
    )
    files = {
        "life_state.json": {**day, "weather": slots},
        f"history/{past}.json": {**day, "date": past},
        f"history/{date}.json": {**day, "schedule_summary": "冲突"},
        "plans.json": {"plans": [plan]},
        "plans_archive.json": {"plans": [{**plan, "id": "old", "status": "ended"}]},
        "weather_forecast.json": {
            "enabled": True,
            "place": " 北京 ",
            "date": date,
            "slots": slots,
            "summary": "晴",
        },
        "weather_overrides.json": {
            "overrides": {date: [dict(time="早上", condition="阴", temperature=7)]}
        },
        "customization.json": {"routine_skeleton": "早起"},
    }
    for path, doc in files.items():
        atomic_write_json(tmp_path / path, {"schema_version": 1, **doc})
    broken = tmp_path / "history/2026-11-24.json"
    broken.write_bytes(b"broken")
    originals = {p: p.read_bytes() for p in tmp_path.rglob("*.json")}
    run_startup_migration(store, {}, LOG)
    assert store.available_dates() == [date, past]
    assert store.forecast_settings() == {
        "mode": "forecast",
        "enabled": True,
        "place": "北京",
        "fallback_policy": "none",
        "latitude": None,
        "longitude": None,
        "resolved_place": "",
    }
    current = store.get(date)
    assert current.schedule.schedule_summary == day["schedule_summary"]
    assert current.environment.place == "北京" and current.generation_context is None
    assert store.override(date)[0].temperature == 7
    assert store.customization()["routine_skeleton"] == "早起"
    plans, archive = store.load_plans()
    assert plans[0].id == "p" and archive[0].id == "old"
    (backup,) = tmp_path.glob("legacy_backup_*")
    for path in (broken, tmp_path / f"history/{date}.json"):
        assert (backup / path.relative_to(tmp_path)).read_bytes() == originals[path]
    with store.transaction():
        store.save_override(date, None)
    store.open()
    run_startup_migration(store, {}, LOG)
    assert store.override(date) is None and store.get(date) == current
    assert all(path.read_bytes() == data for path, data in originals.items())


def test_interrupted_migration_retries_from_untouched_json(
    tmp_path, store, day, monkeypatch
):
    atomic_write_json(tmp_path / "life_state.json", {"schema_version": 1, **day})
    save = store.save_day

    def fail(state):
        save(state)
        raise sqlite3.OperationalError("full")

    with monkeypatch.context() as patch:
        patch.setattr(store, "save_day", fail)
        with pytest.raises(sqlite3.OperationalError):
            run_startup_migration(store, {}, LOG)
    store.open()
    assert store.db.execute("PRAGMA user_version").fetchone()[0] == 0
    assert not store.db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()
    run_startup_migration(store, {}, LOG)
    assert store.get(day["date"]).to_dict()["timeline"] == day["timeline"]
