from __future__ import annotations

import json
import math
import os
import re
import shutil
import stat
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from .workers import build_scene_project
from .spatial import SpatialEngine
from .spatial.export import export_scene, validate_glb
from .skills import Skill, SkillRegistry

SYSTEM_PROMPT = """You are JARVIS, the director of a CPU-first Android production worker swarm.
You do not pretend to control Android apps unless a registered tool does so. You can delegate safe tasks to local workers.
Available tools:
- list_workspace: no arguments; list files and folders in the JARVIS worker workspace.
- read_text_file: {\"name\":\"relative/path\"}; read a small text file in the workspace.
- create_text_file: {\"name\":\"file.txt\",\"content\":\"...\"}; create a NEW text file. Existing files require user approval to overwrite.
- create_blender_scene: {\"name\":\"anime_lab\",\"description\":\"...\"}; creates a Blender Python build script and OBJ/MTL preview.
- create_spatial_scene: {\"name\":\"anime_lab\",\"description\":\"...\",\"objects\":[{\"name\":\"Desk\",\"type\":\"cube|sphere|cylinder|capsule|plane\",\"position\":[0,0,0],\"size\":[1,1,1],\"color\":[0.4,0.6,0.8,1]}]}; creates an editable local Spatial Forge scene and exports a GLB without cloud inference. Provide up to 32 well-spaced objects when you can plan a custom layout; otherwise omit objects to use a procedural preset.
- delete_file: {\"name\":\"relative/path\"}; always asks user approval before deletion.
- run_blender_project: {\"name\":\"project-folder\"}; always asks user approval. Only works if a Blender executable is available to the Termux worker.
Return ONLY a JSON object: {\"reply\":\"short natural language response\",\"actions\":[{\"tool\":\"tool_name\",\"arguments\":{}}]}.
Use an empty actions array when no tool is needed. Never return shell commands, Python code, arbitrary scripts, URLs to download, or tools not listed above. Never request destructive action without explaining why. For a scene request, call both create_blender_scene and create_spatial_scene when available. For a request involving a person's photo, explain that the current procedural scene worker only creates a placeholder and does not reconstruct identity from the photo yet.
"""

SCENE_CREATION_VERBS = ("create", "build", "make", "generate", "construct")
SCENE_CREATION_NOUNS = (
    "scene", "lab", "laboratory", "room", "environment", "studio", "workshop",
    "house", "home", "building", "cabin", "cottage", "villa", "bungalow", "tower",
)
HOUSE_SCENE_WORDS = ("house", "home", "building", "cabin", "cottage", "villa", "bungalow")
SUPPORTED_SCENE_WORDS = HOUSE_SCENE_WORDS + (
    "scene", "lab", "laboratory", "science", "research", "bedroom", "sleep", "bed",
    "workshop", "garage", "maker", "studio", "room", "environment", "office", "kitchen",
)
UNSUPPORTED_SCENE_WORDS = (
    "spaceship", "spacecraft", "rocket", "car", "vehicle", "dragon", "castle",
    "skyscraper", "airplane", "boat", "robot", "dinosaur", "planet",
)
HOUSE_MATERIAL_STYLES = {
    "brick": ([0.62, 0.30, 0.22, 1.0], [0.68, 0.34, 0.24, 1.0], [0.24, 0.20, 0.19, 1.0]),
    "timber": ([0.60, 0.40, 0.22, 1.0], [0.72, 0.52, 0.32, 1.0], [0.30, 0.16, 0.10, 1.0]),
    "wood": ([0.60, 0.40, 0.22, 1.0], [0.72, 0.52, 0.32, 1.0], [0.30, 0.16, 0.10, 1.0]),
    "modern": ([0.80, 0.82, 0.84, 1.0], [0.92, 0.93, 0.92, 1.0], [0.20, 0.21, 0.23, 1.0]),
    "stone": ([0.60, 0.60, 0.58, 1.0], [0.76, 0.74, 0.68, 1.0], [0.30, 0.28, 0.27, 1.0]),
}


def _house_dimension_scale(description: str) -> tuple[float, float]:
    """Parse an explicit width-by-depth footprint or size adjective for house presets."""
    lower = description.lower()
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:m|meters?)?\s*(?:x|×|by)\s*(\d+(?:\.\d+)?)", description)
    if match:
        width, depth = float(match.group(1)), float(match.group(2))
        if not (2.0 <= width <= 20.0 and 2.0 <= depth <= 20.0):
            raise ValueError("House footprint must be between 2 and 20 meters on each side")
        return width / 8.0, depth / 6.0
    if re.search(r"\b(small|compact|tiny|little)\b", lower):
        return 0.75, 0.75
    if re.search(r"\b(large|big|spacious|huge|giant)\b", lower):
        return 1.3, 1.3
    return 1.0, 1.0


def _adapt_house_specs(specs: list[tuple], description: str) -> list[tuple]:
    lower = description.lower()
    sx, sz = _house_dimension_scale(description)
    style = next((HOUSE_MATERIAL_STYLES[name] for name in HOUSE_MATERIAL_STYLES
                  if re.search(rf"\b{name}\b", lower)), None)
    adapted = []
    for spec in specs:
        name, kind, position, size, color = spec[:5]
        rotation = spec[5] if len(spec) == 6 else [0, 0, 0]
        if style is not None:
            if "Roof" in name or "Chimney" in name or "GarageDoor" in name:
                color = style[2]
            elif ("Wall" in name or "Gable" in name or "Foundation" in name
                  or "Partition" in name or "Garage" in name):
                color = style[0] if ("Ground" in name or "Left" in name or "Right" in name
                                     or "Partition" in name or "Garage" in name) else style[1]
            elif "Slab" in name:
                color = style[2]
        position = [round(position[0] * sx, 4), position[1], round(position[2] * sz, 4)]
        size = [round(size[0] * sx, 4), size[1], round(size[2] * sz, 4)]
        adapted.append((name, kind, position, size, list(color), rotation) if len(spec) == 6
                       else (name, kind, position, size, list(color)))
    return adapted


def is_scene_creation_request(message: str) -> bool:
    """Single source of truth for natural-language scene construction routing."""
    lower = str(message or "").lower()
    return (any(word in lower for word in SCENE_CREATION_VERBS)
            and any(word in lower for word in SCENE_CREATION_NOUNS))


class AgentConfigRequest(BaseModel):
    local_base_url: str = Field(default="http://127.0.0.1:8080/v1", max_length=300)
    local_model: str = Field(default="", max_length=200)
    model_routes: dict[str, str] = Field(default_factory=dict)
    remote_base_url: str = Field(default="https://api.openai.com/v1", max_length=300)
    remote_model: str = Field(default="gpt-4o-mini", max_length=200)
    remote_api_key: str | None = Field(default=None, max_length=500)
    clear_remote_key: bool = False

class AgentChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[dict[str, str]] = Field(default_factory=list, max_length=20)

class ApprovalRequest(BaseModel):
    approved: bool


CONFIG_ROOT = Path(os.environ.get("JARVIS_CONFIG_HOME", Path.home() / ".config" / "jarvis-sandbox")).resolve()
MODEL_ROUTE_TYPES = {"chat", "scene", "review"}


