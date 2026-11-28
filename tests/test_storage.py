from datetime import datetime
from pathlib import Path

import pytest
from astrbot_plugin_dynamic_life_state.core.models import LifeState, TimelineEntry
from astrbot_plugin_dynamic_life_state.core.storage import (
    CustomizationStore,
    PlanStore,
    StateStore,
    WeatherOverrideStore,
    document,
)
from astrbot_plugin_dynamic_life_state.utils.io import (
    atomic_write_json,
    commit_json_files,
    read_json_object,
)
from astrbot_plugin_dynamic_life_state.utils.time_slot import CHINA_TIMEZONE

NOW = datetime(2026, 11, 27, tzinfo=CHINA_TIMEZONE)


def test_rollover_and_retention(tmp_path):
    store = StateStore(tmp_path)
    for i in range(1, 11):
        state = LifeState(
            f"2026-11-{i:02d}", [TimelineEntry("00:00", "24:00", "睡觉", "睡衣")]
        )
        store.commit(state)
    assert len(store.history_dates()) == 7 and store.history_dates()[-1] == "2026-11-03"
    assert store.get("2026-11-09").timeline == state.timeline
    assert store.current() == state
    assert not list(tmp_path.rglob("*.tmp"))


def test_batch_rollback(tmp_path, monkeypatch):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    atomic_write_json(a, document(old=True))
    replace = Path.replace

    def fail(path, target):
        if target == b:
            raise OSError("disk")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        commit_json_files({a: document(old=False), b: document()})
    assert (
        read_json_object(a)["old"]
        and not b.exists()
        and not list(tmp_path.glob("*.tmp"))
    )


def test_override_pruning_and_custom_limits(tmp_path):
    weather = WeatherOverrideStore(tmp_path)
    atomic_write_json(
        weather.path, document(overrides={"2026-11-26": [], "2026-11-27": []})
    )
    assert set(weather.load("2026-11-27")) == {"2026-11-27"}
    assert read_json_object(weather.path)["overrides"] == {"2026-11-27": []}
    custom = CustomizationStore(tmp_path)
    assert custom.get()["updated_at"] == ""
    result = custom.save({"routine_skeleton": "  八点  "}, NOW)
    assert result == custom.get() and result["routine_skeleton"] == "八点"
    with pytest.raises(ValueError):
        custom.save({"style_preferences": "a" * 2001}, NOW)
    assert custom.get() == result


def test_plan_boundaries_and_retention(tmp_path):
    store = PlanStore(tmp_path)
    plans, archive = store.load()
    for i in range(52):
        day = f"2026-{i // 25 + 1:02d}-{i % 25 + 1:02d}"
        store.save(plans, dict(title=str(i), start_date=day, end_date=day), NOW)
    assert store.settle_expired(plans, archive, NOW)
    assert (
        not plans and len(archive) == 50 and all(p.status == "ended" for p in archive)
    )
    for _ in range(5):
        store.save(plans, dict(title="开会", start_date="2026-12-01", end_date=""), NOW)
    with pytest.raises(ValueError, match="最多"):
        store.save(plans, dict(title="考试", start_date="2026-12-31"), NOW)
    store.save(
        plans, dict(title="考试", start_date="2026-11-30", end_date="2026-11-30"), NOW
    )
    assert len(store.effective(plans, "2026-11-30")) == 1
    assert len(store.effective(plans, "2026-12-31")) == 5
    commit_json_files(store.changes(plans, archive))
    assert store.load() == (plans, archive)
