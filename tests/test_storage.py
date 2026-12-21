import json
import sqlite3
from datetime import timedelta

import pytest


@pytest.mark.parametrize("operation", ["plan", "weather"])
async def test_failed_day_write_rolls_back_related_changes_and_cache(
    service, operation
):
    original = await service.generate()
    db = service.states.db
    db.execute("""CREATE TEMP TRIGGER reject_day BEFORE INSERT ON daily_state
                  BEGIN SELECT RAISE(ABORT, 'quota'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="quota"):
        if operation == "plan":
            await service.save_plan({"title": "备考", "start_date": original.date})
        else:
            await service.save_weather(
                {
                    "date": original.date,
                    "weather": [dict(time="凌晨", temperature=4, condition="晴")],
                }
            )
    assert service.states.current() == original and not db.in_transaction
    service.initialize()
    assert service.states.current() == original
    assert not (await service.list_plans({}))["active_plans"]
    assert not (await service.get_state({}))["weather_override"]


async def test_midnight_retention_uses_calendar_days_and_protects_references(
    service, day
):
    service.raw_config.update(history_retention_days=-1, history_reference_days=1)
    first = await service.generate()
    service.clock.value += timedelta(days=10)
    service.ports.complete.return_value = json.dumps({**day, "date": "2026-12-07"})
    await service.midnight_generate()
    assert service.states.available_dates() == ["2026-12-07", first.date]
    service.raw_config["history_retention_days"] = 0
    service.clock.value += timedelta(days=1)
    service.ports.complete.side_effect = RuntimeError("unavailable")
    await service.midnight_generate()
    assert service.states.available_dates() == ["2026-12-07"]
    service.raw_config["history_reference_days"] = 0
    await service.midnight_generate()
    service.initialize()
    assert not service.states.available_dates() and service.states.current() is None


async def test_calendar_and_recent_queries_skip_unrequested_bodies(service):
    today = await service.generate()
    with service.states.transaction():
        service.states.db.execute("""INSERT INTO daily_state(day, generated_at, updated_at, schedule_json, environment_json)
            VALUES ('2020-01-01', '', '', 'unreadable', 'unreadable')""")
    assert service.states.available_dates() == [today.date, "2020-01-01"]
    assert service.states.recent("2026-11-28", 1) == [today]
    assert not service.states.recent(today.date, 0)
