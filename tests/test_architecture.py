import ast
import importlib.util
import json
from pathlib import Path

import yaml
from astrbot_plugin_dynamic_life_state.core.models import CONTENT_FIELDS, TIME_SCOPES
from astrbot_plugin_dynamic_life_state.utils.time_slot import (
    DEFAULT_TIMEZONE,
    SUPPORTED_TIMEZONES,
)

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_CORE = {
    "main": {"models", "service", "webui"},
    "webui": {"service"},
    "service": {
        "generator",
        "compat",
        "injector",
        "formatter",
        "models",
        "prompt",
        "storage",
    },
    "compat": {"storage", "models"},
    "models": set(),
}


def imports(path):
    package = ".".join((ROOT.name, *path.parent.relative_to(ROOT).parts))
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = importlib.util.resolve_name(
                "." * node.level + (node.module or ""), package
            )
            yield from (f"{base}.{alias.name}" for alias in node.names)


def test_host_and_layer_boundaries():
    for path in [
        ROOT / "main.py",
        *ROOT.glob("core/**/*.py"),
        *ROOT.glob("utils/**/*.py"),
    ]:
        layer = path.relative_to(ROOT).parts[0]
        for name in imports(path):
            top, _, sub = name.removeprefix(ROOT.name + ".").partition(".")
            if top == "astrbot":
                assert path in (ROOT / "main.py", ROOT / "core/webui.py"), (path, name)
            if layer in ("core", "utils"):
                assert top != "main", (path, name)
            if top == "core":
                assert layer != "utils" and sub.split(".")[0] in ALLOWED_CORE.get(
                    path.stem, {"models"}
                ), (path, name)


async def test_host_metadata_and_projection_choices(service):
    metadata = yaml.safe_load((ROOT / "metadata.yaml").read_text(encoding="utf-8"))
    assert metadata["astrbot_version"] == ">=4.30"
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert list(schema)[:2] == ["timezone", "session_list_mode"]
    assert schema["timezone"]["default"] == DEFAULT_TIMEZONE
    assert schema["timezone"]["options"] == list(SUPPORTED_TIMEZONES)
    assert schema["timezone"]["labels"] == list(SUPPORTED_TIMEZONES.values())
    assert {key for key, spec in schema.items() if spec.get("invisible")} == {
        "injection_content_fields",
        "injection_time_scope",
    }
    assert set(schema) == {
        "timezone",
        "session_list_mode",
        "session_list",
        "history_reference_days",
        "history_retention_days",
        "llm_provider_id",
        "persona_id",
        "injection_mode",
        "injection_time_scope",
        "injection_content_fields",
        "debug_mode",
    }
    meta = await service.meta({})
    choices = meta["config_options"]
    for field, name in (
        ("injection_content_fields", "injection_content_fields"),
        ("injection_time_scope", "injection_time_scopes"),
        ("injection_mode", "injection_modes"),
        ("session_list_mode", "session_list_modes"),
    ):
        assert [item["value"] for item in choices[name]] == schema[field]["options"]
        if "labels" in schema[field]:
            assert [item["label"] for item in choices[name]] == schema[field]["labels"]
    assert schema["injection_content_fields"]["options"] == list(CONTENT_FIELDS)
    assert schema["injection_time_scope"]["options"] == list(TIME_SCOPES)
    assert [item["value"] for item in choices["weather_modes"]] == [
        "simulated",
        "forecast",
        "disabled",
    ]
    assert [item["value"] for item in choices["weather_fallback_policies"]] == [
        "none",
        "simulated",
    ]
    assert (
        meta["limits"]["history_reference_days"]
        == schema["history_reference_days"]["slider"]["max"]
    )
    assert meta["limits"]["weather_place"] == 80
    assert meta["forecast_slots"] == [
        dict(name=f"{h:02}:00", start=f"{h:02}:00", end=f"{h + 3:02}:00")
        for h in range(0, 24, 3)
    ]


def test_registered_handlers_keep_event_signature_and_admin_only_commands():
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    plugin = next(
        n
        for n in tree.body
        if isinstance(n, ast.ClassDef) and n.name == "DynamicLifeStatePlugin"
    )
    registrations = set()
    for method in ast.walk(tree):
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        decorators = {ast.unparse(d) for d in method.decorator_list}
        if not any(d.startswith(("filter.", "dls.command(")) for d in decorators):
            continue
        assert method in plugin.body
        assert [a.arg for a in method.args.args[:2]] == ["self", "event"]
        if any(d.startswith("dls.command(") for d in decorators):
            assert "filter.permission_type(filter.PermissionType.ADMIN)" in decorators
        registrations.update(decorators)
    assert {
        "filter.command_group('dls')",
        "dls.command('show')",
        "dls.command('full')",
        "dls.command('regen')",
        "filter.on_llm_request()",
        "filter.llm_tool(name='get_full_dynamic_life_state')",
    } <= registrations