def normalize_model_routes(value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or len(value) > len(MODEL_ROUTE_TYPES):
        raise ValueError("Model routes must be an object with at most three task types")
    normalized = {}
    for task_type, model_id in value.items():
        if (task_type not in MODEL_ROUTE_TYPES or not isinstance(model_id, str)
                or len(model_id) > 200 or any(ord(character) < 32 or ord(character) == 127 for character in model_id)):
            raise ValueError("Model routes support chat, scene, and review model IDs up to 200 characters")
        model_id = model_id.strip()
        if model_id:
            normalized[task_type] = model_id
    return normalized


def routed_model(config: dict[str, Any], task_type: str) -> str:
    routes = normalize_model_routes(config.get("model_routes", {}))
    return routes.get(task_type, str(config.get("local_model", "")).strip())


def config_path(root: Path) -> Path:
    # Keep provider credentials in Termux private home, never in shared Downloads.
    CONFIG_ROOT.mkdir(parents=True, exist_ok=True)
    return CONFIG_ROOT / "agent-settings.json"


def load_config(root: Path) -> dict[str, Any]:
    defaults = {
        "local_base_url": os.environ.get("JARVIS_LOCAL_LLM_BASE_URL", "http://127.0.0.1:8080/v1"),
        "local_model": os.environ.get("JARVIS_LOCAL_LLM_MODEL", ""),
        "model_routes": {},
        "remote_base_url": os.environ.get("JARVIS_REMOTE_LLM_BASE_URL", "https://api.openai.com/v1"),
        "remote_model": os.environ.get("JARVIS_REMOTE_LLM_MODEL", "gpt-4o-mini"),
        "remote_api_key": os.environ.get("JARVIS_REMOTE_LLM_API_KEY", ""),
    }
    try:
        saved = json.loads(config_path(root).read_text(encoding="utf-8"))
        for key in ("local_base_url", "local_model"):
            if key in saved:
                defaults[key] = str(saved[key])
        defaults["model_routes"] = normalize_model_routes(saved.get("model_routes", {}))
    except (OSError, ValueError, TypeError):
        pass
    # Never load a saved remote key in the local-only distribution.
    defaults["remote_base_url"] = ""
    defaults["remote_model"] = ""
    defaults["remote_api_key"] = ""
    return defaults


def save_config(root: Path, config: dict[str, Any]) -> None:
    path = config_path(root)
    local_only = {
        "local_base_url": str(config.get("local_base_url", "")),
        "local_model": str(config.get("local_model", "")),
        "model_routes": normalize_model_routes(config.get("model_routes", {})),
        "remote_base_url": "",
        "remote_model": "",
        "remote_api_key": "",
    }
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(local_only, indent=2))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            temporary.chmod(stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def public_config(config: dict[str, Any]) -> dict[str, Any]:
    routes = normalize_model_routes(config.get("model_routes", {}))
    return {
        "local_base_url": config["local_base_url"],
        "local_model": config["local_model"],
        "model_routes": routes,
        "remote_base_url": "",
        "remote_model": "",
        "local_configured": bool(config["local_base_url"] and (config["local_model"] or routes)),
        "remote_configured": False,
        "remote_key_set": False,
        "strategy": "local-only; deterministic fallback when no local model is configured",
    }


def _chat_url(base: str) -> str:
    base = validate_local_model_url(base).rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


MAX_MODEL_RESPONSE_BYTES = 1024 * 1024
_MODEL_INFERENCE_SLOT = threading.BoundedSemaphore(1)
MODEL_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string", "maxLength": 4000},
        "actions": {
            "type": "array", "maxItems": 5,
            "items": {
                "type": "object",
                "properties": {
                    "tool": {"type": "string", "maxLength": 80},
                    "arguments": {"type": "object", "maxProperties": 16},
                },
                "required": ["tool", "arguments"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["reply", "actions"],
    "additionalProperties": False,
}


def validate_local_model_url(base: str) -> str:
    """Allow model traffic only to a loopback server on the same device."""
    candidate = (base or "").strip().rstrip("/")
    try:
        parsed = urlsplit(candidate)
        hostname = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        raise ValueError("Local model URL is invalid")
    if (parsed.scheme not in {"http", "https"}
            or hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise ValueError("Local model URL must target the same device (localhost or loopback)")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Local model URL port is invalid")
    return candidate


async def call_model(base: str, model: str, api_key: str, messages: list[dict[str, str]],
                     transport: httpx.AsyncBaseTransport | None = None) -> str:
    """Call an OpenAI-compatible local inference server (for example llama.cpp)."""
    if not _MODEL_INFERENCE_SLOT.acquire(blocking=False):
        raise RuntimeError("Local model is busy; this request was not queued")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": model, "messages": messages, "temperature": 0.2,
        "max_tokens": 512,
        "response_format": {"type": "json_schema", "schema": MODEL_RESPONSE_SCHEMA},
    }
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(75.0, connect=8.0), follow_redirects=False, transport=transport
        ) as client:
            async with client.stream("POST", _chat_url(base), headers=headers, json=payload) as response:
                response.raise_for_status()
                chunks = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(chunks) + len(chunk) > MAX_MODEL_RESPONSE_BYTES:
                        raise ValueError("Local model response exceeded the 1 MiB limit")
                    chunks.extend(chunk)
                data = json.loads(chunks)
        return str(data["choices"][0]["message"].get("content") or "")
    finally:
        _MODEL_INFERENCE_SLOT.release()


def parse_plan(content: str) -> dict[str, Any]:
    text = content.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {"reply": content[:4000], "actions": []}


def safe_workspace_path(root: Path, name: str) -> Path:
    if Path(name).name == "agent-settings.json":
        raise HTTPException(403, "Private agent credentials are not available to AI tools.")
    candidate = (root / name).resolve()
    if candidate != root.resolve() and root.resolve() not in candidate.parents:
        raise HTTPException(400, "Path escapes the JARVIS workspace.")
    if candidate == root.resolve():
        raise HTTPException(400, "Workspace root is not a file.")
    return candidate


def pending_dir(root: Path) -> Path:
    p = root / "approvals"
    p.mkdir(parents=True, exist_ok=True)
    return p


def queue_approval(root: Path, action: str, arguments: dict[str, Any], reason: str) -> dict[str, Any]:
    approval_id = str(uuid.uuid4())
    row = {"approval_id": approval_id, "action": action, "arguments": arguments,
           "reason": reason, "status": "pending", "created_at": int(time.time())}
    (pending_dir(root) / f"{approval_id}.json").write_text(json.dumps(row, indent=2), encoding="utf-8")
    return row


def list_approvals(root: Path) -> list[dict[str, Any]]:
    rows = []
    for path in pending_dir(root).glob("*.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            if row.get("status") == "pending":
                rows.append(row)
        except Exception:
            continue
    return sorted(rows, key=lambda x: x.get("created_at", 0), reverse=True)


def run_approved_action(root: Path, action: str, args: dict[str, Any]) -> dict[str, Any]:
    if action == "delete_file":
        target = safe_workspace_path(root, str(args.get("name", "")))
        if not target.is_file():
            raise HTTPException(404, "File not found or not a regular file.")
        target.unlink()
        return {"ok": True, "result": f"Deleted {target.name}"}
    if action == "overwrite_text_file":
        target = safe_workspace_path(root, str(args.get("name", "")))
        if target.is_dir():
            raise HTTPException(400, "Cannot overwrite a directory.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(args.get("content", "")), encoding="utf-8")
        return {"ok": True, "result": f"Updated {target.relative_to(root)}"}
    if action == "run_blender_project":
        blender = os.environ.get("JARVIS_BLENDER_BIN") or shutil.which("blender")
        if not blender:
            return {"ok": False, "result": "No Blender command-line executable is available in Termux. The generated OBJ and Blender Python script are ready for import/open in the Android Blender app, but this worker cannot control that app directly."}
        project = safe_workspace_path(root, str(args.get("name", "")))
        script = (project / "scene.py").resolve()
        if project not in script.parents or not script.is_file():
            raise HTTPException(404, "Generated scene.py not found in that project.")
        result = subprocess.run([blender, "--background", "--python", str(script)], cwd=str(project),
                                capture_output=True, text=True, timeout=300, check=False)
        return {"ok": result.returncode == 0, "result": (result.stdout + "\n" + result.stderr)[-5000:],
                "return_code": result.returncode}
    raise HTTPException(400, "Unsupported approved action.")



_COUNT_WORDS = {
    "one": 1, "single": 1, "two": 2, "double": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
MAX_STOREYS = 6
MAX_ROOMS = 8


def _parse_count(lower: str, nouns: str) -> int | None:
    words = "|".join(_COUNT_WORDS)
    match = re.search(rf"\b(\d+|{words})\s*[-\s]?\s*(?:{nouns})\b", lower)
    if not match:
        return None
    token = match.group(1)
    return int(token) if token.isdigit() else _COUNT_WORDS[token]


def _room_partition_specs(rooms: int, color: list[float], prefix: str = "",
                          bottom: float = 0.2, top: float = 2.6) -> list[tuple]:
    """Interior partition walls with centered doorway gaps, scaled later with the house."""
    if rooms <= 1:
        return []
    height = round(max(0.2, top - bottom), 4)
    center = round((top + bottom) / 2.0, 4)
    specs: list[tuple] = []
    depth = 6.0
    gap = 1.0
    segment = (depth - gap) / 2.0
    for index in range(1, rooms):
        x = -4.0 + index * (8.0 / rooms)
        specs.append((f"{prefix}RoomPartition{index}Back", "cube",
                      [x, center, -3.0 + segment / 2.0], [0.08, height, segment], list(color)))
        specs.append((f"{prefix}RoomPartition{index}Front", "cube",
                      [x, center, 3.0 - segment / 2.0], [0.08, height, segment], list(color)))
    return specs


def _house_specs(floors: int, rooms: int, wood_color: list[float], metal_color: list[float],
                 lower_color: list[float], upper_color: list[float], roof_color: list[float],
                 brick_color: list[float], glass_color: list[float], door_color: list[float],
                 stone_color: list[float]) -> list[tuple]:
    if floors == 1:
        specs = [
            ("Foundation", "cube", [0, 0.05, 0], [4.2, 0.15, 3.2], stone_color),
            ("Floor", "plane", [0, 0.2, 0], [4.0, 0.1, 3.0], wood_color),
            ("BackWall", "cube", [0, 1.8, -3.0], [4.0, 1.6, 0.1], lower_color),
            ("LeftWall", "cube", [-4.0, 1.8, 0], [0.1, 1.6, 3.0], lower_color),
            ("RightWall", "cube", [4.0, 1.8, 0], [0.1, 1.6, 3.0], lower_color),
            ("FrontWallLeft", "cube", [-2.5, 1.8, 3.0], [1.5, 1.6, 0.1], lower_color),
            ("FrontWallRight", "cube", [2.5, 1.8, 3.0], [1.5, 1.6, 0.1], lower_color),
            ("DoorHeader", "cube", [0, 2.85, 3.0], [1.0, 0.55, 0.1], lower_color),
            ("FrontDoor", "cube", [0, 1.25, 3.06], [0.85, 1.05, 0.08], door_color),
            ("DoorHandle", "sphere", [0.55, 1.25, 3.16], [0.08, 0.08, 0.08], metal_color),
            ("PorchStep", "cube", [0, 0.15, 3.65], [1.1, 0.15, 0.5], stone_color),
            ("WindowFrontLeft", "cube", [-2.5, 2.1, 3.12], [0.65, 0.55, 0.05], glass_color),
            ("WindowFrontRight", "cube", [2.5, 2.1, 3.12], [0.65, 0.55, 0.05], glass_color),
            ("WindowBack", "cube", [-1.6, 2.1, -3.12], [0.8, 0.55, 0.05], glass_color),
            ("WindowSideLeft", "cube", [-4.12, 2.1, 0], [0.05, 0.55, 0.8], glass_color),
            ("WindowSideRight", "cube", [4.12, 2.1, 0], [0.05, 0.55, 0.8], glass_color),
            ("GableFront", "cube", [0, 3.62, 3.0], [1.1, 0.38, 0.1], upper_color),
            ("GableBack", "cube", [0, 3.62, -3.0], [1.1, 0.38, 0.1], upper_color),
            ("RoofLeft", "cube", [-2.2, 4.1, 0], [2.5, 0.12, 3.5], roof_color, [0, 0, 35]),
            ("RoofRight", "cube", [2.2, 4.1, 0], [2.5, 0.12, 3.5], roof_color, [0, 0, -35]),
            ("Chimney", "cube", [2.4, 4.5, -1.1], [0.35, 0.9, 0.35], brick_color),
            ("ChimneyCap", "cube", [2.4, 5.45, -1.1], [0.45, 0.1, 0.45], stone_color),
            ("PorchLight", "sphere", [0.95, 2.45, 3.16], [0.1, 0.14, 0.1], [0.98, 0.82, 0.42, 1.0]),
        ]
        return specs + _room_partition_specs(rooms, lower_color, bottom=0.2, top=2.6)

    story_height = 2.9
    slab_height = 0.16
    step = story_height + 0.18
    specs = [
        ("Foundation", "cube", [0, 0.05, 0], [4.2, 0.15, 3.2], stone_color),
        ("GroundFloor", "plane", [0, 0.2, 0], [4.0, 0.1, 3.0], wood_color),
    ]
    top = 0.2
    for floor in range(floors):
        bottom = round(0.2 + floor * step, 4)
        center = round(bottom + story_height / 2.0, 4)
        top = round(bottom + story_height, 4)
        prefix = "Ground" if floor == 0 else ("Upper" if floor == floors - 1 else f"Level{floor}")
        color = lower_color if floor == 0 else upper_color
        if floor > 0:
            specs.append((f"{prefix}FloorSlab", "cube", [0, round(bottom - 0.09, 4), 0],
                          [4.2, slab_height, 3.2], stone_color))
            specs.append((f"{prefix}Floor", "plane", [0, round(bottom + 0.02, 4), 0],
                          [4.0, 0.08, 3.0], wood_color))
        specs.append((f"{prefix}BackWall", "cube", [0, center, -3.0],
                      [4.0, story_height, 0.1], color))
        specs.append((f"{prefix}LeftWall", "cube", [-4.0, center, 0],
                      [0.1, story_height, 3.0], color))
        specs.append((f"{prefix}RightWall", "cube", [4.0, center, 0],
                      [0.1, story_height, 3.0], color))
        if floor == 0:
            specs.extend([
                (f"{prefix}FrontWallLeft", "cube", [-2.5, center, 3.0], [1.5, story_height, 0.1], color),
                (f"{prefix}FrontWallRight", "cube", [2.5, center, 3.0], [1.5, story_height, 0.1], color),
                ("DoorHeader", "cube", [0, round(bottom + story_height - 0.25, 4), 3.0], [1.0, 0.5, 0.1], color),
                ("FrontDoor", "cube", [0, round(bottom + 1.05, 4), 3.06], [0.85, 1.0, 0.08], door_color),
                ("DoorHandle", "sphere", [0.55, round(bottom + 1.05, 4), 3.16], [0.08, 0.08, 0.08], metal_color),
                ("PorchStep", "cube", [0, 0.15, 3.65], [1.1, 0.15, 0.5], stone_color),
                (f"{prefix}WindowFrontLeft", "cube", [-2.5, round(bottom + 1.7, 4), 3.12], [0.65, 0.55, 0.05], glass_color),
                (f"{prefix}WindowFrontRight", "cube", [2.5, round(bottom + 1.7, 4), 3.12], [0.65, 0.55, 0.05], glass_color),
                (f"{prefix}WindowSideLeft", "cube", [-4.12, round(bottom + 1.7, 4), 0], [0.05, 0.55, 0.8], glass_color),
                (f"{prefix}WindowSideRight", "cube", [4.12, round(bottom + 1.7, 4), 0], [0.05, 0.55, 0.8], glass_color),
            ])
        else:
            specs.append((f"{prefix}FrontWall", "cube", [0, center, 3.0], [4.0, story_height, 0.1], color))
            specs.extend([
                (f"{prefix}WindowFrontLeft", "cube", [-1.3, round(bottom + 1.55, 4), 3.12], [0.75, 0.6, 0.05], glass_color),
                (f"{prefix}WindowFrontRight", "cube", [1.3, round(bottom + 1.55, 4), 3.12], [0.75, 0.6, 0.05], glass_color),
                (f"{prefix}WindowBack", "cube", [0.0, round(bottom + 1.55, 4), -3.12], [0.9, 0.6, 0.05], glass_color),
                (f"{prefix}WindowSideLeft", "cube", [-4.12, round(bottom + 1.55, 4), 0], [0.05, 0.6, 0.85], glass_color),
                (f"{prefix}WindowSideRight", "cube", [4.12, round(bottom + 1.55, 4), 0], [0.05, 0.6, 0.85], glass_color),
            ])
        if floor == floors - 1:
            specs.extend([
                (f"{prefix}Door", "cube", [0, round(bottom + 1.15, 4), 3.1], [0.8, 1.15, 0.07], door_color),
                ("BalconyDeck", "cube", [0, round(bottom - 0.09, 4), 3.4], [1.8, 0.12, 0.8], stone_color),
                ("BalconyRailLeft", "cube", [-0.86, round(bottom + 0.42, 4), 3.76], [0.06, 0.7, 0.06], metal_color),
                ("BalconyRailRight", "cube", [0.86, round(bottom + 0.42, 4), 3.76], [0.06, 0.7, 0.06], metal_color),
                ("BalconyRailTop", "cube", [0, round(bottom + 0.77, 4), 3.76], [1.78, 0.06, 0.06], metal_color),
                (f"{prefix}PorchLight", "sphere", [0.95, round(bottom + 1.9, 4), 3.16], [0.1, 0.14, 0.1], [0.98, 0.82, 0.42, 1.0]),
            ])
        specs.extend(_room_partition_specs(
            rooms, color, prefix="" if floor == 0 else prefix,
            bottom=bottom, top=round(bottom + story_height, 4),
        ))
    specs.extend([
        ("GableFront", "cube", [0, round(top + 0.2, 4), 3.0], [1.2, 0.45, 0.1], upper_color),
        ("GableBack", "cube", [0, round(top + 0.2, 4), -3.0], [1.2, 0.45, 0.1], upper_color),
        ("RoofLeft", "cube", [-2.2, round(top + 0.65, 4), 0], [2.5, 0.12, 3.5], roof_color, [0, 0, 35]),
        ("RoofRight", "cube", [2.2, round(top + 0.65, 4), 0], [2.5, 0.12, 3.5], roof_color, [0, 0, -35]),
        ("Chimney", "cube", [2.4, round(top + 1.2, 4), -1.1], [0.35, 1.0, 0.35], brick_color),
        ("ChimneyCap", "cube", [2.4, round(top + 1.75, 4), -1.1], [0.45, 0.1, 0.45], stone_color),
    ])
    return specs


def _garage_specs(stone_color: list[float], wood_color: list[float], lower_color: list[float],
                  roof_color: list[float], door_color: list[float]) -> list[tuple]:
    """Attached single-storey garage extension for house presets."""
    return [
        ("GarageFoundation", "cube", [6.2, 0.05, 0], [4.2, 0.15, 5.2], stone_color),
        ("GarageFloor", "plane", [6.2, 0.2, 0], [4.0, 0.1, 4.8], wood_color),
        ("GarageBackWall", "cube", [6.2, 1.8, -2.5], [4.0, 1.6, 0.1], lower_color),
        ("GarageLeftWall", "cube", [4.25, 1.8, 0], [0.1, 1.6, 5.0], lower_color),
        ("GarageRightWall", "cube", [8.15, 1.8, 0], [0.1, 1.6, 5.0], lower_color),
        ("GarageFrontHeader", "cube", [6.2, 2.5, 2.5], [4.0, 0.2, 0.1], lower_color),
        ("GarageDoor", "cube", [6.2, 1.3, 2.56], [3.2, 1.3, 0.08], door_color),
        ("GarageRoof", "cube", [6.2, 2.7, 0], [4.5, 0.12, 5.3], roof_color),
        ("GarageLight", "cube", [6.2, 2.25, 2.58], [0.45, 0.08, 0.08], [0.98, 0.82, 0.42, 1.0]),
    ]


def _parse_simple_arrangement(lower: str) -> list[tuple] | None:
    """Deterministic custom primitive layouts described in plain language."""
    match = re.search(
        r"\b(?:arrange|place|layout|lay out|create)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+"
        r"(cubes?|boxes?|spheres?|balls?|cylinders?)\b", lower)
    if not match:
        return None
    token = match.group(1)
    count = int(token) if token.isdigit() else _COUNT_WORDS[token]
    if not 1 <= count <= 32:
        raise ValueError("Custom arrangements support 1 to 32 primitives")
    noun = match.group(2)
    if noun.startswith(("cube", "box")):
        kind, scale = "cube", [0.5, 0.5, 0.5]
    elif noun.startswith(("sphere", "ball")):
        kind, scale = "sphere", [0.5, 0.5, 0.5]
    else:
        kind, scale = "cylinder", [0.35, 0.5, 0.35]
    palette = [
        [0.62, 0.42, 0.24, 1.0], [0.26, 0.52, 0.74, 1.0], [0.72, 0.36, 0.28, 1.0],
        [0.36, 0.62, 0.42, 1.0], [0.66, 0.58, 0.36, 1.0], [0.44, 0.38, 0.68, 1.0],
    ]
    spacing = 1.8
    specs: list[tuple] = []
    if "stack" in lower or "tower" in lower:
        height = scale[1] * 2.0 + 0.15
        for index in range(count):
            specs.append((f"StackPart{index + 1}", kind, [0.0, round(scale[1] + index * height, 4), 0.0],
                          list(scale), list(palette[index % len(palette)])))
    elif "grid" in lower or "square" in lower:
        cols = math.ceil(math.sqrt(count))
        rows = math.ceil(count / cols)
        for index in range(count):
            col, row = index % cols, index // cols
            specs.append((f"GridPart{index + 1}", kind,
                          [round((col - (cols - 1) / 2.0) * spacing, 4), scale[1],
                           round((row - (rows - 1) / 2.0) * spacing, 4)],
                          list(scale), list(palette[index % len(palette)])))
    else:
        for index in range(count):
            specs.append((f"RowPart{index + 1}", kind,
                          [round((index - (count - 1) / 2.0) * spacing, 4), scale[1], 0.0],
                          list(scale), list(palette[index % len(palette)])))
    return specs


def _normalize_custom_objects(objects: Any) -> list[dict[str, Any]]:
    if not isinstance(objects, list):
        raise ValueError("Custom scene objects must be a list")
    if len(objects) > 32:
        raise ValueError("Custom scene layout is limited to 32 objects")
    allowed_types = {"cube", "sphere", "cylinder", "capsule", "plane"}

    def finite_vector(value, label, low, high, absolute=False):
        if not isinstance(value, (list, tuple)) or len(value) != 3:
            raise ValueError(f"Invalid custom object {label}")
        result = []
        for component in value:
            if isinstance(component, bool):
                raise ValueError(f"Invalid custom object {label}")
            try:
                number = float(component)
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"Invalid custom object {label}")
            if not math.isfinite(number):
                raise ValueError(f"Invalid custom object {label}")
            if absolute:
                number = abs(number)
            result.append(max(low, min(high, number)))
        return result

    if not objects:
        raise ValueError("Custom scene layout must contain at least one object")
    normalized = []
    raw_names: list[str] = []
    raw_parents: list[Any] = []
    for index, item in enumerate(objects):
        if not isinstance(item, dict):
            raise ValueError("Each custom scene object must be an object")
        kind = str(item.get("type", "cube")).lower()
        if kind not in allowed_types:
            raise ValueError(f"Unsupported custom primitive type: {kind}")
        object_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(item.get("name") or f"Part_{index+1}")).strip("_")[:40] or f"Part_{index+1}"
        raw_names.append(object_name)
        raw_parents.append(item.get("parent"))
        position = finite_vector(item.get("position", [0, 0, 0]), "position", -50, 50)
        size = finite_vector(item.get("size", [0.25, 0.25, 0.25]), "size", 0.01, 10, absolute=True)
        rotation = finite_vector(item.get("rotation", [0, 0, 0]), "rotation", -360, 360)
        color = item.get("color", [0.65, 0.72, 0.82, 1.0])
        if not isinstance(color, (list, tuple)) or len(color) not in (3, 4):
            raise ValueError("Invalid custom object color")
        channels = []
        for channel in color:
            if isinstance(channel, bool):
                raise ValueError("Invalid custom object color")
            try:
                channel = float(channel)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("Invalid custom object color")
            if not math.isfinite(channel):
                raise ValueError("Invalid custom object color")
            channels.append(max(0.0, min(1.0, channel)))
        if len(channels) == 3:
            channels.append(1.0)
        roughness = item.get("roughness", 0.58)
        if isinstance(roughness, bool):
            raise ValueError("Invalid custom object roughness")
        try:
            roughness = float(roughness)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Invalid custom object roughness")
        if not math.isfinite(roughness):
            raise ValueError("Invalid custom object roughness")
        normalized.append({
            "name": object_name, "type": kind, "position": position, "size": size,
            "color": channels, "rotation": rotation, "roughness": max(0.0, min(1.0, roughness)),
        })

    name_indexes: dict[str, list[int]] = {}
    for index, name in enumerate(raw_names):
        name_indexes.setdefault(name, []).append(index)
    parent_indexes: list[int | None] = [None] * len(normalized)
    for index, raw_parent in enumerate(raw_parents):
        if raw_parent is None:
            continue
        if not isinstance(raw_parent, str) or not raw_parent.strip():
            raise ValueError("Invalid custom object parent")
        candidate = re.sub(r"[^a-zA-Z0-9_-]+", "_", raw_parent.strip()).strip("_")[:40]
        matches = name_indexes.get(candidate, [])
        if not matches:
            raise ValueError(f"Custom object parent not found: {raw_parent}")
        if index in matches:
            raise ValueError("Custom object cannot be its own parent")
        if len(matches) > 1:
            raise ValueError(f"Ambiguous custom object parent reference: {raw_parent}")
        parent_indexes[index] = matches[0]

    # Emit parents before children while detecting cycles over object indices.
    order: list[int] = []
    state = [0] * len(normalized)

    def emit(index: int) -> None:
        if state[index] == 1:
            raise ValueError("Custom object parent hierarchy contains a cycle")
        if state[index] == 2:
            return
        state[index] = 1
        parent_index = parent_indexes[index]
        if parent_index is not None:
            emit(parent_index)
        state[index] = 2
        order.append(index)

    for index in range(len(normalized)):
        emit(index)
    ordered = []
    for index in order:
        item = normalized[index]
        parent_index = parent_indexes[index]
        if parent_index is not None:
            item["parent"] = raw_names[parent_index]
        ordered.append(item)
    return ordered


def plan_spatial_scene(description: str, objects: Any = None) -> dict[str, Any]:
    """Deterministic construction planner shared by direct builds and swarm agents."""
    description = str(description or "")
    lower = description.lower()
    floor_color = [0.10, 0.15, 0.22, 1.0]
    wall_color = [0.18, 0.24, 0.32, 1.0]
    wood_color = [0.42, 0.25, 0.14, 1.0]
    metal_color = [0.34, 0.42, 0.50, 1.0]
    screen_color = [0.10, 0.65, 0.88, 1.0]
    accent_color = [0.20, 0.85, 0.72, 1.0]

    if objects is not None:
        normalized_custom = _normalize_custom_objects(objects)
        if not normalized_custom:
            raise ValueError("Custom scene layout must contain at least one object")
        return {"preset": "custom_local_model_layout", "specs": normalized_custom, "description": description[:1000]}

    arranged = _parse_simple_arrangement(lower)
    if arranged is not None:
        return {
            "preset": "custom_arrangement", "description": description[:1000],
            "specs": [{"name": n, "type": t, "position": p, "size": s, "color": c,
                       "rotation": [0, 0, 0], "roughness": 0.58} for n, t, p, s, c in arranged],
        }

    house_requested = any(word in lower for word in HOUSE_SCENE_WORDS)
    floors = _parse_count(lower, "storeys?|stories|floors?|levels?") or 0
    if house_requested and any(phrase in lower for phrase in (
            "second floor", "upstairs", "multi-storey", "multi storey", "multi-story",
            "multi story", "two-storey", "two storey", "two-story", "two story",
            "2-storey", "2 storey", "2-story", "2 story", "double-storey",
            "double storey", "duplex")):
        floors = max(floors, 2)
    if house_requested and floors > MAX_STOREYS:
        raise ValueError(f"Buildings support 1 to {MAX_STOREYS} floors")
    rooms = _parse_count(lower, "rooms?|bedrooms?")
    if rooms is None:
        if re.search(r"\b(multiple|several|many|numerous)\s+(?:rooms?|bedrooms?)\b", lower):
            rooms = 3
        elif re.search(r"\b(?:rooms|bedrooms)\b", lower):
            rooms = 2
        else:
            rooms = 1
    if rooms > MAX_ROOMS:
        raise ValueError(f"Room layouts support 1 to {MAX_ROOMS} rooms")

    preset = ""
    specs: list[tuple] = []
    # A house request always takes precedence over incidental room/furniture terms
    # (for example "house with a garage or bedroom") just as it did before multi-preset routing.
    if house_requested:
        if re.search(r"\b(irregular|non[- ]?rectangular|l[- ]?shaped|u[- ]?shaped)\b", lower):
            raise ValueError("Unsupported building shape: irregular, L-shaped and other "
                             "non-rectangular layouts cannot be built procedurally")
        if floors >= 2:
            preset = "house_two_storey" if floors == 2 else f"house_{floors}_storey"
        else:
            preset = "house"
        stone_color = [0.52, 0.53, 0.54, 1.0]
        lower_color = [0.86, 0.82, 0.72, 1.0] if preset == "house" else [0.82, 0.78, 0.68, 1.0]
        upper_color = [0.90, 0.88, 0.82, 1.0]
        roof_color = [0.42, 0.16, 0.12, 1.0] if preset == "house" else [0.34, 0.14, 0.12, 1.0]
        brick_color = [0.55, 0.27, 0.20, 1.0]
        glass_color = [0.35, 0.68, 0.86, 0.78]
        door_color = [0.36, 0.20, 0.10, 1.0] if preset == "house" else [0.32, 0.18, 0.10, 1.0]
        specs = _house_specs(max(1, floors), rooms, wood_color, metal_color, lower_color,
                             upper_color, roof_color, brick_color, glass_color, door_color, stone_color)
        if re.search(r"\bgarages?\b", lower):
            specs = specs + _garage_specs(stone_color, wood_color, lower_color,
                                          roof_color, door_color)
        specs = _adapt_house_specs(specs, description)
    elif any(word in lower for word in ("lab", "laboratory", "science", "research")):
        preset = "laboratory"
        if re.search(r"\bcustom\s+(?:lab\s+)?equipment\b|"
                     r"\b(?:custom|speciali[sz]ed)\s+(?:apparatus|devices?|instruments?)\b", lower):
            raise ValueError("Unsupported laboratory customization: custom equipment is not "
                             "supported by the procedural laboratory preset")
        specs = [
            ("Floor", "plane", [0, 0, 0], [4, 0.1, 4], floor_color),
            ("BackWall", "cube", [0, 1.5, -3.6], [4, 1.5, 0.08], wall_color),
            ("LeftWall", "cube", [-3.6, 1.5, 0], [0.08, 1.5, 3.6], wall_color),
            ("RightWall", "cube", [3.6, 1.5, 0], [0.08, 1.5, 3.6], wall_color),
            ("FrontWallLeft", "cube", [-2.4, 1.5, 3.6], [1.2, 1.5, 0.08], wall_color),
            ("FrontWallRight", "cube", [2.4, 1.5, 3.6], [1.2, 1.5, 0.08], wall_color),
            ("CeilingBeam", "cube", [0, 2.95, -1.8], [4.0, 0.1, 0.16], metal_color),
            ("LabBench", "cube", [0, 0.92, 0], [1.75, 0.09, 0.68], metal_color),
            ("BenchLegL", "cube", [-1.45, 0.43, 0], [0.09, 0.48, 0.58], metal_color),
            ("BenchLegR", "cube", [1.45, 0.43, 0], [0.09, 0.48, 0.58], metal_color),
            ("MainDisplay", "cube", [0.1, 1.62, -0.42], [0.68, 0.43, 0.055], screen_color),
            ("DisplayStand", "cylinder", [0.1, 1.12, -0.42], [0.055, 0.20, 0.055], metal_color),
            ("ReactorCore", "sphere", [-0.95, 1.34, 0.05], [0.28, 0.28, 0.28], accent_color),
            ("CorePedestal", "cylinder", [-0.95, 1.05, 0.05], [0.32, 0.06, 0.32], metal_color),
            ("VesselA", "cylinder", [0.85, 1.22, 0.10], [0.12, 0.30, 0.12], [0.35, 0.78, 0.86, 0.8]),
            ("VesselB", "cylinder", [1.22, 1.16, 0.10], [0.10, 0.24, 0.10], [0.28, 0.72, 0.62, 0.8]),
            ("Storage", "cube", [-2.6, 0.9, -2.7], [0.55, 0.9, 0.35], wall_color),
            ("CeilingLight", "cube", [0, 2.92, -0.6], [1.1, 0.035, 0.12], [0.72, 0.90, 1.0, 1]),
            ("ControlConsole", "cube", [0.0, 1.08, 0.65], [0.48, 0.12, 0.30], accent_color),
        ]
    elif any(word in lower for word in ("bedroom", "sleep", "bed")):
        preset = "bedroom"
        specs = [
            ("Floor", "plane", [0, 0, 0], [4, 0.1, 4], floor_color),
            ("BackWall", "cube", [0, 1.5, -3.6], [4, 1.5, 0.08], wall_color),
            ("LeftWall", "cube", [-3.6, 1.5, 0], [0.08, 1.5, 3.6], wall_color),
            ("RightWall", "cube", [3.6, 1.5, 0], [0.08, 1.5, 3.6], wall_color),
            ("BedFrame", "cube", [0, 0.35, -0.5], [1.15, 0.22, 1.75], wood_color),
            ("Mattress", "cube", [0, 0.62, -0.5], [1.08, 0.16, 1.65], [0.78, 0.82, 0.88, 1]),
            ("Headboard", "cube", [0, 1.1, -2.1], [1.18, 0.62, 0.10], wood_color),
            ("PillowL", "cube", [-0.52, 0.86, -1.65], [0.42, 0.12, 0.32], [0.9, 0.92, 0.96, 1]),
            ("PillowR", "cube", [0.52, 0.86, -1.65], [0.42, 0.12, 0.32], [0.9, 0.92, 0.96, 1]),
            ("Nightstand", "cube", [-1.65, 0.55, -1.5], [0.42, 0.5, 0.42], wood_color),
            ("BedsideLamp", "cylinder", [-1.65, 1.18, -1.5], [0.16, 0.28, 0.16], [0.9, 0.72, 0.36, 1]),
            ("Wardrobe", "cube", [2.6, 1.2, -2.8], [0.65, 1.2, 0.42], wood_color),
            ("Window", "cube", [0, 1.9, -3.48], [1.1, 0.72, 0.035], screen_color),
        ]
    elif any(word in lower for word in ("workshop", "garage", "maker")):
        preset = "workshop"
        specs = [
            ("Floor", "plane", [0, 0, 0], [4, 0.1, 4], floor_color),
            ("BackWall", "cube", [0, 1.5, -3.6], [4, 1.5, 0.08], wall_color),
            ("LeftWall", "cube", [-3.6, 1.5, 0], [0.08, 1.5, 3.6], wall_color),
            ("RightWall", "cube", [3.6, 1.5, 0], [0.08, 1.5, 3.6], wall_color),
            ("Workbench", "cube", [0, 0.92, 0], [1.8, 0.10, 0.72], wood_color),
            ("WorkbenchLegL", "cube", [-1.55, 0.44, 0], [0.1, 0.48, 0.62], metal_color),
            ("WorkbenchLegR", "cube", [1.55, 0.44, 0], [0.1, 0.48, 0.62], metal_color),
            ("ToolRack", "cube", [0, 2.05, -3.45], [1.5, 0.5, 0.08], metal_color),
            ("ToolA", "cylinder", [-0.9, 2.05, -3.25], [0.06, 0.38, 0.06], accent_color),
            ("ToolB", "cylinder", [-0.55, 2.05, -3.25], [0.06, 0.32, 0.06], screen_color),
            ("Machine", "cube", [1.85, 0.82, -1.2], [0.55, 0.82, 0.55], metal_color),
            ("MachineCore", "sphere", [1.85, 1.0, -0.6], [0.22, 0.22, 0.22], accent_color),
            ("Storage", "cube", [-2.65, 1.0, -2.8], [0.5, 1.0, 0.4], wall_color),
            ("WorkLight", "cube", [0, 2.85, 0], [0.9, 0.04, 0.12], [0.95, 0.78, 0.42, 1]),
        ]
    elif re.search(r"\b(many|lots of|numerous|dozens of|a lot of)\s+"
                   r"(?:objects|primitives|items|props)\b", lower):
        preset = "many_objects"
        palette = [
            [0.62, 0.42, 0.24, 1.0], [0.26, 0.52, 0.74, 1.0], [0.72, 0.36, 0.28, 1.0],
            [0.36, 0.62, 0.42, 1.0], [0.66, 0.58, 0.36, 1.0], [0.44, 0.38, 0.68, 1.0],
        ]
        specs = []
        for index in range(48):
            column, row = index % 8, index // 8
            kind = ("cube", "sphere", "cylinder")[index % 3]
            size = [0.45, 0.45, 0.45] if kind != "cylinder" else [0.3, 0.45, 0.3]
            specs.append((
                f"ManyObject{index + 1:02d}", kind,
                [round((column - 3.5) * 1.25, 4), 0.45, round((row - 2.5) * 1.25, 4)],
                size, list(palette[index % len(palette)]),
            ))
    else:
        preset = "studio"
        specs = [
            ("Floor", "plane", [0, 0, 0], [4, 0.1, 4], floor_color),
            ("BackWall", "cube", [0, 1.5, -3.6], [4, 1.5, 0.08], wall_color),
            ("LeftWall", "cube", [-3.6, 1.5, 0], [0.08, 1.5, 3.6], wall_color),
            ("RightWall", "cube", [3.6, 1.5, 0], [0.08, 1.5, 3.6], wall_color),
            ("DeskTop", "cube", [0, 0.92, 0], [1.55, 0.09, 0.68], wood_color),
            ("DeskLegL", "cube", [-1.34, 0.44, 0], [0.10, 0.48, 0.58], metal_color),
            ("DeskLegR", "cube", [1.34, 0.44, 0], [0.10, 0.48, 0.58], metal_color),
            ("Monitor", "cube", [0, 1.62, -0.42], [0.72, 0.43, 0.055], screen_color),
            ("MonitorStand", "cylinder", [0, 1.12, -0.42], [0.06, 0.20, 0.06], metal_color),
            ("Keyboard", "cube", [0, 1.08, 0.48], [0.52, 0.035, 0.18], metal_color),
            ("ChairSeat", "cube", [0, 0.62, 1.35], [0.55, 0.10, 0.50], [0.20, 0.26, 0.34, 1]),
            ("ChairBack", "cube", [0, 1.22, 1.78], [0.55, 0.55, 0.10], [0.20, 0.26, 0.34, 1]),
            ("LampBase", "cylinder", [1.2, 1.06, -0.1], [0.22, 0.05, 0.22], metal_color),
            ("LampStem", "cylinder", [1.2, 1.42, -0.1], [0.035, 0.35, 0.035], metal_color),
            ("LampShade", "capsule", [1.2, 1.82, -0.1], [0.20, 0.14, 0.20], [0.94, 0.72, 0.34, 1]),
            ("Shelf", "cube", [-2.8, 1.75, -2.9], [0.55, 0.08, 0.42], wood_color),
            ("PlantPot", "cylinder", [-2.3, 0.3, -1.8], [0.22, 0.3, 0.22], [0.55, 0.28, 0.18, 1]),
            ("Plant", "sphere", [-2.3, 0.75, -1.8], [0.34, 0.42, 0.34], [0.18, 0.55, 0.30, 1]),
        ]

    if (any(word in lower for word in UNSUPPORTED_SCENE_WORDS)
            and not any(word in lower for word in SUPPORTED_SCENE_WORDS)):
        raise ValueError("Unsupported construction request: only houses, rooms, studios, "
                         "workshops and laboratories can be built procedurally")
    if not any(word in lower for word in SUPPORTED_SCENE_WORDS):
        raise ValueError("Ambiguous construction request: specify a house, room, studio, "
                         "workshop or laboratory")

    normalized_specs = []
    for spec in specs:
        name, kind, position, size, color = spec[:5]
        rotation = spec[5] if len(spec) > 5 else [0, 0, 0]
        normalized_specs.append({
            "name": name, "type": kind, "position": list(position), "size": list(size),
            "color": list(color), "rotation": list(rotation), "roughness": 0.58,
        })
    return {"preset": preset, "specs": normalized_specs, "description": description[:1000],
            "floors": max(1, floors) if preset.startswith("house") else 1,
            "rooms": rooms if preset.startswith("house") else 1}


def validate_scene_geometry(scene: dict[str, Any], preset: str | None = None) -> dict[str, Any]:
    """Structural validation independent of GLB export; raises ValueError on incoherence."""
    if not isinstance(scene, dict) or not isinstance(scene.get("objects"), list):
        raise ValueError("Scene snapshot must contain an objects list")
    objects = scene["objects"]
    if not objects:
        raise ValueError("Scene contains no objects")
    if len(objects) > 512:
        raise ValueError("Scene exceeds the 512 object limit")
    names: list[str] = []
    ids: set[str] = set()
    parents: dict[str, str] = {}
    min_y = float("inf")
    max_y = float("-inf")
    allowed_types = {"cube", "sphere", "cylinder", "capsule", "plane", "terrain_chunk"}
    for obj in objects:
        if not isinstance(obj, dict):
            raise ValueError("Scene object must be an object")
        name = obj.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Scene object is missing a name")
        names.append(name)
        object_id = obj.get("id")
        if object_id is not None:
            if not isinstance(object_id, str) or not object_id:
                raise ValueError(f"Object {name} has an invalid id")
            if object_id in ids:
                raise ValueError(f"Object {name} has a duplicate id")
            ids.add(object_id)
        if obj.get("type") not in allowed_types:
            raise ValueError(f"Object {name} has an unsupported primitive type")
        transform = obj.get("transform")
        if not isinstance(transform, dict):
            raise ValueError(f"Object {name} is missing a transform")
        position = transform.get("position")
        rotation = transform.get("rotation")
        scale = obj.get("scale")
        for vector, label in ((position, "position"), (rotation, "rotation"), (scale, "scale")):
            if not isinstance(vector, list) or len(vector) != 3:
                raise ValueError(f"Object {name} has an invalid {label}")
            for value in vector:
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                    raise ValueError(f"Object {name} has a non-finite {label}")
            if label == "scale" and any(float(v) <= 0 or float(v) > 100 for v in vector):
                raise ValueError(f"Object {name} has an out-of-range scale")
            if label == "position" and any(abs(float(v)) > 100000 for v in vector):
                raise ValueError(f"Object {name} has an out-of-range position")
            if label == "rotation" and any(abs(float(v)) > 360000 for v in vector):
                raise ValueError(f"Object {name} has an out-of-range rotation")
        material = obj.get("material")
        color = material.get("base_color") if isinstance(material, dict) else None
        if (not isinstance(color, list) or len(color) != 4
                or any(isinstance(c, bool) or not isinstance(c, (int, float))
                       or not math.isfinite(float(c)) or not 0 <= float(c) <= 1 for c in color)):
            raise ValueError(f"Object {name} has an invalid material color")
        roughness = material.get("roughness") if isinstance(material, dict) else None
        if (isinstance(roughness, bool) or not isinstance(roughness, (int, float))
                or not math.isfinite(float(roughness)) or not 0 <= float(roughness) <= 1):
            raise ValueError(f"Object {name} has an invalid roughness")
        parent = obj.get("parent")
        if parent is not None:
            if not isinstance(parent, str) or not parent:
                raise ValueError(f"Object {name} has an invalid parent reference")
            if object_id is None:
                raise ValueError(f"Object {name} with a parent must have an id")
            if parent == object_id:
                raise ValueError(f"Object {name} cannot be its own parent")
            parents[object_id] = parent
        if obj.get("type") != "plane":
            half_height = abs(float(scale[1]))
            min_y = min(min_y, float(position[1]) - half_height)
            max_y = max(max_y, float(position[1]) + half_height)
    for object_id, parent_id in parents.items():
        if parent_id not in ids:
            raise ValueError(f"Object {object_id} references a missing parent")
    for object_id in parents:
        seen: set[str] = set()
        cursor: str | None = object_id
        while cursor is not None and cursor in parents:
            if cursor in seen:
                raise ValueError("Scene object parent hierarchy contains a cycle")
            seen.add(cursor)
            cursor = parents[cursor]
    if preset and preset.startswith("house"):
        joined = " ".join(names)
        required = ("Foundation", "BackWall", "LeftWall", "RightWall", "RoofLeft", "RoofRight", "FrontDoor")
        missing = [part for part in required if part not in joined]
        if missing:
            raise ValueError(f"House is missing structural components: {', '.join(missing)}")
        if not max_y > min_y:
            raise ValueError("House geometry has invalid vertical extents")
        if preset != "house" and preset != "house_two_storey" and preset.startswith("house_"):
            try:
                floors = int(preset.split("_")[1])
            except (ValueError, IndexError):
                floors = 0
            if floors >= 3:
                for level in range(1, floors - 1):
                    if f"Level{level}" not in joined:
                        raise ValueError(f"House is missing Level{level} structural components")
                if "Upper" not in joined:
                    raise ValueError("House is missing its uppermost storey")
    return {"objects": len(objects), "min_y": min_y, "max_y": max_y}


def build_spatial_scene(root: Path, name: str, description: str,
                        spatial_engine: SpatialEngine | None = None,
                        objects: Any = None, swarm_runtime: Any = None,
                        task_id: str | None = None) -> dict[str, Any]:
    """Create an editable, offline primitive scene and export it as GLB."""
    engine = spatial_engine or SpatialEngine(root)
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(name or "jarvis_scene")).strip("_")[:48] or "jarvis_scene"
    plan = plan_spatial_scene(description, objects)
    preset = plan["preset"]
    specs = plan["specs"]

    def build_transaction() -> dict[str, Any]:
        snapshot = engine.snapshot()
        current = snapshot["scene"].get("objects", [])
        if len(current) + len(specs) > 512:
            raise ValueError(f"Scene needs {len(specs)} free object slots; only {512-len(current)} remain")

        region_id = None
        lease_id = None
        offset_y = 0.0
        if swarm_runtime is not None:
            build_task_id = task_id or str(uuid.uuid4())
            region_id = f"scene/{build_task_id}"
            scheduled = None
            # Scene builds have no pre-existing world footprint. If another
            # unrelated logical region lease currently occupies the origin
            # workspace, reserve an equivalent lease at a disjoint offset and
            # translate the constructed geometry into that leased volume.
            for attempt in range(64):
                shift = attempt * 1000.0
                scheduled = swarm_runtime.schedule_regions(
                    region_id,
                    {"min": [-50.0, -10.0 + shift, -50.0], "max": [50.0, 50.0 + shift, 50.0]},
                    [1, 1, 1], task_id=build_task_id, ttl_seconds=300,
                )
                if scheduled.get("acquired"):
                    break
                if scheduled.get("reason") not in ("region_already_reserved", "batch_regions_overlap"):
                    break
            if not scheduled or not scheduled.get("acquired"):
                raise ValueError("Scene construction could not claim its spatial region")
            offset_y = shift
            lease = scheduled["leases"][0]
            region_id = lease["region_id"]
            lease_id = lease["lease_id"]
            claimed = swarm_runtime.update_region_progress(
                "geometry", region_id, lease_id, "claimed", 0, "Scene geometry region assigned"
            )
            if not claimed.get("updated"):
                swarm_runtime.release_region_lease("geometry", region_id, lease_id)
                raise ValueError("Scene region progress could not be initialized")

        staging: Path | None = None
        output: Path | None = None
        try:
            if swarm_runtime is not None:
                building = swarm_runtime.update_region_progress(
                    "geometry", region_id, lease_id, "building", 1,
                    "Geometry skill started bounded primitive construction",
                )
                if not building.get("updated"):
                    raise ValueError("Scene region lease expired before construction")

            created = []
            created_by_name: dict[str, str] = {}
            for spec in specs:
                object_name = spec["name"]
                kind = spec["type"]
                position = [spec["position"][0], spec["position"][1] + offset_y, spec["position"][2]]
                size = spec["size"]
                color = spec["color"]
                rotation = spec.get("rotation", [0, 0, 0])
                roughness = spec.get("roughness", 0.58)
                parent_name = spec.get("parent")
                parent_id = None
                if parent_name:
                    parent_id = created_by_name.get(str(parent_name))
                    if parent_id is None:
                        raise ValueError(f"Parent object {parent_name} must be constructed before {object_name}")
                parameters = {"radius": size} if kind == "sphere" else {"size": size}
                worker = "geometry" if swarm_runtime is not None else "local_scene_builder"
                operation = {
                    "operation": "create_primitive", "type": kind,
                    "name": f"{safe_name}_{object_name}"[:64], "parameters": parameters,
                    "transform": {"position": position, "rotation": rotation},
                    "region": region_id or preset, "worker": worker,
                }
                if parent_id is not None:
                    operation["parent"] = parent_id
                obj = engine.operation(operation)
                engine.operation({
                    "operation": "assign_material", "object_id": obj["id"],
                    "material": {"base_color": list(color), "roughness": roughness},
                    "worker": "appearance" if swarm_runtime is not None else "local_material_worker",
                })
                created_by_name.setdefault(str(object_name), obj["id"])
                created.append(obj)

            # Export only the objects created by this build. Older projects in the
            # shared scene must never leak geometry into a new project artifact.
            created_ids = {str(obj["id"]) for obj in created}
            full_scene = engine.snapshot()["scene"]
            owned_objects = [obj for obj in full_scene.get("objects", [])
                             if isinstance(obj, dict) and str(obj.get("id")) in created_ids]
            if len(owned_objects) != len(created):
                raise ValueError("Project isolation check failed: build-owned objects are missing")
            owned_scene = {
                "scene_id": full_scene.get("scene_id", "main"),
                "version": full_scene.get("version", 1),
                "objects": owned_objects,
            }
            artifact_suffix = re.sub(r"[^A-Za-z0-9_-]", "", task_id or "")[:48]
            if artifact_suffix:
                filename = f"jarvis_spatial_scene_{artifact_suffix}.glb"
            else:
                filename = f"jarvis_spatial_scene_{safe_name}_{uuid.uuid4().hex[:8]}.glb"
            output = root / "outputs" / filename
            output.parent.mkdir(parents=True, exist_ok=True)
            validate_scene_geometry(owned_scene, preset)
            staging = output.with_name(f".{output.stem}.{uuid.uuid4().hex}.building.glb")
            report = export_scene(owned_scene, staging)
            try:
                validate_glb(staging, expected_objects=len(owned_objects))
            except ValueError as exc:
                raise ValueError(f"GLB export failed structural validation: {exc}") from exc
            if report.get("objects") != len(owned_objects):
                raise ValueError("GLB export failed structural validation: object count mismatch")
            if swarm_runtime is not None:
                ready = swarm_runtime.update_region_progress(
                    "geometry", region_id, lease_id, "ready", 100,
                    f"Validated GLB export with {report['objects']} objects",
                )
                if not ready.get("updated"):
                    raise ValueError("Scene region could not record validated geometry")
                complete = swarm_runtime.update_region_progress(
                    "geometry", region_id, lease_id, "complete", 100,
                    "Editable scene and GLB passed structural validation",
                )
                if not complete.get("updated"):
                    raise ValueError("Scene region completion could not be persisted")
            staging.replace(output)
            staging = None
        except Exception:
            if staging is not None:
                try:
                    staging.unlink(missing_ok=True)
                except OSError:
                    pass
            if swarm_runtime is not None and lease_id:
                swarm_runtime.update_region_progress(
                    "geometry", region_id, lease_id, "blocked", 1,
                    "Scene construction or export validation failed; retry may rebuild the region",
                )
            raise
        finally:
            if staging is not None:
                try:
                    staging.unlink(missing_ok=True)
                except OSError:
                    pass
            if swarm_runtime is not None and lease_id:
                swarm_runtime.release_region_lease("geometry", region_id, lease_id)
        return {
            "type": "spatial_scene", "preset": preset, "name": safe_name,
            "created_objects": len(created),
            "total_objects": len(full_scene.get("objects", [])),
            "exported_objects": len(owned_objects),
            "region_id": region_id, "region_status": "complete" if region_id else "unleased_local_build",
            "glb_path": str(output.relative_to(root)), "filename": output.name,
            "download": f"/api/v1/projects/{task_id}/artifact" if task_id else "/api/v1/spatial/export/glb",
            "scene_snapshot": owned_scene,
            "export": report, "note": "Editable local primitive scene. Procedural blockout only; not photoreal image reconstruction.",
        }

    # Serialize and roll back the whole build: a failed validation or export must
    # leave neither partial scene objects nor a stray artifact behind.
    return engine.transaction(build_transaction)

def _execute_tool_impl(root: Path, tool: str, args: dict[str, Any],
                       spatial_engine: SpatialEngine | None = None,
                       swarm_runtime: Any = None, task_id: str | None = None,
                       defer_scene: bool = False) -> dict[str, Any]:
    if tool == "list_workspace":
        rows = []
        for p in sorted(root.iterdir(), key=lambda x: x.name.lower()):
            if p.name in ("agent-settings.json",):
                continue
            rows.append({"name": p.name, "type": "directory" if p.is_dir() else "file",
                         "size": p.stat().st_size if p.is_file() else None})
        return {"ok": True, "result": rows}
    if tool == "read_text_file":
        target = safe_workspace_path(root, str(args.get("name", "")))
        if not target.is_file():
            raise HTTPException(404, "File not found.")
        if target.stat().st_size > 128 * 1024:
            raise HTTPException(413, "Text file is larger than 128 KB.")
        return {"ok": True, "result": target.read_text(encoding="utf-8", errors="replace")}
    if tool == "create_text_file":
        target = safe_workspace_path(root, str(args.get("name", "")))
        if target.exists():
            approval = queue_approval(root, "overwrite_text_file", args, f"Overwrite existing file {target.name}")
            return {"ok": True, "pending_approval": approval, "result": "Waiting for approval to overwrite existing file."}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(args.get("content", "")), encoding="utf-8")
        return {"ok": True, "result": f"Created {target.relative_to(root)}"}
    if tool == "create_blender_scene":
        name = str(args.get("name") or "jarvis_scene")
        description = str(args.get("description") or "A stylized cinematic room")[:1000]
        result = build_scene_project(root, name, description)
        return {"ok": True, "result": result}
    if tool == "create_spatial_scene":
        name = str(args.get("name") or "jarvis_scene")
        description = str(args.get("description") or "A stylized cinematic room")[:1000]
        if defer_scene:
            plan = plan_spatial_scene(description, args.get("objects"))
            return {"ok": True, "result": {
                "type": "spatial_scene_plan", "name": name, "description": description,
                "preset": plan["preset"], "specs": plan["specs"],
                "floors": plan.get("floors", 1), "rooms": plan.get("rooms", 1),
            }}
        result = build_spatial_scene(root, name, description, spatial_engine, args.get("objects"),
                                     swarm_runtime, task_id)
        return {"ok": True, "result": result}
    if tool == "delete_file":
        target = safe_workspace_path(root, str(args.get("name", "")))
        approval = queue_approval(root, "delete_file", {"name": str(target.relative_to(root))},
                                  f"Delete {target.name}; this cannot be undone.")
        return {"ok": True, "pending_approval": approval, "result": "Deletion requires your approval."}
    if tool == "run_blender_project":
        name = str(args.get("name", ""))
        approval = queue_approval(root, "run_blender_project", {"name": name},
                                  "Execute the generated Blender scene script. This may create or overwrite a .blend project file.")
        return {"ok": True, "pending_approval": approval, "result": "Blender execution requires your approval."}
    return {"ok": False, "result": f"Tool not allowed: {tool}"}


def build_skill_registry(root: Path, spatial_engine: SpatialEngine | None = None,
                         swarm_runtime: Any = None, task_id: str | None = None,
                         defer_scene: bool = False) -> SkillRegistry:
    registry = SkillRegistry(root)
    output_schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}

    def add(skill_id: str, name: str, description: str, permission: str,
            properties: dict[str, Any], required: tuple[str, ...], timeout: int = 15) -> None:
        schema = {"type": "object", "properties": properties, "required": list(required),
                  "additionalProperties": False, "maxProperties": 8}
        registry.register(Skill(
            skill_id=skill_id, name=name, description=description, version="1.0.0",
            input_schema=schema, output_schema=output_schema,
            required_permissions=(permission,), timeout_seconds=timeout,
            documentation=f"Built-in local skill {skill_id}; runs only its registered JARVIS handler.",
            handler=lambda arguments, skill_id=skill_id: _execute_tool_impl(
                root, skill_id, arguments, spatial_engine, swarm_runtime, task_id, defer_scene
            ),
        ))

    string = lambda maximum: {"type": "string", "maxLength": maximum}
    add("list_workspace", "List workspace", "List top-level workspace files.",
        "workspace.read", {}, ())
    add("read_text_file", "Read text file", "Read a bounded text file inside the workspace.",
        "workspace.read", {"name": string(300)}, ("name",))
    add("create_text_file", "Create text file", "Create a text file; overwrites require approval.",
        "workspace.write", {"name": string(300), "content": string(128 * 1024)},
        ("name", "content"))
    add("create_blender_scene", "Create Blender package", "Build a Blender script and OBJ preview package.",
        "scene.construct", {"name": string(100), "description": string(1000)}, (), 30)
    add("create_spatial_scene", "Construct Spatial Forge scene", "Create editable primitives and export a GLB.",
        "scene.construct", {"name": string(100), "description": string(1000),
                            "objects": {"type": "array", "maxItems": 32}}, (), 45)
    add("delete_file", "Request file deletion", "Queue a user approval before deleting a workspace file.",
        "approval.request", {"name": string(300)}, ("name",))
    add("run_blender_project", "Request Blender execution", "Queue approval before running a generated Blender script.",
        "approval.request", {"name": string(300)}, ("name",), 5)
    return registry


