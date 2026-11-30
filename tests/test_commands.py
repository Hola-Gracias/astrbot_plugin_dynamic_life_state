import importlib
import logging
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture
def adapter(monkeypatch, service):
    """Load the adapter against the minimal host interface in an isolated module map."""

    def decorator(*args, **kwargs):
        return lambda f: f

    def group(*args):
        def decorate(fn):
            fn.command = decorator
            return fn

        return decorate

    class Star:
        def __init__(self, context):
            self.context = context
            self.logger = logging.getLogger("host-plugin")

    class Part:
        def __init__(self, text):
            self.text = text

        def mark_as_temp(self):
            self.temporary = True
            return self

    name = "astrbot_plugin_dynamic_life_state"
    modules = {
        "astrbot.api": {"logger": logging.getLogger("test")},
        "astrbot.api.all": {"Context": object, "Star": Star},
        "astrbot.api.event": {
            "AstrMessageEvent": object,
            "filter": SimpleNamespace(
                on_llm_request=decorator,
                llm_tool=decorator,
                command_group=group,
                permission_type=decorator,
                PermissionType=SimpleNamespace(ADMIN="admin"),
            ),
        },
        "astrbot.api.web": {
            "json_response": lambda data: SimpleNamespace(status_code=200, body=data),
            "request": SimpleNamespace(json=AsyncMock(), query={}),
        },
        "astrbot.core.agent.message": {"TextPart": Part},
        "astrbot.core.config.astrbot_config": {"AstrBotConfig": dict},
        "astrbot.core.provider.entities": {"ProviderRequest": object},
        "astrbot.core.star.star_tools": {
            "StarTools": SimpleNamespace(
                get_data_dir=Mock(return_value=service.directory)
            )
        },
    }
    for path, attrs in modules.items():
        mod = ModuleType(path)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, path, mod)
    for path in (name + ".main", name + ".core.webui"):
        monkeypatch.delitem(sys.modules, path, raising=False)
    main = importlib.import_module(name + ".main")
    API = importlib.import_module(name + ".core.webui")
    context = Mock()
    context.registered_web_apis = []
    context.register_web_api.side_effect = lambda *args: (
        context.registered_web_apis.append(args)
    )
    plugin = main.DynamicLifeStatePlugin(context, service.raw_config)
    main.StarTools.get_data_dir.assert_not_called()
    plugin.service = service
    event = SimpleNamespace(
        unified_msg_origin="umo", message_str="/dls regen 晚餐 在家", plain_result=str
    )
    yield plugin, event, API
    sys.modules.pop(name + ".main", None)
    sys.modules.pop(name + ".core.webui", None)


async def test_real_scheduler_and_reload_cleanup(adapter):
    plugin, _, api = adapter
    assert plugin.logger.name == "host-plugin" and plugin.scheduler is None
    await plugin.initialize()
    (job,) = plugin.scheduler.get_jobs()
    assert str(
        job.trigger.timezone
    ) == "Asia/Shanghai" and "hour='0', minute='0'" in str(job.trigger)
    assert len(plugin.context.registered_web_apis) == 12
    other = api.SchedulePageApi(plugin.context, plugin.service)
    other.register()
    await plugin.terminate()
    assert not plugin.scheduler.running
    assert [(r[0], r[1]) for r in plugin.context.registered_web_apis] == other._routes
    other.unregister()
    assert not plugin.context.registered_web_apis


async def test_bridge_success_validation_and_exception(adapter):
    plugin, _, api = adapter
    routes = api.SchedulePageApi(plugin.context, plugin.service)
    routes.register()
    endpoints = {
        r[0].split("/", 2)[2]: r[1] for r in plugin.context.registered_web_apis
    }
    assert "optional_fields" in (await endpoints["schedule/meta"]()).body
    route, handler, methods, _ = next(
        r for r in plugin.context.registered_web_apis if r[3] == "schedule/bot_view"
    )
    assert route == "/astrbot_plugin_dynamic_life_state/schedule/bot_view"
    assert methods == ["GET"]
    api.request.query["date"] = "2026-11-26"
    response = await handler()
    assert response.status_code == 200 and response.body["date"] == "2026-11-26"
    assert not response.body["has_state"]
    api.request.query["date"] = "invalid"
    response = await handler()
    assert response.status_code == 200 and response.body["status"] == "error"
    api.request.query.clear()
    api.request.json.return_value = []
    invalid = await endpoints["plans/save"]()
    assert invalid.status_code == 200 and invalid.body["status"] == "error"
    api.request.json.return_value = {"date": "invalid"}
    assert "日期" in (await endpoints["schedule/weather/reset"]()).body["message"]
    await plugin.service.save_customization({"routine_skeleton": "保留的作息"})
    api.request.json.side_effect = lambda *, default: default
    invalid = await endpoints["customization/save"]()
    assert invalid.status_code == 200 and invalid.body == {
        "status": "error",
        "message": "请求内容必须是有效的 JSON 对象。",
    }
    assert (await plugin.service.get_customization({}))[
        "routine_skeleton"
    ] == "保留的作息"
    api.request.json.side_effect = OSError("failed")
    assert (await endpoints["customization/save"]()).body["status"] == "error"


