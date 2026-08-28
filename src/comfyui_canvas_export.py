from __future__ import annotations

from typing import Any


COLORS = {
    "CodexDialogue": ("#23395d", "#dbeafe"),
    "ShotState": ("#3b3b1f", "#fef3c7"),
    "ComfyUICanvas": ("#1f3a2e", "#dcfce7"),
    "GatewayModelRequest": ("#3a2448", "#f3e8ff"),
    "AssetTarget": ("#422006", "#ffedd5"),
}


def build_comfyui_visual_workflow(canvas_bundle: dict[str, Any]) -> dict[str, Any]:
    """Create a ComfyUI UI-workflow made of note nodes for visual planning."""
    bundle_nodes = [node for node in canvas_bundle.get("nodes", []) if isinstance(node, dict)]
    bundle_edges = [edge for edge in canvas_bundle.get("edges", []) if isinstance(edge, dict)]
    positions = layout_positions(bundle_nodes)
    nodes = []
    for index, node in enumerate(bundle_nodes, start=1):
        node_type = str(node.get("type", "Note"))
        border, background = COLORS.get(node_type, ("#334155", "#f8fafc"))
        nodes.append(
            {
                "id": index,
                "type": "Note",
                "pos": positions.get(str(node.get("id")), [0, 0]),
                "size": note_size(node_type),
                "flags": {},
                "order": index - 1,
                "mode": 0,
                "inputs": [],
                "outputs": [],
                "properties": {
                    "codex_node_id": node.get("id"),
                    "codex_node_type": node_type,
                    "Node name for S&R": "Note",
                },
                "widgets_values": [note_text(node, bundle_edges)],
                "color": border,
                "bgcolor": background,
            }
        )
    return {
        "last_node_id": len(nodes),
        "last_link_id": 0,
        "nodes": nodes,
        "links": [],
        "groups": build_groups(canvas_bundle, bundle_nodes, positions),
        "config": {},
        "extra": {
            "ds": {"scale": 0.75, "offset": [120, 100]},
            "codex_canvas": {
                "kind": canvas_bundle.get("kind"),
                "project": canvas_bundle.get("project", {}),
                "edges": bundle_edges,
            },
        },
        "version": 0.4,
    }


def layout_positions(nodes: list[dict[str, Any]]) -> dict[str, list[int]]:
    shot_rows: dict[str, int] = {}
    next_row = 0
    positions: dict[str, list[int]] = {}
    for node in nodes:
        node_id = str(node.get("id"))
        node_type = str(node.get("type"))
        shot_id = extract_shot_id(node)
        if node_type == "CodexDialogue":
            positions[node_id] = [-420, 0]
            continue
        if shot_id not in shot_rows:
            shot_rows[shot_id] = next_row
            next_row += 1
        row = shot_rows[shot_id]
        y = row * 360
        x = {
            "ShotState": 0,
            "ComfyUICanvas": 420,
            "GatewayModelRequest": 880,
            "AssetTarget": 1340,
        }.get(node_type, 0)
        if node_type == "ComfyUICanvas":
            x += 0 if str(node.get("stage")) in {"image", "keyframe"} else 40
            y += 0 if str(node.get("stage")) in {"image", "keyframe"} else 170
        if node_type == "GatewayModelRequest":
            y += 0 if "keyframe" in node_id or "image" in node_id else 170
        if node_type == "AssetTarget":
            y += 0 if "keyframe" in node_id or "image" in node_id else 170
        positions[node_id] = [x, y]
    return positions


def build_groups(canvas_bundle: dict[str, Any], nodes: list[dict[str, Any]], positions: dict[str, list[int]]) -> list[dict[str, Any]]:
    project = canvas_bundle.get("project", {})
    groups = [
        {
            "title": f"Codex Project: {project.get('name', 'untitled')}",
            "bounding": [-520, -90, 2300, max(360, len(nodes) * 80)],
            "color": "#94a3b8",
            "font_size": 24,
        }
    ]
    shots = sorted({extract_shot_id(node) for node in nodes if extract_shot_id(node) != "project"})
    for shot in shots:
        ys = [pos[1] for node_id, pos in positions.items() if shot in node_id]
        y = min(ys) if ys else 0
        groups.append(
            {
                "title": f"Shot {shot}",
                "bounding": [-40, y - 50, 1780, 310],
                "color": "#64748b",
                "font_size": 18,
            }
        )
    return groups


def extract_shot_id(node: dict[str, Any]) -> str:
    node_id = str(node.get("id", ""))
    if node_id.startswith("shot:"):
        return node_id.split(":", 1)[1]
    for part in node_id.replace(":", "_").split("_"):
        if part.startswith("s") and part[1:].isdigit():
            return part
    return "project"


def note_size(node_type: str) -> list[int]:
    if node_type == "CodexDialogue":
        return [320, 150]
    if node_type == "ShotState":
        return [340, 190]
    if node_type == "ComfyUICanvas":
        return [390, 170]
    if node_type == "GatewayModelRequest":
        return [390, 170]
    return [340, 130]


def note_text(node: dict[str, Any], edges: list[dict[str, Any]]) -> str:
    node_id = str(node.get("id"))
    lines = [
        str(node.get("label") or node_id),
        f"type: {node.get('type')}",
    ]
    for key in ("scene", "action", "emotion", "stage", "model_profile", "model", "endpoint", "output_type"):
        value = node.get(key)
        if value not in (None, "", []):
            lines.append(f"{key}: {value}")
    workflow = node.get("workflow")
    if isinstance(workflow, dict):
        bindings = workflow.get("bindings", {})
        if isinstance(bindings, dict):
            prompt = bindings.get("prompt") or bindings.get("motion_prompt")
            target = bindings.get("asset_target")
            if prompt:
                lines.append(f"prompt: {prompt}")
            if target:
                lines.append(f"asset_target: {target}")
    preview = node.get("preview")
    if isinstance(preview, dict):
        url = preview.get("url")
        if url:
            lines.append(f"url: {url}")
    outgoing = [edge for edge in edges if edge.get("from") == node_id]
    if outgoing:
        lines.append("next: " + " | ".join(f"{edge.get('to')} ({edge.get('label')})" for edge in outgoing))
    return "\n".join(lines)
