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
import weakref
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

# Construction workflows mutate several scene/PROJECTS/SWARM records across steps.
# The threading lock serializes async workflows with sync HTTP routes; the
# per-event-loop asyncio lock keeps concurrent workflow coroutines from racing
# before they acquire that shared lock.
# Semaphore rather than RLock: the async workflow acquires from an executor
# thread and releases from the event-loop thread after awaiting the workflow.
_SCENE_OPERATION_LOCK = threading.Semaphore(1)
_SCENE_WORKFLOW_LOCKS = weakref.WeakKeyDictionary()
_SCENE_WORKFLOW_LOCKS_GUARD = threading.Lock()


class _RegionProgressRejected(RuntimeError):
    pass


def _scene_workflow_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _SCENE_WORKFLOW_LOCKS_GUARD:
        lock = _SCENE_WORKFLOW_LOCKS.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            _SCENE_WORKFLOW_LOCKS[loop] = lock
        return lock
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
    AgentChatRequest, AgentConfigRequest, ApprovalRequest, handle_chat, is_scene_creation_request,
    load_config, public_config, save_config, pending_dir, list_approvals,
    run_approved_action, probe_local_models, call_model, validate_local_model_url,
    build_skill_registry, normalize_model_routes, routed_model, validate_scene_geometry,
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

def _scene_task_paths(task_id: str) -> tuple[Path, Path]:
    suffix = re.sub(r"[^A-Za-z0-9_-]", "", str(task_id))[:48] or "task"
    return (OUTPUTS / f"jarvis_plan_{suffix}.json",
            OUTPUTS / f"jarvis_scene_result_{suffix}.json")


def _load_scene_task_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def _blocked_swarm_detail(task: dict[str, Any] | None) -> str | None:
    if not isinstance(task, dict):
        return None
    fallback = None
    for item in task.get("subtasks", []):
        if not (isinstance(item, dict) and item.get("status") == "blocked"
                and isinstance(item.get("result"), str) and item["result"].strip()):
            continue
        detail = item["result"].strip()
        if detail.startswith("Blocked because one or more prerequisite"):
            fallback = fallback or detail
            continue
        return detail[:400]
    return fallback[:400] if fallback else None


async def _run_agent_chat_workflow(req: AgentChatRequest, force_scene: bool = False) -> dict[str, Any]:
    """Serialize construction workflows and all direct scene edit routes."""
    async with _scene_workflow_lock():
        # Semaphore release is not thread-owned, so it can be safely released
        # from the event loop after all awaited workflow work completes.
        _SCENE_OPERATION_LOCK.acquire()
        try:
            return await _run_agent_chat_workflow_locked(req, force_scene)
        finally:
            _SCENE_OPERATION_LOCK.release()


