from __future__ import annotations

from .base import RenderRequest, RenderResult


class PlaceholderAdapter:
    def submit(self, request: RenderRequest) -> str:
        return f"placeholder:{request.job_id}"

    def status(self, remote_id: str) -> dict:
        return {"remote_id": remote_id, "status": "queued"}

    def fetch(self, remote_id: str) -> RenderResult:
        job_id = remote_id.split(":", 1)[-1]
        return RenderResult(job_id=job_id, status="succeeded", assets=[], raw={"remote_id": remote_id})
