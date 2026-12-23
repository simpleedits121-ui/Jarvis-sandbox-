from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

APP_ROOT = Path(os.environ.get("JARVIS_WORKSPACE", Path.home() / "storage" / "downloads" / "JARVIS_WORKSPACE")).resolve()
UPLOADS = APP_ROOT / "uploads"
OUTPUTS = APP_ROOT / "outputs"
JOBS = APP_ROOT / "jobs"
for folder in (APP_ROOT, UPLOADS, OUTPUTS, JOBS):
    folder.mkdir(parents=True, exist_ok=True)

HOST = os.environ.get("JARVIS_HOST", "127.0.0.1")
PORT = int(os.environ.get("JARVIS_PORT", "8765"))
ACCESS_TOKEN = os.environ.get("JARVIS_ACCESS_TOKEN", "")
THREED_PROVIDER_URL = ""  # Local-only build: external image-to-3D providers are disabled.
THREED_PROVIDER_TOKEN = os.environ.get("JARVIS_3D_PROVIDER_TOKEN", "")
LLM_BASE_URL = os.environ.get("JARVIS_LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.environ.get("JARVIS_LLM_API_KEY", "")
LLM_MODEL = os.environ.get("JARVIS_LLM_MODEL", "")

app = FastAPI(title="JARVIS Sandbox Worker", version="0.4.0")
agent_tasks: dict[str, dict[str, Any]] = {}
three_d_jobs: dict[str, dict[str, Any]] = {}
for saved_job in JOBS.glob("3d-*.json"):
    try:
        row = json.loads(saved_job.read_text())
        three_d_jobs[row["job_id"]] = row
    except Exception:
        pass

def persist_3d_job(row: dict[str, Any]) -> None:
    (JOBS / f"3d-{row['job_id']}.json").write_text(json.dumps(row, indent=2))

def auth(authorization: str | None) -> None:
    # Loopback-only mode is safe for same-device use. Network binding requires a token.
    if HOST not in ("127.0.0.1", "localhost", "::1") and not ACCESS_TOKEN:
        raise HTTPException(503, "Set JARVIS_ACCESS_TOKEN before exposing the worker to a network.")
    if ACCESS_TOKEN and authorization != f"Bearer {ACCESS_TOKEN}":
        raise HTTPException(401, "Invalid worker token.")

def safe_path(name: str) -> Path:
    if name == "agent-settings.json":
        raise HTTPException(403, "Private agent credentials are not exposed through the file API.")
    if not name or name in (".", "..") or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,127}", name):
        raise HTTPException(400, "Use a simple filename (letters, numbers, spaces, dot, underscore or hyphen).")
    target = (APP_ROOT / name).resolve()
    if target.parent != APP_ROOT:
        raise HTTPException(400, "Path escapes workspace.")
    return target

class CommandRequest(BaseModel):
    command: str = Field(min_length=1, max_length=500)
    confirm: bool = False

class AgentRequest(BaseModel):
    task: str = Field(min_length=3, max_length=4000)

@app.get("/health")
def health():
    try:
        brain = public_config(load_config(APP_ROOT))
    except Exception:
        brain = {"local_configured": False, "remote_configured": False}
    return {
        "ok": True,
        "service": "jarvis-sandbox-worker",
        "version": app.version,
        "workspace": str(APP_ROOT),
        "three_d_provider_configured": bool(THREED_PROVIDER_URL),
        "agent_brain": brain,
    }

@app.get("/api/v1/files")
def list_files(authorization: str | None = Header(default=None)):
    auth(authorization)
    rows = []
    for p in sorted(APP_ROOT.iterdir(), key=lambda x: x.name.lower()):
        if p.name == "agent-settings.json":
            continue
        rows.append({"name": p.name, "type": "directory" if p.is_dir() else "file",
                     "size": p.stat().st_size if p.is_file() else None})
    return {"files": rows}

@app.post("/api/v1/files")
async def upload_file(file: UploadFile = File(...), authorization: str | None = Header(default=None)):
    auth(authorization)
    raw_name = Path(file.filename or "upload.bin").name
    name = re.sub(r"[^A-Za-z0-9._ -]", "_", raw_name).strip(" .")[:128] or "upload.bin"
    target = safe_path(name)
    data = await file.read()
    if len(data) > 100 * 1024 * 1024:
        raise HTTPException(413, "Maximum upload size is 100 MB.")
    target.write_bytes(data)
    return {"name": target.name, "size": len(data)}

