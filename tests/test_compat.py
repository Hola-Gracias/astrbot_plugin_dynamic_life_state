import json
import logging
from pathlib import Path

import pytest
from astrbot_plugin_dynamic_life_state.core.compat import (
    resolve_natural_slot_query,
    run_startup_migration,
)
from astrbot_plugin_dynamic_life_state.core.models import LifeState
from astrbot_plugin_dynamic_life_state.utils.io import (
    atomic_write_json,
    read_json_object,
)

DAY = "2026-11-27"
LOG = logging.getLogger("migration")


def old_state():
    return dict(
        date=DAY,
        holiday="节日",
        status="ok",
        generated_at="timestamp",
        timeline=[
            dict(time=t, schedule=t, outfit="毛衣", mood="认真")
            for t in ("在上午", "10:00-11:00", "23:00-01:00")
        ],
    )


def test_full_migration_idempotent(tmp_path, caplog):
    source = tmp_path / "history/life_state_2026.11.27.json"
    active = tmp_path / "life_state.json"
    for path in (active, source):
        atomic_write_json(path, old_state())
    weather = {DAY: [{"time": "凌晨", "temperature": 3}]}
    atomic_write_json(tmp_path / "weather_overrides.json", weather)
    conf = {"prompt_template": "  old {date}  "}
    run_startup_migration(tmp_path, conf, LOG)
    raw = read_json_object(active)
    assert raw == read_json_object(tmp_path / f"history/{DAY}.json")
    assert [(r["start"], r["end"]) for r in raw["timeline"]] == [
        ("09:00", "10:00"),
        ("10:00", "11:00"),
        ("11:00", "12:00"),
        ("23:00", "24:00"),
    ]
    assert (
        raw["timeline"][2]["mood"] == "认真"
        and raw["active_plans"] == []
        and "status" not in raw
    )
    assert not source.exists()
    assert read_json_object(tmp_path / "weather_overrides.json") == {
        "schema_version": 1,
        "overrides": weather,
    }
    assert (tmp_path / "legacy_prompt_template_backup.txt").read_text() == conf[
        "prompt_template"
    ]
    assert "生成定制" in caplog.text and not (tmp_path / "customization.json").exists()
    caplog.clear()
    stamp = active.stat().st_mtime_ns
    run_startup_migration(tmp_path, conf, LOG)
    assert active.stat().st_mtime_ns == stamp and not caplog.text
    entries = LifeState.from_dict(raw).timeline
    assert resolve_natural_slot_query(entries, "上午") == entries[:3]
    idle = resolve_natural_slot_query(entries, "下午")[0]
    assert (idle.start, idle.end, idle.schedule, idle.outfit) == (
        "14:00",
        "18:00",
        "空闲",
        "毛衣",
    )


def test_failed_invalid_iso_and_backups(tmp_path):
    h = tmp_path / "history"
    atomic_write_json(h / f"{DAY}.json", old_state())
    atomic_write_json(tmp_path / "life_state.json", {"status": "failed"})
    (h / "2026-11-20.json").write_text("broken")
    atomic_write_json(h / "2026-11-21.json", {"date": "bad"})
    run_startup_migration(tmp_path, {}, LOG)
    assert not (tmp_path / "life_state.json").exists()
    assert read_json_object(h / f"{DAY}.json")["schema_version"] == 1
    (backup,) = tmp_path.glob("legacy_backup_*")
    assert len(list((backup / "history").iterdir())) == 2


def test_backup_moves_rolled_back(tmp_path, monkeypatch):
    one = tmp_path / "life_state.json"
    two = tmp_path / "history/2026-11-20.json"
    two.parent.mkdir()
    for path in (one, two):
        path.write_text("broken")
    replace = Path.replace

    def fail(path, target):
        if path == two:
            raise OSError("disk")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        run_startup_migration(tmp_path, {}, LOG)
    assert one.read_text() == two.read_text() == "broken"


def test_specific_entries_keep_original_precedence(tmp_path):
    raw = old_state()
    raw["timeline"].insert(
        2, dict(time="10:30-11:15", schedule="第二项", outfit="外套")
    )
    path = tmp_path / "life_state.json"
    path.write_text(json.dumps(raw))
    run_startup_migration(tmp_path, {}, LOG)
    assert [r["schedule"] for r in read_json_object(path)["timeline"]][1:3] == [
        "10:00-11:00",
        "第二项",
    ]


@pytest.mark.parametrize(
    "filename,damage",
    [
        ("life_state.json", {"date": DAY, "timeline": []}),
        ("life_state.json", {"date": "invalid", "timeline": []}),
        ("weather_overrides.json", {}),
        ("weather_overrides.json", {"overrides": []}),
        ("weather_overrides.json", {"overrides": {DAY: None}}),
        ("weather_overrides.json", {"overrides": {DAY: ["incorrect"]}}),
        ("weather_overrides.json", {"overrides": {"bad-date": []}}),
    ],
)
async def test_restart_quarantines_damaged_v1_only(service, tmp_path, filename, damage):
    previous = await service.generate()
    await service.save_weather(
        {"date": DAY, "weather": [s.to_dict() for s in previous.weather]}
    )
    path = tmp_path / filename
    raw = json.dumps({"schema_version": 1, **damage})
    path.write_text(raw, encoding="utf-8")
    service.initialize()
    (backup,) = tmp_path.glob("legacy_backup_*")
    assert (backup / filename).read_text(encoding="utf-8") == raw
    assert list(backup.iterdir()) == [backup / filename]
    if filename == "life_state.json":
        assert service.states.current() is None and not path.exists()
        assert (await service.get_state({}))["weather_override"]
    else:
        assert service.states.current() == previous
        assert read_json_object(path) == {"schema_version": 1, "overrides": {}}
    service.initialize()
    assert list(tmp_path.glob("legacy_backup_*")) == [backup]
