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
            ("POST", "schedule/save", self.service.save_schedule),
            ("POST", "schedule/weather/save", self.service.save_weather),
            ("POST", "schedule/weather/reset", self.service.reset_weather),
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
        registry = self.context.registered_web_apis
        registry[:] = [
            r for r in registry if not (isinstance(r, tuple) and r[:2] in self._routes)
        ]
        self._routes.clear()

    async def _dispatch(self, method, action):
        try:
            data = (
                dict(request.query.items()) if method == "GET" else await request.json()
            )
            if not isinstance(data, dict):
                raise ValueError("请求内容必须是 JSON 对象。")
            return json_response(await action(data))
        except ValueError as exc:
            return json_response({"status": "error", "message": str(exc)})
        except Exception as exc:
            logger.error(f"Life state Web API failed: {exc}")
            return json_response(
                {"status": "error", "message": "操作失败，请查看 AstrBot 日志。"}
            )