@app.get("/api/v1/files/{name}")
def read_file(name: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    target = safe_path(name)
    if not target.is_file():
        raise HTTPException(404, "File not found.")
    if target.stat().st_size > 2 * 1024 * 1024:
        raise HTTPException(413, "Use download endpoint for files over 2 MB.")
    return {"name": name, "content": target.read_text(errors="replace")}

@app.get("/api/v1/files/{name}/download")
def download_file(name: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    target = safe_path(name)
    if not target.is_file():
        raise HTTPException(404, "File not found.")
    return FileResponse(target, filename=target.name)

@app.delete("/api/v1/files/{name}")
def delete_file(name: str, confirm: bool = False, authorization: str | None = Header(default=None)):
    auth(authorization)
    if not confirm:
        raise HTTPException(409, "Deletion requires confirm=true.")
    target = safe_path(name)
    if not target.is_file():
        raise HTTPException(404, "File not found.")
    target.unlink()
    return {"deleted": name}

@app.post("/api/v1/commands")
def run_workspace_command(req: CommandRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    parts = req.command.strip().split(maxsplit=2)
    if not parts:
        raise HTTPException(400, "Empty command.")
    op = parts[0].lower()
    if op == "help":
        return {"output": "help | pwd | ls | touch NAME | mkdir NAME | write NAME TEXT | cat NAME | rm NAME (rm requires confirm=true)"}
    if op == "pwd":
        return {"output": str(APP_ROOT)}
    if op == "ls":
        return {"output": "\n".join(p.name for p in sorted(APP_ROOT.iterdir()))}
    if op in ("touch", "mkdir", "cat", "rm", "write"):
        if len(parts) < 2:
            raise HTTPException(400, "Filename required.")
        target = safe_path(parts[1])
        if op == "touch":
            target.touch(exist_ok=True)
            return {"output": f"Created {target.name}"}
        if op == "mkdir":
            target.mkdir(exist_ok=True)
            return {"output": f"Created directory {target.name}"}
        if op == "write":
            if len(parts) != 3:
                raise HTTPException(400, "Usage: write NAME TEXT")
            target.write_text(parts[2])
            return {"output": f"Wrote {target.stat().st_size} bytes"}
        if op == "cat":
            if not target.is_file():
                raise HTTPException(404, "File not found.")
            return {"output": target.read_text(errors="replace")[:12000]}
        if op == "rm":
            if not req.confirm:
                raise HTTPException(409, "Deletion requires confirm=true.")
            if not target.is_file():
                raise HTTPException(404, "File not found.")
            target.unlink()
            return {"output": f"Deleted {target.name}"}
    raise HTTPException(403, "Command not allowed. This worker does not expose an unrestricted shell.")

@app.post("/api/v1/agent/tasks")
def create_agent_task(req: AgentRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    task_id = str(uuid.uuid4())
    row = {"task_id": task_id, "task": req.task, "status": "queued",
           "created_at": int(time.time()),
           "note": "Task recorded. Connect an OpenAI-compatible model endpoint to enable AI planning."}
    agent_tasks[task_id] = row
    (JOBS / f"agent-{task_id}.json").write_text(json.dumps(row, indent=2))
    return row

@app.get("/api/v1/agent/tasks/{task_id}")
def get_agent_task(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    if task_id not in agent_tasks:
        raise HTTPException(404, "Task not found.")
    return agent_tasks[task_id]

@app.get("/api/v1/3d/providers")
def three_d_providers(authorization: str | None = Header(default=None)):
    auth(authorization)
    return {
        "configured": bool(THREED_PROVIDER_URL),
        "provider_protocol": "JARVIS 3D Job API v1",
        "input": ["png", "jpg", "jpeg", "webp"],
        "outputs_expected": ["glb"],
        "note": "A compatible image-to-3D provider endpoint must be configured."
    }

@app.post("/api/v1/3d/jobs")
async def create_3d_job(image: UploadFile = File(...), prompt: str = Form(default="Create a complete textured 3D asset from this reference image."),
                        authorization: str | None = Header(default=None)):
    auth(authorization)
    suffix = Path(image.filename or "reference.png").suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
        raise HTTPException(415, "Upload PNG, JPG, JPEG or WEBP reference images.")
    raw = await image.read()
    if len(raw) > 20 * 1024 * 1024:
        raise HTTPException(413, "Reference image limit is 20 MB.")
    job_id = str(uuid.uuid4())
    source = UPLOADS / f"{job_id}{suffix}"
    source.write_bytes(raw)
    job = {"job_id": job_id, "status": "received", "source": source.name,
           "created_at": int(time.time()), "outputs": [], "prompt": prompt}
    three_d_jobs[job_id] = job
    persist_3d_job(job)
    if not THREED_PROVIDER_URL:
        job["status"] = "needs_provider"
        job["message"] = "Image stored. Configure JARVIS_3D_PROVIDER_URL to run actual image-to-3D inference."
        persist_3d_job(job)
        return job
    headers = {}
    if THREED_PROVIDER_TOKEN:
        headers["Authorization"] = f"Bearer {THREED_PROVIDER_TOKEN}"
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            with source.open("rb") as stream:
                response = await client.post(
                    f"{THREED_PROVIDER_URL}/jobs",
                    headers=headers,
                    data={"prompt": prompt, "output_format": "glb"},
                    files={"image": (source.name, stream, image.content_type or "image/png")}
                )
        response.raise_for_status()
        provider_data = response.json()
        job["status"] = provider_data.get("status", "submitted")
        job["provider_job_id"] = provider_data.get("job_id") or provider_data.get("id")
        job["provider_response"] = provider_data
    except Exception as exc:
        job["status"] = "provider_error"
        job["message"] = f"Provider submission failed: {type(exc).__name__}: {exc}"
    persist_3d_job(job)
    return job

@app.get("/api/v1/3d/jobs/{job_id}")
async def get_3d_job(job_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    job = three_d_jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found in this worker session.")
    provider_id = job.get("provider_job_id")
    if provider_id and THREED_PROVIDER_URL:
        headers = {}
        if THREED_PROVIDER_TOKEN:
            headers["Authorization"] = f"Bearer {THREED_PROVIDER_TOKEN}"
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.get(f"{THREED_PROVIDER_URL}/jobs/{provider_id}", headers=headers)
            response.raise_for_status()
            data = response.json()
            job["status"] = data.get("status", job["status"])
            job["provider_response"] = data
            # Provider contract: outputs is a list of {url, filename}; worker downloads completed GLBs.
            for output in data.get("outputs", []):
                url = output.get("url")
                filename = Path(output.get("filename") or f"{job_id}.glb").name
                if url and filename.lower().endswith(".glb") and not any(x.get("filename") == filename for x in job["outputs"]):
                    async with httpx.AsyncClient(timeout=180) as client:
                        asset = await client.get(url)
                    asset.raise_for_status()
                    local = OUTPUTS / f"{job_id}-{filename}"
                    local.write_bytes(asset.content)
                    job["outputs"].append({"filename": local.name, "size": local.stat().st_size,
                                           "download": f"/api/v1/3d/jobs/{job_id}/outputs/{local.name}"})
        except Exception as exc:
            job["provider_poll_error"] = f"{type(exc).__name__}: {exc}"
    persist_3d_job(job)
    return job

@app.get("/api/v1/3d/jobs/{job_id}/outputs/{filename}")
def get_3d_output(job_id: str, filename: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    safe_name = Path(filename).name
    if safe_name != filename or not safe_name.endswith(".glb"):
        raise HTTPException(400, "Invalid output name.")
    target = (OUTPUTS / safe_name).resolve()
    if target.parent != OUTPUTS.resolve() or not target.is_file():
        raise HTTPException(404, "Output not found.")
    return FileResponse(target, filename=safe_name, media_type="model/gltf-binary")


# --- JARVIS Swarm: model gateway, local workers and approval queue ---
from .agent import (
    AgentChatRequest, AgentConfigRequest, ApprovalRequest, handle_chat,
    load_config, public_config, save_config, pending_dir, list_approvals, queue_approval,
    run_approved_action,
)

@app.get("/api/v1/agent/config")
def get_agent_config(authorization: str | None = Header(default=None)):
    auth(authorization)
    return public_config(load_config(APP_ROOT))

@app.post("/api/v1/agent/config")
def update_agent_config(req: AgentConfigRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    config = load_config(APP_ROOT)
    for field in ("local_base_url", "local_model", "remote_base_url", "remote_model"):
        value = getattr(req, field).strip()
        if field.endswith("base_url") and value and not value.startswith(("http://", "https://")):
            raise HTTPException(400, f"{field} must start with http:// or https://")
        config[field] = value
    if req.clear_remote_key:
        config["remote_api_key"] = ""
    elif req.remote_api_key is not None and req.remote_api_key.strip():
        config["remote_api_key"] = req.remote_api_key.strip()
    save_config(APP_ROOT, config)
    return public_config(config)

@app.post("/api/v1/agent/chat")
async def agent_chat(req: AgentChatRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    return await handle_chat(APP_ROOT, req, inference=INFERENCE)

@app.get("/api/v1/agent/approvals")
def get_agent_approvals(authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"approvals": list_approvals(APP_ROOT)}

@app.post("/api/v1/agent/approvals/{approval_id}")
def decide_agent_approval(approval_id: str, req: ApprovalRequest,
                          authorization: str | None = Header(default=None)):
    auth(authorization)
    path = (pending_dir(APP_ROOT) / f"{approval_id}.json").resolve()
    if path.parent != pending_dir(APP_ROOT).resolve() or not path.is_file():
        raise HTTPException(404, "Approval request not found.")
    row = json.loads(path.read_text(encoding="utf-8"))
    if row.get("status") != "pending":
        raise HTTPException(409, "Approval request has already been handled.")
    action = str(row.get("action") or "")
    if not req.approved:
        row["status"] = "rejected"
        row["result"] = "Rejected by user."
    elif action.startswith("skill:"):
        skill_id = action.split(":", 1)[1]
        actor = str(row.get("actor") or "orchestrator")
        try:
            result = SKILLS.execute(skill_id, row.get("arguments", {}), actor=actor, approved=True,
                                    task_id=row.get("task_id"), subtask_id=row.get("subtask_id"))
            row["status"] = "approved"
            row["result"] = result
        except Exception as exc:
            row["status"] = "approved"
            row["result"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    else:
        result = run_approved_action(APP_ROOT, action, row.get("arguments", {}))
        row["status"] = "approved"
        row["result"] = result
    path.write_text(json.dumps(row, indent=2), encoding="utf-8")
    return row


# --- JARVIS Character Forge v0.1: offline procedural mesh generation ---
from .character_forge import generate_character

class CharacterGenerateRequest(BaseModel):
    character: str = Field(default="rem-inspired", min_length=3, max_length=40)

@app.post("/api/v1/character/generate")
def character_generate(req: CharacterGenerateRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    # Keep the first milestone deterministic, local and bounded. No external services.
    if req.character.lower() not in ("rem", "rem-inspired", "blue-maid"):
        raise HTTPException(400, "Supported starter preset: rem-inspired")
    stem = f"character-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    target = OUTPUTS / stem
    try:
        report = generate_character(target, req.character)
    except Exception as exc:
        shutil.rmtree(target, ignore_errors=True)
        raise HTTPException(500, f"Character generation failed: {type(exc).__name__}: {exc}")
    files = []
    for filename in report["files"] + ["jarvis_rem_character_report.json"]:
        files.append({"filename": filename, "download": f"/api/v1/character/{stem}/{filename}"})
    return {"status": "generated", "job_id": stem, "report": report, "files": files,
            "note": "Offline procedural starter generated. This is a blockout asset, not final cinematic character art."}

@app.get("/api/v1/character/{job_id}/{filename}")
def character_download(job_id: str, filename: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    if not re.fullmatch(r"character-[0-9]+-[a-f0-9]{8}", job_id):
        raise HTTPException(400, "Invalid character job id.")
    if filename not in ("jarvis_rem_character.glb", "jarvis_rem_character.obj", "jarvis_rem_character.mtl", "jarvis_rem_character_report.json"):
        raise HTTPException(400, "Invalid character output filename.")
    target = (OUTPUTS / job_id / filename).resolve()
    if target.parent != (OUTPUTS / job_id).resolve() or not target.is_file():
        raise HTTPException(404, "Character output not found.")
    media = "model/gltf-binary" if filename.endswith(".glb") else "application/octet-stream"
    return FileResponse(target, filename=filename, media_type=media)

# --- JARVIS Swarm v0.4: offline coordination API ---
from .swarm import SwarmRuntime
from .spatial import SpatialEngine

class SwarmTaskRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=4000)

@app.get("/api/v1/swarm/agents")
def swarm_agents(authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"agents": SWARM.agents(), "mode": SWARM.mode(),
            "reasoning_available": SWARM.mode() == "model_directed_swarm"}

@app.post("/api/v1/swarm/tasks")
def swarm_create_task(req: SwarmTaskRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.create_task(req.goal)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.get("/api/v1/swarm/tasks")
def swarm_list_tasks(limit: int = 50, authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"tasks": SWARM.list_tasks(limit)}

@app.get("/api/v1/swarm/tasks/{task_id}")
def swarm_get_task(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    task = SWARM.get_task(task_id)
    if not task:
        raise HTTPException(404, "Swarm task not found.")
    return task

@app.post("/api/v1/swarm/tasks/{task_id}/run")
def swarm_run_task(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.run_task(task_id)
    except KeyError:
        raise HTTPException(404, "Swarm task not found.")

@app.get("/api/v1/swarm/tasks/{task_id}/messages")
def swarm_task_messages(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    if not SWARM.get_task(task_id):
        raise HTTPException(404, "Swarm task not found.")
    return {"messages": SWARM.messages(task_id)}

@app.get("/api/v1/swarm/agents/{agent_id}/memory")
def swarm_agent_memory(agent_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.memory(agent_id)
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")

@app.get("/api/v1/blender/status")
def blender_runtime_status(authorization: str | None = Header(default=None)):
    auth(authorization)
    binary = os.environ.get("JARVIS_BLENDER_BIN") or shutil.which("blender")
    return {"available": bool(binary), "binary": binary,
            "mode": "background Blender Python" if binary else "script-and-OBJ export only",
            "note": "The Android Blender app is a separate sandbox. Termux cannot silently control its UI or embedded Python unless that app exposes a compatible bridge."}


# --- JARVIS Spatial Forge / Nano-Builder local scene API ---
class NanoBuildRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=1000)

class SpatialOperationRequest(BaseModel):
    operation: str = Field(min_length=3, max_length=40)
    type: str | None = None
    name: str | None = None
    object_id: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    transform: dict[str, Any] = Field(default_factory=dict)
    material: dict[str, Any] = Field(default_factory=dict)
    region: str = "general"
    worker: str = "manual"

SPATIAL = SpatialEngine(APP_ROOT)

@app.get("/api/v1/spatial/scene")
def spatial_scene(authorization: str | None = Header(default=None)):
    auth(authorization)
    return SPATIAL.snapshot()

@app.post("/api/v1/spatial/operations")
def spatial_operation(req: SpatialOperationRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"ok": True, "object": SPATIAL.operation(req.model_dump(exclude_none=True))}
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/spatial/nano-build")
def spatial_nano_build(req: NanoBuildRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"ok": True, "mode": "local_geometry_workers", "result": SPATIAL.build_demo(req.goal)}

@app.get("/api/v1/spatial/export/obj")
def spatial_export_obj(authorization: str | None = Header(default=None)):
    auth(authorization)
    lines=["# JARVIS Spatial Forge editable primitive blockout"]
    # Export primitive placeholders as scaled vertices/faces; scene remains editable in scene.json.
    for i,obj in enumerate(SPATIAL.scene["objects"]):
        x,y,z=obj["transform"].get("position",[0,0,0]); sx,sy,sz=obj["scale"]
        base=len([line for line in lines if line.startswith("v ")])
        verts=[(-1,-1,-1),(1,-1,-1),(1,1,-1),(-1,1,-1),(-1,-1,1),(1,-1,1),(1,1,1),(-1,1,1)]
        lines.append("o "+re.sub(r"[^A-Za-z0-9_ -]","_",obj["name"]).replace(" ","_"))
        for a,b,c in verts: lines.append(f"v {x+a*sx/2:.6f} {y+b*sy/2:.6f} {z+c*sz/2:.6f}")
        for face in ((1,2,3,4),(5,8,7,6),(1,5,6,2),(2,6,7,3),(3,7,8,4),(5,1,4,8)):
            lines.append("f "+" ".join(str(base+n) for n in face))
    out=OUTPUTS/"jarvis_spatial_blockout.obj"
    out.write_text(SPATIAL.export_obj_text())
    return FileResponse(out, filename=out.name, media_type="text/plain")


# ============================================================================
# Part 1 Intelligence Foundation: local GGUF inference, model manager, skills,
# persistent memory, dynamic agents, planner-backed swarm with checkpoints.
# ============================================================================
import queue as _queue
import threading as _threading

from fastapi.responses import StreamingResponse

from .inference import (
    GenerationBusyError, InferenceError, InferenceManager, InsufficientMemoryError,
    ModelBusyError, ModelImportError, ModelNotFoundError, ModelValidationError, NoModelLoadedError,
)
from .inference.manager import _atomic_write_json
from .inference.native import GenerationCancelled, GenerationError, ModelLoadError, NativeLibraryError
from .memory import MemoryStore
from .security import ApprovalRequired, AuditLog, PermissionDenied
from .skills import (
    SkillError, SkillExecutionError, SkillInputError, SkillNotFoundError, SkillOutputError, SkillRegistry,
    register_builtin_skills,
)
from .swarm.registry import AgentRegistry
from .swarm import SwarmRuntime

INFERENCE = InferenceManager(APP_ROOT)
AUDIT = AuditLog(APP_ROOT)
MEMORY = MemoryStore(APP_ROOT)
AGENTS = AgentRegistry(APP_ROOT)


def _request_skill_approval(action: str, arguments: dict[str, Any], reason: str,
                           meta: dict[str, Any] | None = None) -> dict[str, Any]:
    row = queue_approval(APP_ROOT, action, arguments, reason)
    if meta:
        row.update({k: v for k, v in meta.items() if k in ("actor", "task_id", "subtask_id")})
        _atomic_write_json(pending_dir(APP_ROOT) / f"{row['approval_id']}.json", row)
    return row


SKILLS = SkillRegistry(
    APP_ROOT, agent_lookup=AGENTS.get, audit=AUDIT,
    approval_queue=_request_skill_approval,
)
register_builtin_skills(SKILLS, spatial=SPATIAL, memory=MEMORY)
SWARM = SwarmRuntime(
    APP_ROOT, inference=INFERENCE, memory=MEMORY, agents=AGENTS, skills=SKILLS, audit=AUDIT,
)


def _inference_http(exc: Exception) -> HTTPException:
    if isinstance(exc, (ModelNotFoundError,)):
        return HTTPException(404, str(exc))
    if isinstance(exc, (ModelValidationError, ModelImportError, GenerationError)):
        return HTTPException(400, str(exc))
    if isinstance(exc, NoModelLoadedError):
        return HTTPException(409, str(exc))
    if isinstance(exc, (ModelBusyError, GenerationBusyError)):
        return HTTPException(409, str(exc))
    if isinstance(exc, InsufficientMemoryError):
        return HTTPException(409, {"message": str(exc), "estimate": exc.estimate})
    if isinstance(exc, (ModelLoadError, NativeLibraryError, InferenceError)):
        return HTTPException(503 if "backend unavailable" in str(exc).lower() else 422, str(exc))
    return HTTPException(500, f"{type(exc).__name__}: {exc}")


# ------------------------------------------------------------------ inference / model manager
class ModelImportRequest(BaseModel):
    source_path: str = Field(min_length=1, max_length=1024)
    copy_into_workspace: bool = Field(default=True, alias="copy")

    class Config:
        allow_population_by_field_name = True

class ModelScanRequest(BaseModel):
    include_external: bool = True

class ModelLoadRequest(BaseModel):
    model_id: str = Field(min_length=1, max_length=80)
    n_ctx: int | None = Field(default=None, ge=64, le=131072)
    n_threads: int | None = Field(default=None, ge=1, le=64)
    n_batch: int | None = Field(default=None, ge=1, le=4096)
    n_gpu_layers: int = Field(default=0, ge=0, le=999)
    force: bool = False

class GenerateRequest(BaseModel):
    messages: list[dict[str, Any]] | None = None
    prompt: str | None = Field(default=None, max_length=32000)
    max_tokens: int = Field(default=256, ge=1, le=2048)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    top_p: float = Field(default=0.9, gt=0.0, le=1.0)
    top_k: int = Field(default=40, ge=0, le=200)
    seed: int | None = None
    timeout_seconds: float | None = Field(default=None, ge=1.0, le=1800.0)


@app.get("/api/v1/inference/status")
def inference_status(authorization: str | None = Header(default=None)):
    auth(authorization)
    return INFERENCE.status()


@app.get("/api/v1/inference/models")
def inference_list_models(authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"models": INFERENCE.list_models()}


@app.post("/api/v1/inference/scan")
def inference_scan(req: ModelScanRequest | None = None, authorization: str | None = Header(default=None)):
    auth(authorization)
    return INFERENCE.scan_models(include_external=(req.include_external if req else True))


@app.post("/api/v1/inference/models/import")
def inference_import_model(req: ModelImportRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        record = INFERENCE.import_model(req.source_path, copy=req.copy_into_workspace)
    except Exception as exc:
        raise _inference_http(exc)
    return {"imported": True, "model": INFERENCE.get_model(record["model_id"])}


@app.get("/api/v1/inference/models/{model_id}")
def inference_get_model(model_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return INFERENCE.get_model(model_id)
    except Exception as exc:
        raise _inference_http(exc)


@app.post("/api/v1/inference/models/{model_id}/validate")
def inference_validate_model(model_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return INFERENCE.validate_model(model_id)
    except Exception as exc:
        raise _inference_http(exc)


@app.get("/api/v1/inference/models/{model_id}/memory")
def inference_model_memory(model_id: str, n_ctx: int | None = None, n_batch: int | None = None,
                           authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return INFERENCE.estimate_memory(model_id, n_ctx=n_ctx, n_batch=n_batch)
    except Exception as exc:
        raise _inference_http(exc)


@app.post("/api/v1/inference/load")
def inference_load_model(req: ModelLoadRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return INFERENCE.load_model(
            req.model_id, n_ctx=req.n_ctx, n_threads=req.n_threads, n_batch=req.n_batch,
            n_gpu_layers=req.n_gpu_layers, force=req.force,
        )
    except Exception as exc:
        raise _inference_http(exc)


@app.post("/api/v1/inference/switch")
def inference_switch_model(req: ModelLoadRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return INFERENCE.switch_model(
            req.model_id, n_ctx=req.n_ctx, n_threads=req.n_threads, n_batch=req.n_batch,
            n_gpu_layers=req.n_gpu_layers, force=req.force,
        )
    except Exception as exc:
        raise _inference_http(exc)


@app.post("/api/v1/inference/unload")
def inference_unload_model(authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return INFERENCE.unload_model()
    except Exception as exc:
        raise _inference_http(exc)


@app.delete("/api/v1/inference/models/{model_id}")
def inference_delete_model(model_id: str, delete_file: bool = False,
                           authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return INFERENCE.delete_model(model_id, delete_file=delete_file)
    except Exception as exc:
        raise _inference_http(exc)


@app.post("/api/v1/inference/cancel")
def inference_cancel(authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"cancel_requested": INFERENCE.request_cancel()}


@app.post("/api/v1/inference/generate")
def inference_generate(req: GenerateRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return INFERENCE.generate(
            messages=req.messages, prompt=req.prompt, max_tokens=req.max_tokens,
            temperature=req.temperature, top_p=req.top_p, top_k=req.top_k, seed=req.seed,
            timeout_seconds=req.timeout_seconds,
        )
    except Exception as exc:
        raise _inference_http(exc)


@app.post("/api/v1/inference/generate/stream")
def inference_generate_stream(req: GenerateRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    if not INFERENCE.is_available():
        raise HTTPException(409, "No model is loaded. Load a GGUF model first.")
    if not isinstance(req.messages, list) and not (req.prompt and req.prompt.strip()):
        raise HTTPException(400, "Provide messages or a prompt.")

    def event_stream():
        events: "_queue.Queue[Any]" = _queue.Queue()
        cancel_event = _threading.Event()
        done = object()
        holder: dict[str, Any] = {}

        def run_generation() -> None:
            try:
                def on_token(piece: str) -> None:
                    events.put(("token", piece))
                holder["result"] = INFERENCE.generate(
                    messages=req.messages, prompt=req.prompt, max_tokens=req.max_tokens,
                    temperature=req.temperature, top_p=req.top_p, top_k=req.top_k, seed=req.seed,
                    cancel_event=cancel_event, on_token=on_token, timeout_seconds=req.timeout_seconds,
                )
            except Exception as exc:
                holder["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                events.put(done)

        worker = _threading.Thread(target=run_generation, daemon=True, name="jarvis-stream")
        worker.start()
        try:
            yield "data: " + json.dumps({"event": "start", "model_id": INFERENCE.loaded_model_id()}) + "\n\n"
            while True:
                item = events.get()
                if item is done:
                    break
                yield "data: " + json.dumps({"event": "token", "text": item[1]}, ensure_ascii=False) + "\n\n"
            if "error" in holder:
                yield "data: " + json.dumps({"event": "error", "error": holder["error"]}, ensure_ascii=False) + "\n\n"
            else:
                result = holder.get("result", {})
                payload = {"event": "done", "text": result.get("text", ""), "cancelled": result.get("cancelled", False),
                           "finish_reason": result.get("finish_reason"),
                           "generated_tokens": result.get("generated_tokens"),
                           "prompt_tokens": result.get("prompt_tokens"),
                           "tokens_per_second": result.get("tokens_per_second"),
                           "elapsed_ms": result.get("elapsed_ms"), "model_id": result.get("model_id")}
                yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
        except GeneratorExit:
            cancel_event.set()
            raise
        finally:
            cancel_event.set()
            worker.join(timeout=5)

    return StreamingResponse(event_stream(), media_type="application/x-ndjson")


# ------------------------------------------------------------------ skills
class SkillExecuteRequest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    actor: str = Field(default="orchestrator", min_length=2, max_length=60)
    task_id: str | None = Field(default=None, max_length=80)
    approved: bool = False


@app.get("/api/v1/skills")
def skills_list(actor: str | None = None, capability: str | None = None,
                authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"skills": SKILLS.list_skills(capability=capability, actor=actor)}


@app.get("/api/v1/skills/history")
def skills_history(limit: int = 50, skill_id: str | None = None, task_id: str | None = None,
                   authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"history": SKILLS.history(limit=limit, skill_id=skill_id, task_id=task_id)}


@app.get("/api/v1/skills/{skill_id}")
def skills_get(skill_id: str, actor: str | None = None, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        spec = SKILLS.get(skill_id)
    except SkillNotFoundError as exc:
        raise HTTPException(404, str(exc))
    row = SKILLS.public_skill(spec)
    if actor:
        agent = AGENTS.get(actor)
        row["allowed_for_actor"] = bool(agent and SKILLS.agent_can_execute(agent, skill_id))
    return row


@app.post("/api/v1/skills/{skill_id}/execute")
def skills_execute(skill_id: str, req: SkillExecuteRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SKILLS.execute(
            skill_id, req.arguments, actor=req.actor, task_id=req.task_id, approved=req.approved,
            services={},
        )
    except SkillNotFoundError as exc:
        raise HTTPException(404, str(exc))
    except PermissionDenied as exc:
        raise HTTPException(403, str(exc))
    except ApprovalRequired as exc:
        raise HTTPException(409, {"message": str(exc), "approval_required": True, "approval": exc.approval})
    except SkillInputError as exc:
        raise HTTPException(422, {"message": str(exc), "errors": exc.errors})
    except (SkillOutputError, SkillExecutionError):
        raise HTTPException(500, "Skill execution failed safely; no partial result was accepted.")
    except SkillError as exc:
        raise HTTPException(500, str(exc))


# ------------------------------------------------------------------ shared persistent memory
class MemoryWriteRequest(BaseModel):
    scope: str = Field(min_length=4, max_length=20)
    scope_id: str = Field(default="default", min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=8000)
    kind: str = Field(default="note", max_length=40)
    tags: list[str] = Field(default_factory=list, max_length=20)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    source_task_id: str | None = Field(default=None, max_length=80)

class MemoryContextRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=1000)
    project_id: str = Field(default="default", min_length=1, max_length=120)
    task_id: str | None = Field(default=None, max_length=80)
    agent_id: str | None = Field(default=None, max_length=60)
    limit: int = Field(default=6, ge=1, le=20)
    budget_chars: int = Field(default=3500, ge=500, le=12000)


@app.get("/api/v1/memory/stats")
def memory_stats(authorization: str | None = Header(default=None)):
    auth(authorization)
    return MEMORY.stats()


@app.get("/api/v1/memory")
def memory_list(scope: str | None = None, scope_id: str | None = None, limit: int = 20,
                authorization: str | None = Header(default=None)):
    auth(authorization)
    if scope and scope not in ("project", "task", "agent", "conversation", "knowledge"):
        raise HTTPException(400, "Unknown memory scope.")
    return {"items": MEMORY.recent(scope=scope, scope_id=scope_id, limit=limit)}


@app.get("/api/v1/memory/search")
def memory_search(q: str = "", scope: str | None = None, scope_id: str | None = None, limit: int = 8,
                  authorization: str | None = Header(default=None)):
    auth(authorization)
    if len(q) > 500:
        raise HTTPException(400, "Search query is too long.")
    scopes = [scope] if scope else None
    if scope and scope not in ("project", "task", "agent", "conversation", "knowledge"):
        raise HTTPException(400, "Unknown memory scope.")
    return {"items": MEMORY.search(q, scopes=scopes, scope_id=scope_id, limit=limit)}


@app.post("/api/v1/memory/context")
def memory_context(req: MemoryContextRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    return MEMORY.build_context(req.goal, project_id=req.project_id, task_id=req.task_id,
                                agent_id=req.agent_id, limit=req.limit, budget_chars=req.budget_chars)


@app.post("/api/v1/memory")
def memory_write(req: MemoryWriteRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return MEMORY.remember(req.scope, req.scope_id, req.content, kind=req.kind, tags=req.tags,
                               importance=req.importance, source_task_id=req.source_task_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/v1/memory/{entry_id}")
def memory_delete(entry_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    if not MEMORY.forget(entry_id):
        raise HTTPException(404, "Memory entry not found.")
    return {"deleted": entry_id}


# ------------------------------------------------------------------ dynamic agents / swarm checkpoints
class AgentCreateRequest(BaseModel):
    agent_id: str = Field(min_length=2, max_length=41)
    name: str = Field(min_length=2, max_length=80)
    role: str = Field(min_length=2, max_length=60)
    objective: str = Field(min_length=3, max_length=400)
    capabilities: list[str] = Field(min_length=1, max_length=24)
    permissions: list[str] | None = None
    skills: list[str] = Field(default_factory=list, max_length=40)


@app.post("/api/v1/swarm/agents")
def swarm_create_agent(req: AgentCreateRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    unknown_skills = [s for s in req.skills if s not in SKILLS.skill_ids()]
    if unknown_skills:
        raise HTTPException(400, "Unknown skill(s): " + ", ".join(unknown_skills))
    try:
        agent = AGENTS.create(
            req.agent_id, req.name, req.role, req.objective, capabilities=req.capabilities,
            permissions=req.permissions, skills=req.skills,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    spec = AGENTS.get(agent.agent_id)
    return {"agent": {**{k: v for k, v in agent.__dict__.items() if k not in ("capabilities", "permissions", "skills", "tools")},
                      "capabilities": list(agent.capabilities), "permissions": list(agent.permissions),
                      "skills": list(agent.skills), "tools": [],
                      "allowed_skills": SKILLS.skills_for_agent(spec) if spec else []}}


@app.delete("/api/v1/swarm/agents/{agent_id}")
def swarm_delete_agent(agent_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        removed = AGENTS.delete(agent_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if not removed:
        raise HTTPException(404, "Agent not found.")
    return {"deleted": agent_id}


@app.get("/api/v1/swarm/tasks/{task_id}/checkpoints")
def swarm_task_checkpoints(task_id: str, limit: int = 200, authorization: str | None = Header(default=None)):
    auth(authorization)
    if not SWARM.get_task(task_id):
        raise HTTPException(404, "Swarm task not found.")
    return {"task_id": task_id, "checkpoints": SWARM.checkpoints(task_id, limit)}


@app.get("/api/v1/swarm/checkpoints/{task_id}")
def swarm_checkpoints_alias(task_id: str, limit: int = 200, authorization: str | None = Header(default=None)):
    auth(authorization)
    if not SWARM.get_task(task_id):
        raise HTTPException(404, "Swarm task not found.")
    return {"task_id": task_id, "checkpoints": SWARM.checkpoints(task_id, limit)}
