import importlib
import logging
import sys
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.fixture
def host(monkeypatch, tmp_path):
    """Expose only the AstrBot 4.30 interfaces used at the plugin boundary."""

    def decorator(*args, **kwargs):
        return lambda fn: fn

    def group(name):
        def register(fn):
            fn.command = decorator
            return fn

        return register

    class Star:
        def __init__(self, context):
            self.context = context

    class TextPart:
        def __init__(self, text):
            self.text = text
            self._no_save = False

        def mark_as_temp(self):
            self._no_save = True
            return self

    def json_response(data, *, status_code=200):
        return SimpleNamespace(status_code=status_code, body=data)

    request = SimpleNamespace(query={}, json=AsyncMock())
    filters = SimpleNamespace(
        command_group=group,
        on_llm_request=decorator,
        llm_tool=decorator,
        permission_type=decorator,
        PermissionType=SimpleNamespace(ADMIN="admin"),
    )
    modules = {
        "astrbot.api": dict(logger=logging.getLogger("host")),
        "astrbot.api.all": dict(Star=Star, Context=object),
        "astrbot.api.event": dict(AstrMessageEvent=object, filter=filters),
        "astrbot.api.web": dict(json_response=json_response, request=request),
        "astrbot.core.agent.message": dict(TextPart=TextPart),
        "astrbot.core.config.astrbot_config": dict(AstrBotConfig=dict),
        "astrbot.core.provider.entities": dict(ProviderRequest=object),
        "astrbot.core.star.star_tools": dict(
            StarTools=SimpleNamespace(get_data_dir=lambda name: tmp_path)
        ),
    }
    for name, attrs in modules.items():
        monkeypatch.setitem(sys.modules, name, SimpleNamespace(**attrs))

    package = "astrbot_plugin_dynamic_life_state"
    for name in (package + ".main", package + ".core.webui"):
        parent, _, attribute = name.rpartition(".")
        monkeypatch.setitem(vars(sys.modules[parent]), attribute, None)
        monkeypatch.delitem(sys.modules, name, raising=False)
    context = Mock(registered_web_apis=[])

    def register(route, handler, methods, desc):
        routes = context.registered_web_apis
        routes[:] = [r for r in routes if (r[0], r[2]) != (route, methods)]
        routes.append((route, handler, methods, desc))

    context.register_web_api.side_effect = register
    try:
        main = importlib.import_module(package + ".main")
        yield main.DynamicLifeStatePlugin(context, {}), request
    finally:
        sys.modules.pop(package + ".main", None)
        sys.modules.pop(package + ".core.webui", None)


async def test_bad_bridge_json_cannot_erase_settings_and_reload_keeps_new_routes(host):
    plugin, request = host
    await plugin.initialize()
    registry = plugin.context.registered_web_apis
    try:
        trigger = plugin.scheduler.get_job("dynamic_life_state_daily").trigger
        assert str(trigger.timezone) == "Asia/Shanghai"
        now = datetime(2026, 11, 27, 9, tzinfo=trigger.timezone)
        assert trigger.get_next_fire_time(None, now) == now.replace(day=28, hour=0)
        await plugin.service.save_customization({"routine_skeleton": "早起"})
        save = next(
            handler
            for path, handler, methods, _ in registry
            if path.endswith("/customization/save") and methods == ["POST"]
        )
        request.json.side_effect = lambda default=None: default
        response = await save()
        assert response.status_code == 200 and response.body["status"] == "error"
        assert "JSON" in response.body["message"]
        assert (await plugin.service.get_customization({}))[
            "routine_skeleton"
        ] == "早起"
        replacement = type(plugin.page_api)(plugin.context, plugin.service)
        replacement.register()
        new_routes = list(registry)
    finally:
        await plugin.terminate()
    assert registry == new_routes and all(r[1] is not save for r in registry)
    assert not plugin.scheduler.running
    replacement.unregister()
    assert not registry


async def test_config_and_weather_routes_use_host_persistence_and_error_envelope(host):
    plugin, request = host

    class Config(dict):
        save_config = Mock()

    plugin.config = Config(timezone="America/New_York")
    await plugin.initialize()
    try:
        trigger = plugin.scheduler.get_job("dynamic_life_state_daily").trigger
        assert str(trigger.timezone) == "America/New_York"
        assert plugin.service.clock.now().tzinfo == trigger.timezone
        now = datetime(2026, 3, 8, 12, tzinfo=trigger.timezone)
        assert trigger.get_next_fire_time(None, now) == now.replace(day=9, hour=0)
        handlers = {
            (methods[0], endpoint): handler
            for _, handler, methods, endpoint in plugin.context.registered_web_apis
        }
        config = (await handlers["GET", "config/get"]()).body
        assert "timezone" not in config
        request.json.return_value = {**config, "history_retention_days": -1}
        result = await handlers["POST", "config/save"]()
        assert result.body["history_retention_days"] == -1
        assert plugin.config["timezone"] == "America/New_York"
        plugin.config.save_config.assert_called_once_with()
        request.json.return_value = {}
        denied = await handlers["POST", "schedule/weather/refresh"]()
        assert denied.status_code == 200
        assert denied.body == {"status": "error", "message": "当前未启用真实天气模式。"}
    finally:
        await plugin.terminate()


async def test_gemini_override_is_temporary_and_hook_failure_is_isolated(host, service):
    plugin, _ = host
    plugin.service = service
    await service.generate()
    service.raw_config["injection_mode"] = "fake_tool_call"
    event = SimpleNamespace(unified_msg_origin="on", get_extra=lambda key: None)
    plugin.context.get_using_provider.return_value = SimpleNamespace(
        provider_config={"type": "openai"}
    )
    req = SimpleNamespace(model="gemini-pro", contexts=[], extra_user_content_parts=[])
    await plugin.on_llm_request(event, req)
    (part,) = req.extra_user_content_parts
    assert part._no_save and "复习" in part.text and not req.contexts
    service.injection = AsyncMock(side_effect=RuntimeError("unavailable"))
    await plugin.on_llm_request(event, req)
    assert req.extra_user_content_parts == [part] and not req.contexts
