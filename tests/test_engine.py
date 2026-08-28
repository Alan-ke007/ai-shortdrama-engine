from __future__ import annotations

import unittest
import base64
import json
import os
import tempfile
from unittest.mock import patch
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import workbench
from comfyui_canvas_export import build_comfyui_visual_workflow
from engine import build_manifest, filter_manifest
from engine import apply_model_profile_override
from adapters.base import RenderRequest
from adapters.model_gateway import ModelGatewayAdapter, ModelGatewayConfig
from env import load_dotenv
from mini_yaml import dump_yaml, parse_yaml
from worker import build_command
from workflow import render_template


class EngineTests(unittest.TestCase):
    def test_yaml_parser_handles_project_shape(self) -> None:
        parsed = parse_yaml(
            """
name: demo
generation:
  retry_limit: 2
items:
  - id: one
    tags: [a, b]
"""
        )
        self.assertEqual(parsed["name"], "demo")
        self.assertEqual(parsed["generation"]["retry_limit"], 2)
        self.assertEqual(parsed["items"][0]["tags"], ["a", "b"])

    def test_yaml_writer_round_trips_engine_config_shape(self) -> None:
        source = [
            {
                "id": "s01",
                "episode": "ep01",
                "characters": ["hero_01", "hero_02"],
                "duration_sec": 5,
                "reference_assets": [],
                "constraints": ["keep face", "keep hair"],
            }
        ]
        self.assertEqual(parse_yaml(dump_yaml(source)), source)

    def test_dotenv_keeps_a_nonempty_process_value(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            dotenv_path = Path(directory) / ".env"
            dotenv_path.write_text("N1N_API_KEY=loaded-key\n", encoding="utf-8")
            with patch.dict("os.environ", {"N1N_API_KEY": "process-key"}):
                load_dotenv(dotenv_path)
                self.assertEqual(os.environ["N1N_API_KEY"], "process-key")

    def test_video_shot_becomes_keyframe_and_video_jobs(self) -> None:
        project = {
            "name": "demo",
            "language": "zh",
            "aspect_ratio": "9:16",
            "style": "realistic",
            "generation": {"image_provider": "model_gateway", "video_provider": "model_gateway"},
        }
        characters = {"hero_01": {"name": "女主"}}
        shots = [
            {
                "id": "s01",
                "episode": "ep01",
                "scene": "便利店门口",
                "characters": ["hero_01"],
                "duration_sec": 5,
                "action": "抬头",
                "emotion": "压抑",
                "output_type": "video",
                "reference_assets": [],
            }
        ]
        manifest = build_manifest(project, characters, shots)
        self.assertEqual(manifest["counts"]["jobs"], 2)
        self.assertEqual(manifest["jobs"][0]["stage"], "keyframe")
        self.assertEqual(manifest["jobs"][1]["stage"], "video")
        self.assertEqual(manifest["jobs"][1]["depends_on"], ["ep01_s01_keyframe"])
        self.assertEqual(manifest["jobs"][1]["reference_assets"], ["assets/keyframes/ep01_s01_keyframe.png"])

    def test_dialogue_is_included_in_generation_prompt(self) -> None:
        project = {"style": "realistic", "generation": {}}
        manifest = build_manifest(
            project,
            {},
            [{"id": "s01", "scene": "走廊", "action": "回头", "emotion": "警惕", "dialogue": "你怎么会在这里", "output_type": "image"}],
        )
        self.assertIn("你怎么会在这里", manifest["jobs"][0]["prompt"])

    def test_video_uses_selected_keyframe_without_new_keyframe_dependency(self) -> None:
        project = {"style": "realistic", "generation": {}}
        manifest = build_manifest(
            project,
            {},
            [{"id": "s01", "scene": "走廊", "output_type": "video", "reference_assets": ["assets/versions/s01/keyframe-v1.jpg"]}],
        )
        video_job = manifest["jobs"][1]
        self.assertEqual(video_job["reference_assets"], ["assets/versions/s01/keyframe-v1.jpg"])
        self.assertEqual(video_job["depends_on"], [])

    def test_template_supports_list_index_lookup(self) -> None:
        template = {"image": "${job.reference_assets.0}", "prompt": "${prompt}"}
        rendered = render_template(
            template,
            {
                "job": {"reference_assets": ["assets/keyframes/a.png"]},
                "prompt": "hello",
            },
        )
        self.assertEqual(rendered["image"], "assets/keyframes/a.png")
        self.assertEqual(rendered["prompt"], "hello")

    def test_gateway_response_parser_extracts_assets(self) -> None:
        adapter = ModelGatewayAdapter(ModelGatewayConfig(base_url="https://example.invalid/v1"))
        result = adapter._build_result(
            "job_01",
            "remote_01",
            {
                "id": "remote_01",
                "data": [
                    {"url": "https://cdn.example/image.png"},
                    {"video_url": "https://cdn.example/video.mp4"},
                ],
            },
        )
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(
            result.assets,
            [
                "https://cdn.example/image.png",
                "https://cdn.example/video.mp4",
            ],
        )

    def test_gateway_response_parser_keeps_async_task(self) -> None:
        adapter = ModelGatewayAdapter(ModelGatewayConfig(base_url="https://example.invalid/v1"))
        result = adapter._build_result("job_02", "task_02", {"task_id": "task_02", "status": "running"})
        self.assertEqual(result.status, "running")
        self.assertEqual(result.assets, [])
        self.assertEqual(result.remote_id, "task_02")

    def test_gateway_response_parser_detects_base64_image(self) -> None:
        adapter = ModelGatewayAdapter(ModelGatewayConfig(base_url="https://example.invalid/v1"))
        encoded = base64.b64encode(b"fake-png").decode("ascii")
        result = adapter._build_result("job_03", "job_03", {"data": [{"b64_json": encoded}]})
        self.assertEqual(result.status, "succeeded")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "image.png"
            saved = adapter.persist_result(result, target)
            self.assertEqual(saved, [str(target)])
            self.assertEqual(target.read_bytes(), b"fake-png")

    def test_gateway_video_payload_embeds_local_keyframe(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyframe = root / "assets" / "keyframes" / "shot.png"
            keyframe.parent.mkdir(parents=True)
            keyframe.write_bytes(b"fake-png")
            adapter = ModelGatewayAdapter(ModelGatewayConfig(base_url="https://example.invalid/v1", project_root=root))
            request_obj = RenderRequest(
                job_id="shot_video",
                template="image_to_video",
                prompt="slow turn",
                negative_prompt="blurry",
                payload={
                    "bindings": {"input_image": "assets/keyframes/shot.png"},
                    "meta": {"model": "video-model", "request_style": "responses"},
                },
            )
            payload = adapter._build_payload(request_obj)
            self.assertEqual(payload["input"][0]["content"][0]["type"], "input_text")
            self.assertTrue(payload["input"][0]["content"][1]["image_url"].startswith("data:image/png;base64,"))

    def test_filter_manifest_keeps_one_job(self) -> None:
        manifest = {"jobs": [{"job_id": "a"}, {"job_id": "b"}], "counts": {"jobs": 2}}
        filtered = filter_manifest(manifest, "b")
        self.assertEqual(filtered["jobs"], [{"job_id": "b"}])
        self.assertEqual(filtered["counts"]["jobs"], 1)

    def test_model_profile_override_rewrites_job_choice(self) -> None:
        project = {
            "name": "demo",
            "language": "zh",
            "aspect_ratio": "9:16",
            "style": "realistic",
            "model_profile": "n1n-gpt-image",
            "model_gateway": {"profiles_file": "model_profiles.yaml"},
        }
        manifest = build_manifest(
            project,
            {"hero_01": {"name": "女主"}},
            [
                {
                    "id": "s01",
                    "episode": "ep01",
                    "scene": "便利店门口",
                    "characters": ["hero_01"],
                    "duration_sec": 5,
                    "action": "抬头",
                    "emotion": "压抑",
                    "output_type": "image",
                    "reference_assets": [],
                    "model_profile": "n1n-gpt-image",
                }
            ],
        )
        overridden = apply_model_profile_override(project, manifest, "cheap-test")
        self.assertEqual(overridden["project"]["model_profile"], "cheap-test")
        self.assertEqual(overridden["jobs"][0]["model_profile"], "cheap-test")
        self.assertEqual(overridden["jobs"][0]["endpoint"], "/images/generations")
        self.assertEqual(overridden["jobs"][0]["model"], "gpt-image-2-c")
        self.assertEqual(overridden["jobs"][0]["generation_options"], {"quality": "low", "format": "jpeg"})
        self.assertEqual(overridden["jobs"][0]["asset_target"], "assets/images/ep01_s01.jpg")

    def test_gateway_image_payload_includes_profile_options(self) -> None:
        adapter = ModelGatewayAdapter(ModelGatewayConfig(base_url="https://example.invalid/v1"))
        request_obj = RenderRequest(
            job_id="image_01",
            template="text_to_image",
            prompt="a film still",
            negative_prompt="blurry",
            payload={
                "bindings": {"width": 1024, "height": 1024},
                "meta": {
                    "model": "gpt-image-2-c",
                    "request_style": "images_generations",
                    "generation_options": {"n": 1, "quality": "low", "format": "jpeg"},
                },
            },
        )
        self.assertEqual(
            adapter._build_payload(request_obj),
            {
                "model": "gpt-image-2-c",
                "prompt": "a film still",
                "size": "1024x1024",
                "quality": "low",
                "format": "jpeg",
            },
        )

    def test_worker_builds_fixed_engine_command(self) -> None:
        command = build_command(
            {
                "id": "image-demo",
                "adapter": "placeholder",
                "model_profile": "cheap-test",
                "only_job": "ep01_s01_keyframe",
                "out": "jobs/worker/image-demo",
            }
        )
        self.assertIn("submit", command)
        self.assertIn("placeholder", command)
        self.assertIn("cheap-test", command)
        self.assertIn("ep01_s01_keyframe", command)

    def test_completed_render_is_copied_into_an_asset_version(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "assets" / "images" / "render.jpg"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"versioned-image")
            output = root / "jobs" / "workbench" / "job-01"
            output.mkdir(parents=True)
            (output / "worker_result.json").write_text('{"status":"completed"}', encoding="utf-8")
            (output / "submit_state.json").write_text(
                json.dumps({"records": [{"status": "succeeded", "saved_assets": [str(source)]}]}),
                encoding="utf-8",
            )
            state = {"asset_versions": [], "render_jobs": [{"id": "job-01", "shot_id": "s01", "stage": "keyframe", "status": "queued", "output": "jobs/workbench/job-01", "model_profile": "cheap-test"}]}
            previous_base, previous_queue = workbench.BASE_DIR, workbench.QUEUE_DIR
            try:
                workbench.BASE_DIR = root
                workbench.QUEUE_DIR = root / "jobs" / "queue"
                self.assertTrue(workbench.refresh_render_state(state))
            finally:
                workbench.BASE_DIR, workbench.QUEUE_DIR = previous_base, previous_queue
            self.assertEqual(state["render_jobs"][0]["status"], "completed")
            version = state["asset_versions"][0]
            self.assertEqual((root / version["path"]).read_bytes(), b"versioned-image")

    def test_comfyui_visual_workflow_exports_note_canvas(self) -> None:
        workflow = build_comfyui_visual_workflow(
            {
                "kind": "codex_comfyui_gateway_link",
                "project": {"name": "demo"},
                "nodes": [
                    {"id": "codex_dialogue", "type": "CodexDialogue", "label": "Codex"},
                    {"id": "shot:s01", "type": "ShotState", "label": "镜头 s01", "scene": "便利店"},
                    {
                        "id": "gateway:ep01_s01_keyframe",
                        "type": "GatewayModelRequest",
                        "label": "中转站模型",
                        "model": "gpt-image-2-c",
                    },
                ],
                "edges": [{"from": "codex_dialogue", "to": "shot:s01", "label": "整理成镜头状态"}],
            }
        )
        self.assertEqual(workflow["last_node_id"], 3)
        self.assertTrue(all(node["type"] == "Note" for node in workflow["nodes"]))
        self.assertEqual(workflow["nodes"][0]["properties"]["codex_node_id"], "codex_dialogue")
        self.assertEqual(workflow["extra"]["codex_canvas"]["project"]["name"], "demo")


if __name__ == "__main__":
    unittest.main()
