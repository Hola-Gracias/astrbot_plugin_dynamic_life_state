import json
import re


def extract_first_json_object(text: str) -> dict:
    start = text.find("{")
    if start >= 0:
        try:
            data, _ = json.JSONDecoder().raw_decode(text[start:])
            return data
        except ValueError:
            pass
    raise ValueError("未能从模型输出中解析出 JSON 对象。")


def clean_singleline(value: object, limit: int) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def clean_multiline(value: object, limit: int) -> str:
    return (
        value.replace("\r\n", "\n").replace("\r", "\n").strip()[:limit]
        if isinstance(value, str)
        else ""
    )


def extract_command_args(message: str, command: str) -> str:
    match = re.search(
        r"(?:^|[\s/])" + re.escape(command) + r"(?:\s+(.*))?$",
        " ".join(message.split()),
    )
    return (match.group(1) or "") if match else ""
