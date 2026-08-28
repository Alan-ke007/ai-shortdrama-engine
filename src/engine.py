from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

from adapters.base import RenderRequest
from adapters.comfyui import ComfyUIAdapter, ComfyUIConfig
from adapters.model_gateway import ModelGatewayAdapter, ModelGatewayConfig
from adapters.placeholder import PlaceholderAdapter
from env import load_dotenv
from mini_yaml import load_yaml
from runner import dry_run, poll_submit_state, run_with_adapter
from workflow import build_rendered_workflow


BASE_DIR = Path(__file__).resolve().parents[1]


@dataclass
class ShotJob:
    job_id: str
    shot_id: str
    episode: str | None
    stage: str
    template: str
    provider: str | None
    model_profile: str | None
    model: str | None
    request_style: str | None
    endpoint: str | None
    prompt: str
    negative_prompt: str
    output_type: str
    duration_sec: int | float | None
    characters: list[str]
    scene: str | None
    action: str | None
    emotion: str | None
    reference_assets: list[str]
    asset_target: str | None
    depends_on: list[str]
    status: str = "queued"


def load_project_config(path: Path) -> dict[str, Any]:
    data = load_yaml(path)
    if not isinstance(data, dict):
        raise ValueError("project config must be a mapping")
    return data


def load_characters(path: Path) -> dict[str, dict[str, Any]]:
    data = load_yaml(path)
    if not isinstance(data, list):
        raise ValueError("characters config must be a list")
    result: dict[str, dict[str, Any]] = {}
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("character items must be mappings")
        char_id = item.get("id")
        if not char_id:
            raise ValueError("character is missing id")
        result[str(char_id)] = item
    return result


def load_shots(path: Path) -> list[dict[str, Any]]:
    data = load_yaml(path)
    if not isinstance(data, list):
        raise ValueError("shots config must be a list")
    shots: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("shot items must be mappings")
        shots.append(item)
    return shots


def build_prompt(project: dict[str, Any], characters: dict[str, dict[str, Any]], shot: dict[str, Any]) -> str:
    character_names = [
        str(characters[cid].get("name", cid))
        for cid in shot.get("characters", [])
        if cid in characters
    ]
    parts = [
        str(project.get("style", "realistic")),
        str(shot.get("scene", "")),
        ", ".join(character_names) if character_names else "",
        str(shot.get("action", "")),
        str(shot.get("emotion", "")),
        str(shot.get("dialogue", "")),
    ]
    return ", ".join(part for part in parts if part)


def build_jobs_for_shot(project: dict[str, Any], characters: dict[str, dict[str, Any]], shot: dict[str, Any]) -> list[ShotJob]:
    output_type = str(shot.get("output_type", "image"))
    episode = shot.get("episode")
    shot_id = str(shot.get("id"))
    base_job_id = f"{episode}_{shot_id}" if episode else shot_id
    prompt = build_prompt(project, characters, shot)
    if output_type == "video":
        keyframe_job_id = f"{base_job_id}_keyframe"
        video_job_id = f"{base_job_id}_video"
        keyframe_target = f"assets/keyframes/{keyframe_job_id}.png"
        selected_references = [str(x) for x in shot.get("reference_assets", [])]
        video_references = selected_references or [keyframe_target]
        return [
            build_job(
                project=project,
                shot=shot,
                job_id=keyframe_job_id,
                shot_id=shot_id,
                episode=episode,
                stage="keyframe",
                template="text_to_image",
                provider=project.get("generation", {}).get("image_provider"),
                prompt=prompt,
                output_type="image",
                reference_assets=[str(x) for x in shot.get("reference_assets", [])],
                asset_target=keyframe_target,
                depends_on=[],
            ),
            build_job(
                project=project,
                shot=shot,
                job_id=video_job_id,
                shot_id=shot_id,
                episode=episode,
                stage="video",
                template="image_to_video",
                provider=project.get("generation", {}).get("video_provider"),
                prompt=prompt,
                output_type="video",
                reference_assets=video_references,
                asset_target=f"assets/videos/{video_job_id}.mp4",
                depends_on=[] if selected_references else [keyframe_job_id],
            ),
        ]
    return [
        build_job(
            project=project,
            shot=shot,
            job_id=base_job_id,
            shot_id=shot_id,
            episode=episode,
            stage="image",
            template="text_to_image",
            provider=project.get("generation", {}).get("image_provider"),
            prompt=prompt,
            output_type="image",
            reference_assets=[str(x) for x in shot.get("reference_assets", [])],
            asset_target=f"assets/images/{base_job_id}.png",
            depends_on=[],
        )
    ]


