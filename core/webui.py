from functools import partial

from astrbot.api import logger
from astrbot.api.web import json_response, request

from .service import LifeStateService

PLUGIN_NAME = "astrbot_plugin_dynamic_life_state"


class SchedulePageApi:
    def __init__(self, context, service: LifeStateService):
        self.context = context
        self.service = service
        self._routes = []

    def register(self):
        routes = [
            ("GET", "schedule/meta", self.service.meta),
            ("GET", "schedule/state", self.service.get_state),
            ("GET", "schedule/bot_view", self.service.get_bot_view),
            ("POST", "schedule/save", self.service.save_schedule),
            ("POST", "schedule/weather/save", self.service.save_weather),
            ("POST", "schedule/weather/reset", self.service.reset_weather),
            ("POST", "schedule/weather/refresh", self.service.refresh_weather),
            ("GET", "config/get", self.service.get_config),
            ("POST", "config/save", self.service.save_config),
            ("GET", "plans/list", self.service.list_plans),
            ("POST", "plans/save", self.service.save_plan),
            ("POST", "plans/delete", self.service.delete_plan),
            ("POST", "plans/restore", self.service.restore_plan),
            ("GET", "customization/get", self.service.get_customization),
            ("POST", "customization/save", self.service.save_customization),
        ]
        for method, path, action in routes:
            route = f"/{PLUGIN_NAME}/{path}"
            handler = partial(self._dispatch, method, action)
            self.context.register_web_api(route, handler, [method], path)
            self._routes.append((route, handler))

    def unregister(self):
        try:
            registry = getattr(self.context, "registered_web_apis", None)
            if isinstance(registry, list):
                registry[:] = [
                    r
                    for r in registry
                    if not (isinstance(r, tuple) and r[:2] in self._routes)
                ]
        except Exception as exc:
            logger.warning(f"Life state Web API cleanup failed: {exc}")
        finally:
            self._routes.clear()

    async def _dispatch(self, method, action):
        try:
            if method == "GET":
                data = dict(request.query.items())
            else:
                # The bridge returns the supplied default on a decoding error.
                invalid_body = {}
                data = await request.json(default=invalid_body)
                if data is invalid_body or not isinstance(data, dict):
                    raise ValueError("请求内容必须是有效的 JSON 对象。")
            return json_response(await action(data))
        except ValueError as exc:
            return json_response({"status": "error", "message": str(exc)})
        except Exception as exc:
            logger.error(f"Life state Web API failed: {exc}")
            return json_response(
                {"status": "error", "message": "操作失败，请查看 AstrBot 日志。"}
            )
