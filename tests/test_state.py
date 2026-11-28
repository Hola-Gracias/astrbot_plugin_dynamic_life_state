import pytest
from astrbot_plugin_dynamic_life_state.core.models import LifeState, TimelineEntry


def test_flat_versioned_round_trip(day_payload):
    raw = {
        **day_payload,
        "schema_version": 1,
        "holiday": "节日",
        "active_plans": [
            dict(
                id="p",
                title="项目",
                detail="准备",
                start_date=day_payload["date"],
                end_date="",
            )
        ],
    }
    state = LifeState.from_dict(raw)
    assert LifeState.from_dict(state.to_dict()) == state
    assert state.active_plans[0].title == "项目" and "status" not in state.to_dict()
    assert "extra_fields" not in state.to_dict()["timeline"][0]


@pytest.mark.parametrize(
    "key,value",
    [
        ("schedule", ""),
        ("schedule", 100),
        ("outfit", None),
        ("start", "08:61"),
        ("end", "24:01"),
    ],
)
def test_required_fields(key, value, day_payload):
    with pytest.raises(ValueError):
        TimelineEntry.from_dict({**day_payload["timeline"][0], key: value})


@pytest.mark.parametrize(
    "change",
    [
        {"date": "20261127"},
        {"date": "2026-02-30"},
        {"schema_version": 0},
        {"timeline": []},
        {"timeline": [None]},
    ],
)
def test_invalid_persisted_state(day_payload, change):
    with pytest.raises(ValueError):
        LifeState.from_dict({**day_payload, "schema_version": 1, **change})
