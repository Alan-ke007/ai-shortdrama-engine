from __future__ import annotations

import json
import os
import socket
import base64
import binascii
import http.client
import re
from dataclasses import dataclass
from pathlib import Path
from mimetypes import guess_type
from typing import Any
from urllib import error, request

from .base import RenderRequest, RenderResult


@dataclass
class ModelGatewayConfig:
    base_url: str
    api_key_env: str = "N1N_API_KEY"
    timeout_sec: int = 120
    poll_interval_sec: int = 3
    poll_attempts: int = 0
    project_root: Path | None = None


class ModelGatewayAdapter:
    def __init__(self, config: ModelGatewayConfig) -> None:
        self.config = config
        self._recent_results: dict[str, RenderResult] = {}
        self._recent_requests: dict[str, RenderRequest] = {}

    def submit(self, request_obj: RenderRequest) -> str:
        endpoint = self._endpoint(request_obj)
        payload = self._build_payload(request_obj)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        api_key = os.environ.get(self.config.api_key_env)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = request.Request(self.config.base_url.rstrip("/") + endpoint, data=body, headers=headers, method="POST")
        try:
            with request.urlopen(req, timeout=self.config.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                remote_id = self._extract_remote_id(data, request_obj.job_id)
                self._recent_results[remote_id] = self._build_result(request_obj.job_id, remote_id, data)
                self._recent_requests[remote_id] = request_obj
                return str(remote_id)
        except error.HTTPError as exc:
            remote_id = f"offline:{request_obj.job_id}"
            response_body = exc.read().decode("utf-8", errors="replace")[:2000]
            self._recent_results[remote_id] = RenderResult(
                job_id=request_obj.job_id,
                status="failed",
                assets=[],
                raw={
                    "error": str(exc),
                    "kind": "http",
                    "status_code": exc.code,
                    "response_body": response_body,
                    "url": req.full_url,
                    "payload": self._redacted_payload(payload),
                },
                remote_id=remote_id,
            )
            return remote_id
        except socket.timeout as exc:
            remote_id = f"timeout:{request_obj.job_id}"
            self._recent_results[remote_id] = RenderResult(
                job_id=request_obj.job_id,
                status="failed",
                assets=[],
                raw={
                    "error": str(exc),
                    "kind": "timeout",
                    "url": req.full_url,
                    "payload": self._redacted_payload(payload),
                },
                remote_id=remote_id,
            )
            return remote_id
        except (http.client.RemoteDisconnected, error.URLError, OSError, ValueError) as exc:
            remote_id = f"offline:{request_obj.job_id}"
            self._recent_results[remote_id] = RenderResult(
                job_id=request_obj.job_id,
                status="failed",
                assets=[],
                raw={
                    "error": str(exc),
                    "kind": "network",
                    "url": req.full_url,
                    "payload": self._redacted_payload(payload),
                },
                remote_id=remote_id,
            )
            return remote_id

    def ping(self) -> dict[str, Any]:
        data = self.fetch_models()
        if data.get("ok"):
            return {
                "ok": True,
                "url": data["url"],
                "status_code": data["status_code"],
                "model_count": len(data.get("models", [])),
            }
        return data

    def fetch_models(self) -> dict[str, Any]:
        url = self.config.base_url.rstrip("/") + "/models"
        headers = {}
        api_key = os.environ.get(self.config.api_key_env)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = request.Request(url, headers=headers, method="GET")
        try:
            with request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                models = data.get("data") if isinstance(data, dict) else None
                return {
                    "ok": True,
                    "url": url,
                    "status_code": resp.status,
                    "models": models if isinstance(models, list) else [],
                }
        except error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")[:500]
            return {"ok": False, "url": url, "status_code": exc.code, "error": body}
        except socket.timeout:
            return {"ok": False, "url": url, "error": "timeout"}
        except error.URLError as exc:
            return {"ok": False, "url": url, "error": str(exc.reason)}

    def status(self, remote_id: str) -> dict[str, Any]:
        result = self.fetch(remote_id)
        return {"remote_id": remote_id, "status": result.status, "assets": result.assets}

    def fetch(self, remote_id: str) -> RenderResult:
        cached = self._recent_results.get(remote_id)
        if cached and (cached.assets or cached.status in {"succeeded", "completed", "failed", "cancelled"}):
            return cached
        request_obj = self._recent_requests.get(remote_id)
        if request_obj and not remote_id.startswith(("offline:", "timeout:")):
            result = self._poll_result(remote_id, request_obj)
            self._recent_results[remote_id] = result
            return result
        if cached:
            return cached
        job_id = remote_id.split(":", 1)[-1]
        return RenderResult(job_id=job_id, status="submitted", assets=[], raw={"remote_id": remote_id}, remote_id=remote_id)

    def resume(self, remote_id: str, request_obj: RenderRequest, cached_raw: dict[str, Any] | None = None) -> None:
        self._recent_requests[remote_id] = request_obj
        if cached_raw:
            self._recent_results[remote_id] = self._build_result(request_obj.job_id, remote_id, cached_raw)

    def persist_result(self, result: RenderResult, target: Path) -> list[str]:
        inline = self._extract_inline_assets(result.raw)
        if inline:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(inline[0])
            return [str(target)]

        for asset in result.assets:
            if not self._is_url(asset):
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                req = request.Request(asset, headers=self._auth_headers(), method="GET")
                with request.urlopen(req, timeout=self.config.timeout_sec) as resp:
                    target.write_bytes(resp.read())
                return [str(target)]
            except (error.URLError, socket.timeout, OSError):
                continue
        return []

    def _build_payload(self, request_obj: RenderRequest) -> dict[str, Any]:
        bindings = request_obj.payload.get("bindings", {}) if isinstance(request_obj.payload, dict) else {}
        meta = request_obj.payload.get("meta", {}) if isinstance(request_obj.payload, dict) else {}
        model = str(meta.get("model") or "replace-with-model")
        request_style = str(meta.get("request_style") or "responses")
        if request_style == "images_generations":
            payload = {
                "model": model,
                "prompt": request_obj.prompt,
                "size": self._image_size(bindings, model),
            }
            options = meta.get("generation_options", {})
            if isinstance(options, dict):
                if model == "gpt-image-2-c":
                    options = {key: value for key, value in options.items() if key != "n"}
                payload.update(options)
            return payload
        if request_style == "responses":
            content: list[dict[str, Any]] = [
                {
                    "type": "input_text",
                    "text": request_obj.prompt,
                }
            ]
            image_url = self._image_reference(bindings)
            if image_url:
                content.append({"type": "input_image", "image_url": image_url})
            return {
                "model": model,
                "input": [
                    {
                        "role": "user",
                        "content": content,
                    }
                ],
                "metadata": {
                    "job_id": request_obj.job_id,
                    "template": request_obj.template,
                    "asset_target": bindings.get("asset_target"),
                },
                "extra": {
                    "negative_prompt": request_obj.negative_prompt,
                    "inputs": bindings,
                    "workflow": request_obj.payload,
                },
            }
        if request_style == "chat_completions":
            image_url = self._image_reference(bindings)
            message_content: Any = request_obj.prompt
            if image_url:
                message_content = [
                    {"type": "text", "text": request_obj.prompt},
                    {"type": "image_url", "image_url": {"url": image_url}},
                ]
            return {
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": message_content,
                    }
                ],
                "metadata": {
                    "job_id": request_obj.job_id,
                    "template": request_obj.template,
                    "asset_target": bindings.get("asset_target"),
                },
            }
        return {
            "job_id": request_obj.job_id,
            "model": model,
            "template": request_obj.template,
            "prompt": request_obj.prompt,
            "negative_prompt": request_obj.negative_prompt,
            "inputs": bindings,
            "workflow": request_obj.payload,
        }

    def _image_reference(self, bindings: dict[str, Any]) -> str | None:
        value = bindings.get("input_image")
        if not isinstance(value, str) or not value:
            return None
        if value.startswith(("http://", "https://", "data:")):
            return value
        path = Path(value)
        if not path.is_absolute() and self.config.project_root:
            path = self.config.project_root / path
        try:
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError:
            return None
        mime_type = guess_type(path.name)[0] or "application/octet-stream"
        return f"data:{mime_type};base64,{encoded}"

    def preview_payload(self, request_obj: RenderRequest) -> dict[str, Any]:
        endpoint = self._endpoint(request_obj)
        return {
            "url": self.config.base_url.rstrip("/") + endpoint,
            "method": "POST",
            "api_key_env": self.config.api_key_env,
            "payload": self._build_payload(request_obj),
        }

    def _redacted_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return json.loads(json.dumps(payload, ensure_ascii=False))

    def _endpoint(self, request_obj: RenderRequest) -> str:
        meta = request_obj.payload.get("meta", {}) if isinstance(request_obj.payload, dict) else {}
        return str(meta.get("endpoint") or "/responses")

    def _poll_result(self, remote_id: str, request_obj: RenderRequest) -> RenderResult:
        attempts = max(0, self.config.poll_attempts)
        if attempts == 0:
            return self._get_result(remote_id, request_obj)
        result: RenderResult | None = None
        for attempt in range(attempts):
            result = self._get_result(remote_id, request_obj)
            if result.status in {"succeeded", "completed", "failed", "cancelled"} or result.assets:
                return result
            if attempt < attempts - 1 and self.config.poll_interval_sec > 0:
                import time

                time.sleep(self.config.poll_interval_sec)
        return result or RenderResult(
            job_id=request_obj.job_id,
            status="submitted",
            assets=[],
            raw={"remote_id": remote_id},
            remote_id=remote_id,
        )

    def _get_result(self, remote_id: str, request_obj: RenderRequest) -> RenderResult:
        endpoint = self._result_endpoint(request_obj)
        url = f"{self.config.base_url.rstrip('/')}{endpoint.replace('{id}', remote_id)}"
        req = request.Request(url, headers=self._auth_headers(), method="GET")
        try:
            with request.urlopen(req, timeout=self.config.timeout_sec) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return self._build_result(request_obj.job_id, remote_id, data)
        except (error.HTTPError, error.URLError, socket.timeout, ValueError):
            return self._recent_results.get(remote_id) or RenderResult(
                job_id=request_obj.job_id,
                status="submitted",
                assets=[],
                raw={"remote_id": remote_id, "poll_url": url},
                remote_id=remote_id,
            )

    def _result_endpoint(self, request_obj: RenderRequest) -> str:
        meta = request_obj.payload.get("meta", {}) if isinstance(request_obj.payload, dict) else {}
        endpoint = str(meta.get("result_endpoint") or "").strip()
        if endpoint:
            if "{id}" in endpoint:
                return endpoint
            return endpoint.rstrip("/") + "/{id}"
        endpoint = self._endpoint(request_obj).rstrip("/")
        if endpoint.endswith("/generations"):
            endpoint = "/responses"
        return endpoint + "/{id}"

    def _auth_headers(self) -> dict[str, str]:
        headers = {}
        api_key = os.environ.get(self.config.api_key_env)
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return headers

    def _image_size(self, bindings: dict[str, Any], model: str) -> str:
        if model == "gpt-image-2-c":
            return "1024x1024"
        width = bindings.get("width")
        height = bindings.get("height")
        if width and height:
            return f"{width}x{height}"
        return "1024x1536"

    def _extract_remote_id(self, data: dict[str, Any], fallback: str) -> str:
        candidates = [
            data.get("id"),
            data.get("task_id"),
            data.get("request_id"),
            data.get("output", {}).get("id") if isinstance(data.get("output"), dict) else None,
            data.get("data", {}).get("id") if isinstance(data.get("data"), dict) else None,
        ]
        for candidate in candidates:
            if candidate:
                return str(candidate)
        return fallback

    def _build_result(self, job_id: str, remote_id: str, data: dict[str, Any]) -> RenderResult:
        assets = self._extract_assets(data)
        status = self._extract_status(data)
        return RenderResult(
            job_id=job_id,
            status=status,
            assets=assets,
            raw=data,
            remote_id=remote_id,
        )

    def _extract_status(self, data: dict[str, Any]) -> str:
        for key in ("status", "state", "job_status"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value
        if self._extract_assets(data) or self._extract_inline_assets(data):
            return "succeeded"
        return "submitted"

    def _extract_assets(self, data: dict[str, Any]) -> list[str]:
        assets: list[str] = []
        for key in ("url", "image_url", "video_url", "output_url", "file_url"):
            value = data.get(key)
            if isinstance(value, str) and value:
                assets.append(value)
        for key in ("urls", "images", "videos", "outputs", "files", "data"):
            value = data.get(key)
            assets.extend(self._flatten_assets(value))
        output = data.get("output")
        assets.extend(self._flatten_assets(output))
        # preserve order while removing duplicates
        deduped: list[str] = []
        for item in assets:
            if item and item not in deduped:
                deduped.append(item)
        return deduped

    def _flatten_assets(self, value: Any) -> list[str]:
        found: list[str] = []
        if isinstance(value, str):
            found.append(value)
            found.extend(re.findall(r"https?://[^\s\"'<>）)]+", value))
        elif isinstance(value, dict):
            for key in ("url", "image", "video", "file", "path", "download_url", "content"):
                nested = value.get(key)
                if isinstance(nested, str) and nested:
                    found.append(nested)
            for nested in value.values():
                found.extend(self._flatten_assets(nested))
        elif isinstance(value, list):
            for item in value:
                found.extend(self._flatten_assets(item))
        return found

    def _extract_inline_assets(self, data: Any) -> list[bytes]:
        found: list[bytes] = []
        if isinstance(data, str):
            candidates = re.findall(r"data:image/[^;]+;base64,[A-Za-z0-9+/=\n\r]+", data)
            candidates.extend(re.findall(r"[A-Za-z0-9+/]{200,}={0,2}", data))
            for candidate in candidates:
                encoded = candidate.split(",", 1)[-1] if candidate.startswith("data:") else candidate
                try:
                    found.append(base64.b64decode(encoded, validate=True))
                except (ValueError, binascii.Error):
                    pass
            return found
        if isinstance(data, dict):
            for key in ("b64_json", "base64", "base64_data"):
                value = data.get(key)
                if isinstance(value, str) and value:
                    encoded = value.split(",", 1)[-1] if value.startswith("data:") else value
                    try:
                        found.append(base64.b64decode(encoded, validate=True))
                    except (ValueError, binascii.Error):
                        pass
            for nested in data.values():
                found.extend(self._extract_inline_assets(nested))
        elif isinstance(data, list):
            for item in data:
                found.extend(self._extract_inline_assets(item))
        return found

    def _is_url(self, value: str) -> bool:
        return value.startswith(("http://", "https://"))
