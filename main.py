import asyncio

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from astrbot.api import logger
from astrbot.api.all import Context, Star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core.agent.message import TextPart
from astrbot.core.config.astrbot_config import AstrBotConfig
from astrbot.core.provider.entities import ProviderRequest
from astrbot.core.star.star_tools import StarTools

from .core.models import PluginConfig
from .core.service import LifeStateService
from .core.webui import PLUGIN_NAME, SchedulePageApi
from .utils.time_slot import SystemClock, resolve_timezone


class DynamicLifeStatePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.scheduler = None
        self.page_api = None
        self.service = None

    async def initialize(self):
        _, tz = resolve_timezone(PluginConfig.from_mapping(self.config).timezone)
        self.service = LifeStateService(
            StarTools.get_data_dir(PLUGIN_NAME),
            self.config,
            self,
            SystemClock(tz),
            logger,
        )
        self.service.initialize()
        self.page_api = SchedulePageApi(self.context, self.service)
        self.scheduler = AsyncIOScheduler(timezone=tz)
        try:
            self.page_api.register()
            self.scheduler.add_job(
                self.service.midnight_generate,
                "cron",
                hour=0,
                minute=0,
                id="dynamic_life_state_daily",
                coalesce=True,
                max_instances=1,
                misfire_grace_time=120,
            )
            self.scheduler.start()
        except Exception:
            await self.terminate()
            raise

    async def terminate(self):
        try:
            if self.scheduler and self.scheduler.running:
                self.scheduler.shutdown()
                # APScheduler dispatches shutdown onto the asyncio event loop.
                await asyncio.sleep(0)
            if self.service:
                await self.service.close()
        finally:
            if self.page_api:
                self.page_api.unregister()

    def save_config(self) -> None:
        self.config.save_config()

    async def complete(self, provider_id: str, prompt: str, session_id: str) -> str:
        provider = (
            self.context.get_provider_by_id(provider_id)
            if provider_id
            else self.context.get_using_provider()
        )
        if not provider:
            raise RuntimeError("没有可用的文本模型。")
        response = await provider.text_chat(prompt, session_id=session_id)
        for name in ("completion_text", "completion", "text", "content"):
            value = getattr(response, name, None)
            if isinstance(value, str) and value.strip():
                return value
        return ""

    async def persona(self, persona_id: str) -> str:
        manager = self.context.persona_manager
        value = None
        if persona_id:
            try:
                value = await manager.get_persona(persona_id)
            except Exception as exc:
                logger.warning(f"Configured life state persona unavailable: {exc}")
        if not value:
            try:
                value = await manager.get_default_persona_v3()
            except Exception as exc:
                logger.warning(f"Default life state persona unavailable: {exc}")
                return ""
        if isinstance(value, dict):
            return value.get("system_prompt") or value.get("prompt", "")
        return getattr(value, "system_prompt", None) or getattr(value, "prompt", "")

    def _is_gemini(self, event: AstrMessageEvent, req: ProviderRequest) -> bool:
        """Check per-request overrides before the session's default provider.

        Args:
            event: Message event that may select a provider for this turn.
            req: Request that may override the provider's model.

        Returns:
            Whether the request uses Gemini or Google GenAI.
        """
        try:
            model = (getattr(req, "model", None) or "").lower()
            if "gemini" in model or "googlegenai" in model:
                return True

            get_extra = getattr(event, "get_extra", None)
            selected = get_extra("selected_provider") if callable(get_extra) else None
            provider = (
                self.context.get_provider_by_id(selected)
                if isinstance(selected, str) and selected
                else self.context.get_using_provider(event.unified_msg_origin)
            )
            config = getattr(provider, "provider_config", None)
            if isinstance(config, dict):
                kind = str(config.get("type", "")).lower()
                if "googlegenai" in kind or "gemini" in kind:
                    return True
            get_model = getattr(provider, "get_model", None)
            model = str(get_model()).lower() if callable(get_model) else ""
            return "gemini" in model or "googlegenai" in model
        except Exception as exc:
            logger.debug(f"Life state provider detection unavailable: {exc}")
            return False

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req: ProviderRequest):
        """为当前模型请求注入生活状态。

        Args:
            event: 触发模型请求的消息事件。
            req: 即将发送给模型的请求。
        """
        try:
            origin = event.unified_msg_origin
            text = await self.service.injection(
                origin, req.contexts, lambda: self._is_gemini(event, req)
            )
            if text:
                req.extra_user_content_parts.append(TextPart(text=text).mark_as_temp())
        except Exception as exc:
            logger.warning(f"Life state injection skipped: {exc}")

    @filter.llm_tool(name="get_full_dynamic_life_state")
    async def get_full_dynamic_life_state(
        self, event: AstrMessageEvent, date: str = ""
    ) -> str:
        """用户询问全天安排、其他时段或历史状态时获取该日生活状态。

        Args:
            date (string): 可选日期 YYYY-MM-DD，默认今天。

        Returns:
            对当前会话可见的生活状态。
        """
        try:
            return await self.service.tool(event.unified_msg_origin, date)
        except ValueError as exc:
            return f"查询失败：{exc}"
        except Exception as exc:
            logger.error(f"Life state tool failed: {exc}")
            return "生活状态查询失败，请稍后再试。"

    async def _command(self, event, action, argument):
        try:
            async for message in self.service.command(action, argument):
                yield event.plain_result(message)
        except ValueError as exc:
            yield event.plain_result(f"操作失败：{exc}")
        except Exception as exc:
            logger.error(f"Life state command {action} failed: {exc}")
            yield event.plain_result("生活状态操作失败，请查看 AstrBot 日志。")

    @filter.command_group("dls")
    def dls(self, event: AstrMessageEvent):
        """动态生活状态管理。"""

    @dls.command("show")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def dls_show(self, event: AstrMessageEvent, time_query: str = ""):
        """查看当前时段、具体时刻或自然时段。"""
        async for result in self._command(event, "show", time_query):
            yield result

    @dls.command("full")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def dls_full(self, event: AstrMessageEvent, date: str = ""):
        """查看今天或指定日期的完整生活状态。"""
        async for result in self._command(event, "full", date):
            yield result

    @dls.command("regen")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def dls_regen(self, event: AstrMessageEvent):
        """按可选的附加要求重新生成今天的生活状态。"""
        async for result in self._command(event, "regen", event.message_str):
            yield result
