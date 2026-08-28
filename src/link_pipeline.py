from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from adapters.base import RenderRequest
from adapters.comfyui import ComfyUIAdapter, ComfyUIConfig
from adapters.model_gateway import ModelGatewayAdapter, ModelGatewayConfig
from comfyui_canvas_export import build_comfyui_visual_workflow
from engine import (
    BASE_DIR,
    apply_model_profile_override,
    build_manifest,
    emit_manifest,
    emit_workflows,
    load_characters,
    load_project_config,
    load_shots,
    resolve_path,
)
from mini_yaml import dump_yaml
from runner import run_with_adapter


def batch_id() -> str:
    return datetime.now().strftime("link-%Y%m%d-%H%M%S")


def shot_prefix(shot: dict[str, Any]) -> str:
    shot_id = str(shot.get("id"))
    episode = shot.get("episode")
    return f"{episode}_{shot_id}" if episode else shot_id


def selected_shots(shots: list[dict[str, Any]], shot_id: str | None) -> list[dict[str, Any]]:
    if not shot_id:
        return shots
    selected = [shot for shot in shots if str(shot.get("id")) == shot_id]
    if not selected:
        available = ", ".join(str(shot.get("id")) for shot in shots)
        raise ValueError(f"Unknown shot {shot_id}. Available shots: {available}")
    return selected


def select_jobs(manifest: dict[str, Any], shot_id: str | None, stage: str) -> dict[str, Any]:
    jobs = []
    for job in manifest["jobs"]:
        if shot_id and str(job.get("shot_id")) != shot_id:
            continue
        if stage != "shot" and str(job.get("stage")) != stage:
            continue
        jobs.append(job)
    if not jobs:
        raise ValueError(f"No jobs matched shot={shot_id or '*'} stage={stage}")
    filtered = dict(manifest)
    filtered["jobs"] = jobs
    filtered["counts"] = dict(manifest["counts"])
    filtered["counts"]["shots"] = len({job.get("shot_id") for job in jobs})
    filtered["counts"]["jobs"] = len(jobs)
    return filtered


def gateway_adapter(project: dict[str, Any]) -> ModelGatewayAdapter:
    config = project.get("model_gateway", {})
    return ModelGatewayAdapter(
        ModelGatewayConfig(
            base_url=str(config.get("base_url", "https://llm-api.net/v1")),
            api_key_env=str(config.get("api_key_env", "N1N_API_KEY")),
            timeout_sec=int(config.get("timeout_sec", 120)),
            poll_interval_sec=int(config.get("poll_interval_sec", 3)),
            poll_attempts=int(config.get("poll_attempts", 0)),
            project_root=BASE_DIR,
        )
    )


