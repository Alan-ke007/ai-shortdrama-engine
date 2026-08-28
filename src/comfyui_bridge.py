from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any
from urllib import error, request

from engine import BASE_DIR


DEFAULT_COMFY_ROOT = Path("/Users/a./ComfyUI-Installs/ComfyUI/ComfyUI")
DEFAULT_SHARED_ROOT = Path("/Users/a./ComfyUI-Shared")
DEFAULT_BASE_URL = "http://127.0.0.1:8188"


def ping(base_url: str) -> dict[str, Any]:
    url = base_url.rstrip("/") + "/system_stats"
    try:
        with request.urlopen(url, timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return {"online": True, "url": url, "status_code": resp.status, "system_stats": data}
    except (OSError, ValueError, error.URLError) as exc:
        return {"online": False, "url": url, "error": str(exc)}


def install_visual_workflow(
    source: Path,
    name: str,
    comfy_root: Path,
    shared_root: Path,
) -> dict[str, Any]:
    if not source.is_file():
        raise ValueError(f"Missing visual workflow: {source}")
    workflow_dir = comfy_root / "user" / "default" / "workflows"
    input_dir = shared_root / "input" / "codex-shortdrama"
    workflow_dir.mkdir(parents=True, exist_ok=True)
    input_dir.mkdir(parents=True, exist_ok=True)

    workflow_target = workflow_dir / f"{name}.json"
    input_target = input_dir / f"{name}.json"
    shutil.copy2(source, workflow_target)
    shutil.copy2(source, input_target)
    return {
        "source": str(source),
        "workflow_target": str(workflow_target),
        "input_target": str(input_target),
    }


def latest_visual_workflow() -> Path:
    candidates = sorted((BASE_DIR / "jobs" / "linked").glob("*/comfyui_visual_workflow.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not candidates:
        raise ValueError("No comfyui_visual_workflow.json found. Run link_pipeline.py prepare first.")
    return candidates[0]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local bridge for ComfyUI Desktop file/API integration.")
    sub = parser.add_subparsers(dest="command", required=True)

    status_parser = sub.add_parser("status")
    status_parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    status_parser.add_argument("--comfy-root", default=str(DEFAULT_COMFY_ROOT))
    status_parser.add_argument("--shared-root", default=str(DEFAULT_SHARED_ROOT))

    install_parser = sub.add_parser("install-workflow")
    install_parser.add_argument("--source")
    install_parser.add_argument("--name", default="codex-shortdrama-project")
    install_parser.add_argument("--comfy-root", default=str(DEFAULT_COMFY_ROOT))
    install_parser.add_argument("--shared-root", default=str(DEFAULT_SHARED_ROOT))
    install_parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "status":
        comfy_root = Path(args.comfy_root)
        shared_root = Path(args.shared_root)
        result = {
            "api": ping(args.base_url),
            "comfy_root": str(comfy_root),
            "shared_root": str(shared_root),
            "workflow_dir": str(comfy_root / "user" / "default" / "workflows"),
            "input_dir": str(shared_root / "input"),
            "workflow_dir_exists": (comfy_root / "user" / "default" / "workflows").is_dir(),
            "input_dir_exists": (shared_root / "input").is_dir(),
        }
    else:
        source = Path(args.source).resolve() if args.source else latest_visual_workflow()
        result = {
            "api": ping(args.base_url),
            "installed": install_visual_workflow(
                source=source,
                name=args.name,
                comfy_root=Path(args.comfy_root),
                shared_root=Path(args.shared_root),
            ),
        }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
