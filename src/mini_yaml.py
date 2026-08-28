from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def load_yaml(path: str | Path) -> Any:
    return parse_yaml(Path(path).read_text(encoding="utf-8"))


def dump_yaml(value: Any, indent: int = 0) -> str:
    """Write the small YAML subset understood by this module."""
    if isinstance(value, dict):
        lines: list[str] = []
        for key, item in value.items():
            prefix = " " * indent + f"{key}:"
            if isinstance(item, (dict, list)):
                if not item:
                    lines.append(prefix + (" {}" if isinstance(item, dict) else " []"))
                else:
                    lines.append(prefix)
                    lines.append(dump_yaml(item, indent + 2).rstrip("\n"))
            else:
                lines.append(prefix + " " + _dump_scalar(item))
        return "\n".join(lines) + "\n"
    if isinstance(value, list):
        lines = []
        for item in value:
            prefix = " " * indent + "-"
            if isinstance(item, dict):
                items = list(item.items())
                if not items:
                    lines.append(prefix + " {}")
                    continue
                first_key, first_value = items[0]
                first_is_container = isinstance(first_value, (dict, list)) and bool(first_value)
                if isinstance(first_value, (dict, list)) and not first_value:
                    first_inline = " {}" if isinstance(first_value, dict) else " []"
                else:
                    first_inline = "" if first_is_container else " " + _dump_scalar(first_value)
                lines.append(prefix + f" {first_key}:" + first_inline)
                if first_is_container:
                    lines.append(dump_yaml(first_value, indent + 4).rstrip("\n"))
                for key, child in items[1:]:
                    child_prefix = " " * (indent + 2) + f"{key}:"
                    if isinstance(child, (dict, list)):
                        if not child:
                            lines.append(child_prefix + (" {}" if isinstance(child, dict) else " []"))
                        else:
                            lines.append(child_prefix)
                            lines.append(dump_yaml(child, indent + 4).rstrip("\n"))
                    else:
                        lines.append(child_prefix + " " + _dump_scalar(child))
            elif isinstance(item, list):
                lines.append(prefix)
                lines.append(dump_yaml(item, indent + 2).rstrip("\n"))
            else:
                lines.append(prefix + " " + _dump_scalar(item))
        return "\n".join(lines) + "\n"
    return " " * indent + _dump_scalar(value) + "\n"


def parse_yaml(text: str) -> Any:
    lines = _preprocess(text)
    if not lines:
        return None
    value, index = _parse_block(lines, 0, 0)
    if index != len(lines):
        raise ValueError(f"Unexpected trailing content at line {index + 1}")
    return value


@dataclass
class Line:
    indent: int
    text: str


def _preprocess(text: str) -> list[Line]:
    out: list[Line] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        stripped = line.lstrip(" ")
        if stripped.startswith("#"):
            continue
        out.append(Line(indent=len(line) - len(stripped), text=stripped))
    return out


def _parse_block(lines: list[Line], index: int, indent: int) -> tuple[Any, int]:
    if index >= len(lines):
        return {}, index
    if lines[index].indent < indent:
        return {}, index
    if lines[index].text.startswith("- "):
        return _parse_list(lines, index, indent)
    return _parse_map(lines, index, indent)


def _parse_list(lines: list[Line], index: int, indent: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    while index < len(lines):
        line = lines[index]
        if line.indent < indent or not line.text.startswith("- "):
            break
        if line.indent != indent:
            raise ValueError(f"Invalid list indentation at line {index + 1}")
        item_text = line.text[2:].strip()
        index += 1
        item: Any
        if not item_text:
            item = None
        elif _looks_like_mapping(item_text):
            item = _parse_inline_mapping(item_text)
        else:
            item = _parse_scalar(item_text)
        if index < len(lines) and lines[index].indent > indent:
            nested, index = _parse_block(lines, index, lines[index].indent)
            item = _merge_value(item, nested)
        items.append(item)
    return items, index


def _parse_map(lines: list[Line], index: int, indent: int) -> tuple[dict[str, Any], int]:
    out: dict[str, Any] = {}
    while index < len(lines):
        line = lines[index]
        if line.indent < indent:
            break
        if line.indent != indent:
            raise ValueError(f"Invalid map indentation at line {index + 1}")
        if line.text.startswith("- "):
            break
        if ":" not in line.text:
            raise ValueError(f"Expected key/value pair at line {index + 1}")
        key, rest = line.text.split(":", 1)
        key = key.strip()
        rest = rest.strip()
        index += 1
        if rest:
            value: Any = _parse_scalar(rest)
            if index < len(lines) and lines[index].indent > indent:
                nested, index = _parse_block(lines, index, lines[index].indent)
                value = _merge_value(value, nested)
        else:
            if index < len(lines) and lines[index].indent > indent:
                value, index = _parse_block(lines, index, lines[index].indent)
            else:
                value = None
        out[key] = value
    return out, index


def _looks_like_mapping(text: str) -> bool:
    return ":" in text


def _parse_inline_mapping(text: str) -> dict[str, Any]:
    key, rest = text.split(":", 1)
    return {key.strip(): _parse_scalar(rest.strip())}


def _merge_value(base: Any, nested: Any) -> Any:
    if base is None:
        return nested
    if isinstance(base, dict) and isinstance(nested, dict):
        merged = dict(base)
        merged.update(nested)
        return merged
    if isinstance(base, list) and isinstance(nested, list):
        return base + nested
    if isinstance(base, dict) and isinstance(nested, list):
        merged = dict(base)
        merged["_items"] = nested
        return merged
    return nested


def _parse_scalar(text: str) -> Any:
    if not text:
        return None
    if text == "{}":
        return {}
    if text.startswith("[") and text.endswith("]"):
        inner = text[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part.strip()) for part in inner.split(",")]
    if (text.startswith('"') and text.endswith('"')) or (text.startswith("'") and text.endswith("'")):
        return text[1:-1]
    lowered = text.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in {"null", "none", "~"}:
        return None
    if _NUMBER_RE.match(text):
        if "." in text:
            return float(text)
        return int(text)
    return text


def _dump_scalar(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        if value and not value.startswith(("[", "{", "- ")) and "\n" not in value:
            return value
        return '"' + value.replace('"', "'").replace("\n", " ") + '"'
    raise ValueError(f"Unsupported YAML value: {type(value).__name__}")