AGENT_SKILL_PERMISSIONS = {
    "workspace.read", "workspace.write", "scene.construct", "approval.request",
}


def execute_tool(root: Path, tool: str, args: dict[str, Any],
                 spatial_engine: SpatialEngine | None = None, swarm_runtime: Any = None,
                 task_id: str | None = None, defer_scene: bool = False) -> dict[str, Any]:
    return build_skill_registry(root, spatial_engine, swarm_runtime, task_id, defer_scene).execute(
        tool, args, AGENT_SKILL_PERMISSIONS
    )


def deterministic_fallback(root: Path, message: str, spatial_engine: SpatialEngine | None = None,
                           swarm_runtime: Any = None, task_id: str | None = None,
                           force_scene: bool = False, defer_scene: bool = False) -> dict[str, Any]:
    lower = message.lower()
    if force_scene or is_scene_creation_request(message):
        name_match = re.search(r"(?:named|called)\s+([a-zA-Z0-9_-]+)", message, re.IGNORECASE)
        name = name_match.group(1) if name_match else "jarvis_scene"
        result = execute_tool(root, "create_blender_scene", {"name": name, "description": message})
        spatial_result = execute_tool(root, "create_spatial_scene", {"name": name, "description": message},
                                      spatial_engine, swarm_runtime, task_id, defer_scene)
        if not spatial_result.get("ok"):
            return {"reply": f"Local scene construction failed: {spatial_result.get('error', 'unknown spatial error')}",
                    "provider": "local_worker_fallback", "actions": [result, spatial_result],
                    "worker_trace": ["Director: decomposed scene request",
                                     f"Spatial Forge: failed ({spatial_result.get('error', 'unknown error')})"]}
        return {"reply": "I built a local editable Spatial Forge blockout and a companion Blender project package. The GLB can be previewed in Filament and placed in Immersive AR. This is a procedural starter environment, not photoreal image reconstruction.",
                "provider": "local_worker_fallback", "actions": [result, spatial_result],
                "worker_trace": ["Director: decomposed scene request", "Geometry Worker: created primitive layout",
                                 "Material Worker: assigned procedural materials", "World Worker: assembled room layout",
                                 "Cinematography Worker: added camera path and lighting plan", "Quality Worker: validated transforms"]}
    if any(x in lower for x in ("list files", "show files", "workspace files")):
        result = execute_tool(root, "list_workspace", {})
        return {"reply": "Here is the current worker workspace.", "provider": "local_worker_fallback", "actions": [result], "worker_trace": ["Workspace Worker: listed local files"]}
    return {"reply": "The local worker gateway is running, but no local AI model answered this request. Start a local OpenAI-compatible GGUF server and set its model name. Cloud fallback is disabled; the built-in CPU scene recipe remains available for rooms, labs, studios and environments.",
            "provider": "local_worker_fallback", "actions": [],
            "worker_trace": ["Local model: unavailable or not configured", "Remote model: unavailable or not configured", "Safe deterministic workers: ready"]}