async def test_commands_tool_and_hook(adapter):
    plugin, event, _ = adapter
    req = SimpleNamespace(contexts=[], extra_user_content_parts=[])
    msgs = [r async for r in plugin.dls_regen(event)]
    assert "晚餐 在家" in msgs[0] and "重新生成完成" in msgs[-1]
    assert "晚餐 在家" in plugin.service.ports.complete.await_args.args[1]
    assert "实验" in [r async for r in plugin.dls_show(event, "上午")][-1]
    assert "时间格式" in [r async for r in plugin.dls_show(event, "不支持")][-1]
    assert "日期" in [r async for r in plugin.dls_full(event, "2026-02-30")][-1]
    await plugin.on_llm_request(event, req)
    assert req.extra_user_content_parts[0].temporary
    assert "穿搭" in await plugin.get_full_dynamic_life_state(event)
    plugin.service = None
    await plugin.on_llm_request(event, req)
    assert len(req.extra_user_content_parts) == 1
    assert "失败" in await plugin.get_full_dynamic_life_state(event)
    assert "失败" in [r async for r in plugin.dls_full(event)][0]


async def test_gemini_adapter(adapter):
    plugin, event, _ = adapter
    await plugin.service.generate()
    plugin.config["injection_mode"] = "fake_tool_call"
    provider = SimpleNamespace(
        provider_config={"type": "googlegenai_chat_completion"},
        get_model=lambda: "custom",
    )
    plugin.context.get_using_provider.return_value = provider
    req = SimpleNamespace(contexts=[], extra_user_content_parts=[])
    await plugin.on_llm_request(event, req)
    assert req.extra_user_content_parts[0].temporary and not req.contexts


async def test_regen_preserves_old_state_and_history_lookup_is_read_only(adapter):
    plugin, event, _ = adapter
    old = await plugin.service.generate()
    plugin.service.ports.complete.return_value = "broken"
    msgs = [reply async for reply in plugin.dls_regen(event)]
    assert "已保留原状态" in msgs[-1] and plugin.service.states.current() == old
    calls = plugin.service.ports.complete.await_count
    assert "不存在" in [r async for r in plugin.dls_full(event, "2026-11-22")][-1]
    assert "尚未生成" in await plugin.get_full_dynamic_life_state(event, "2026-11-22")
    assert plugin.service.ports.complete.await_count == calls


@pytest.mark.parametrize(
    "provider, temporary",
    [
        (SimpleNamespace(provider_config=None), False),
        (SimpleNamespace(provider_config=None, get_model=lambda: "gemini-pro"), True),
        (SimpleNamespace(provider_config={"type": "googlegenai"}), True),
        (
            SimpleNamespace(
                get_model=Mock(side_effect=RuntimeError("metadata unavailable"))
            ),
            False,
        ),
        (None, False),
    ],
)
async def test_incomplete_provider_still_injects(adapter, provider, temporary):
    plugin, event, _ = adapter
    await plugin.service.generate()
    plugin.config["injection_mode"] = "fake_tool_call"
    if provider is None:
        plugin.context.get_using_provider.side_effect = RuntimeError("no provider")
    else:
        plugin.context.get_using_provider.return_value = provider
    req = SimpleNamespace(contexts=[], extra_user_content_parts=[])
    await plugin.on_llm_request(event, req)
    if temporary:
        assert req.extra_user_content_parts[0].temporary and not req.contexts
    else:
        assert req.contexts[-1]["content"].startswith("<life_state>")
        assert not req.extra_user_content_parts


async def test_terminate_tolerates_changed_host_registry(adapter):
    plugin, _, api = adapter

    class ReadOnlyRegistry(list):
        def __setitem__(self, key, value):
            raise RuntimeError("registry unavailable")

    for context in (
        SimpleNamespace(),
        SimpleNamespace(registered_web_apis=()),
        SimpleNamespace(registered_web_apis=ReadOnlyRegistry()),
    ):
        plugin.page_api = api.SchedulePageApi(plugin.context, plugin.service)
        plugin.page_api.register()
        plugin.page_api.context = context
        await plugin.terminate()
        assert plugin.page_api._routes == []
