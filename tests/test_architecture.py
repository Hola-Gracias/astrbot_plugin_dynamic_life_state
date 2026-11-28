import ast
import importlib.util
import json
from pathlib import Path

import pytest
from astrbot_plugin_dynamic_life_state.core.models import CONTENT_FIELDS, TIME_SCOPES

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT.name


@pytest.mark.parametrize(
    "path",
    sorted([ROOT / "main.py", *ROOT.glob("core/*.py"), *ROOT.glob("utils/*.py")]),
    ids=lambda p: str(p.relative_to(ROOT)),
)
def test_import_direction(path):
    layer = path.parent.name
    module = path.stem
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            package = PACKAGE if path.parent == ROOT else f"{PACKAGE}.{layer}"
            base = importlib.util.resolve_name(
                "." * node.level + (node.module or ""), package
            )
            names = [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        for name in names:
            parts = name.split(".")
            if parts[0] == "astrbot":
                assert path.parent == ROOT or (layer == "core" and module == "webui"), (
                    path,
                    name,
                )
            local = parts[parts.index(PACKAGE) + 1 :] if PACKAGE in parts else parts
            if layer == "utils":
                assert local[0] not in {"core", "main"}, (path, name)
            if layer == "core":
                assert local[0] != "main", (path, name)
            if local[0] == "core":
                allowed = {
                    "main": {"service", "webui"},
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
                    "models": set(),
                }.get(module, {"models"})
                assert len(local) > 1 and local[1] in allowed, (path, name)


def test_handler_signatures_and_permissions():
    tree = ast.parse((ROOT / "main.py").read_text())
    cls = next(
        n
        for n in tree.body
        if isinstance(n, ast.ClassDef) and n.name == "DynamicLifeStatePlugin"
    )
    handlers = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        decorators = [ast.unparse(d) for d in node.decorator_list]
        if any(d.startswith(("filter.", "dls.command(")) for d in decorators):
            assert node in cls.body
            assert [a.arg for a in node.args.args[:2]] == ["self", "event"]
            handlers.add(node.name)
        if any(d.startswith("dls.command(") for d in decorators):
            assert "filter.permission_type(filter.PermissionType.ADMIN)" in decorators
    assert handlers == {
        "dls",
        "dls_show",
        "dls_full",
        "dls_regen",
        "on_llm_request",
        "get_full_dynamic_life_state",
    }


def test_config_and_retired_modules():
    schema = json.loads((ROOT / "_conf_schema.json").read_text())
    assert set(schema["injection_content_fields"]["options"]) == set(CONTENT_FIELDS)
    assert set(schema["injection_content_fields"]["default"]) == set(CONTENT_FIELDS)
    assert schema["injection_time_scope"]["options"] == list(TIME_SCOPES)
    assert "prompt_template" not in schema
    assert not any(
        (ROOT / "core" / name).exists() for name in ("state.py", "weather.py")
    )