def preview_gateway_requests(
    adapter: ModelGatewayAdapter,
    manifest: dict[str, Any],
    workflows: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    previews = {}
    for job in manifest["jobs"]:
        request_obj = RenderRequest(
            job_id=job["job_id"],
            template=job["template"],
            prompt=job["prompt"],
            negative_prompt=job["negative_prompt"],
            payload=workflows[job["job_id"]],
        )
        previews[job["job_id"]] = adapter.preview_payload(request_obj)
    return previews


def build_canvas_bundle(
    project: dict[str, Any],
    manifest: dict[str, Any],
    workflows: dict[str, dict[str, Any]],
    gateway_previews: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    nodes: list[dict[str, Any]] = [
        {
            "id": "codex_dialogue",
            "type": "CodexDialogue",
            "label": "Codex 对话入口",
            "note": "用户在 Codex 里改剧本、台词、角色和镜头。",
        }
    ]
    edges: list[dict[str, str]] = []

    for job in manifest["jobs"]:
        shot_node = f"shot:{job['shot_id']}"
        comfy_node = f"comfy:{job['job_id']}"
        gateway_node = f"gateway:{job['job_id']}"
        asset_node = f"asset:{job['job_id']}"
        if not any(node["id"] == shot_node for node in nodes):
            nodes.append(
                {
                    "id": shot_node,
                    "type": "ShotState",
                    "label": f"镜头 {job['shot_id']}",
                    "scene": job.get("scene"),
                    "action": job.get("action"),
                    "emotion": job.get("emotion"),
                    "characters": job.get("characters", []),
                }
            )
            edges.append({"from": "codex_dialogue", "to": shot_node, "label": "整理成镜头状态"})
        nodes.extend(
            [
                {
                    "id": comfy_node,
                    "type": "ComfyUICanvas",
                    "label": f"ComfyUI 画布: {job['job_id']}",
                    "stage": job.get("stage"),
                    "workflow": workflows[job["job_id"]],
                },
                {
                    "id": gateway_node,
                    "type": "GatewayModelRequest",
                    "label": f"中转站模型: {job.get('model')}",
                    "model_profile": job.get("model_profile"),
                    "model": job.get("model"),
                    "endpoint": job.get("endpoint"),
                    "preview": gateway_previews[job["job_id"]],
                },
                {
                    "id": asset_node,
                    "type": "AssetTarget",
                    "label": str(job.get("asset_target")),
                    "output_type": job.get("output_type"),
                },
            ]
        )
        edges.extend(
            [
                {"from": shot_node, "to": comfy_node, "label": "可视化流程"},
                {"from": comfy_node, "to": gateway_node, "label": "同一份提示词和参数"},
                {"from": gateway_node, "to": asset_node, "label": "生成结果保存"},
            ]
        )

    return {
        "schema_version": 1,
        "kind": "codex_comfyui_gateway_link",
        "project": {
            "name": project.get("name"),
            "aspect_ratio": project.get("aspect_ratio"),
            "style": project.get("style"),
        },
        "comfyui": project.get("comfyui", {}),
        "model_gateway": {
            "base_url": project.get("model_gateway", {}).get("base_url"),
            "api_key_env": project.get("model_gateway", {}).get("api_key_env"),
        },
        "nodes": nodes,
        "edges": edges,
    }


def write_queue_job(
    queue_dir: Path,
    job_id: str,
    render_out: str,
    shots_file: str,
    model_profile: str | None,
    only_job: str | None,
) -> Path:
    queue_dir.mkdir(parents=True, exist_ok=True)
    job = {
        "id": job_id,
        "adapter": "model_gateway",
        "model_profile": model_profile,
        "shots": shots_file,
        "out": render_out,
    }
    if only_job:
        job["only_job"] = only_job
    path = queue_dir / f"{job_id}.json"
    path.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def prepare(args: argparse.Namespace) -> dict[str, Any]:
    project_path = resolve_path(args.project, "project.yaml")
    characters_path = resolve_path(args.characters, "characters.yaml")
    shots_path = resolve_path(args.shots, "shots.yaml")
    project = load_project_config(project_path)
    characters = load_characters(characters_path)
    shots = load_shots(shots_path)
    shot_subset = selected_shots(shots, args.shot)

    manifest = build_manifest(project, characters, shot_subset)
    manifest = apply_model_profile_override(project, manifest, args.model_profile)
    manifest = select_jobs(manifest, args.shot, args.stage)

    out_dir = resolve_path(args.out or f"jobs/linked/{batch_id()}", "jobs/linked")
    out_dir.mkdir(parents=True, exist_ok=True)
    shots_file = out_dir / "shots.selected.yaml"
    shots_file.write_text(dump_yaml(shot_subset), encoding="utf-8")

    written = [str(path.relative_to(BASE_DIR)) for path in emit_manifest(manifest, out_dir)]
    workflow_paths = emit_workflows(project, manifest, out_dir)
    written.extend(str(path.relative_to(BASE_DIR)) for path in workflow_paths)
    workflows = {
        job["job_id"]: json.loads((out_dir / "workflows" / f"{job['job_id']}.json").read_text(encoding="utf-8"))
        for job in manifest["jobs"]
    }
    gateway_previews = preview_gateway_requests(gateway_adapter(project), manifest, workflows)
    gateway_preview_path = out_dir / "gateway_preview.json"
    gateway_preview_path.write_text(json.dumps(gateway_previews, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    canvas_bundle = build_canvas_bundle(project, manifest, workflows, gateway_previews)
    canvas_path = out_dir / "comfyui_canvas_bundle.json"
    canvas_path.write_text(json.dumps(canvas_bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    visual_workflow_path = out_dir / "comfyui_visual_workflow.json"
    visual_workflow_path.write_text(
        json.dumps(build_comfyui_visual_workflow(canvas_bundle), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    written.extend(
        [
            str(gateway_preview_path.relative_to(BASE_DIR)),
            str(canvas_path.relative_to(BASE_DIR)),
            str(visual_workflow_path.relative_to(BASE_DIR)),
            str(shots_file.relative_to(BASE_DIR)),
        ]
    )

    queued = []
    if args.queue:
        queue_id = out_dir.name.replace("_", "-")
        only_job = None if args.stage == "shot" else str(manifest["jobs"][0]["job_id"])
        if args.stage != "shot" and len(manifest["jobs"]) != 1:
            raise ValueError("Queueing a partial stage requires exactly one matched job")
        queue_path = write_queue_job(
            queue_dir=BASE_DIR / "jobs" / "queue",
            job_id=queue_id,
            render_out=f"{out_dir.relative_to(BASE_DIR).as_posix()}/render",
            shots_file=shots_file.relative_to(BASE_DIR).as_posix(),
            model_profile=args.model_profile or str(project.get("model_profile") or "default"),
            only_job=only_job,
        )
        queued.append(str(queue_path.relative_to(BASE_DIR)))

    comfyui_submit = None
    if args.send_comfyui:
        comfy_config = project.get("comfyui", {})
        comfyui_submit = run_with_adapter(
            manifest,
            workflows,
            ComfyUIAdapter(
                ComfyUIConfig(
                    base_url=str(comfy_config.get("base_url", "http://127.0.0.1:8188")),
                    client_id=str(comfy_config.get("client_id", "demo_short_drama_engine")),
                    submit_path=str(comfy_config.get("submit_path", "/prompt")),
                )
            ),
        )
        comfyui_state_path = out_dir / "comfyui_submit_state.json"
        comfyui_state_path.write_text(json.dumps(comfyui_submit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(str(comfyui_state_path.relative_to(BASE_DIR)))

    return {
        "status": "linked",
        "out": str(out_dir.relative_to(BASE_DIR)),
        "jobs": [job["job_id"] for job in manifest["jobs"]],
        "written": written,
        "queued": queued,
        "comfyui_submit": comfyui_submit,
        "note": "This prepares ComfyUI canvas data and gateway queue jobs. It does not start paid generation.",
    }


def status(args: argparse.Namespace) -> dict[str, Any]:
    project = load_project_config(resolve_path(args.project, "project.yaml"))
    shots = load_shots(resolve_path(args.shots, "shots.yaml"))
    queue_dir = BASE_DIR / "jobs" / "queue"
    queued = sorted(path.name for path in queue_dir.glob("*.json")) if queue_dir.exists() else []
    return {
        "status": "ok",
        "codex_state": "project.yaml + characters.yaml + shots.yaml",
        "shots": [shot.get("id") for shot in shots],
        "comfyui": project.get("comfyui", {}),
        "model_gateway": {
            "base_url": project.get("model_gateway", {}).get("base_url"),
            "api_key_env": project.get("model_gateway", {}).get("api_key_env"),
            "model_profile": project.get("model_profile"),
        },
        "queue": queued,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Link Codex dialogue, ComfyUI canvas, and gateway generation.")
    sub = parser.add_subparsers(dest="command", required=True)

    status_parser = sub.add_parser("status")
    status_parser.add_argument("--project", default="project.yaml")
    status_parser.add_argument("--shots", default="shots.yaml")

    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("--project", default="project.yaml")
    prepare_parser.add_argument("--characters", default="characters.yaml")
    prepare_parser.add_argument("--shots", default="shots.yaml")
    prepare_parser.add_argument("--shot")
    prepare_parser.add_argument("--stage", choices=["shot", "image", "keyframe", "video"], default="shot")
    prepare_parser.add_argument("--model-profile")
    prepare_parser.add_argument("--out")
    prepare_parser.add_argument("--queue", action="store_true")
    prepare_parser.add_argument("--send-comfyui", action="store_true")
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    result = status(args) if args.command == "status" else prepare(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
