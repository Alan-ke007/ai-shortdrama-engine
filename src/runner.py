from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from adapters.base import RenderRequest
from adapters.placeholder import PlaceholderAdapter


def dry_run(manifest: dict[str, Any], workflows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return run_with_adapter(manifest, workflows, PlaceholderAdapter())


def run_with_adapter(
    manifest: dict[str, Any],
    workflows: dict[str, dict[str, Any]],
    adapter: Any,
    asset_root: Path | None = None,
) -> dict[str, Any]:
    completed: set[str] = set()
    records: list[dict[str, Any]] = []

    for job in manifest["jobs"]:
        missing = [dep for dep in job.get("depends_on", []) if dep not in completed]
        if missing:
            records.append(
                {
                    "job_id": job["job_id"],
                    "status": "blocked",
                    "missing_dependencies": missing,
                }
            )
            continue

        workflow = workflows[job["job_id"]]
        request_obj = RenderRequest(
            job_id=job["job_id"],
            template=job["template"],
            prompt=job["prompt"],
            negative_prompt=job["negative_prompt"],
            payload=workflow,
        )
        remote_id = adapter.submit(request_obj)
        result = adapter.fetch(remote_id)
        saved_assets: list[str] = []
        asset_target = job.get("asset_target")
        if asset_root and asset_target and hasattr(adapter, "persist_result"):
            saved_assets = adapter.persist_result(result, asset_root / str(asset_target))
        if result.status not in {"failed", "cancelled"}:
            completed.add(job["job_id"])
        records.append(
            {
                "job_id": job["job_id"],
                "stage": job.get("stage"),
                "status": result.status,
                "remote_id": remote_id,
                "asset_target": job.get("asset_target"),
                "saved_assets": saved_assets,
                "adapter_result": asdict(result),
            }
        )

    return {
        "status": "ok",
        "jobs_total": len(manifest["jobs"]),
        "jobs_completed": len(completed),
        "records": records,
    }


def poll_submit_state(
    state: dict[str, Any],
    manifest: dict[str, Any],
    workflows: dict[str, dict[str, Any]],
    adapter: Any,
    asset_root: Path | None = None,
) -> dict[str, Any]:
    jobs_by_id = {job["job_id"]: job for job in manifest["jobs"]}
    for record in state.get("records", []):
        job_id = record.get("job_id")
        remote_id = record.get("remote_id")
        job = jobs_by_id.get(job_id)
        if not job or not remote_id or str(remote_id).startswith(("offline:", "timeout:")):
            continue
        request_obj = RenderRequest(
            job_id=job_id,
            template=job["template"],
            prompt=job["prompt"],
            negative_prompt=job["negative_prompt"],
            payload=workflows[job_id],
        )
        if hasattr(adapter, "resume"):
            adapter.resume(remote_id, request_obj, record.get("adapter_result", {}).get("raw"))
        result = adapter.fetch(remote_id)
        saved_assets: list[str] = []
        asset_target = job.get("asset_target")
        if asset_root and asset_target and hasattr(adapter, "persist_result"):
            saved_assets = adapter.persist_result(result, asset_root / str(asset_target))
        record.update(
            {
                "status": result.status,
                "saved_assets": saved_assets,
                "adapter_result": asdict(result),
            }
        )
    state["jobs_completed"] = sum(
        1 for record in state.get("records", []) if record.get("status") not in {"failed", "cancelled", "blocked"}
    )
    state["status"] = "ok"
    return state
