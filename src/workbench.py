from __future__ import annotations

import argparse
import json
import mimetypes
import re
import shutil
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from engine import BASE_DIR, load_characters, load_model_profiles, load_project_config, load_shots
from mini_yaml import dump_yaml


STATE_PATH = BASE_DIR / "director_workspace.json"
STATIC_DIR = BASE_DIR / "workbench_static"
QUEUE_DIR = BASE_DIR / "jobs" / "queue"
ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_workspace() -> dict[str, Any]:
    project = load_project_config(BASE_DIR / "project.yaml")
    characters = list(load_characters(BASE_DIR / "characters.yaml").values())
    shots = load_shots(BASE_DIR / "shots.yaml")
    for character in characters:
        character.setdefault("locked_reference", False)
    for shot in shots:
        shot.setdefault("status", "draft")
        shot.setdefault("review_state", "unreviewed")
        shot.setdefault("selected_asset_version", None)
        shot.setdefault("reference_locked", False)
    return {
        "schema_version": 1,
        "revision": 0,
        "updated_at": now(),
        "project": project,
        "script": {
            "title": project.get("name", "未命名项目"),
            "premise": "在这里写下故事方向，Codex 可以据此扩写剧本、台词和分镜。",
            "outline": "第一集\n建立人物与冲突。\n\n每一条分镜都可独立修改和重新生成。",
        },
        "characters": characters,
        "shots": shots,
        "review_notes": [],
        "render_jobs": [],
        "asset_versions": [],
    }


def read_workspace() -> dict[str, Any]:
    if not STATE_PATH.exists():
        state = default_workspace()
        save_workspace(state, sync=False)
        return state
    data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("director_workspace.json must contain an object")
    return normalize_workspace(data)


def normalize_workspace(state: dict[str, Any]) -> dict[str, Any]:
    state.pop("model_profiles", None)
    state.pop("queue_count", None)
    state.setdefault("schema_version", 1)
    state.setdefault("revision", 1)
    state.setdefault("updated_at", now())
    state.setdefault("project", {})
    state.setdefault("script", {})
    state.setdefault("characters", [])
    state.setdefault("shots", [])
    state.setdefault("review_notes", [])
    state.setdefault("render_jobs", [])
    state.setdefault("asset_versions", [])
    if not isinstance(state["characters"], list) or not isinstance(state["shots"], list):
        raise ValueError("characters and shots must be lists")
    return state


def validate_workspace(state: dict[str, Any]) -> dict[str, Any]:
    state = normalize_workspace(state)
    if not isinstance(state["project"].get("name"), str) or not state["project"]["name"].strip():
        raise ValueError("项目名称不能为空")
    for collection in ("characters", "shots"):
        ids: set[str] = set()
        for item in state[collection]:
            item_id = item.get("id") if isinstance(item, dict) else None
            if not isinstance(item_id, str) or not ID_RE.fullmatch(item_id):
                raise ValueError(f"{collection} 的 id 只能使用字母、数字、下划线和连字符")
            if item_id in ids:
                raise ValueError(f"{collection} 存在重复 id: {item_id}")
            ids.add(item_id)
    character_ids = {character["id"] for character in state["characters"]}
    for shot in state["shots"]:
        unknown = set(shot.get("characters", [])) - character_ids
        if unknown:
            raise ValueError(f"分镜 {shot['id']} 引用了不存在的角色: {', '.join(sorted(unknown))}")
    return state


def sync_engine_inputs(state: dict[str, Any]) -> None:
    """Keep the CLI's source files in sync with the daily director workspace."""
    (BASE_DIR / "project.yaml").write_text(dump_yaml(state["project"]), encoding="utf-8")
    engine_characters = []
    for character in state["characters"]:
        engine_characters.append({key: value for key, value in character.items() if key not in {"locked_reference", "selected_asset_version"}})
    (BASE_DIR / "characters.yaml").write_text(dump_yaml(engine_characters), encoding="utf-8")
    engine_shots = []
    allowed = {"id", "episode", "scene", "characters", "duration_sec", "action", "emotion", "dialogue", "shot_type", "output_type", "model_profile", "reference_assets"}
    for shot in state["shots"]:
        engine_shots.append({key: value for key, value in shot.items() if key in allowed})
    (BASE_DIR / "shots.yaml").write_text(dump_yaml(engine_shots), encoding="utf-8")


