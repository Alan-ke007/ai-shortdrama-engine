from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parents[1]
ALLOWED_ADAPTERS = {"placeholder", "model_gateway", "comfyui"}


def load_job(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("queue job must be a JSON object")
    job_id = data.get("id")
    if not isinstance(job_id, str) or not job_id.replace("-", "").replace("_", "").isalnum():
        raise ValueError("queue job id must use letters, numbers, hyphens, or underscores")
    adapter = str(data.get("adapter", "model_gateway"))
    if adapter not in ALLOWED_ADAPTERS:
        raise ValueError(f"unsupported adapter: {adapter}")
    return data


def build_command(job: dict[str, Any]) -> list[str]:
    command = [
        sys.executable,
        str(BASE_DIR / "src" / "engine.py"),
        "submit",
        "--project",
        str(job.get("project", "project.yaml")),
        "--characters",
        str(job.get("characters", "characters.yaml")),
        "--shots",
        str(job.get("shots", "shots.yaml")),
        "--out",
        str(job.get("out", f"jobs/worker/{job['id']}")),
        "--adapter",
        str(job.get("adapter", "model_gateway")),
    ]
    if job.get("only_job"):
        command.extend(["--only-job", str(job["only_job"])])
    if job.get("model_profile"):
        command.extend(["--model-profile", str(job["model_profile"])])
    return command


def state_is_successful(output_dir: Path) -> bool:
    state_path = output_dir / "submit_state.json"
    if not state_path.exists():
        return False
    data = json.loads(state_path.read_text(encoding="utf-8"))
    records = data.get("records", []) if isinstance(data, dict) else []
    return bool(records) and all(record.get("status") not in {"failed", "cancelled", "blocked"} for record in records)


def process_next(queue_dir: Path) -> bool:
    queue_dir.mkdir(parents=True, exist_ok=True)
    pending = sorted(path for path in queue_dir.glob("*.json") if path.is_file())
    if not pending:
        return False

    source_path = pending[0]
    processing_path = source_path.with_suffix(".processing")
    source_path.rename(processing_path)
    completed_dir = queue_dir / "completed"
    failed_dir = queue_dir / "failed"
    completed_dir.mkdir(exist_ok=True)
    failed_dir.mkdir(exist_ok=True)

    try:
        job = load_job(processing_path)
        output_dir = BASE_DIR / str(job.get("out", f"jobs/worker/{job['id']}"))
        output_dir.mkdir(parents=True, exist_ok=True)
        log_path = output_dir / "worker.log"
        completed = subprocess.run(
            build_command(job),
            cwd=BASE_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        log_path.write_text(completed.stdout, encoding="utf-8")
        succeeded = completed.returncode == 0 and state_is_successful(output_dir)
        result = {
            "id": job["id"],
            "status": "completed" if succeeded else "failed",
            "returncode": completed.returncode,
            "out": str(output_dir.relative_to(BASE_DIR)),
            "log": str(log_path.relative_to(BASE_DIR)),
        }
        (output_dir / "worker_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        destination = (completed_dir if succeeded else failed_dir) / f"{job['id']}.json"
        processing_path.rename(destination)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        failure_path = failed_dir / f"{processing_path.stem}.json"
        processing_path.rename(failure_path)
        failure_path.with_suffix(".error.txt").write_text(str(exc), encoding="utf-8")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="AI short drama queue worker")
    parser.add_argument("--queue-dir", default="jobs/queue")
    parser.add_argument("--poll-interval", type=float, default=3)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()

    queue_dir = (BASE_DIR / args.queue_dir).resolve()
    while True:
        processed = process_next(queue_dir)
        if args.once:
            return 0
        if not processed:
            time.sleep(max(0.2, args.poll_interval))


if __name__ == "__main__":
    raise SystemExit(main())
