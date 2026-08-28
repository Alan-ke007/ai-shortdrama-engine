from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass
class RenderRequest:
    job_id: str
    template: str
    prompt: str
    negative_prompt: str
    payload: dict


@dataclass
class RenderResult:
    job_id: str
    status: str
    assets: list[str]
    raw: dict
    remote_id: str | None = None


class ModelAdapter(Protocol):
    def submit(self, request: RenderRequest) -> str:
        ...

    def status(self, remote_id: str) -> dict:
        ...

    def fetch(self, remote_id: str) -> RenderResult:
        ...
