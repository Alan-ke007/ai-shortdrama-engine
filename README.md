# AI Short Drama Engine

## 项目简介（中文）

ai-shortdrama-engine 是一个以 [ComfyUI](https://www.comfy.org/) 为核心的 **AI 短剧生产引擎**。它将短剧创作拆解为一条可编排的流水线：

```text
脚本 → 结构化分镜 → ComfyUI 工作流模板 → 模型网关 → 出图 / 视频
```

ComfyUI 负责可视化编排与画布，所有实际生成调用都收敛到 `adapters`（模型网关）。项目提供命令行引擎、Codex 联动脚本、本地队列 worker 与导演工作台（workbench），方便从创意迭代到出图的闭环。

### 目录结构概览

```text
ai-shortdrama-engine/
├── project.yaml            # 项目级配置与默认模型档案
├── characters.yaml         # 可复用角色资产
├── shots.yaml              # 分镜 / 任务定义
├── model_profiles.yaml     # 模型档案（含候选 n1n 配置）
├── director_workspace.json # 导演工作台持久化状态
├── adapters/               # 上游模型服务集成
├── workflow_templates/     # ComfyUI 工作流模板
├── src/                    # 引擎、link_pipeline、worker、workbench 等
├── jobs/                   # 任务状态、日志与产出
├── assets/                 # 生成资产落盘目录
├── docs/                   # 设计文档（如 Codex 对话流）
├── tests/                  # 测试
└── workbench_static/       # 工作台前端静态资源
```

> 注意：`.env` 含密钥，已被 `.gitignore` 排除，请勿提交。

This folder is the working base for a ComfyUI-centered short drama pipeline.

## What goes here

- `project.yaml` - project-level settings and model profile
- `characters.yaml` - reusable character assets
- `shots.yaml` - shot/task definitions
- `workflow_templates/` - ComfyUI workflow templates
- `adapters/` - integrations for upstream model services
- `jobs/` - job status, logs, and run outputs

## Flow

```text
script -> structured shots -> workflow template -> model service -> assets/jobs
```

## Goal

Keep ComfyUI as the canvas/orchestrator and keep generation itself behind adapters.

## Codex + ComfyUI + gateway link

Use the link command when Codex needs to turn the current conversation/project state into both a ComfyUI canvas bundle and a gateway render queue item:

```bash
python3 src/link_pipeline.py status
python3 src/link_pipeline.py prepare --shot s01 --stage shot --model-profile cheap-test --queue
python3 src/link_pipeline.py prepare --shot s01 --stage shot --model-profile cheap-test --send-comfyui
```

`prepare` writes a linked package under `jobs/linked/`:

- `manifest.json` and per-job JSON files for Codex/task state
- `workflows/*.json`, `comfyui_canvas_bundle.json`, and `comfyui_visual_workflow.json` for ComfyUI visualization
- `gateway_preview.json` for the exact model gateway payload preview
- one queue JSON under `jobs/queue/` when `--queue` is used
- `comfyui_submit_state.json` when `--send-comfyui` is used and a local ComfyUI endpoint is targeted

This does not start the worker and does not call paid models by itself.

For the current infinite-canvas prototype, import `comfyui_visual_workflow.json` into ComfyUI to inspect the project map. It is a visual planning graph made from note nodes. Gateway generation still starts from the queue/worker path, not by loading that visual graph.

ComfyUI Desktop local bridge:

```bash
python3 src/comfyui_bridge.py status
python3 src/comfyui_bridge.py install-workflow
```

`install-workflow` copies the latest visual workflow into:

- `/Users/a./ComfyUI-Installs/ComfyUI/ComfyUI/user/default/workflows/codex-shortdrama-project.json`
- `/Users/a./ComfyUI-Shared/input/codex-shortdrama/codex-shortdrama-project.json`

## Primary usage

The main daily interface is Codex dialogue. See `docs/codex_dialogue_flow.md` for the intended workflow: Codex expands ideas into characters, dialogue, and shots; ComfyUI acts as the visual canvas; gateway models generate image/video assets only when the user explicitly starts or reruns generation.

## Quick start

```bash
python3 src/engine.py plan --project project.yaml --characters characters.yaml --shots shots.yaml
python3 src/engine.py emit --project project.yaml --characters characters.yaml --shots shots.yaml --out jobs/generated
python3 src/engine.py dry-run --project project.yaml --characters characters.yaml --shots shots.yaml --out jobs/generated
python3 src/engine.py submit --project project.yaml --characters characters.yaml --shots shots.yaml --out jobs/generated --adapter placeholder
python3 src/engine.py preview-gateway --project project.yaml --characters characters.yaml --shots shots.yaml --out jobs/generated
python3 src/engine.py list-profiles --project project.yaml --characters characters.yaml --shots shots.yaml
python3 src/engine.py submit --project project.yaml --characters characters.yaml --shots shots.yaml --out jobs/generated --adapter model_gateway --only-job ep01_s01_keyframe --model-profile cheap-test
python3 src/engine.py poll --project project.yaml --characters characters.yaml --shots shots.yaml --out jobs/generated
python3 src/engine.py ping-gateway --project project.yaml --characters characters.yaml --shots shots.yaml
python3 src/engine.py search-models --project project.yaml --characters characters.yaml --shots shots.yaml --query gpt-image,happyhorse,kling,wan
```

## Queue worker

For image and video models that take longer than a terminal request, run the local queue worker from a persistent process:

```bash
python3 src/worker.py --queue-dir jobs/queue
```

Put a JSON job in `jobs/queue/`. The worker accepts only the existing engine fields: `id`, `adapter`, `model_profile`, `only_job`, `out`, `project`, `characters`, and `shots`. It moves completed jobs to `jobs/queue/completed/`, failures to `jobs/queue/failed/`, and writes the engine result plus `worker.log` under the job's `out` directory.

## Director workbench

The daily UI is a local director workbench. It keeps story direction, outline, characters, dialogue, shots, review notes, model choice, and queued renders together. It is intentionally separate from the ComfyUI node graph: use the workbench for creative iteration and ComfyUI for workflow-level tuning.

```bash
python3 src/workbench.py
```

Open `http://127.0.0.1:8765`. The workbench writes its durable state to `director_workspace.json` and keeps `project.yaml`, `characters.yaml`, and `shots.yaml` synchronized for the existing engine. The **Generate keyframe** and **Generate video** controls only create JSON jobs in `jobs/queue/`; they do not start a worker or call a paid model themselves.

When the gateway key is valid and you are ready to render, start the worker separately:

```bash
python3 src/worker.py --queue-dir jobs/queue
```

## Model gateway

The default gateway is configured for an OpenAI-compatible relay:

- Base URL: `https://llm-api.net/v1`
- Optional fallback URLs can be added as `fallback_base_urls` in `project.yaml`
- API key environment variable: `N1N_API_KEY`
- Default endpoint style: `/responses`
- Model choices live in `model_profiles.yaml`

Set real model ids in `model_profiles.yaml`. Use `model_profile` in `project.yaml` for the default, or override it per shot in `shots.yaml`.

Candidate n1n profiles have been added from the console announcements:

- `n1n-gpt-image`
- `n1n-gemini-image`
- `n1n-kling-video`
- `n1n-happyhorse-i2v`
- `n1n-happyhorse-t2v`
- `n1n-grok-video`
- `n1n-veo-fast`

Treat these as candidates until one real request/response is verified.

If a provider returns a task id before the asset is ready, run `poll` against the same `--out` directory. Successful gateway URLs or base64 results are saved to the job's `asset_target` under `assets/`.

The default profile uses the queryable `/responses` path. For a real test, submit only `ep01_s01_keyframe` first, then run `poll` against the same job directory if the provider returns a task id.
