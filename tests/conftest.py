import json
import logging
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot_plugin_dynamic_life_state.core.service import LifeStateService
from astrbot_plugin_dynamic_life_state.utils.time_slot import CHINA_TIMEZONE


@pytest.fixture
def day_payload():
    return {
        "date": "2026-11-27",
        "schedule_summary": "实验摘要",
        "style_summary": "风格摘要",
        "timeline": [
            {
                "start": s,
                "end": e,
                "schedule": job,
                "outfit": "针织衫",
                "mood": "专注",
                "location": "实验室",
                "note": "备忘",
            }
            for s, e, job in (
                ("06:00", "08:00", "早餐"),
                ("09:00", "11:00", "实验"),
                ("14:00", "17:00", "记录"),
            )
        ],
    }


@pytest.fixture
def service(tmp_path, day_payload):
    ports = SimpleNamespace(
        complete=AsyncMock(return_value=json.dumps(day_payload)),
        persona=AsyncMock(return_value="角色设定"),
    )
    clock = Mock()
    clock.now.return_value = datetime(2026, 11, 27, 9, 20, tzinfo=CHINA_TIMEZONE)
    service = LifeStateService(
        tmp_path,
        {"session_list_mode": "none"},
        ports,
        clock,
        logging.getLogger("dls-test"),
    )
    service.initialize()
    return service