async def _run_agent_chat_workflow_locked(req: AgentChatRequest, force_scene: bool = False) -> dict[str, Any]:
    """Construction workflow shared by Agent Chat and Spatial Forge Build.

    The language step produces a structured construction plan (never geometry).
    Swarm agents then perform the real work: the Geometry Agent claims disjoint
    spatial regions and constructs primitives, the Appearance Agent assigns PBR
    materials, and the Quality Agent validates and exports the GLB assembly.
    """
    creation_request = force_scene or is_scene_creation_request(req.message)
    if not creation_request:
        return await handle_chat(APP_ROOT, req, spatial_engine=SPATIAL)

    task = SWARM.create_task(req.message)
    task_id = task["task_id"]
    plan_path, result_path = _scene_task_paths(task_id)
    workflow_failure = None
    try:
        result = await handle_chat(
            APP_ROOT, req, spatial_engine=SPATIAL, swarm_runtime=SWARM,
            task_id=task_id, force_scene=force_scene, defer_scene=True,
        )
    except Exception as exc:
        workflow_failure = f"Construction failed: {type(exc).__name__}: {str(exc)[:300]}"
        result = {
            "reply": "Construction failed before a scene could be produced. Existing projects were left unchanged.",
            "provider": "workflow_error", "actions": [],
            "worker_trace": [workflow_failure], "fallback_errors": [workflow_failure],
        }

    plan_action = next((action.get("result") for action in result.get("actions", [])
                        if isinstance(action, dict) and isinstance(action.get("result"), dict)
                        and action["result"].get("type") == "spatial_scene_plan"), None)
    failed_action = next((action for action in result.get("actions", [])
                          if isinstance(action, dict) and action.get("ok") is False
                          and action.get("error")), None)
    plan_error = None
    if failed_action:
        plan_error = f"Spatial construction plan failed: {failed_action.get('error')}"
    elif not isinstance(plan_action, dict):
        plan_error = "No spatial construction plan was produced for this request"

    scene_checkpoint = SPATIAL.checkpoint()
    build_scene_started = False
    if isinstance(plan_action, dict):
        specs = plan_action.get("specs")
        if not isinstance(specs, list) or not specs:
            plan_error = "Spatial construction plan contains no components"
        else:
            plan_record = {
                "task_id": task_id,
                "name": str(plan_action.get("name") or "jarvis_scene"),
                "description": str(plan_action.get("description") or req.message)[:1000],
                "preset": str(plan_action.get("preset") or "studio"),
                "specs": specs,
                "floors": plan_action.get("floors", 1),
                "rooms": plan_action.get("rooms", 1),
            }
            try:
                atomic_write_json(plan_path, plan_record)
                result_path.unlink(missing_ok=True)
            except OSError as exc:
                plan_error = f"Construction plan could not be persisted: {type(exc).__name__}"
            else:
                # Appearance materials depend on geometry existing first.
                current_task = SWARM.get_task(task_id) or task
                for item in current_task.get("subtasks", []):
                    if isinstance(item, dict) and item.get("agent_id") == "appearance":
                        item["depends_on"] = ["geometry"]
                SWARM.store.save_task(current_task)
                try:
                    # Isolate construction from any previously active project scene.
                    SPATIAL.activate_project_scene(
                        task_id, {"scene_id": task_id, "project_id": task_id,
                                  "version": 1, "objects": []})
                    build_scene_started = True
                except Exception as exc:
                    plan_error = f"Scene construction workspace failed: {exc}"

    coordination_error = None
    coordinated: dict[str, Any] = task
    if isinstance(plan_action, dict) and plan_error is None:
        try:
            coordinated = SWARM.run_task(task_id)
        except Exception as exc:
            coordinated = SWARM.get_task(task_id) or task
            coordination_error = f"{type(exc).__name__}: {str(exc)[:200]}"
    else:
        coordinated = SWARM.get_task(task_id) or task

    scene_result = _load_scene_task_json(result_path) if plan_error is None else None
    artifact = None
    owned_scene = None
    spatial_action = None
    candidate: Path | None = None
    validation_error = workflow_failure or plan_error
    if plan_error is None and coordinated.get("status") == "review" and scene_result:
        if scene_result.get("quality_complete") and scene_result.get("glb_path"):
            relative = str(scene_result["glb_path"])
            candidate = (APP_ROOT / relative).resolve()
            if APP_ROOT not in candidate.parents or not candidate.is_file():
                candidate = None
                validation_error = "Generated GLB is missing or outside the project workspace"
            else:
                try:
                    glb_report = validate_glb(candidate, expected_objects=len(scene_result.get("created", [])))
                except ValueError as exc:
                    validation_error = f"Generated GLB failed structural validation: {exc}"
                else:
                    artifact = {
                        "filename": candidate.name,
                        "path": str(candidate.relative_to(APP_ROOT)),
                        "size": candidate.stat().st_size,
                        "sha256": sha256_file(candidate),
                        "objects": glb_report["objects"],
                        "object_count": glb_report["objects"],
                        "scene_version": scene_result.get("scene_version"),
                    }
                    snapshot = SPATIAL.snapshot()["scene"]
                    by_id = {row["id"]: row for row in snapshot.get("objects", [])
                             if isinstance(row, dict) and isinstance(row.get("id"), str)}
                    entries = scene_result.get("created", [])
                    owned_objects = [by_id.get(entry.get("id")) for entry in entries
                                     if isinstance(entry, dict)]
                    if any(obj is None for obj in owned_objects):
                        artifact = None
                        validation_error = "Assembly validation failed: constructed objects are missing"
                    else:
                        owned_scene = {
                            "scene_id": task_id,
                            "version": snapshot.get("version", 1),
                            "objects": owned_objects,
                        }
        else:
            validation_error = "Quality Agent did not produce a validated GLB assembly"
    elif plan_error is None and coordinated.get("status") == "review":
        validation_error = "Swarm construction completed without a persisted scene result"
    if validation_error is None and coordinated.get("status") != "review":
        validation_error = _blocked_swarm_detail(coordinated) or "Swarm construction did not complete"

    if artifact and owned_scene:
        spatial_action = {
            "type": "spatial_scene",
            "preset": str(plan_action.get("preset") or "studio"),
            "name": re.sub(r"[^a-zA-Z0-9_-]+", "_", str(plan_action.get("name") or "jarvis_scene")).strip("_")[:48] or "jarvis_scene",
            "created_objects": len(owned_scene["objects"]),
            "total_objects": len(SPATIAL.snapshot()["scene"].get("objects", [])),
            "exported_objects": len(owned_scene["objects"]),
            "region_id": scene_result.get("primary_region_id"),
            "regions": scene_result.get("regions", []),
            "region_status": "complete",
            "glb_path": artifact["path"],
            "filename": artifact["filename"],
            "download": f"/api/v1/projects/{task_id}/artifact",
            "scene_snapshot": owned_scene,
            "export": scene_result.get("export"),
            "note": ("Swarm construction: Geometry Agent built disjoint regions, "
                     "Appearance Agent assigned PBR materials and Quality Agent validated the GLB."),
        }
        for action in result.get("actions", []):
            if (isinstance(action, dict) and isinstance(action.get("result"), dict)
                    and action["result"].get("type") == "spatial_scene_plan"):
                action["result"] = spatial_action
                break

    scene_snapshot = owned_scene
    scene_meta = None
    if artifact and isinstance(scene_snapshot, dict) and isinstance(scene_snapshot.get("objects"), list):
        try:
            validate_scene_geometry(scene_snapshot, plan_action.get("preset"))
        except ValueError as exc:
            artifact = None
            owned_scene = None
            scene_snapshot = None
            validation_error = f"Assembled scene failed geometry validation: {exc}"
        else:
            try:
                scene_meta = PROJECTS.save_scene(task_id, scene_snapshot)
            except Exception as exc:
                if isinstance(exc, ValueError):
                    validation_error = f"Per-project scene snapshot failed validation: {exc}"
                else:
                    validation_error = (f"Per-project scene snapshot failed: "
                                        f"{type(exc).__name__}: {str(exc)[:200]}")
                scene_meta = None
    if scene_meta:
        try:
            SPATIAL.activate_project_scene(task_id, scene_snapshot)
        except Exception as exc:
            if isinstance(exc, ValueError):
                validation_error = f"Per-project scene activation failed: {exc}"
            else:
                validation_error = (f"Per-project scene activation failed: "
                                     f"{type(exc).__name__}: {str(exc)[:200]}")
            PROJECTS.delete_scene(task_id)
            scene_meta = None
    if build_scene_started and scene_meta is None:
        # A failed or unvalidated build must not leave the live scene polluted.
        try:
            SPATIAL.restore_checkpoint(scene_checkpoint)
        except Exception:
            pass
        build_scene_started = False

    total_objects = len(scene_snapshot.get("objects", [])) if scene_snapshot else 0
    status = "completed" if artifact and coordinated.get("status") == "review" and scene_meta else "incomplete"
    project_payload = {
        "project_id": task_id, "goal": req.message,
        "status": status,
        "reasoning_mode": "local_model" if result.get("provider") == "local" else "deterministic_fallback",
        "swarm_status": coordinated.get("status", "unknown"),
        "reasoning_available": bool(coordinated.get("reasoning_available", False)),
        "artifact": artifact, "validation_error": validation_error,
        "coordination_error": coordination_error,
        "has_scene": bool(scene_meta),
        "scene": scene_meta,
        "scene_version": scene_snapshot.get("version", 1) if scene_meta else None,
        "created_at": int(time.time()),
    }
    if artifact and isinstance(spatial_action, dict):
        project_payload["preset"] = spatial_action.get("preset")
        project_payload["region_id"] = spatial_action.get("region_id")
        project_payload["region_count"] = len(spatial_action.get("regions", []))
        project_payload["floors"] = plan_action.get("floors", 1)
        project_payload["rooms"] = plan_action.get("rooms", 1)
    try:
        project = PROJECTS.save(project_payload)
    except Exception:
        if scene_meta:
            PROJECTS.delete_scene(task_id)
        if candidate is not None:
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass
        if build_scene_started:
            try:
                SPATIAL.restore_checkpoint(scene_checkpoint)
            except Exception:
                pass
        raise
    if status != "completed" and candidate is not None:
        # Validated GLB was produced for a build that could not be committed as a project.
        try:
            candidate.unlink(missing_ok=True)
        except OSError:
            pass
    if artifact:
        SWARM.record_world_fact(
            "geometry", "artifact",
            f"Project {project['project_id']} exported and structurally validated {artifact['filename']} ({artifact['size']} bytes)",
            task_id=task_id, entity_id=spatial_action.get("region_id"),
        )
    result["workflow"] = {
        "project_id": project["project_id"], "status": status,
        "task_id": task_id, "swarm_status": coordinated.get("status", "unknown"),
        "reasoning_available": project["reasoning_available"],
        "artifact": artifact, "validation_error": validation_error,
        "coordination_error": coordination_error,
        "preset": spatial_action.get("preset") if isinstance(spatial_action, dict) else None,
        "has_scene": bool(scene_meta),
        "scene_available": bool(scene_meta),
        "object_count": scene_meta["object_count"] if scene_meta else 0,
        "construction_mode": "swarm_regions" if spatial_action else "none",
        "note": "Swarm agents performed region construction, PBR material assignment and GLB assembly validation.",
    }
    result.setdefault("worker_trace", []).extend([
        f"Swarm task: {coordinated.get('status', 'unknown')}",
        f"Project persistence: {project['project_id']} v{project['version']}",
        f"Editable scene snapshot: {'saved' if scene_meta else 'missing'}",
        f"Artifact validation: {'passed' if artifact else 'failed'}",
    ])
    return result

