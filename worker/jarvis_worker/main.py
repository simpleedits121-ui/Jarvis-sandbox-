from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import time
import threading
import uuid
from uuid import UUID
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field, conlist


def bounded_list(item_type: Any, minimum: int, maximum: int):
    """Build a bounded list field with Pydantic v1/v2 keyword compatibility."""
    try:
        return conlist(item_type, min_length=minimum, max_length=maximum)
    except TypeError:
        return conlist(item_type, min_items=minimum, max_items=maximum)


def model_data(model: BaseModel, *, exclude_none: bool = False) -> dict[str, Any]:
    """Serialize request models on both Pydantic major versions."""
    dump = getattr(model, "model_dump", None)
    if callable(dump):
        return dump(exclude_none=exclude_none)
    return model.dict(exclude_none=exclude_none)

APP_ROOT = Path(os.environ.get("JARVIS_WORKSPACE", Path.home() / "storage" / "downloads" / "JARVIS_WORKSPACE")).resolve()
UPLOADS = APP_ROOT / "uploads"
OUTPUTS = APP_ROOT / "outputs"
JOBS = APP_ROOT / "jobs"
MAX_WORKSPACE_UPLOAD_BYTES = 100 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024
for folder in (APP_ROOT, UPLOADS, OUTPUTS, JOBS):
    folder.mkdir(parents=True, exist_ok=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_json(path: Path, value: Any) -> None:
    """Replace one persisted record atomically so restart cannot observe a partial JSON write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("xb", buffering=0) as stream:
            stream.write(json.dumps(value, indent=2, ensure_ascii=False).encode("utf-8"))
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)

HOST = os.environ.get("JARVIS_HOST", "127.0.0.1")
PORT = int(os.environ.get("JARVIS_PORT", "8765"))
ACCESS_TOKEN = os.environ.get("JARVIS_ACCESS_TOKEN", "")
THREED_PROVIDER_URL = ""  # Local-only build: external image-to-3D providers are disabled.
THREED_PROVIDER_TOKEN = os.environ.get("JARVIS_3D_PROVIDER_TOKEN", "")
LLM_BASE_URL = os.environ.get("JARVIS_LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.environ.get("JARVIS_LLM_API_KEY", "")
LLM_MODEL = os.environ.get("JARVIS_LLM_MODEL", "")

app = FastAPI(title="JARVIS Sandbox Worker", version="0.4.0")
RATE_LIMITS = {
    ("POST", "/api/v1/agent/chat"): (10, 60),
    ("POST", "/api/v1/agent/tasks"): (20, 60),
    ("POST", "/api/v1/swarm/regions/assemble"): (4, 60),
    ("POST", "/api/v1/3d/jobs"): (6, 60),
    ("POST", "/api/v1/character/generate"): (3, 60),
}
_rate_lock = threading.Lock()
_rate_events: dict[tuple[str, str, str], deque[float]] = {}


@app.middleware("http")
async def enforce_expensive_route_limits(request, call_next):
    policy = RATE_LIMITS.get((request.method, request.url.path))
    if (policy is None and request.method == "POST"
            and re.fullmatch(r"/api/v1/agent/tasks/[0-9a-fA-F-]{36}/run", request.url.path)):
        policy = (6, 60)
    if (policy is None and request.method == "POST"
            and re.fullmatch(r"/api/v1/agent/tasks/[0-9a-fA-F-]{36}/retry", request.url.path)):
        policy = (3, 60)
    if policy is None:
        return await call_next(request)
    limit, window_seconds = policy
    client_id = request.client.host if request.client else "unknown"
    key = (client_id, request.method, request.url.path)
    now = time.monotonic()
    with _rate_lock:
        events = _rate_events.setdefault(key, deque())
        while events and now - events[0] >= window_seconds:
            events.popleft()
        if len(events) >= limit:
            retry_after = max(1, int(window_seconds - (now - events[0])))
            return JSONResponse(
                status_code=429,
                content={"detail": "Request rate limit reached; retry after the indicated delay."},
                headers={"Retry-After": str(retry_after)},
            )
        events.append(now)
        if len(_rate_events) > 512:
            stale_before = now - 600
            for stale_key in [key for key, rows in _rate_events.items()
                              if not rows or rows[-1] < stale_before]:
                _rate_events.pop(stale_key, None)
            while len(_rate_events) > 512:
                oldest_key = min(
                    _rate_events,
                    key=lambda candidate: _rate_events[candidate][-1]
                    if _rate_events[candidate] else float("-inf"),
                )
                _rate_events.pop(oldest_key, None)
    return await call_next(request)

agent_tasks: dict[str, dict[str, Any]] = {}
three_d_jobs: dict[str, dict[str, Any]] = {}
for saved_job in JOBS.glob("3d-*.json"):
    try:
        row = json.loads(saved_job.read_text())
        three_d_jobs[row["job_id"]] = row
    except Exception:
        pass

def persist_3d_job(row: dict[str, Any]) -> None:
    atomic_write_json(JOBS / f"3d-{row['job_id']}.json", row)

def auth(authorization: str | None) -> None:
    # Loopback-only mode is safe for same-device use. Network binding requires a token.
    if HOST not in ("127.0.0.1", "localhost", "::1") and not ACCESS_TOKEN:
        raise HTTPException(503, "Set JARVIS_ACCESS_TOKEN before exposing the worker to a network.")
    expected = f"Bearer {ACCESS_TOKEN}"
    supplied = authorization or ""
    if ACCESS_TOKEN and not hmac.compare_digest(supplied, expected):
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
    # Stream into a same-directory temporary file. This keeps memory bounded and
    # ensures a rejected upload cannot truncate a previously uploaded asset.
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.upload")
    size = 0
    try:
        with temporary.open("xb") as stream:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_WORKSPACE_UPLOAD_BYTES:
                    raise HTTPException(413, "Maximum upload size is 100 MB.")
                stream.write(chunk)
        temporary.replace(target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return {"name": target.name, "size": size}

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
    try:
        task = SWARM.create_task(req.task)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(503 if isinstance(exc, RuntimeError) else 400, str(exc))
    return {**task, "task": task["goal"],
            "note": f"Persistent swarm task created. Run it at /api/v1/agent/tasks/{task['task_id']}/run."}

def load_agent_task(task_id: str) -> dict[str, Any] | None:
    """Reload one persisted task after a worker restart without trusting path input."""
    try:
        canonical_id = str(UUID(task_id))
    except (ValueError, TypeError, AttributeError):
        return None
    path = JOBS / f"agent-{canonical_id}.json"
    try:
        if path.is_symlink() or path.resolve().parent != JOBS.resolve():
            return None
    except OSError:
        return None
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(row, dict) or row.get("task_id") != canonical_id:
        return None
    if not isinstance(row.get("task"), str) or not isinstance(row.get("created_at"), int):
        return None
    if row.get("status") not in {"queued", "running", "completed", "blocked", "failed"}:
        return None
    # Legacy pre-swarm task records may contain an in-flight state. Never resume
    # an interrupted operation as if it had completed.
    if row["status"] == "running":
        row["status"] = "blocked"
        row["note"] = "Worker restarted while this task was running; retry is required."
        try:
            atomic_write_json(path, row)
        except OSError:
            pass
    return row

@app.get("/api/v1/agent/tasks/{task_id}")
def get_agent_task(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    coordinated = SWARM.get_task(task_id)
    if coordinated is not None:
        return {**coordinated, "task": coordinated.get("goal", "")}
    if task_id not in agent_tasks:
        restored = load_agent_task(task_id)
        if restored is not None:
            agent_tasks[task_id] = restored
    if task_id not in agent_tasks:
        raise HTTPException(404, "Task not found.")
    return agent_tasks[task_id]

@app.post("/api/v1/agent/tasks/{task_id}/run")
def run_agent_task(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.run_task(task_id)
    except KeyError:
        raise HTTPException(404, "Task not found.")
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(409, str(exc))

@app.post("/api/v1/agent/tasks/{task_id}/retry")
def retry_agent_task(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.retry_task(task_id)
    except KeyError:
        raise HTTPException(404, "Task not found.")
    except ValueError as exc:
        raise HTTPException(409, str(exc))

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
    load_config, public_config, save_config, pending_dir, list_approvals,
    run_approved_action, probe_local_models, call_model, validate_local_model_url,
    build_skill_registry, normalize_model_routes, routed_model,
)
from .projects import ProjectCatalog

class SkillStateRequest(BaseModel):
    enabled: bool

PROJECTS = ProjectCatalog(APP_ROOT)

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
        if field == "local_base_url" and value:
            try:
                value = validate_local_model_url(value)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
        config[field] = value
    # Older Android clients omit task routes; keep existing route settings when
    # an older client saves only the default endpoint/model pair.
    fields_set = getattr(req, "model_fields_set", getattr(req, "__fields_set__", set()))
    if "model_routes" in fields_set:
        try:
            config["model_routes"] = normalize_model_routes(req.model_routes)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    if req.clear_remote_key:
        config["remote_api_key"] = ""
    elif req.remote_api_key is not None and req.remote_api_key.strip():
        config["remote_api_key"] = req.remote_api_key.strip()
    save_config(APP_ROOT, config)
    return public_config(config)

@app.get("/api/v1/agent/local-models")
async def discover_agent_local_models(authorization: str | None = Header(default=None)):
    auth(authorization)
    config = load_config(APP_ROOT)
    try:
        return await probe_local_models(config.get("local_base_url", ""))
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        return {"available": False, "models": [], "count": 0, "error": type(exc).__name__}

@app.post("/api/v1/agent/chat")
async def agent_chat(req: AgentChatRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    lower = req.message.lower()
    creation_request = (
        any(word in lower for word in ("create", "build", "make", "generate"))
        and any(word in lower for word in ("scene", "lab", "laboratory", "room", "environment", "studio", "workshop"))
    )
    if not creation_request:
        return await handle_chat(APP_ROOT, req, spatial_engine=SPATIAL)

    task = SWARM.create_task(req.message)
    result = await handle_chat(
        APP_ROOT, req, spatial_engine=SPATIAL, swarm_runtime=SWARM,
        task_id=task["task_id"],
    )
    coordination_error = None
    try:
        coordinated = SWARM.run_task(task["task_id"])
    except Exception as exc:
        coordinated = SWARM.get_task(task["task_id"]) or task
        coordination_error = type(exc).__name__

    spatial_action = next((action.get("result") for action in result.get("actions", [])
                           if isinstance(action, dict) and isinstance(action.get("result"), dict)
                           and action["result"].get("type") == "spatial_scene"), None)
    artifact = None
    validation_error = None
    if isinstance(spatial_action, dict):
        relative = spatial_action.get("glb_path", "")
        candidate = (APP_ROOT / str(relative)).resolve()
        if APP_ROOT not in candidate.parents or not candidate.is_file():
            validation_error = "Generated GLB is missing or outside the project workspace"
        else:
            header = candidate.read_bytes()[:12]
            if (len(header) != 12 or header[:4] != b"glTF"
                    or int.from_bytes(header[4:8], "little") != 2
                    or int.from_bytes(header[8:12], "little") != candidate.stat().st_size):
                validation_error = "Generated GLB failed structural validation"
            else:
                artifact = {
                    "filename": candidate.name, "path": str(candidate.relative_to(APP_ROOT)),
                    "size": candidate.stat().st_size,
                    "sha256": sha256_file(candidate),
                }
    else:
        validation_error = "No spatial geometry skill produced a GLB artifact"

    status = "completed" if artifact and coordinated.get("status") == "review" else "incomplete"
    project = PROJECTS.save({
        "project_id": task["task_id"], "goal": req.message,
        "status": status, "reasoning_mode": "local_model" if result.get("provider") == "local" else "deterministic_fallback",
        "swarm_status": coordinated.get("status", "unknown"),
        "reasoning_available": bool(coordinated.get("reasoning_available", False)),
        "artifact": artifact, "validation_error": validation_error,
        "coordination_error": coordination_error,
        "created_at": int(time.time()),
    })
    if artifact:
        SWARM.record_world_fact(
            "geometry", "artifact",
            f"Project {project['project_id']} exported and structurally validated {artifact['filename']} ({artifact['size']} bytes)",
            task_id=task["task_id"], entity_id=spatial_action.get("region_id"),
        )
    result["workflow"] = {
        "project_id": project["project_id"], "status": status,
        "task_id": task["task_id"], "swarm_status": coordinated.get("status", "unknown"),
        "reasoning_available": project["reasoning_available"],
        "artifact": artifact, "validation_error": validation_error,
        "coordination_error": coordination_error,
        "note": "Swarm specialist reports are coordination/checklist work. Geometry was executed by the registered Spatial Forge skill under a persisted region lease.",
    }
    result.setdefault("worker_trace", []).extend([
        f"Swarm task: {coordinated.get('status', 'unknown')}",
        f"Project persistence: {project['project_id']} v{project['version']}",
        f"Artifact validation: {'passed' if artifact else 'failed'}",
    ])
    return result

@app.get("/api/v1/projects")
def list_projects(limit: int = 50, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"projects": PROJECTS.list(limit)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.get("/api/v1/projects/{project_id}")
def get_project(project_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    project = PROJECTS.get(project_id)
    if not project:
        raise HTTPException(404, "Project not found.")
    return project

@app.get("/api/v1/projects/{project_id}/artifact")
def download_project_artifact(project_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    project = PROJECTS.get(project_id)
    artifact = project.get("artifact") if project else None
    if not isinstance(artifact, dict):
        raise HTTPException(404, "Project artifact not found.")
    target = (APP_ROOT / str(artifact.get("path", ""))).resolve()
    if APP_ROOT not in target.parents or not target.is_file():
        raise HTTPException(404, "Project artifact not found.")
    if target.stat().st_size != artifact.get("size") or sha256_file(target) != artifact.get("sha256"):
        raise HTTPException(409, "Project artifact integrity check failed.")
    return FileResponse(target, filename=target.name, media_type="model/gltf-binary")

@app.get("/api/v1/skills")
def list_skills(authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"skills": build_skill_registry(APP_ROOT, SPATIAL).list()}

@app.put("/api/v1/skills/{skill_id}/state")
def update_skill_state(skill_id: str, req: SkillStateRequest,
                       authorization: str | None = Header(default=None)):
    auth(authorization)
    registry = build_skill_registry(APP_ROOT, SPATIAL)
    try:
        return {"skill": registry.set_enabled(skill_id, req.enabled)}
    except KeyError:
        raise HTTPException(404, "Skill not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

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
    if not req.approved:
        row["status"] = "rejected"
        row["result"] = "Rejected by user."
    else:
        result = run_approved_action(APP_ROOT, row["action"], row.get("arguments", {}))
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
from .spatial.nanobot import GeometryNanobotRuntime
from .swarm.nanobots import NanobotCoordinator
from .spatial.export import export_scene as export_spatial_scene
from .spatial.export import _quaternion as spatial_quaternion

class SwarmTaskRequest(BaseModel):
    goal: str = Field(min_length=3, max_length=4000)

class SwarmBatchRunRequest(BaseModel):
    task_ids: bounded_list(str, 1, 5)

class SwarmLeaseRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    entity_id: str = Field(min_length=1, max_length=128)
    task_id: str | None = Field(default=None, max_length=64)
    ttl_seconds: int = Field(default=30, ge=5, le=300)

class SwarmLeaseReleaseRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    entity_id: str = Field(min_length=1, max_length=128)
    lease_id: str = Field(min_length=1, max_length=64)


class SwarmRegionLeaseRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    region_id: str = Field(min_length=1, max_length=128)
    bounds: dict[str, Any]
    task_id: str | None = Field(default=None, max_length=64)
    ttl_seconds: int = Field(default=30, ge=5, le=300)

class SwarmRegionLeaseReleaseRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    region_id: str = Field(min_length=1, max_length=128)
    lease_id: str = Field(min_length=1, max_length=64)





class SwarmRegionBuildRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    region_id: str = Field(min_length=1, max_length=128)
    lease_id: str = Field(min_length=1, max_length=64)
    operations: bounded_list(dict, 1, 32)
    note: str | None = Field(default=None, max_length=500)

class SwarmRegionAssemblyRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=64)
    region_ids: bounded_list(str, 1, 64)

class SwarmRegionProgressRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    region_id: str = Field(min_length=1, max_length=128)
    lease_id: str = Field(min_length=1, max_length=64)
    status: str
    progress: int = Field(ge=0, le=100)
    note: str | None = Field(default=None, max_length=500)

class SwarmRegionBatchRequest(BaseModel):
    claims: bounded_list(dict, 1, 64)

class SwarmRegionScheduleRequest(BaseModel):
    region_id: str = Field(min_length=1, max_length=96)
    bounds: dict[str, Any]
    divisions: list[int]
    task_id: str | None = Field(default=None, max_length=64)
    ttl_seconds: int = Field(default=60, ge=5, le=300)

class SwarmRegionPartitionRequest(BaseModel):
    region_id: str = Field(min_length=1, max_length=96)
    bounds: dict[str, Any]
    divisions: list[int]

class SwarmBoundaryPublishRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    recipient_agent_id: str = Field(min_length=3, max_length=32)
    region_id: str = Field(min_length=1, max_length=128)
    lease_id: str = Field(min_length=1, max_length=64)
    boundary_id: str = Field(min_length=1, max_length=128)
    axis: str
    side: str
    coordinate: float
    span: list[list[float]]
    data: dict[str, Any] = Field(default_factory=dict)
    task_id: str | None = Field(default=None, max_length=64)

class SwarmBoundaryAckRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    decision: str
    note: str | None = Field(default=None, max_length=500)

class SwarmWorldFactRequest(BaseModel):
    agent_id: str = Field(min_length=3, max_length=32)
    kind: str = Field(min_length=3, max_length=24)
    content: str = Field(min_length=1, max_length=1000)
    task_id: str | None = Field(default=None, max_length=64)
    entity_id: str | None = Field(default=None, max_length=128)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)

async def _swarm_local_model_review(goal: str, reports: list[dict[str, str]]) -> str:
    config = load_config(APP_ROOT)
    base_url = config.get("local_base_url", "").strip()
    model_id = routed_model(config, "review")
    if not base_url or not model_id:
        return ""
    messages = [
        {"role": "system", "content": (
            "You are JARVIS's local NanoSwarm supervisor. Review the completed specialist reports. "
            "Identify contradictions, missing deliverables, risks and the next concrete steps. "
            "Do not claim that geometry was generated, images were understood, or visual quality was verified. "
            "This is a report-only review; do not request tools or external services. Be concise."
        )},
        {"role": "user", "content": json.dumps(
            {"goal": goal[:3000], "specialist_reports": reports}, ensure_ascii=False
        )},
    ]
    return await asyncio.wait_for(call_model(base_url, model_id, "", messages), timeout=45.0)


def _execute_spatial_swarm_agent(agent_id: str, goal: str, task: dict[str, Any]) -> str | None:
    """Perform evidence-based geometry/material/export checks for chat-built scenes."""
    if agent_id not in {"geometry", "appearance", "quality"}:
        return None
    task_id = str(task.get("task_id", ""))
    region = next((row for row in SWARM.list_region_work()
                   if row.get("task_id") == task_id and row.get("agent_id") == "geometry"), None)
    if region is None:
        return None
    if region.get("status") != "complete" or region.get("progress") != 100:
        raise RuntimeError("Spatial build region has not reached validated completion")
    region_id = str(region.get("region_id", ""))
    objects = [row for row in SPATIAL.snapshot()["scene"].get("objects", [])
               if isinstance(row, dict) and row.get("region") == region_id]
    if not objects:
        raise RuntimeError("Completed geometry region contains no persisted objects")
    if agent_id == "geometry":
        if any(not isinstance(obj.get("transform"), dict) for obj in objects):
            raise RuntimeError("Geometry validation found a malformed transform")
        return f"Geometry Agent verified {len(objects)} persisted scene objects in completed region {region_id}."
    if agent_id == "appearance":
        for obj in objects:
            material = obj.get("material")
            color = material.get("base_color") if isinstance(material, dict) else None
            if (not isinstance(color, list) or len(color) != 4
                    or not isinstance(material.get("roughness"), (int, float))):
                raise RuntimeError(f"Appearance validation failed for {obj.get('name', 'unnamed object')}")
        return f"Appearance Agent verified PBR color and roughness on {len(objects)} constructed objects."

    artifact = OUTPUTS / f"jarvis_spatial_scene_{re.sub(r'[^A-Za-z0-9_-]', '', task_id)[:48]}.glb"
    if not artifact.is_file():
        raise RuntimeError("Quality Agent could not find the region GLB export")
    data = artifact.read_bytes()
    if (len(data) < 20 or data[:4] != b"glTF"
            or int.from_bytes(data[4:8], "little") != 2
            or int.from_bytes(data[8:12], "little") != len(data)):
        raise RuntimeError("Quality Agent rejected an invalid GLB header")
    json_length = int.from_bytes(data[12:16], "little")
    if json_length < 2 or 20 + json_length > len(data):
        raise RuntimeError("Quality Agent rejected an invalid GLB JSON chunk")
    document = json.loads(data[20:20 + json_length].decode("utf-8").strip())
    if len(document.get("nodes", [])) < len(objects):
        raise RuntimeError("Quality Agent found fewer GLB nodes than scene objects")
    return f"Quality Agent verified GLB v2 structure and {len(document['nodes'])} exported nodes; visual appearance remains unverified."


SWARM = SwarmRuntime(APP_ROOT, model_review=_swarm_local_model_review,
                     agent_executor=_execute_spatial_swarm_agent)

@app.get("/api/v1/swarm/resources")
def swarm_resource_limits(authorization: str | None = Header(default=None)):
    auth(authorization)
    return SWARM._resource_snapshot()

@app.get("/api/v1/swarm/agents")
def swarm_agents(authorization: str | None = Header(default=None)):
    auth(authorization)
    config = load_config(APP_ROOT)
    mode = "local_model_supervised" if routed_model(config, "review") else "offline_coordination"
    return {"agents": SWARM.agents(), "mode": mode}

@app.get("/api/v1/swarm/agents/{agent_id}/lifecycle")
def swarm_agent_lifecycle(agent_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.agent_lifecycle(agent_id)
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")

@app.post("/api/v1/swarm/agents/{agent_id}/{action}")
def swarm_set_agent_lifecycle(agent_id: str, action: str,
                              authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.set_agent_lifecycle(agent_id, action)
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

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

@app.post("/api/v1/swarm/tasks/{task_id}/retry")
def swarm_retry_task(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.retry_task(task_id)
    except KeyError:
        raise HTTPException(404, "Swarm task not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/tasks/{task_id}/run")
def swarm_run_task(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.run_task(task_id)
    except KeyError:
        raise HTTPException(404, "Swarm task not found.")
    except ValueError as exc:
        raise HTTPException(409, str(exc))

@app.post("/api/v1/swarm/tasks/recover")
def swarm_recover_tasks(req: SwarmBatchRunRequest,
                        authorization: str | None = Header(default=None)):
    """Retry selected blocked tasks; completed agent checkpoints remain intact."""
    auth(authorization)
    try:
        return SWARM.recover_tasks(req.task_ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/v1/swarm/tasks/run-batch")
def swarm_run_batch(req: SwarmBatchRunRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.run_tasks(req.task_ids)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.get("/api/v1/swarm/tasks/{task_id}/messages")
def swarm_task_messages(task_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    if not SWARM.get_task(task_id):
        raise HTTPException(404, "Swarm task not found.")
    return {"messages": SWARM.messages(task_id)}

@app.get("/api/v1/swarm/world")
def swarm_world_state(task_id: str | None = None, entity_id: str | None = None,
                      agent_id: str | None = None, kind: str | None = None,
                      limit: int = 200,
                      authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.world_state(task_id, entity_id, agent_id, kind, limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/world/facts")
def swarm_record_world_fact(req: SwarmWorldFactRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.record_world_fact(
            req.agent_id, req.kind, req.content, req.task_id, req.entity_id, req.confidence
        )
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.get("/api/v1/swarm/leases")
def swarm_entity_leases(authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"leases": SWARM.entity_leases()}

@app.post("/api/v1/swarm/leases")
def swarm_acquire_entity_lease(req: SwarmLeaseRequest,
                               authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.acquire_entity_lease(req.agent_id, req.entity_id, req.task_id, req.ttl_seconds)
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/leases/release")
def swarm_release_entity_lease(req: SwarmLeaseReleaseRequest,
                               authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.release_entity_lease(req.agent_id, req.entity_id, req.lease_id)
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))



@app.get("/api/v1/swarm/regions")
def swarm_region_leases(authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"leases": SWARM.region_leases()}

@app.post("/api/v1/swarm/regions")
def swarm_acquire_region_lease(req: SwarmRegionLeaseRequest,
                               authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.acquire_region_lease(
            req.agent_id, req.region_id, req.bounds, req.task_id, req.ttl_seconds
        )
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/regions/release")
def swarm_release_region_lease(req: SwarmRegionLeaseReleaseRequest,
                               authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.release_region_lease(req.agent_id, req.region_id, req.lease_id)
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))





@app.get("/api/v1/swarm/regions/work")
def swarm_list_region_work(status: str | None = None, agent_id: str | None = None,
                           authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"regions": SWARM.list_region_work(status, agent_id)}
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/regions/build")
def swarm_build_region(req: SwarmRegionBuildRequest,
                       authorization: str | None = Header(default=None)):
    """Execute real editable scene primitives only while the caller owns the region lease."""
    auth(authorization)
    lease = next((row for row in SWARM.region_leases()
                  if row.get("region_id") == req.region_id
                  and row.get("agent_id") == req.agent_id
                  and row.get("lease_id") == req.lease_id), None)
    if lease is None:
        raise HTTPException(409, "A live matching region lease is required.")
    bounds = lease.get("bounds", {})
    minimum, maximum = bounds.get("min"), bounds.get("max")
    if not isinstance(minimum, list) or not isinstance(maximum, list):
        raise HTTPException(409, "Region lease has invalid bounds.")
    prepared = []
    for item in req.operations:
        if item.get("operation") not in {"create_primitive", "create_terrain_chunk"}:
            raise HTTPException(400, "Region build accepts primitive or terrain-chunk operations only.")
        transform = item.get("transform") if isinstance(item.get("transform"), dict) else {}
        position = transform.get("position", [0, 0, 0])
        if not isinstance(position, list) or len(position) != 3:
            raise HTTPException(400, "Every primitive needs a three-axis position.")
        try:
            if any(isinstance(value, bool) for value in position):
                raise ValueError
            coordinates = [float(value) for value in position]
            if any(not math.isfinite(value) for value in coordinates):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(400, "Primitive position must contain finite numeric coordinates.")
        operation = dict(item)
        if operation.get("operation") == "create_terrain_chunk":
            params = operation.get("parameters", {})
            if not isinstance(params, dict):
                raise HTTPException(400, "Terrain parameters must be an object.")
            width, depth = params.get("width", 16.0), params.get("depth", 16.0)
            try:
                width, depth = float(width), float(depth)
                if (not math.isfinite(width) or not math.isfinite(depth)
                        or width < 0.1 or depth < 0.1):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                raise HTTPException(400, "Terrain width and depth must be finite positive numbers.")
            # Terrain chunks are centered on their transform position. Validate the
            # complete X/Z footprint, not just the center, before committing a batch.
            x, y, z = coordinates
            if (x - width / 2 < float(minimum[0]) or x + width / 2 > float(maximum[0])
                    or z - depth / 2 < float(minimum[2]) or z + depth / 2 > float(maximum[2])):
                raise HTTPException(400, "Terrain chunk footprint must fit inside the leased region.")
            amplitude = params.get("amplitude", 2.0)
            try:
                amplitude = float(amplitude)
            except (TypeError, ValueError, OverflowError):
                raise HTTPException(400, "Terrain amplitude must be finite and non-negative.")
            if (not math.isfinite(amplitude) or amplitude < 0 or amplitude > 10000
                    or y - amplitude < float(minimum[1]) or y + amplitude > float(maximum[1])):
                raise HTTPException(400, "Terrain height range must fit inside the leased region.")
        else:
            params = operation.get("parameters", {})
            if not isinstance(params, dict):
                raise HTTPException(400, "Primitive parameters must be an object.")
            primitive_type = operation.get("type", "")
            scale_value = params.get("radius", [1, 1, 1]) if primitive_type == "sphere" else params.get("size", [1, 1, 1])
            rotation = transform.get("rotation", [0, 0, 0])
            if not isinstance(scale_value, (list, tuple)) or len(scale_value) != 3:
                raise HTTPException(400, "Primitive size must contain three finite values.")
            if not isinstance(rotation, (list, tuple)) or len(rotation) != 3:
                raise HTTPException(400, "Primitive rotation must contain three finite values.")
            try:
                if any(isinstance(value, bool) for value in (*scale_value, *rotation)):
                    raise ValueError
                scale = [max(0.001, min(100.0, abs(float(value)))) for value in scale_value]
                angles = [math.radians(max(-360000.0, min(360000.0, float(value)))) for value in rotation]
                if any(not math.isfinite(float(value)) for value in (*scale_value, *rotation)):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                raise HTTPException(400, "Primitive size and rotation must contain finite numeric values.")
            cx, cy, cz = (math.cos(value / 2) for value in angles)
            sx, sy, sz = (math.sin(value / 2) for value in angles)
            qx = sx * cy * cz - cx * sy * sz
            qy = cx * sy * cz + sx * cy * sz
            qz = cx * cy * sz - sx * sy * cz
            qw = cx * cy * cz + sx * sy * sz
            matrix = (
                (1 - 2 * (qy*qy + qz*qz), 2 * (qx*qy - qz*qw), 2 * (qx*qz + qy*qw)),
                (2 * (qx*qy + qz*qw), 1 - 2 * (qx*qx + qz*qz), 2 * (qy*qz - qx*qw)),
                (2 * (qx*qz - qy*qw), 2 * (qy*qz + qx*qw), 1 - 2 * (qx*qx + qy*qy)),
            )
            extents = [sum(abs(matrix[axis][index]) * scale[index] for index in range(3))
                       for axis in range(3)]
            if any(coordinates[axis] - extents[axis] < float(minimum[axis])
                   or coordinates[axis] + extents[axis] > float(maximum[axis])
                   for axis in range(3)):
                raise HTTPException(400, "Primitive geometry must fit inside the leased region.")
        operation["region"] = req.region_id
        operation["worker"] = req.agent_id
        prepared.append(operation)
    try:
        created = SPATIAL.operation_batch(prepared)
        progress = SWARM.update_region_progress(
            req.agent_id, req.region_id, req.lease_id, "building",
            min(99, max(1, len(created) * 10)), req.note
        )
        return {"ok": True, "region_id": req.region_id,
                "created": len(created), "objects": created, "progress": progress}
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))


def _object_fits_region(obj: dict[str, Any], bounds: dict[str, Any]) -> bool:
    try:
        minimum = [float(value) for value in bounds["min"]]
        maximum = [float(value) for value in bounds["max"]]
        transform = obj["transform"]
        position = [float(value) for value in transform["position"]]
        if len(minimum) != 3 or len(maximum) != 3 or len(position) != 3:
            return False
        if obj.get("type") == "terrain_chunk":
            params = obj["parameters"]
            width, depth = float(params["width"]), float(params["depth"])
            amplitude = float(params["amplitude"])
            low = [position[0] - width / 2, position[1] - amplitude, position[2] - depth / 2]
            high = [position[0] + width / 2, position[1] + amplitude, position[2] + depth / 2]
        else:
            scale = [float(value) for value in obj["scale"]]
            rotation = [float(value) for value in transform.get("rotation", [0, 0, 0])]
            if len(scale) != 3 or len(rotation) != 3:
                return False
            qx, qy, qz, qw = spatial_quaternion(rotation)
            matrix = (
                (1 - 2 * (qy*qy + qz*qz), 2 * (qx*qy - qz*qw), 2 * (qx*qz + qy*qw)),
                (2 * (qx*qy + qz*qw), 1 - 2 * (qx*qx + qz*qz), 2 * (qy*qz - qx*qw)),
                (2 * (qx*qz - qy*qw), 2 * (qy*qz + qx*qw), 1 - 2 * (qx*qx + qy*qy)),
            )
            extent = [sum(abs(matrix[axis][index]) * abs(scale[index]) for index in range(3))
                      for axis in range(3)]
            low = [position[axis] - extent[axis] for axis in range(3)]
            high = [position[axis] + extent[axis] for axis in range(3)]
        values = (*minimum, *maximum, *low, *high)
        return all(math.isfinite(value) for value in values) and all(
            low[axis] >= minimum[axis] - 1e-6 and high[axis] <= maximum[axis] + 1e-6
            for axis in range(3)
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


@app.post("/api/v1/swarm/regions/assemble")
def swarm_assemble_regions(req: SwarmRegionAssemblyRequest,
                           authorization: str | None = Header(default=None)):
    """Assemble completed region geometry into one provenance-bearing editable GLB."""
    auth(authorization)
    if len(set(req.region_ids)) != len(req.region_ids):
        raise HTTPException(400, "Region IDs must be unique.")
    task = SWARM.get_task(req.task_id)
    if task is None:
        raise HTTPException(404, "Swarm task not found.")
    ledger = {row.get("region_id"): row for row in SWARM.list_region_work()
              if isinstance(row, dict) and isinstance(row.get("region_id"), str)}
    selected_work = []
    for region_id in req.region_ids:
        work = ledger.get(region_id)
        if (not work or work.get("task_id") != req.task_id
                or work.get("status") != "complete" or work.get("progress") != 100
                or not isinstance(work.get("bounds"), dict)):
            raise HTTPException(409, f"Region {region_id} has no completed task-owned work record.")
        try:
            normalized_bounds = SWARM._validate_region_bounds(work["bounds"])
        except ValueError:
            raise HTTPException(409, f"Region {region_id} has invalid persisted bounds.")
        selected_work.append({**work, "bounds": normalized_bounds})

    for index, left in enumerate(selected_work):
        for right in selected_work[index + 1:]:
            a, b = left["bounds"], right["bounds"]
            if all(max(a["min"][axis], b["min"][axis]) < min(a["max"][axis], b["max"][axis])
                   for axis in range(3)):
                raise HTTPException(409, "Selected region bounds overlap.")
            adjacent_axes = [axis for axis in range(3)
                             if (abs(a["max"][axis] - b["min"][axis]) <= 1e-6
                                 or abs(b["max"][axis] - a["min"][axis]) <= 1e-6)]
            shares_face = any(
                all(max(a["min"][other], b["min"][other]) < min(a["max"][other], b["max"][other])
                    for other in range(3) if other != axis)
                for axis in adjacent_axes
            )
            if shares_face and left.get("agent_id") != right.get("agent_id"):
                handoff = any(
                    row.get("status") == "accepted"
                    and row.get("task_id") == req.task_id
                    and ((row.get("region_id") == left["region_id"]
                          and row.get("recipient_region_id") == right["region_id"])
                         or (row.get("region_id") == right["region_id"]
                             and row.get("recipient_region_id") == left["region_id"]))
                    and ((row.get("region_id") == left["region_id"]
                          and row.get("agent_id") == left.get("agent_id")
                          and row.get("recipient_agent_id") == right.get("agent_id"))
                         or (row.get("region_id") == right["region_id"]
                             and row.get("agent_id") == right.get("agent_id")
                             and row.get("recipient_agent_id") == left.get("agent_id")))
                    for row in SWARM.list_boundaries(status="accepted")
                )
                if not handoff:
                    raise HTTPException(409, "Adjacent regions owned by different agents need an accepted boundary handoff.")

    snapshot = SPATIAL.snapshot()["scene"]
    region_ids = set(req.region_ids)
    objects = [obj for obj in snapshot.get("objects", [])
               if isinstance(obj, dict) and obj.get("region") in region_ids]
    if not objects:
        raise HTTPException(409, "Completed regions contain no persisted geometry.")
    for work in selected_work:
        owned = [obj for obj in objects if obj.get("region") == work["region_id"]]
        if not owned or any(obj.get("owner") != work.get("agent_id")
                            or not _object_fits_region(obj, work["bounds"]) for obj in owned):
            raise HTTPException(409, f"Region {work['region_id']} geometry is missing, has a different owner, or exceeds its bounds.")

    scene = {"scene_id": snapshot.get("scene_id", "main"),
             "version": snapshot.get("version", 1), "objects": objects}
    safe_task = re.sub(r"[^A-Za-z0-9_-]", "", req.task_id)[:48]
    if not safe_task:
        raise HTTPException(400, "Task ID cannot produce a safe artifact filename.")
    filename = f"jarvis_region_assembly_{safe_task}.glb"
    destination = OUTPUTS / filename
    try:
        report = export_spatial_scene(scene, destination)
        data = destination.read_bytes()
        if (len(data) < 20 or data[:4] != b"glTF"
                or int.from_bytes(data[4:8], "little") != 2
                or int.from_bytes(data[8:12], "little") != len(data)
                or report.get("objects") != len(objects)):
            raise ValueError("Assembly GLB structural validation failed")
    except (OSError, ValueError) as exc:
        raise HTTPException(500, f"Region assembly failed validation: {type(exc).__name__}")

    artifact = {"filename": filename, "path": str(destination.relative_to(APP_ROOT)),
                "size": destination.stat().st_size, "sha256": sha256_file(destination),
                "object_count": len(objects), "region_ids": req.region_ids}
    project = PROJECTS.save({
        "project_id": req.task_id, "goal": task.get("goal", "Assemble spatial regions"),
        "status": "completed", "reasoning_mode": "region_assembly",
        "swarm_status": task.get("status", "unknown"), "artifact": artifact,
        "validation_error": None, "created_at": int(time.time()),
    })
    SWARM.record_world_fact(
        "geometry", "artifact",
        f"Assembled {len(objects)} editable objects from {len(req.region_ids)} completed regions into {filename}; no mesh welding was performed.",
        task_id=req.task_id, entity_id=req.task_id,
    )
    return {"ok": True, "project": project, "artifact": artifact,
            "regions": [{"region_id": row["region_id"], "agent_id": row["agent_id"],
                         "status": row["status"], "bounds": row["bounds"]}
                        for row in selected_work],
            "export": report,
            "note": "Validated region objects were packaged into one editable GLB. Adjacent worker handoffs are checked; meshes are not welded."}

@app.post("/api/v1/swarm/regions/work")
def swarm_update_region_work(req: SwarmRegionProgressRequest,
                             authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.update_region_progress(
            req.agent_id, req.region_id, req.lease_id, req.status, req.progress, req.note
        )
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/regions/batch")
def swarm_acquire_region_batch(req: SwarmRegionBatchRequest,
                               authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.acquire_region_batch(req.claims)
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/regions/schedule")
def swarm_schedule_regions(req: SwarmRegionScheduleRequest,
                           authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.schedule_regions(req.region_id, req.bounds, req.divisions,
                                      req.task_id, req.ttl_seconds)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/regions/partition")
def swarm_partition_regions(req: SwarmRegionPartitionRequest,
                            authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.partition_region(req.region_id, req.bounds, req.divisions)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.get("/api/v1/swarm/boundaries")
def swarm_list_boundaries(agent_id: str | None = None, status: str | None = None,
                          authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"boundaries": SWARM.list_boundaries(agent_id, status)}
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/boundaries")
def swarm_publish_boundary(req: SwarmBoundaryPublishRequest,
                           authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return SWARM.publish_boundary(
            req.agent_id, req.recipient_agent_id, req.region_id, req.lease_id,
            req.boundary_id, req.axis, req.side, req.coordinate, req.span,
            req.data, req.task_id
        )
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/swarm/boundaries/{boundary_id}/acknowledge")
def swarm_acknowledge_boundary(boundary_id: str, req: SwarmBoundaryAckRequest,
                               authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        result = SWARM.acknowledge_boundary(boundary_id, req.agent_id, req.decision, req.note)
        if not result.get("found"):
            raise HTTPException(404, "Boundary handoff not found.")
        return result
    except KeyError:
        raise HTTPException(404, "Swarm agent not found.")
    except ValueError as exc:
        raise HTTPException(400, str(exc))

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
BOT001 = GeometryNanobotRuntime(APP_ROOT)
NANOBOT_SWARM = NanobotCoordinator(APP_ROOT, BOT001)


@app.get("/api/v1/spatial/bot-001")
def spatial_bot001_state(authorization: str | None = Header(default=None)):
    auth(authorization)
    return BOT001.snapshot()


class MeshImportRequest(BaseModel):
    name: str = Field(default="Imported mesh", min_length=1, max_length=96)
    vertices: list[Any]
    faces: list[Any]


class ObjMeshImportRequest(BaseModel):
    name: str = Field(default="Imported OBJ", min_length=1, max_length=96)
    obj: str = Field(min_length=1, max_length=8 * 1024 * 1024)


class Bot001SplitFaceRequest(BaseModel):
    bot_id: str = Field(default="BOT-001", min_length=1, max_length=64)
    face_index: int = Field(ge=0)
    expected_revision: int = Field(ge=1)
    position: list[Any]
    rotation: list[Any]
    bounds: dict[str, Any]


class Bot001RollbackRequest(BaseModel):
    expected_revision: int = Field(ge=2)


class Bot001TransformRequest(BaseModel):
    bot_id: str = Field(default="BOT-001", min_length=1, max_length=64)
    expected_revision: int = Field(ge=1)
    translation: list[Any]
    rotation: list[Any] = Field(default_factory=lambda: [0, 0, 0])
    bounds: dict[str, Any]
    vertex_indices: list[int] | None = None


class NanobotConstructionRequest(BaseModel):
    face_ids: bounded_list(str, 1, 500)
    bot_count: int = Field(ge=1, le=100)
    bounds: dict[str, Any]
    task_id: str | None = Field(default=None, max_length=128)
    dependencies: dict[str, list[str]] = Field(default_factory=dict)


class NanobotRecoveryRequest(BaseModel):
    bounds: dict[str, Any]


@app.get("/api/v1/spatial/swarm")
def spatial_nanobot_swarm(authorization: str | None = Header(default=None)):
    auth(authorization)
    return NANOBOT_SWARM.snapshot()


@app.post("/api/v1/spatial/meshes/{mesh_id}/swarm/construction")
def spatial_nanobot_construction(mesh_id: str, req: NanobotConstructionRequest,
                                 authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"ok": True, "run": NANOBOT_SWARM.construct(
            mesh_id, face_ids=req.face_ids, bot_count=req.bot_count,
            bounds=req.bounds, task_id=req.task_id, dependencies=req.dependencies,
        )}
    except KeyError:
        raise HTTPException(404, "Mesh not found")
    except ValueError as exc:
        code = 409 if "conflict" in str(exc).lower() else 400
        raise HTTPException(code, str(exc))


@app.post("/api/v1/spatial/swarm/runs/{run_id}/recover")
def spatial_nanobot_recover(run_id: str, req: NanobotRecoveryRequest,
                            authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"ok": True, "run": NANOBOT_SWARM.recover(run_id, bounds=req.bounds)}
    except KeyError:
        raise HTTPException(404, "Swarm run not found")
    except ValueError as exc:
        raise HTTPException(409, str(exc))


@app.post("/api/v1/spatial/meshes")
def spatial_import_mesh(req: MeshImportRequest, authorization: str | None = Header(default=None)):
    """Import actual indexed triangle geometry for BOT-001 to inspect and edit."""
    auth(authorization)
    try:
        return {"ok": True, "mesh": BOT001.import_mesh(req.name, req.vertices, req.faces)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/v1/spatial/meshes/obj")
def spatial_import_obj(req: ObjMeshImportRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"ok": True, "mesh": BOT001.import_obj(req.name, req.obj)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/v1/spatial/meshes/{mesh_id}")
def spatial_get_mesh(mesh_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"ok": True, "mesh": BOT001.get_mesh(mesh_id)}
    except KeyError:
        raise HTTPException(404, "Mesh not found")
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/v1/spatial/meshes/{mesh_id}/export.obj")
def spatial_export_bot_mesh_obj(mesh_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    from fastapi.responses import Response
    try:
        source, report = BOT001.export_obj(mesh_id)
    except KeyError:
        raise HTTPException(404, "Mesh not found")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return Response(content=source, media_type="model/obj", headers={
        "Content-Disposition": f'attachment; filename="bot001_{mesh_id}.obj"',
        "X-Jarvis-Mesh-Revision": str(report["revision"]),
        "X-Jarvis-Mesh-SHA256": report["sha256"],
    })


@app.get("/api/v1/spatial/meshes/{mesh_id}/inspect")
def spatial_inspect_mesh(mesh_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        mesh = BOT001.get_mesh(mesh_id)
    except KeyError:
        raise HTTPException(404, "Mesh not found")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "bot_id": "BOT-001", "mesh_id": mesh_id,
            "revision": mesh["revision"], "inspection": mesh["inspection"],
            "bot_state": mesh["bot_state"]}


@app.post("/api/v1/spatial/meshes/{mesh_id}/bot-001/split-face")
def spatial_bot001_split_face(mesh_id: str, req: Bot001SplitFaceRequest,
                              authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        result = BOT001.execute_split_face(
            mesh_id, face_index=req.face_index, expected_revision=req.expected_revision,
            position=req.position, rotation=req.rotation, bounds=req.bounds, bot_id=req.bot_id,
        )
    except KeyError:
        raise HTTPException(404, "Mesh not found")
    except ValueError as exc:
        code = 409 if str(exc).startswith("Revision conflict:") else 400
        raise HTTPException(code, str(exc))
    return {"ok": True, "bot_id": "BOT-001", **result}


@app.post("/api/v1/spatial/meshes/{mesh_id}/bot-001/rollback")
def spatial_bot001_rollback(mesh_id: str, req: Bot001RollbackRequest,
                            authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        result = BOT001.rollback_latest(mesh_id, expected_revision=req.expected_revision)
    except KeyError:
        raise HTTPException(404, "Mesh not found")
    except ValueError as exc:
        code = 409 if str(exc).startswith("Revision conflict:") else 400
        raise HTTPException(code, str(exc))
    return {"ok": True, "bot_id": "BOT-001", **result}


@app.post("/api/v1/spatial/meshes/{mesh_id}/bot-001/transform")
def spatial_bot001_transform(mesh_id: str, req: Bot001TransformRequest,
                             authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        result = BOT001.transform_vertices(
            mesh_id, expected_revision=req.expected_revision, translation=req.translation,
            rotation=req.rotation, bounds=req.bounds, vertex_indices=req.vertex_indices,
            bot_id=req.bot_id,
        )
    except KeyError:
        raise HTTPException(404, "Mesh not found")
    except ValueError as exc:
        code = 409 if "conflict" in str(exc).lower() or "revision" in str(exc).lower() else 400
        raise HTTPException(code, str(exc))
    return {"ok": True, "bot_id": req.bot_id, **result}

@app.get("/api/v1/spatial/scene")
def spatial_scene(authorization: str | None = Header(default=None)):
    auth(authorization)
    return SPATIAL.snapshot()

@app.post("/api/v1/spatial/operations")
def spatial_operation(req: SpatialOperationRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    try:
        return {"ok": True, "object": SPATIAL.operation(model_data(req, exclude_none=True))}
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/spatial/nano-build")
def spatial_nano_build(req: NanoBuildRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    return {"ok": True, "mode": "local_geometry_workers", "result": SPATIAL.build_demo(req.goal)}

@app.get("/api/v1/spatial/export/glb")
def spatial_export_glb(authorization: str | None = Header(default=None)):
    auth(authorization)
    out = OUTPUTS / "jarvis_spatial_scene.glb"
    try:
        report = export_spatial_scene(SPATIAL.snapshot()["scene"], out)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return FileResponse(out, filename=out.name, media_type="model/gltf-binary",
                        headers={"X-Jarvis-Object-Count": str(report["objects"])})

@app.get("/api/v1/spatial/export/obj")
def spatial_export_obj(authorization: str | None = Header(default=None)):
    auth(authorization)
    lines=["# JARVIS Spatial Forge editable primitive blockout"]
    # Export primitive placeholders as scaled vertices/faces; scene remains editable in scene.json.
    for i,obj in enumerate(SPATIAL.snapshot()["scene"]["objects"]):
        x,y,z=obj["transform"].get("position",[0,0,0]); sx,sy,sz=obj["scale"]
        base=len([line for line in lines if line.startswith("v ")])
        verts=[(-1,-1,-1),(1,-1,-1),(1,1,-1),(-1,1,-1),(-1,-1,1),(1,-1,1),(1,1,1),(-1,1,1)]
        lines.append("o "+re.sub(r"[^A-Za-z0-9_ -]","_",obj["name"]).replace(" ","_"))
        for a,b,c in verts: lines.append(f"v {x+a*sx/2:.6f} {y+b*sy/2:.6f} {z+c*sz/2:.6f}")
        for face in ((1,2,3,4),(5,8,7,6),(1,5,6,2),(2,6,7,3),(3,7,8,4),(5,1,4,8)):
            lines.append("f "+" ".join(str(base+n) for n in face))
    out=OUTPUTS/"jarvis_spatial_blockout.obj"
    out.write_text("\n".join(lines)+"\n")
    return FileResponse(out, filename=out.name, media_type="text/plain")