async def handle_chat(root: Path, request: AgentChatRequest, spatial_engine: SpatialEngine | None = None,
                      swarm_runtime: Any = None, task_id: str | None = None,
                      force_scene: bool = False, defer_scene: bool = False) -> dict[str, Any]:
    config = load_config(root)
    scene_request = force_scene or is_scene_creation_request(request.message)
    task_type = "scene" if scene_request else "chat"
    selected_model = routed_model(config, task_type)
    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for item in request.history[-16:]:
        role = item.get("role", "")
        content = item.get("content", "")
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:4000]})
    messages.append({"role": "user", "content": request.message})

    providers = []
    if config["local_base_url"] and selected_model:
        providers.append(("local", config["local_base_url"], selected_model, ""))
    # JARVIS Sandbox is configured for local-only operation. Remote settings are
    # retained only for backwards-compatible config parsing and are never called.

    errors = []
    for provider, base, model, key in providers:
        try:
            content = await call_model(base, model, key, messages)
            plan = parse_plan(content)
            results = []
            traces = [f"Director model: {provider}"]
            for action in plan.get("actions", [])[:5] if isinstance(plan.get("actions", []), list) else []:
                if not isinstance(action, dict):
                    continue
                tool = str(action.get("tool", ""))
                args = action.get("arguments") if isinstance(action.get("arguments"), dict) else {}
                result = execute_tool(root, tool, args, spatial_engine, swarm_runtime, task_id, defer_scene)
                results.append(result)
                if result.get("pending_approval"):
                    traces.append(f"Approval Worker: waiting for approval for {tool}")
                else:
                    traces.append(f"{tool}: completed" if result.get("ok") else f"{tool}: failed")
            has_spatial_scene = any(
                isinstance(row, dict) and isinstance(row.get("result"), dict)
                and row["result"].get("type") in ("spatial_scene", "spatial_scene_plan")
                for row in results
            )
            if scene_request and not has_spatial_scene:
                result = execute_tool(root, "create_spatial_scene",
                                       {"name": "jarvis_scene", "description": request.message},
                                       spatial_engine, swarm_runtime, task_id, defer_scene)
                results.append(result)
                traces.append("Spatial Forge: planned editable local GLB" if defer_scene
                              else "Spatial Forge: created editable local GLB")
            return {"reply": str(plan.get("reply") or "Task processed."), "provider": provider,
                    "actions": results, "worker_trace": traces, "fallback_errors": errors}
        except Exception as exc:
            errors.append(f"{provider}: {type(exc).__name__}: {str(exc)[:300]}")
    fallback = deterministic_fallback(root, request.message, spatial_engine, swarm_runtime, task_id,
                                      force_scene=force_scene, defer_scene=defer_scene)
    fallback["fallback_errors"] = errors
    return fallback