@app.post("/api/v1/agent/chat")
async def agent_chat(req: AgentChatRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    return await _run_agent_chat_workflow(req)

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

@app.get("/api/v1/projects/{project_id}/scene")
def get_project_scene(project_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    project = PROJECTS.get(project_id)
    if not project:
        raise HTTPException(404, "Project not found.")
    scene = PROJECTS.get_scene(project_id)
    if scene is None:
        raise HTTPException(404, "Project has no editable scene snapshot.")
    return {"project_id": project_id, "scene": scene}

@app.post("/api/v1/projects/{project_id}/open")
def open_project_scene(project_id: str, authorization: str | None = Header(default=None)):
    auth(authorization)
    with _SCENE_OPERATION_LOCK:
        project = PROJECTS.get(project_id)
        if not project:
            raise HTTPException(404, "Project not found.")
        scene = PROJECTS.get_scene(project_id)
        if scene is None:
            raise HTTPException(409, "Project has no editable scene snapshot; use GLB preview.")
        try:
            SPATIAL.activate_project_scene(project_id, scene)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {
            "ok": True,
            "project_id": project_id,
            "project": project,
            "snapshot": SPATIAL.snapshot(),
            "object_count": len(scene.get("objects", [])),
        }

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
    # Register the generated GLB in the existing project catalog so Character
    # Forge outputs are discoverable and previewable from Spatial Forge without
    # changing the character downloads or rigging data.
    glb_path = target / "jarvis_rem_character.glb"
    artifact = {
        "filename": glb_path.name, "path": str(glb_path.relative_to(APP_ROOT)),
        "size": glb_path.stat().st_size, "sha256": sha256_file(glb_path),
        "source": "character_forge",
    }
    PROJECTS.save({
        "project_id": stem, "goal": f"Character Forge: {req.character}",
        "status": "completed", "reasoning_mode": "character_forge_procedural",
        "project_type": "character", "character": req.character,
        "artifact": artifact, "validation_error": None,
        "files": [row["filename"] for row in files],
        "skeleton_joints": report.get("skeleton_joints", 0),
        "triangles": report.get("triangles", 0),
        "created_at": int(time.time()),
    })
    return {"status": "generated", "job_id": stem, "report": report, "files": files,
            "artifact": artifact, "project_id": stem,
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
from .spatial.export import export_scene as export_spatial_scene, validate_glb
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


def _scene_plan_regions(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Group plan components into spatially disjoint leased construction regions.

    Primitive dimensions are stored as engine scale (half-extents), and rotations
    are applied when computing world AABBs. Groups are only split at true gaps
    along one axis so no object can cross out of the region that owns it.
    """
    specs = plan.get("specs") or []
    if not isinstance(specs, list) or not specs:
        raise ValueError("Spatial construction plan contains no components")
    pad = 0.1
    boxes: list[tuple[list[float], list[float]]] = []
    for index, spec in enumerate(specs):
        if not isinstance(spec, dict):
            raise ValueError(f"Construction component {index} is invalid")
        position = spec.get("position", [0, 0, 0])
        size = spec.get("size", [0.5, 0.5, 0.5])
        rotation = spec.get("rotation", [0, 0, 0])
        if (not isinstance(position, (list, tuple)) or len(position) != 3
                or not isinstance(size, (list, tuple)) or len(size) != 3
                or not isinstance(rotation, (list, tuple)) or len(rotation) != 3):
            raise ValueError(f"Construction component {index} has invalid geometry vectors")
        try:
            position = [float(value) for value in position]
            size = [abs(float(value)) for value in size]
            rotation = [float(value) for value in rotation]
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"Construction component {index} has invalid geometry vectors")
        if not all(math.isfinite(value) for value in (*position, *size, *rotation)):
            raise ValueError(f"Construction component {index} has non-finite geometry values")
        qx, qy, qz, qw = spatial_quaternion(rotation)
        matrix = (
            (1 - 2 * (qy*qy + qz*qz), 2 * (qx*qy - qz*qw), 2 * (qx*qz + qy*qw)),
            (2 * (qx*qy + qz*qw), 1 - 2 * (qx*qx + qz*qz), 2 * (qy*qz - qx*qw)),
            (2 * (qx*qz - qy*qw), 2 * (qy*qz + qx*qw), 1 - 2 * (qx*qx + qy*qy)),
        )
        extent = [sum(abs(matrix[axis][component]) * size[component] for component in range(3))
                  for axis in range(3)]
        boxes.append((
            [position[axis] - extent[axis] for axis in range(3)],
            [position[axis] + extent[axis] for axis in range(3)],
        ))
    target_chunks = min(4, max(1, math.ceil(len(specs) / 12.0)))
    global_extents = [
        max(box[1][axis] for box in boxes) - min(box[0][axis] for box in boxes)
        for axis in range(3)
    ]
    best: tuple[tuple[float, float, int], int, list[int], list[int]] | None = None
    for axis in range(3):
        order = sorted(range(len(specs)), key=lambda index: (
            (boxes[index][0][axis] + boxes[index][1][axis]) / 2.0, index))
        prefix_max: list[float] = []
        running = float("-inf")
        for index in order:
            running = max(running, boxes[index][1][axis])
            prefix_max.append(running)
        suffix_min = [0.0] * len(order)
        running = float("inf")
        for position in range(len(order) - 1, -1, -1):
            running = min(running, boxes[order[position]][0][axis])
            suffix_min[position] = running
        cuts = [cut for cut in range(1, len(order))
                if prefix_max[cut - 1] + 2.0 * pad <= suffix_min[cut]]
        allowed = min(len(cuts), target_chunks - 1)
        selected: list[int] = []
        for slot in range(allowed):
            pick = round((slot + 1) * len(cuts) / (allowed + 1)) - 1
            pick = max(0, min(len(cuts) - 1, pick))
            while pick in selected and pick + 1 < len(cuts):
                pick += 1
            while pick in selected and pick > 0:
                pick -= 1
            if pick not in selected:
                selected.append(pick)
        boundaries = sorted(cuts[pick] for pick in selected)
        score = (float(len(boundaries) + 1), global_extents[axis], -axis)
        if best is None or score > best[0]:
            best = (score, axis, order, boundaries)
    assert best is not None
    _score, axis, order, boundaries = best
    groups: list[dict[str, Any]] = []
    start = 0
    for end in [*boundaries, len(order)]:
        indices = order[start:end]
        start = end
        low = [min(boxes[index][0][dimension] for index in indices) - pad
               for dimension in range(3)]
        high = [max(boxes[index][1][dimension] for index in indices) + pad
                for dimension in range(3)]
        groups.append({"bounds": {"min": low, "max": high}, "indices": indices})
    return groups


def _execute_scene_plan_geometry(plan: dict[str, Any], task_id: str) -> str:
    specs = plan.get("specs") or []
    if not isinstance(specs, list) or not specs:
        raise RuntimeError("Construction plan contains no components")
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(plan.get("name") or "jarvis_scene")).strip("_")[:48] or "jarvis_scene"
    try:
        groups = _scene_plan_regions(plan)
    except ValueError as exc:
        raise RuntimeError(f"Scene region planning failed: {exc}") from exc
    chunks = len(groups)
    leases = None
    offset_x = 0.0
    for attempt in range(64):
        shift = attempt * 5000.0
        claims = []
        for cell_index, group in enumerate(groups):
            bounds = group["bounds"]
            shifted = {
                "min": [bounds["min"][0] + shift, bounds["min"][1], bounds["min"][2]],
                "max": [bounds["max"][0] + shift, bounds["max"][1], bounds["max"][2]],
            }
            claims.append({
                "agent_id": "geometry",
                "region_id": f"scene/{task_id}/0/0/{cell_index}",
                "bounds": shifted, "task_id": task_id, "ttl_seconds": 300,
            })
        try:
            acquired = SWARM.acquire_region_batch(claims)
        except ValueError as exc:
            raise RuntimeError(f"Scene region partition failed: {exc}") from exc
        if acquired.get("acquired"):
            leases = acquired["leases"]
            offset_x = shift
            break
        if acquired.get("reason") not in ("region_already_reserved", "batch_regions_overlap"):
            break
    if leases is None:
        raise RuntimeError("Scene construction could not claim independent spatial regions")
    by_cell: dict[int, list[int]] = {
        index: list(group["indices"]) for index, group in enumerate(groups)
    }
    created: list[dict[str, Any] | None] = [None] * len(specs)
    region_rows: list[dict[str, Any]] = []
    failure: Exception | None = None
    try:
        for cell_index, lease in enumerate(leases):
            region_id = lease["region_id"]
            lease_id = lease["lease_id"]
            spec_indexes = by_cell.get(cell_index, [])
            claimed = SWARM.update_region_progress(
                "geometry", region_id, lease_id, "claimed", 0,
                "Independent construction region assigned to Geometry Agent",
            )
            if not claimed.get("updated"):
                raise RuntimeError("Geometry Agent could not initialize region progress")
            building = SWARM.update_region_progress(
                "geometry", region_id, lease_id, "building", 10,
                f"Constructing {len(spec_indexes)} primitives in region",
            )
            if not building.get("updated"):
                raise RuntimeError("Geometry Agent lost its region lease during construction")
            def build_region() -> list[dict[str, Any]]:
                rows = []
                for spec_index in spec_indexes:
                    spec = specs[spec_index]
                    kind = str(spec.get("type") or "cube")
                    size = list(spec.get("size") or [0.5, 0.5, 0.5])
                    parameters = {"radius": size} if kind == "sphere" else {"size": size}
                    position = list(spec.get("position") or [0, 0, 0])
                    position[0] = float(position[0]) + offset_x
                    obj = SPATIAL.operation({
                        "operation": "create_primitive", "type": kind,
                        "name": f"{safe_name}_{spec.get('name', f'Part_{spec_index + 1}')}"[:64],
                        "parameters": parameters,
                        "transform": {"position": position,
                                      "rotation": list(spec.get("rotation") or [0, 0, 0])},
                        "region": region_id, "worker": "geometry",
                    })
                    rows.append({"index": spec_index, "id": obj["id"],
                                 "name": obj["name"], "region": region_id,
                                 "spec_name": str(spec.get("name") or f"Part_{spec_index + 1}")})
                return rows
            for row in SPATIAL.transaction(build_region):
                created[row["index"]] = row
            ready = SWARM.update_region_progress(
                "geometry", region_id, lease_id, "ready", 100,
                f"Constructed {len(spec_indexes)} primitives; awaiting assembly",
            )
            if not ready.get("updated"):
                raise RuntimeError("Geometry Agent could not mark region ready")
            complete = SWARM.update_region_progress(
                "geometry", region_id, lease_id, "complete", 100,
                "Region geometry construction complete",
            )
            if not complete.get("updated"):
                raise RuntimeError("Geometry Agent could not complete region work")
            region_rows.append({"region_id": region_id, "objects": len(spec_indexes)})
        parent_links: list[tuple[str, str]] = []
        if all(entry is not None for entry in created):
            by_spec_name: dict[str, str] = {}
            for spec, entry in zip(specs, created):
                if entry is None:
                    continue
                by_spec_name.setdefault(str(spec.get("name") or ""), entry["id"])
            for spec, entry in zip(specs, created):
                parent_name = spec.get("parent")
                if not parent_name or entry is None:
                    continue
                parent_id = by_spec_name.get(str(parent_name))
                if parent_id is None:
                    raise RuntimeError(f"Parent component {parent_name} was not constructed")
                parent_links.append((entry["id"], parent_id))
        if parent_links:
            def attach_parents() -> None:
                for child_id, parent_id in parent_links:
                    SPATIAL.operation({
                        "operation": "set_parent", "object_id": child_id,
                        "parent": parent_id, "worker": "geometry",
                    })
            SPATIAL.transaction(attach_parents)
    except Exception as exc:
        failure = exc
    finally:
        for lease in leases or []:
            try:
                SWARM.release_region_lease("geometry", lease["region_id"], lease["lease_id"])
            except Exception:
                pass
    if failure is not None:
        # Remove partial objects from this failed attempt; the workflow restores its checkpoint too.
        for entry in reversed([row for row in created if row]):
            try:
                SPATIAL.operation({"operation": "delete", "object_id": entry["id"], "worker": "geometry"})
            except Exception:
                pass
        raise RuntimeError(f"Geometry construction failed: {failure}")
    if any(entry is None for entry in created):
        raise RuntimeError("Geometry construction did not produce every planned component")
    payload = {
        "task_id": task_id, "name": safe_name, "preset": plan.get("preset"),
        "created": created, "regions": region_rows,
        "primary_region_id": region_rows[0]["region_id"] if region_rows else None,
        "scene_version": SPATIAL.snapshot()["scene"].get("version", 1),
        "geometry_complete": True,
    }
    _plan_path, result_path = _scene_task_paths(task_id)
    atomic_write_json(result_path, payload)
    return (f"Geometry Agent verified {len(created)} persisted scene objects across "
            f"{len(region_rows)} independent region(s) after constructing primitives.")


def _execute_scene_plan_appearance(plan: dict[str, Any], task_id: str) -> str:
    _plan_path, result_path = _scene_task_paths(task_id)
    result = _load_scene_task_json(result_path)
    if not result or not result.get("geometry_complete"):
        raise RuntimeError("Geometry construction result is missing")
    specs = plan.get("specs") or []
    created = result.get("created") or []
    snapshot = {row["id"]: row for row in SPATIAL.snapshot()["scene"].get("objects", [])
                if isinstance(row, dict) and isinstance(row.get("id"), str)}
    def assign_materials() -> None:
        for entry in created:
            if entry.get("id") not in snapshot:
                raise RuntimeError(f"Constructed object {entry.get('name', 'unknown')} is missing")
            spec = specs[int(entry.get("index", 0))]
            SPATIAL.operation({
                "operation": "assign_material", "object_id": entry["id"],
                "material": {"base_color": list(spec.get("color") or [0.65, 0.72, 0.82, 1.0]),
                             "roughness": float(spec.get("roughness", 0.58))},
                "worker": "appearance",
            })
    SPATIAL.transaction(assign_materials)
    result["appearance_complete"] = True
    atomic_write_json(result_path, result)
    return f"Appearance Agent verified PBR color and roughness on {len(created)} constructed objects."


def _execute_scene_plan_quality(plan: dict[str, Any], task_id: str) -> str:
    from . import agent as agent_module

    _plan_path, result_path = _scene_task_paths(task_id)
    result = _load_scene_task_json(result_path)
    if not result or not result.get("appearance_complete"):
        raise RuntimeError("Appearance material pass is incomplete")
    entries = result.get("created") or []
    snapshot = SPATIAL.snapshot()["scene"]
    by_id = {row["id"]: row for row in snapshot.get("objects", [])
             if isinstance(row, dict) and isinstance(row.get("id"), str)}
    objects = [by_id[entry["id"]] for entry in entries if entry.get("id") in by_id]
    if len(objects) != len(entries) or not objects:
        raise RuntimeError("Assembly validation found missing constructed objects")
    owned_scene = {"scene_id": task_id, "version": snapshot.get("version", 1), "objects": objects}
    suffix = re.sub(r"[^A-Za-z0-9_-]", "", task_id)[:48]
    output = OUTPUTS / f"jarvis_spatial_scene_{suffix}.glb"
    staging = None
    try:
        geometry_report = validate_scene_geometry(owned_scene, plan.get("preset"))
        output.parent.mkdir(parents=True, exist_ok=True)
        staging = output.with_name(f".{output.stem}.{uuid.uuid4().hex}.quality.glb")
        report = agent_module.export_scene(owned_scene, staging)
        validation = validate_glb(staging, expected_objects=len(objects))
        if report.get("objects") != len(objects):
            raise ValueError("GLB export object count does not match the assembled scene")
        staging.replace(output)
        staging = None
    except Exception as exc:
        raise RuntimeError(f"Quality Agent export failed: {exc}") from exc
    finally:
        if staging is not None:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
    result.update({
        "quality_complete": True,
        "glb_path": str(output.relative_to(APP_ROOT)),
        "filename": output.name,
        "export": report,
        "geometry_validation": geometry_report,
        "glb_validation": validation,
        "scene_version": snapshot.get("version", 1),
    })
    try:
        atomic_write_json(result_path, result)
    except Exception as exc:
        # An exported GLB must not outlive an unpersisted quality result.
        try:
            output.unlink(missing_ok=True)
        except OSError:
            pass
        raise RuntimeError(f"Quality Agent could not persist validated export: {exc}") from exc
    return (f"Quality Agent verified GLB v2 structure and {validation['objects']} exported nodes; "
            "visual appearance remains unverified.")


def _execute_spatial_swarm_agent(agent_id: str, goal: str, task: dict[str, Any]) -> str | None:
    """Real swarm work for construction tasks plus evidence checks for direct builds."""
    task_id = str(task.get("task_id", "")) if isinstance(task, dict) else ""
    plan_path, _result_path = _scene_task_paths(task_id) if task_id else (None, None)
    plan = _load_scene_task_json(plan_path) if plan_path is not None else None
    if plan is not None:
        if agent_id == "design":
            return (f"Design plan ready: {plan.get('preset')} with {len(plan.get('specs', []))} components "
                    f"({plan.get('floors', 1)} floor(s), {plan.get('rooms', 1)} room(s)); "
                    "deterministic local plan, not an AI model improvisation.")
        if agent_id == "geometry":
            return _execute_scene_plan_geometry(plan, task_id)
        if agent_id == "appearance":
            return _execute_scene_plan_appearance(plan, task_id)
        if agent_id == "quality":
            return _execute_scene_plan_quality(plan, task_id)
        return None
    if agent_id not in {"geometry", "appearance", "quality"}:
        return None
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
    validation = validate_glb(artifact, expected_objects=len(objects))
    return f"Quality Agent verified GLB v2 structure and {validation['objects']} exported nodes; visual appearance remains unverified."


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
        def commit_region_build() -> tuple[list[dict[str, Any]], dict[str, Any]]:
            created = SPATIAL.operation_batch(prepared)
            progress = SWARM.update_region_progress(
                req.agent_id, req.region_id, req.lease_id, "building",
                min(99, max(1, len(created) * 10)), req.note
            )
            if not progress.get("updated"):
                raise _RegionProgressRejected(progress.get("reason") or "invalid_status_transition")
            return created, progress

        with _SCENE_OPERATION_LOCK:
            created, progress = SPATIAL.transaction(commit_region_build)
        return {"ok": True, "region_id": req.region_id,
                "created": len(created), "objects": created, "progress": progress}
    except _RegionProgressRejected as exc:
        raise HTTPException(409, f"Region progress update was rejected; no geometry was committed: {exc}")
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
    with _SCENE_OPERATION_LOCK:
        return _assemble_regions_locked(req)


def _assemble_regions_locked(req: SwarmRegionAssemblyRequest):
    """Assemble under the scene lock so reads, export, and catalog save are atomic."""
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
    staging = OUTPUTS / f".{filename}.{uuid.uuid4().hex}.tmp"
    backup = OUTPUTS / f".{filename}.{uuid.uuid4().hex}.bak"
    had_existing = destination.exists()
    replaced = False
    try:
        report = export_spatial_scene(scene, staging)
        validate_glb(staging, expected_objects=len(objects))
        data = staging.read_bytes()
        if (len(data) < 20 or data[:4] != b"glTF"
                or int.from_bytes(data[4:8], "little") != 2
                or int.from_bytes(data[8:12], "little") != len(data)
                or report.get("objects") != len(objects)):
            raise ValueError("Assembly GLB structural validation failed")
        artifact = {"filename": filename, "path": str(destination.relative_to(APP_ROOT)),
                    "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                    "object_count": len(objects), "region_ids": req.region_ids}
        if had_existing:
            shutil.copy2(destination, backup)
        staging.replace(destination)
        replaced = True
        project = PROJECTS.save({
            "project_id": req.task_id, "goal": task.get("goal", "Assemble spatial regions"),
            "status": "completed", "reasoning_mode": "region_assembly",
            "swarm_status": task.get("status", "unknown"), "artifact": artifact,
            "validation_error": None, "created_at": int(time.time()),
        })
    except Exception as exc:
        if replaced:
            if had_existing and backup.exists():
                backup.replace(destination)
            else:
                destination.unlink(missing_ok=True)
        raise HTTPException(500, f"Region assembly failed: {type(exc).__name__}: {exc}")
    finally:
        staging.unlink(missing_ok=True)
        backup.unlink(missing_ok=True)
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
    parent: Any = None
    scale: Any = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    transform: dict[str, Any] = Field(default_factory=dict)
    material: dict[str, Any] = Field(default_factory=dict)
    region: str = "general"
    worker: str = "manual"
    scene_version: int | None = Field(default=None, ge=1)

SPATIAL = SpatialEngine(APP_ROOT)

@app.get("/api/v1/spatial/scene")
def spatial_scene(authorization: str | None = Header(default=None)):
    auth(authorization)
    with _SCENE_OPERATION_LOCK:
        return SPATIAL.snapshot()

def _sync_active_project_scene(scene: dict[str, Any]) -> int | None:
    """Persist edits to snapshot, catalog metadata and the project's GLB artifact."""
    project_id = scene.get("project_id")
    if not isinstance(project_id, str) or not project_id or project_id == "main":
        return None
    project = PROJECTS.get(project_id)
    previous_scene = PROJECTS.get_scene(project_id)
    if not project or previous_scene is None:
        return None
    meta = PROJECTS.save_scene(project_id, scene)
    artifact_meta = project.get("artifact") if isinstance(project.get("artifact"), dict) else None
    candidate: Path | None = None
    if artifact_meta and isinstance(artifact_meta.get("path"), str):
        proposed = (APP_ROOT / artifact_meta["path"]).resolve()
        if OUTPUTS.resolve() in proposed.parents and proposed.suffix == ".glb":
            candidate = proposed
    if candidate is None:
        suffix = re.sub(r"[^A-Za-z0-9_-]", "", project_id)[:48] or "project"
        candidate = (OUTPUTS / f"jarvis_spatial_scene_{suffix}.glb").resolve()
    staging = candidate.with_name(f".{candidate.stem}.{uuid.uuid4().hex}.edit.glb")
    backup: Path | None = None
    try:
        report = export_spatial_scene(scene, staging)
        object_count = len(scene.get("objects", []))
        validate_glb(staging, expected_objects=object_count)
        if report.get("objects") != object_count:
            raise ValueError("edited scene export object count mismatch")
        candidate.parent.mkdir(parents=True, exist_ok=True)
        if candidate.is_file():
            backup = candidate.with_name(f".{candidate.name}.{uuid.uuid4().hex}.backup")
            candidate.replace(backup)
        try:
            staging.replace(candidate)
            updated_artifact = dict(artifact_meta or {})
            updated_artifact.update({
                "filename": candidate.name,
                "path": str(candidate.relative_to(APP_ROOT)),
                "size": candidate.stat().st_size,
                "sha256": sha256_file(candidate),
                "objects": object_count,
                "object_count": object_count,
                "scene_version": scene.get("version", 1),
            })
            saved = PROJECTS.save({
                **project,
                "has_scene": True,
                "scene": meta,
                "artifact": updated_artifact,
                "scene_version": scene.get("version", 1),
                "updated_at": int(time.time()),
            })
        except Exception:
            candidate.unlink(missing_ok=True)
            if backup is not None and backup.is_file():
                backup.replace(candidate)
            raise
    except Exception:
        # Keep snapshot, catalog and artifact consistent if refresh fails.
        PROJECTS.save_scene(project_id, previous_scene)
        raise
    finally:
        staging.unlink(missing_ok=True)
        if backup is not None:
            backup.unlink(missing_ok=True)
    return saved.get("version")

def _scene_version_precondition(value: str | None) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if text[:2].lower() == "w/":
        text = text[2:].strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    if not re.fullmatch(r"[0-9]+", text):
        raise HTTPException(400, "If-Match must contain a numeric scene version.")
    version = int(text)
    if version < 1:
        raise HTTPException(400, "If-Match scene version must be at least 1.")
    return version

@app.post("/api/v1/spatial/operations")
def spatial_operation(req: SpatialOperationRequest,
                      if_match: str | None = Header(default=None, alias="If-Match"),
                      authorization: str | None = Header(default=None)):
    auth(authorization)
    operation = model_data(req, exclude_none=True)
    fields_set = getattr(req, "model_fields_set", None)
    if fields_set is None:
        fields_set = getattr(req, "__fields_set__", set())
    for explicit_field in ("name", "type", "object_id", "parent", "scale"):
        if explicit_field in fields_set:
            operation[explicit_field] = getattr(req, explicit_field)
    expected_version = req.scene_version
    operation.pop("scene_version", None)
    header_version = _scene_version_precondition(if_match)
    if header_version is not None:
        if expected_version is not None and expected_version != header_version:
            raise HTTPException(400, "Conflicting scene_version and If-Match preconditions.")
        expected_version = header_version

    def apply_edit() -> dict[str, Any]:
        if expected_version is not None:
            current_version = SPATIAL.snapshot()["scene"].get("version", 1)
            if current_version != expected_version:
                raise HTTPException(
                    409,
                    f"Scene version conflict: expected {expected_version}, current {current_version}.",
                )
        obj = SPATIAL.operation(operation)
        scene = SPATIAL.snapshot()["scene"]
        project_version = _sync_active_project_scene(scene)
        return {
            "ok": True, "object": obj,
            "active_project_id": scene.get("project_id"),
            "project_version": project_version,
            "scene_version": scene.get("version", 1),
        }

    try:
        with _SCENE_OPERATION_LOCK:
            return SPATIAL.transaction(apply_edit)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

@app.post("/api/v1/spatial/nano-build")
async def spatial_nano_build(req: NanoBuildRequest, authorization: str | None = Header(default=None)):
    auth(authorization)
    chat = await _run_agent_chat_workflow(AgentChatRequest(message=req.goal), force_scene=True)
    workflow = chat.get("workflow") or {}
    spatial_action = next((action.get("result") for action in chat.get("actions", [])
                           if isinstance(action, dict) and isinstance(action.get("result"), dict)
                           and action["result"].get("type") == "spatial_scene"), None)
    return {
        "ok": workflow.get("status") == "completed",
        "mode": "agent_scene_workflow",
        "status": workflow.get("status", "incomplete"),
        "project_id": workflow.get("project_id"),
        "task_id": workflow.get("task_id"),
        "has_scene": bool(workflow.get("has_scene")),
        "validation_error": workflow.get("validation_error"),
        "result": spatial_action,
        "workflow": workflow,
        "reply": chat.get("reply"),
        "provider": chat.get("provider"),
        "actions": chat.get("actions", []),
        "worker_trace": chat.get("worker_trace", []),
    }

@app.get("/api/v1/spatial/export/glb")
def spatial_export_glb(authorization: str | None = Header(default=None)):
    auth(authorization)
    with _SCENE_OPERATION_LOCK:
        scene = SPATIAL.snapshot()["scene"]
        out = OUTPUTS / f".jarvis_spatial_export_{uuid.uuid4().hex}.glb"
        try:
            report = export_spatial_scene(scene, out)
            data = out.read_bytes()
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise HTTPException(400, f"Scene export failed: {exc}")
        finally:
            out.unlink(missing_ok=True)
    return Response(
        content=data, media_type="model/gltf-binary",
        headers={"Content-Disposition": 'attachment; filename="jarvis_spatial_scene.glb"',
                 "X-Jarvis-Object-Count": str(report.get("objects", 0))},
    )

@app.get("/api/v1/spatial/export/obj")
def spatial_export_obj(authorization: str | None = Header(default=None)):
    auth(authorization)
    with _SCENE_OPERATION_LOCK:
        scene = SPATIAL.snapshot()["scene"]
    lines = ["# JARVIS Spatial Forge editable primitive blockout"]
    vertex_count = 0
    try:
        objects = scene.get("objects")
        if not isinstance(objects, list):
            raise ValueError("scene has no objects list")
        # Export primitive placeholders as scaled vertices/faces; scene remains editable in scene.json.
        for index, obj in enumerate(objects):
            if not isinstance(obj, dict):
                raise ValueError(f"object {index} is not an object")
            name = obj.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"object {index} has no name")
            transform = obj.get("transform")
            if not isinstance(transform, dict):
                raise ValueError(f"object {name} has no transform")
            position = transform.get("position", [0, 0, 0])
            scale = obj.get("scale", [1, 1, 1])
            vectors = []
            for value, label in ((position, "position"), (scale, "scale")):
                if not isinstance(value, list) or len(value) != 3:
                    raise ValueError(f"object {name} has an invalid {label}")
                if any(isinstance(channel, bool) or not isinstance(channel, (int, float))
                       or not math.isfinite(float(channel)) for channel in value):
                    raise ValueError(f"object {name} has a non-finite {label}")
                vectors.append([float(channel) for channel in value])
            x, y, z = vectors[0]
            sx, sy, sz = vectors[1]
            base = vertex_count
            verts = [(-1, -1, -1), (1, -1, -1), (1, 1, -1), (-1, 1, -1),
                     (-1, -1, 1), (1, -1, 1), (1, 1, 1), (-1, 1, 1)]
            safe_name = re.sub(r"[^A-Za-z0-9_ -]", "_", name).strip().replace(" ", "_")
            lines.append("o " + (safe_name or f"Object_{index + 1}"))
            for a, b, c in verts:
                lines.append(f"v {x + a * sx / 2:.6f} {y + b * sy / 2:.6f} {z + c * sz / 2:.6f}")
            vertex_count += len(verts)
            for face in ((1, 2, 3, 4), (5, 8, 7, 6), (1, 5, 6, 2),
                         (2, 6, 7, 3), (3, 7, 8, 4), (5, 1, 4, 8)):
                lines.append("f " + " ".join(str(base + n) for n in face))
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(409, f"Scene cannot be exported as OBJ: {exc}")
    return Response(
        content="\n".join(lines) + "\n", media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="jarvis_spatial_blockout.obj"'},
    )
