from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib import error, request

from .base import RenderRequest, RenderResult


@dataclass
class ComfyUIConfig:
    base_url: str = "http://127.0.0.1:8188"
    client_id: str = "demo_short_drama_engine"
    submit_path: str = "/prompt"


class ComfyUIAdapter:
    def __init__(self, config: ComfyUIConfig) -> None:
        self.config = config

    def submit(self, request_obj: RenderRequest) -> str:
        payload = {
            "client_id": self.config.client_id,
            "prompt": request_obj.payload,
            "extra_data": {
                "job_id": request_obj.job_id,
                "template": request_obj.template,
            },
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        url = self.config.base_url.rstrip("/") + self.config.submit_path
        req = request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                prompt_id = data.get("prompt_id") or data.get("id") or request_obj.job_id
                return str(prompt_id)
        except error.URLError:
            return f"offline:{request_obj.job_id}"

    def status(self, remote_id: str) -> dict[str, Any]:
        return {"remote_id": remote_id, "status": "submitted"}

    def fetch(self, remote_id: str) -> RenderResult:
        job_id = remote_id.split(":", 1)[-1]
        return RenderResult(job_id=job_id, status="submitted", assets=[], raw={"remote_id": remote_id})
