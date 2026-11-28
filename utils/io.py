import json
from pathlib import Path


def read_json_object(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} 的顶层必须是 JSON 对象。")
    return data


def atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    try:
        temp.write_text(content, encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def atomic_write_json(path: Path, data: dict) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def commit_json_files(changes: dict[Path, dict | None]) -> None:
    """Apply a service-locked batch and undo completed writes if a later write fails.

    Args:
        changes: New documents in commit order. None removes a document.

    Raises:
        OSError: A file could not be committed or restored.
    """
    originals = {}
    try:
        for path, value in changes.items():
            old = path.read_text(encoding="utf-8") if path.exists() else None
            if value is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write_json(path, value)
            originals[path] = old
    except Exception:
        for path, old in reversed(originals.items()):
            if old is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write_text(path, old)
        raise