def build_job(
    project: dict[str, Any],
    shot: dict[str, Any],
    job_id: str,
    shot_id: str,
    episode: Any,
    stage: str,
    template: str,
    provider: Any,
    prompt: str,
    output_type: str,
    reference_assets: list[str],
    asset_target: str | None,
    depends_on: list[str],
) -> ShotJob:
    return ShotJob(
        job_id=job_id,
        shot_id=shot_id,
        episode=str(episode) if episode is not None else None,
        stage=stage,
        template=template,
        provider=str(provider) if provider is not None else None,
        model_profile=str(shot.get("model_profile") or project.get("model_profile") or "default"),
        model=None,
        request_style=None,
        endpoint=None,
        prompt=prompt,
        negative_prompt="low quality, blurry, deformed, extra limbs, bad anatomy",
        output_type=output_type,
        duration_sec=shot.get("duration_sec"),
        characters=[str(c) for c in shot.get("characters", [])],
        scene=str(shot.get("scene")) if shot.get("scene") is not None else None,
        action=str(shot.get("action")) if shot.get("action") is not None else None,
        emotion=str(shot.get("emotion")) if shot.get("emotion") is not None else None,
        reference_assets=reference_assets,
        asset_target=asset_target,
        depends_on=depends_on,
    )


def build_manifest(project: dict[str, Any], characters: dict[str, dict[str, Any]], shots: list[dict[str, Any]]) -> dict[str, Any]:
    job_objects: list[ShotJob] = []
    for shot in shots:
        job_objects.extend(build_jobs_for_shot(project, characters, shot))
    jobs = [attach_model_choice(project, asdict(job)) for job in job_objects]
    manifest = {
        "project": {
            "name": project.get("name"),
            "language": project.get("language"),
            "aspect_ratio": project.get("aspect_ratio"),
            "style": project.get("style"),
        },
        "jobs": jobs,
        "counts": {
            "characters": len(characters),
            "shots": len(shots),
            "jobs": len(jobs),
        },
    }
    align_image_asset_targets(manifest)
    return manifest


def filter_manifest(manifest: dict[str, Any], only_job: str | None) -> dict[str, Any]:
    if not only_job:
        return manifest
    jobs = [job for job in manifest["jobs"] if job["job_id"] == only_job]
    if not jobs:
        available = ", ".join(job["job_id"] for job in manifest["jobs"])
        raise ValueError(f"Unknown job {only_job}. Available jobs: {available}")
    filtered = dict(manifest)
    filtered["jobs"] = jobs
    filtered["counts"] = dict(manifest["counts"])
    filtered["counts"]["jobs"] = len(jobs)
    return filtered


