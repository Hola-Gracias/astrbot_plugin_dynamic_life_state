import asyncio
import json
from datetime import timedelta
from pathlib import Path

import pytest


async def test_generation_lock_and_all_writers(service, day_payload):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(*args):
        entered.set()
        await release.wait()
        return json.dumps(day_payload)

    service.ports.complete.side_effect = slow
    first = asyncio.create_task(service.generate())
    await entered.wait()
    second = asyncio.create_task(service.generate())
    for name in (
        "save_schedule",
        "save_weather",
        "reset_weather",
        "save_plan",
        "delete_plan",
        "restore_plan",
        "save_customization",
    ):
        with pytest.raises(ValueError, match="正在生成，请等待完成后再操作"):
            await asyncio.wait_for(getattr(service, name)({}), 0.5)
    release.set()
    assert await first == await second
    assert service.ports.complete.await_count == 1


async def test_missing_state_background_and_session_filter(service, day_payload):
    service.raw_config.update(session_list_mode="whitelist", session_list=["on"])
    assert (
        await service.injection("off", [], lambda: False) is None
        and service._background is None
    )
    assert await service.injection("on", [], lambda: False) is None
    task = service._background
    assert (
        await service.injection("on", [], lambda: False) is None
        and service._background is task
    )
    await task
    assert "实验" in await service.injection("on", [], lambda: False)
    assert "未启用" in await service.tool("off")


async def test_today_plan_snapshots_archive_restore(service):
    state = await service.generate()
    plan = dict(title="备考", start_date=state.date, end_date=state.date)
    await service.save_plan(plan)
    saved = (await service.list_plans({}))["active_plans"][0]
    assert service.states.current().active_plans[0].title == "备考"
    await service.save_plan({**saved, "enabled": False})
    assert service.states.current().active_plans == []
    await service.save_plan({**saved, "end_date": "", "title": "长期"})
    assert service.states.current().active_plans[0].end_date == ""
    await service.save_plan(saved)
    service.clock.now.return_value += timedelta(days=1)
    archive = (await service.list_plans({}))["archived_plans"]
    assert archive[0]["status"] == "ended"
    await service.restore_plan({"id": saved["id"], "end_date": ""})
    restored = (await service.list_plans({}))["active_plans"][0]
    assert (
        restored["id"] == saved["id"]
        and restored["enabled"]
        and restored["status"] == "active"
    )
    assert service.states.current().generated_at == state.generated_at
    assert service.states.current().timeline == state.timeline
    await service.delete_plan({"id": saved["id"]})
    assert not (await service.list_plans({}))["active_plans"]


async def test_archived_plan_rejoins_today(service):
    state = await service.generate()
    await service.save_plan(
        dict(title="昨日", start_date="2026-11-25", end_date="2026-11-26")
    )
    archived = (await service.list_plans({}))["archived_plans"][0]
    with pytest.raises(ValueError):
        await service.restore_plan(dict(id=archived["id"], end_date="2026-11-26"))
    await service.restore_plan(dict(id=archived["id"], end_date=state.date))
    assert service.states.current().active_plans[0].id == archived["id"]
    await service.delete_plan(dict(id=archived["id"]))
    assert service.states.current().active_plans == []


async def test_weather_sync_edit_and_reset(service):
    old = await service.generate()
    view = await service.get_state({})
    manual = view["weather"]
    manual[0]["temperature"] = -40
    await service.save_weather({"date": old.date, "weather": manual})
    changed = service.states.current()
    assert (
        changed.weather[0].temperature == -40
        and changed.generated_at == old.generated_at
        and changed.timeline == old.timeline
    )
    await service.reset_weather({"date": old.date})
    assert service.states.current() == old
    tomorrow = await service.save_weather({"date": "2026-11-28", "weather": manual})
    assert (
        tomorrow["is_tomorrow"]
        and not tomorrow["editable"]
        and tomorrow["weather_override"]
    )
    assert service.states.current() == old
    with pytest.raises(ValueError):
        await service.reset_weather({"date": "2026-11-26"})


@pytest.mark.parametrize("operation", ["plan", "weather"])
async def test_failed_snapshot_commit_rolls_back_stores(
    service, monkeypatch, operation
):
    old = await service.generate()
    root = service.directory
    before = {p: p.read_bytes() for p in root.glob("*.json")}
    replace = Path.replace

    def fail(path, dest):
        if dest == root / "life_state.json":
            raise OSError("quota")
        return replace(path, dest)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(OSError):
        if operation == "plan":
            await service.save_plan(dict(title="plan", start_date=old.date))
        else:
            await service.save_weather(
                dict(
                    date=old.date,
                    weather=[dict(time="凌晨", temperature=50, condition="晴")],
                )
            )
    assert {p: p.read_bytes() for p in root.glob("*.json")} == before
    assert service.states.current() == old


async def test_admin_scope_and_tool(service):
    await service.generate()
    service.raw_config.update(injection_content_fields={"mood": True})
    tool = await service.tool("umo")
    assert "专注" in tool and "针织衫" not in tool and "实验室" not in tool
    for action, arg in (("show", "上午"), ("show", "09:30"), ("full", "")):
        reply = [m async for m in service.command(action, arg)][-1]
        assert "针织衫" in reply and "实验室" in reply
    assert service.ports.complete.await_count == 1


async def test_manual_timeline_validation_and_preservation(service, day_payload):
    old = await service.generate()
    with pytest.raises(ValueError, match="重叠"):
        await service.save_schedule(
            {**day_payload, "timeline": day_payload["timeline"] * 2}
        )
    await service.save_schedule(
        {**day_payload, "timeline": day_payload["timeline"][:1]}
    )
    updated = service.states.current()
    assert (
        updated.generated_at == old.generated_at
        and updated.timeline == old.timeline[:1]
    )


async def test_injection_reads_committed_memory(service, monkeypatch):
    await service.generate()

    def unexpected_read(*args, **kwargs):
        raise AssertionError("The foreground hook must not read storage")

    monkeypatch.setattr(Path, "read_text", unexpected_read)
    assert "实验" in await service.injection("umo", [], lambda: False)


async def test_close_cancels_cold_start(service):
    entered = asyncio.Event()

    async def pending(*args):
        entered.set()
        await asyncio.Event().wait()

    service.ports.complete.side_effect = pending
    await service.injection("umo", [], lambda: False)
    await entered.wait()
    await service.close()
    assert service._background.cancelled() and service.states.current() is None
    await service.save_customization({"routine_skeleton": "作息"})
