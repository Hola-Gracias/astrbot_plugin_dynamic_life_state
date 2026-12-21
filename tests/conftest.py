import json
import logging
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot_plugin_dynamic_life_state.core.service import LifeStateService
from astrbot_plugin_dynamic_life_state.utils.time_slot import CHINA_TIMEZONE


@pytest.fixture
def day():
    return {
        "date": "2026-11-27",
        "schedule_summary": "复习日",
        "style_summary": "休闲风",
        "timeline": [
            dict(start="00:00", end="08:00", schedule="睡觉", outfit="睡衣"),
            dict(
                start="09:00",
                end="12:00",
                schedule="复习",
                outfit="毛衣",
                location="书房",
                mood="专注",
                note="错题集",
            ),
            dict(start="12:00", end="24:00", schedule="休息", outfit="家居服"),
        ],
    }


@pytest.fixture
async def service(tmp_path, day):
    now = datetime(2026, 11, 27, 9, 0, tzinfo=CHINA_TIMEZONE)
    clock = SimpleNamespace(value=now, now=lambda: clock.value)
    ports = SimpleNamespace(
        save_config=Mock(),
        complete=AsyncMock(return_value=json.dumps(day)),
        persona=AsyncMock(return_value="人设正文"),
    )
    app = LifeStateService(
        tmp_path, {"session_list_mode": "none"}, ports, clock, logging.getLogger("dls")
    )
    app.initialize()
    try:
        yield app
    finally:
        await app.close()