def attach_model_choice(project: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    profiles = load_model_profiles(project)
    profile_name = job.get("model_profile") or project.get("model_profile")
    profile = profiles.get(str(profile_name), {})
    is_video = job.get("template") == "image_to_video"
    job["model"] = profile.get("video_model" if is_video else "image_model")
    style_key = "video_request_style" if is_video else "image_request_style"
    job["request_style"] = profile.get(style_key, profile.get("request_style", "responses"))
    job["endpoint"] = profile.get("video_endpoint" if is_video else "image_endpoint", "/responses")
    job["result_endpoint"] = profile.get("video_result_endpoint" if is_video else "image_result_endpoint")
    options_key = "video_options" if is_video else "image_options"
    job["generation_options"] = profile.get(options_key, {})
    return job


def apply_model_profile_override(project: dict[str, Any], manifest: dict[str, Any], model_profile: str | None) -> dict[str, Any]:
    if not model_profile:
        return manifest
    profiles = load_model_profiles(project)
    if model_profile not in profiles:
        available = ", ".join(sorted(profiles))
        raise ValueError(f"Unknown model profile {model_profile}. Available profiles: {available}")
    manifest["project"]["model_profile"] = model_profile
    for job in manifest["jobs"]:
        job["model_profile"] = model_profile
        attach_model_choice(project, job)
    align_image_asset_targets(manifest)
    return manifest


def align_image_asset_targets(manifest: dict[str, Any]) -> None:
    replacements: dict[str, str] = {}
    for job in manifest["jobs"]:
        if job.get("output_type") != "image":
            continue
        options = job.get("generation_options")
        image_format = options.get("format") if isinstance(options, dict) else None
        suffix = {"jpeg": ".jpg", "jpg": ".jpg", "png": ".png", "webp": ".webp"}.get(str(image_format).lower())
        target = job.get("asset_target")
        if not suffix or not isinstance(target, str):
            continue
        updated_target = str(Path(target).with_suffix(suffix))
        if target != updated_target:
            replacements[target] = updated_target
            job["asset_target"] = updated_target
    if replacements:
        for job in manifest["jobs"]:
            job["reference_assets"] = [replacements.get(asset, asset) for asset in job.get("reference_assets", [])]


def load_model_profiles(project: dict[str, Any]) -> dict[str, dict[str, Any]]:
    gateway = project.get("model_gateway", {})
    profiles_file = gateway.get("profiles_file")
    profiles: dict[str, dict[str, Any]] = {}
    if profiles_file:
        path = resolve_path(str(profiles_file), "model_profiles.yaml")
        if path.exists():
            data = load_yaml(path)
            if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
                profiles.update(data["profiles"])
    if not profiles:
        profiles["default"] = {
            "image_model": gateway.get("image_model", "replace-with-image-model"),
            "video_model": gateway.get("video_model", "replace-with-video-model"),
            "request_style": gateway.get("request_style", "responses"),
            "image_endpoint": gateway.get("image_endpoint", "/responses"),
            "video_endpoint": gateway.get("video_endpoint", "/responses"),
        }
    return profiles


def emit_manifest(manifest: dict[str, Any], out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    written.append(manifest_path)
    for job in manifest["jobs"]:
        job_path = out_dir / f'{job["job_id"]}.json'
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(job_path)
    return written


def emit_workflows(project: dict[str, Any], manifest: dict[str, Any], out_dir: Path) -> list[Path]:
    workflows_dir = out_dir / "workflows"
    workflows_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    templates_dir = resolve_path(project.get("paths", {}).get("workflows_dir"), "workflow_templates")
    for job in manifest["jobs"]:
        template_name = job["template"]
        template_path = templates_dir / f"{template_name}.json"
        rendered = build_rendered_workflow(template_path, project, job)
        workflow_path = workflows_dir / f'{job["job_id"]}.json'
        workflow_path.write_text(json.dumps(rendered, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(workflow_path)
    return written


def load_workflows_for_manifest(manifest: dict[str, Any], workflows_dir: Path) -> dict[str, dict[str, Any]]:
    workflows: dict[str, dict[str, Any]] = {}
    for job in manifest["jobs"]:
        workflow_path = workflows_dir / f'{job["job_id"]}.json'
        workflows[job["job_id"]] = json.loads(workflow_path.read_text(encoding="utf-8"))
    return workflows


def build_adapter(project: dict[str, Any], name: str, gateway_base_url: str | None = None) -> Any:
    if name == "placeholder":
        return PlaceholderAdapter()
    if name == "comfyui":
        config = project.get("comfyui", {})
        return ComfyUIAdapter(
            ComfyUIConfig(
                base_url=str(config.get("base_url", "http://127.0.0.1:8188")),
                client_id=str(config.get("client_id", "demo_short_drama_engine")),
                submit_path=str(config.get("submit_path", "/prompt")),
            )
        )
    if name == "model_gateway":
        config = project.get("model_gateway", {})
        return ModelGatewayAdapter(
            ModelGatewayConfig(
                base_url=str(gateway_base_url or config.get("base_url", "https://example.invalid")),
                api_key_env=str(config.get("api_key_env", "N1N_API_KEY")),
                timeout_sec=int(config.get("timeout_sec", 120)),
                poll_interval_sec=int(config.get("poll_interval_sec", 3)),
                poll_attempts=int(config.get("poll_attempts", 0)),
                project_root=BASE_DIR,
            )
        )
    raise ValueError(f"Unknown adapter: {name}")


def ping_gateways(project: dict[str, Any], gateway_base_url: str | None = None) -> list[dict[str, Any]]:
    config = project.get("model_gateway", {})
    base_urls = [str(gateway_base_url or config.get("base_url", "https://llm-api.net/v1"))]
    for item in config.get("fallback_base_urls", []) or []:
        if str(item) not in base_urls:
            base_urls.append(str(item))
    results = []
    for base_url in base_urls:
        adapter = ModelGatewayAdapter(
            ModelGatewayConfig(
                base_url=base_url,
                api_key_env=str(config.get("api_key_env", "N1N_API_KEY")),
                timeout_sec=int(config.get("timeout_sec", 120)),
                poll_interval_sec=int(config.get("poll_interval_sec", 3)),
                poll_attempts=int(config.get("poll_attempts", 0)),
                project_root=BASE_DIR,
            )
        )
        results.append(adapter.ping())
    return results


def search_gateway_models(project: dict[str, Any], query: str, gateway_base_url: str | None = None) -> dict[str, Any]:
    config = project.get("model_gateway", {})
    adapter = ModelGatewayAdapter(
        ModelGatewayConfig(
            base_url=str(gateway_base_url or config.get("base_url", "https://llm-api.net/v1")),
            api_key_env=str(config.get("api_key_env", "N1N_API_KEY")),
            timeout_sec=int(config.get("timeout_sec", 120)),
            poll_interval_sec=int(config.get("poll_interval_sec", 3)),
            poll_attempts=int(config.get("poll_attempts", 0)),
            project_root=BASE_DIR,
        )
    )
    data = adapter.fetch_models()
    terms = [term.strip().lower() for term in query.split(",") if term.strip()]
    matches: list[dict[str, Any]] = []
    for model in data.get("models", []):
        model_id = str(model.get("id") or model.get("name") or model)
        haystack = json.dumps(model, ensure_ascii=False).lower()
        if not terms or any(term in haystack for term in terms):
            matches.append({"id": model_id, "raw": model})
    return {"ok": data.get("ok"), "query": query, "count": len(matches), "matches": matches[:80]}


def resolve_path(value: str | None, fallback: str) -> Path:
    if value:
        path = Path(value)
        if path.is_absolute():
            return path
        cwd_candidate = (Path.cwd() / path).resolve()
        if cwd_candidate.exists():
            return cwd_candidate
        base_candidate = (BASE_DIR / path).resolve()
        if base_candidate.exists():
            return base_candidate
        return cwd_candidate
    return (BASE_DIR / fallback).resolve()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AI short drama engine")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("plan", "emit", "pack", "dry-run", "submit", "poll", "preview-gateway", "list-profiles", "ping-gateway", "search-models"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--project", default="project.yaml")
        cmd.add_argument("--characters", default="characters.yaml")
        cmd.add_argument("--shots", default="shots.yaml")
        if name in ("plan", "emit", "pack", "dry-run", "submit", "poll", "preview-gateway"):
            cmd.add_argument("--model-profile")
        if name in ("emit", "pack", "dry-run", "submit", "poll", "preview-gateway"):
            cmd.add_argument("--out", default="jobs/generated")
            cmd.add_argument("--only-job")
        if name == "submit":
            cmd.add_argument("--adapter", choices=["placeholder", "comfyui", "model_gateway"], default="placeholder")
        if name == "search-models":
            cmd.add_argument("--query", default="")
        if name in ("submit", "poll", "preview-gateway", "ping-gateway", "search-models"):
            cmd.add_argument("--gateway-base-url")
    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()

    project = load_project_config(resolve_path(args.project, "project.yaml"))
    load_dotenv(BASE_DIR / ".env")
    characters = load_characters(resolve_path(args.characters, "characters.yaml"))
    shots = load_shots(resolve_path(args.shots, "shots.yaml"))
    manifest = build_manifest(project, characters, shots)
    manifest = apply_model_profile_override(project, manifest, getattr(args, "model_profile", None))

    if args.command == "list-profiles":
        profiles = load_model_profiles(project)
        print(json.dumps({"default_profile": project.get("model_profile"), "profiles": profiles}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "ping-gateway":
        print(json.dumps({"results": ping_gateways(project, getattr(args, "gateway_base_url", None))}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "search-models":
        print(json.dumps(search_gateway_models(project, args.query, getattr(args, "gateway_base_url", None)), ensure_ascii=False, indent=2))
        return 0

    if args.command == "plan":
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0

    manifest = filter_manifest(manifest, getattr(args, "only_job", None))
    out_dir = resolve_path(args.out, "jobs/generated")
    written = emit_manifest(manifest, out_dir)
    workflow_written = emit_workflows(project, manifest, out_dir)
    written.extend(workflow_written)
    if args.command == "dry-run":
        workflows = load_workflows_for_manifest(manifest, out_dir / "workflows")
        run_state = dry_run(manifest, workflows)
        run_state_path = out_dir / "run_state.json"
        run_state_path.write_text(json.dumps(run_state, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(run_state_path)
    if args.command == "submit":
        workflows = load_workflows_for_manifest(manifest, out_dir / "workflows")
        adapter = build_adapter(project, args.adapter, getattr(args, "gateway_base_url", None))
        submit_state = run_with_adapter(manifest, workflows, adapter, asset_root=BASE_DIR)
        submit_state_path = out_dir / "submit_state.json"
        submit_state_path.write_text(json.dumps(submit_state, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(submit_state_path)
    if args.command == "poll":
        submit_state_path = out_dir / "submit_state.json"
        if not submit_state_path.exists():
            raise ValueError(f"Missing submit state: {submit_state_path}")
        state = json.loads(submit_state_path.read_text(encoding="utf-8"))
        workflows = load_workflows_for_manifest(manifest, out_dir / "workflows")
        adapter = build_adapter(project, "model_gateway", getattr(args, "gateway_base_url", None))
        state = poll_submit_state(state, manifest, workflows, adapter, asset_root=BASE_DIR)
        submit_state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(submit_state_path)
    if args.command == "preview-gateway":
        workflows = load_workflows_for_manifest(manifest, out_dir / "workflows")
        adapter = build_adapter(project, "model_gateway", getattr(args, "gateway_base_url", None))
        previews: list[dict[str, Any]] = []
        for job in manifest["jobs"]:
            request_obj = RenderRequest(
                job_id=job["job_id"],
                template=job["template"],
                prompt=job["prompt"],
                negative_prompt=job["negative_prompt"],
                payload=workflows[job["job_id"]],
            )
            previews.append({"job_id": job["job_id"], **adapter.preview_payload(request_obj)})
        preview_path = out_dir / "gateway_preview.json"
        preview_path.write_text(json.dumps(previews, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(preview_path)
    print(json.dumps({"written": [str(path) for path in written]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