def save_workspace(state: dict[str, Any], sync: bool = True) -> dict[str, Any]:
    state = validate_workspace(state)
    state["revision"] = int(state.get("revision", 0)) + 1
    state["updated_at"] = now()
    if sync:
        sync_engine_inputs(state)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return state


def public_workspace() -> dict[str, Any]:
    state = read_workspace()
    if refresh_render_state(state):
        save_workspace(state, sync=False)
    profiles = load_model_profiles(state["project"])
    queued_paths = sorted(QUEUE_DIR.glob("*.json")) if QUEUE_DIR.exists() else []
    return {**state, "model_profiles": sorted(profiles), "queue_count": len(queued_paths)}


def safe_asset_path(value: str) -> Path | None:
    path = Path(value)
    candidate = path.resolve() if path.is_absolute() else (BASE_DIR / path).resolve()
    assets_root = (BASE_DIR / "assets").resolve()
    if candidate == assets_root or assets_root not in candidate.parents:
        return None
    return candidate


def read_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def output_directory(record: dict[str, Any]) -> Path | None:
    output = record.get("output")
    if not isinstance(output, str):
        return None
    candidate = (BASE_DIR / output).resolve()
    jobs_root = (BASE_DIR / "jobs").resolve()
    return candidate if jobs_root in candidate.parents else None


def refresh_render_state(state: dict[str, Any]) -> bool:
    changed = False
    known_versions = {str(item.get("id")) for item in state["asset_versions"] if isinstance(item, dict)}
    for record in state["render_jobs"]:
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            continue
        job_id = record["id"]
        previous_status = record.get("status")
        if (QUEUE_DIR / f"{job_id}.json").exists():
            status = "queued"
        elif (QUEUE_DIR / f"{job_id}.processing").exists():
            status = "rendering"
        elif (QUEUE_DIR / "failed" / f"{job_id}.json").exists():
            status = "failed"
        else:
            status = previous_status or "queued"
        output_dir = output_directory(record)
        worker_result = read_json_file(output_dir / "worker_result.json") if output_dir else None
        submit_state = read_json_file(output_dir / "submit_state.json") if output_dir else None
        if worker_result:
            if worker_result.get("status") == "failed":
                status = "failed"
            elif submit_state:
                result_statuses = [str(item.get("status")) for item in submit_state.get("records", []) if isinstance(item, dict)]
                if result_statuses and all(item == "succeeded" for item in result_statuses):
                    status = "completed"
                elif any(item in {"failed", "cancelled", "blocked"} for item in result_statuses):
                    status = "failed"
                else:
                    status = "submitted"
        if status != previous_status:
            record["status"] = status
            record["updated_at"] = now()
            changed = True
        if status != "completed" or not submit_state:
            continue
        saved_assets = []
        for result in submit_state.get("records", []):
            if isinstance(result, dict):
                saved_assets.extend(item for item in result.get("saved_assets", []) if isinstance(item, str))
        for index, source_value in enumerate(saved_assets, start=1):
            version_id = f"{job_id}-v{index}"
            if version_id in known_versions:
                continue
            source_path = safe_asset_path(source_value)
            if not source_path or not source_path.is_file():
                continue
            suffix = source_path.suffix or ".bin"
            version_relative = Path("assets") / "versions" / str(record.get("shot_id", "unknown")) / f"{version_id}{suffix}"
            version_path = (BASE_DIR / version_relative).resolve()
            version_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, version_path)
            version = {
                "id": version_id,
                "render_job_id": job_id,
                "shot_id": record.get("shot_id"),
                "stage": record.get("stage"),
                "kind": "video" if record.get("stage") == "video" else "image",
                "path": version_relative.as_posix(),
                "created_at": now(),
                "model_profile": record.get("model_profile"),
            }
            state["asset_versions"].insert(0, version)
            record.setdefault("asset_version_ids", []).append(version_id)
            known_versions.add(version_id)
            changed = True
    return changed