async def probe_local_models(base_url: str) -> dict[str, Any]:
    """Discover model IDs from an OpenAI-compatible local inference server."""
    base = validate_local_model_url(base_url)
    endpoint = base if base.endswith("/models") else base + "/models"
    timeout = httpx.Timeout(6.0, connect=2.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        response = await client.get(endpoint)
        response.raise_for_status()
        payload = response.json()
    rows = payload.get("data", []) if isinstance(payload, dict) else []
    models = []
    metadata = []
    if isinstance(rows, list):
        for row in rows[:100]:
            if isinstance(row, dict):
                model_id = row.get("id")
                if isinstance(model_id, str) and model_id.strip():
                    model_id = model_id.strip()[:200]
                    models.append(model_id)
                    # llama.cpp publishes useful resource metadata under `meta`; keep
                    # this optional because other OpenAI-compatible servers vary.
                    raw = row.get("meta") if isinstance(row.get("meta"), dict) else {}
                    details: dict[str, Any] = {"id": model_id}
                    for output, candidates, minimum, maximum in (
                        ("context_length", ("n_ctx", "context_length"), 1, 1_000_000),
                        ("training_context_length", ("n_ctx_train", "training_context_length"), 1, 1_000_000),
                        ("parameter_count", ("n_params", "parameter_count"), 1, 10**15),
                        ("size_bytes", ("size", "size_bytes"), 1, 10**15),
                    ):
                        value = next((raw.get(key) for key in candidates if raw.get(key) is not None), None)
                        try:
                            parsed = int(value)
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if minimum <= parsed <= maximum:
                            details[output] = parsed
                    for output, candidates in (
                        ("quantization", ("ftype", "quantization", "general.file_type")),
                        ("architecture", ("architecture", "general.architecture")),
                    ):
                        value = next((raw.get(key) for key in candidates if isinstance(raw.get(key), str)), None)
                        if value:
                            details[output] = value[:80]
                    capabilities = row.get("capabilities")
                    if isinstance(capabilities, list):
                        details["capabilities"] = [item[:40] for item in capabilities[:16] if isinstance(item, str)]
                    metadata.append(details)
    return {"available": True, "models": models, "model_metadata": metadata, "count": len(models)}
