import pytest
from astrbot_plugin_dynamic_life_state.core.models import PluginConfig, parse_timeline
from astrbot_plugin_dynamic_life_state.utils.time_slot import (
    TimeInterval,
    natural_slot_for_interval,
    natural_slot_for_minute,
)


@pytest.mark.parametrize(
    "start,end",
    [
        ("24:00", "24:00"),
        ("23:00", "01:00"),
        ("00:00", "00:00"),
        ("23:59", "24:01"),
        ("01:60", "02:00"),
        ("上午", "12:00"),
    ],
)
def test_invalid(start, end):
    with pytest.raises(ValueError):
        TimeInterval.parse(start, end)


def test_mapping_and_ties():
    assert natural_slot_for_interval(TimeInterval.parse("08:45", "09:15")) == "早上"
    assert natural_slot_for_minute(910) == "下午"
    assert natural_slot_for_minute(1439) == "深夜"
    assert TimeInterval.parse("23:59", "24:00").end == 1440


def test_sorted_flat_entries():
    item = dict(
        start="09:01",
        end="10:11",
        schedule="a",
        outfit="b",
        mood=" 好 ",
        location=1,
        note=" ",
        other="drop",
    )
    earlier = dict(item, start="08:00", end="09:01")
    entries = parse_timeline([item, earlier])
    assert entries[0].end == entries[1].start
    assert entries[1].to_dict() == dict(
        start="09:01", end="10:11", schedule="a", outfit="b", mood="好"
    )
    with pytest.raises(ValueError, match="重叠"):
        parse_timeline([item, item])


@pytest.mark.parametrize("raw", [["outfit"], {"outfit": True, "weather": False}])
def test_config_content_scope(raw):
    assert PluginConfig.from_mapping(
        {"injection_content_fields": raw}
    ).injection_content_fields == {"outfit"}


@pytest.mark.parametrize(
    "value,expected", [("", 3), (None, 3), ("invalid", 3), ("5", 5), (-1, 0), (99, 7)]
)
def test_history_days_fallback_and_limits(value, expected):
    assert (
        PluginConfig.from_mapping(
            {"history_reference_days": value}
        ).history_reference_days
        == expected
    )


@pytest.mark.parametrize(
    "sessions,expected",
    [
        ("umo", ()),
        ({"umo": True}, ()),
        (False, ()),
        (["umo"], ("umo",)),
        (("umo",), ("umo",)),
    ],
)
def test_session_list_accepts_only_lists_or_tuples(sessions, expected):
    config = PluginConfig.from_mapping({"session_list": sessions})
    assert config.session_list == expected
    assert config.session_enabled("umo") == bool(expected)
