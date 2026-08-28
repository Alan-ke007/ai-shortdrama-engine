from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


_PLACEHOLDER_RE = re.compile(r"\$\{([a-zA-Z0-9_.-]+)\}")


def load_template(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def render_template(value: Any, context: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {key: render_template(inner, context) for key, inner in value.items()}
    if isinstance(value, list):
        return [render_template(item, context) for item in value]
    if isinstance(value, str):
        return _render_string(value, context)
    return value


def _render_string(value: str, context: dict[str, Any]) -> Any:
    match = _PLACEHOLDER_RE.fullmatch(value)
    if match:
        return _lookup(context, match.group(1))

    def repl(match_obj: re.Match[str]) -> str:
        found = _lookup(context, match_obj.group(1))
        return "" if found is None else str(found)

    return _PLACEHOLDER_RE.sub(repl, value)


def _lookup(context: dict[str, Any], path: str) -> Any:
    current: Any = context
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return None
            current = current[index]
        else:
            return None
    return current


def build_context(project: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    return {
        "project": project,
        "job": job,
        "shot": job,
        "template_name": job.get("template"),
        "prompt": job.get("prompt"),
        "negative_prompt": job.get("negative_prompt"),
        "duration_sec": job.get("duration_sec"),
        "output_type": job.get("output_type"),
        "job_id": job.get("job_id"),
        "episode": job.get("episode"),
        "shot_id": job.get("shot_id"),
    }


def build_rendered_workflow(template_path: Path, project: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    template = load_template(template_path)
    context = build_context(project, job)
    rendered = render_template(template, context)
    if isinstance(rendered, dict):
        rendered.setdefault("meta", {})
        rendered["meta"].update(
            {
                "job_id": job.get("job_id"),
                "template": job.get("template"),
                "provider": job.get("provider"),
                "model_profile": job.get("model_profile"),
                "model": job.get("model"),
                "request_style": job.get("request_style"),
                "endpoint": job.get("endpoint"),
                "result_endpoint": job.get("result_endpoint"),
                "generation_options": job.get("generation_options", {}),
            }
        )
    return rendered