def select_asset_version(shot_id: str, version_id: str) -> dict[str, Any]:
    state = read_workspace()
    shot = next((item for item in state["shots"] if item.get("id") == shot_id), None)
    version = next((item for item in state["asset_versions"] if item.get("id") == version_id), None)
    if not shot or not version or version.get("shot_id") != shot_id:
        raise ValueError("找不到该资产版本")
    if version.get("kind") != "image":
        raise ValueError("视频不能作为图生视频的关键帧参考")
    path = version.get("path")
    if not isinstance(path, str) or not safe_asset_path(path) or not safe_asset_path(path).is_file():
        raise ValueError("资产文件不存在")
    shot["selected_asset_version"] = version_id
    shot["reference_assets"] = [path]
    shot["reference_locked"] = True
    save_workspace(state)
    return {"shot_id": shot_id, "selected_asset_version": version_id, "reference_assets": shot["reference_assets"]}


def enqueue_render(shot_id: str, stage: str) -> dict[str, Any]:
    state = read_workspace()
    shot = next((item for item in state["shots"] if item["id"] == shot_id), None)
    if not shot:
        raise ValueError("找不到该分镜")
    if stage not in {"image", "keyframe", "video"}:
        raise ValueError("不支持的生成阶段")
    if stage == "video" and shot.get("output_type") != "video":
        raise ValueError("图片分镜不能直接生成视频")
    if stage == "keyframe" and shot.get("output_type") != "video":
        stage = "image"
    prefix = f"{shot.get('episode')}_{shot_id}" if shot.get("episode") else shot_id
    engine_job = prefix if stage == "image" else f"{prefix}_{stage}"
    job_id = f"{engine_job}-r{state['revision']}-{datetime.now().strftime('%H%M%S')}"
    output = f"jobs/workbench/{job_id}"
    queue_job = {
        "id": job_id,
        "adapter": "model_gateway",
        "model_profile": shot.get("model_profile") or state["project"].get("model_profile"),
        "only_job": engine_job,
        "out": output,
    }
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    (QUEUE_DIR / f"{job_id}.json").write_text(json.dumps(queue_job, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    record = {
        "id": job_id,
        "shot_id": shot_id,
        "stage": stage,
        "status": "queued",
        "model_profile": queue_job["model_profile"],
        "created_at": now(),
        "output": output,
    }
    shot["status"] = "ready"
    state["render_jobs"].insert(0, record)
    save_workspace(state)
    return record


class WorkbenchHandler(SimpleHTTPRequestHandler):
    server_version = "ShortDramaWorkbench/0.1"

    def do_GET(self) -> None:
        path = unquote(urlparse(self.path).path)
        if path == "/api/workspace":
            self.send_json(HTTPStatus.OK, public_workspace())
            return
        if path.startswith("/assets/"):
            self.serve_asset(path.removeprefix("/assets/"))
            return
        if path == "/" or path == "/index.html":
            self.serve_static("index.html")
            return
        self.serve_static(path.lstrip("/"))

    def do_PUT(self) -> None:
        if urlparse(self.path).path != "/api/workspace":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            data = self.read_json()
            self.send_json(HTTPStatus.OK, save_workspace(data))
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def do_POST(self) -> None:
        match = re.fullmatch(r"/api/shots/([A-Za-z0-9_-]+)/queue", urlparse(self.path).path)
        select_match = re.fullmatch(r"/api/shots/([A-Za-z0-9_-]+)/assets/select", urlparse(self.path).path)
        if not match and not select_match:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        try:
            data = self.read_json()
            if select_match:
                self.send_json(HTTPStatus.OK, select_asset_version(select_match.group(1), str(data.get("version_id", ""))))
            else:
                self.send_json(HTTPStatus.ACCEPTED, enqueue_render(match.group(1), str(data.get("stage", "keyframe"))))
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def read_json(self) -> dict[str, Any]:
        size = int(self.headers.get("Content-Length", "0"))
        if size > 5_000_000:
            raise ValueError("请求过大")
        data = json.loads(self.rfile.read(size).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求必须是 JSON 对象")
        return data

    def send_json(self, status: HTTPStatus, value: Any) -> None:
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve_static(self, relative_path: str) -> None:
        path = (STATIC_DIR / relative_path).resolve()
        if STATIC_DIR not in path.parents or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.serve_file(path)

    def serve_asset(self, relative_path: str) -> None:
        path = (BASE_DIR / "assets" / relative_path).resolve()
        asset_root = (BASE_DIR / "assets").resolve()
        if asset_root not in path.parents or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        self.serve_file(path)

    def serve_file(self, path: Path) -> None:
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, _format: str, *_args: Any) -> None:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="AI short drama director workbench")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), WorkbenchHandler)
    print(f"Director workbench: http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
