import os
import tempfile
import pytest
import httpx
from fastapi.testclient import TestClient

tmp = tempfile.mkdtemp(prefix="jarvis-worker-test-")
os.environ["JARVIS_WORKSPACE"] = tmp
os.environ["JARVIS_CONFIG_HOME"] = os.path.join(tmp, "private-config")
os.environ["JARVIS_HOST"] = "127.0.0.1"

from jarvis_worker.main import SWARM, app
client = TestClient(app)

def test_health():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_worker_auth_validates_token_and_refuses_unauthenticated_network_binding(monkeypatch):
    from fastapi import HTTPException
    from jarvis_worker import main

    monkeypatch.setattr(main, "HOST", "127.0.0.1")
    monkeypatch.setattr(main, "ACCESS_TOKEN", "local-secret")
    main.auth("Bearer local-secret")
    with pytest.raises(HTTPException) as invalid:
        main.auth("Bearer wrong")
    assert invalid.value.status_code == 401

    monkeypatch.setattr(main, "HOST", "0.0.0.0")
    monkeypatch.setattr(main, "ACCESS_TOKEN", "")
    with pytest.raises(HTTPException) as exposed:
        main.auth(None)
    assert exposed.value.status_code == 503


def test_expensive_route_rate_limit_returns_retry_after(monkeypatch):
    from jarvis_worker import main

    with main._rate_lock:
        main._rate_events.clear()
    responses = [client.post("/api/v1/character/generate", json={"character": "unknown"}) for _ in range(4)]
    assert all(response.status_code == 400 for response in responses[:3])
    assert responses[3].status_code == 429
    assert responses[3].headers["retry-after"].isdigit()
    with main._rate_lock:
        main._rate_events.clear()

def test_android_gguf_launcher_checks_resources_and_binds_loopback(tmp_path):
    import os
    import subprocess
    from pathlib import Path

    worker_dir = Path(__file__).resolve().parents[1]
    model = tmp_path / "tiny.gguf"
    model.write_bytes(b"gguf-test-model" * 100)
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemAvailable: 1000000 kB\n", encoding="utf-8")
    capture = tmp_path / "server-args"
    server = tmp_path / "llama-server"
    server.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$CAPTURE_FILE\"\n", encoding="utf-8")
    server.chmod(0o700)
    environment = {
        **os.environ,
        "JARVIS_GGUF_MODEL": str(model),
        "JARVIS_LLAMA_SERVER_BIN": str(server),
        "JARVIS_MEMINFO_PATH": str(meminfo),
        "JARVIS_LLAMA_THREADS": "6",
        "CAPTURE_FILE": str(capture),
    }

    started = subprocess.run(["bash", str(worker_dir / "run_local_gguf.sh")], env=environment,
                             capture_output=True, text=True, check=False, timeout=5)
    assert started.returncode == 0, started.stderr
    arguments = capture.read_text(encoding="utf-8").splitlines()
    assert arguments[arguments.index("--host") + 1] == "127.0.0.1"
    assert arguments[arguments.index("--threads") + 1] == "4"
    assert arguments[arguments.index("--ctx-size") + 1] == "2048"
    assert arguments[arguments.index("--parallel") + 1] == "1"
    assert arguments[arguments.index("--poll") + 1] == "0"
    assert arguments[arguments.index("-m") + 1] == str(model)

    meminfo.write_text("MemAvailable: 1 kB\n", encoding="utf-8")
    rejected = subprocess.run(["bash", str(worker_dir / "run_local_gguf.sh")], env=environment,
                              capture_output=True, text=True, check=False, timeout=5)
    assert rejected.returncode == 2
    assert "insufficient available memory" in rejected.stderr

def test_safe_commands_and_file_lifecycle():
    assert client.post("/api/v1/commands", json={"command": "touch sample.txt"}).status_code == 200
    assert client.post("/api/v1/commands", json={"command": "write sample.txt hello"}).status_code == 200
    assert client.get("/api/v1/files/sample.txt").json()["content"] == "hello"
    assert client.post("/api/v1/commands", json={"command": "rm sample.txt"}).status_code == 409
    assert client.post("/api/v1/commands", json={"command": "rm sample.txt", "confirm": True}).status_code == 200

def test_workspace_upload_streams_and_rejects_oversize_without_replacing_existing(monkeypatch):
    from pathlib import Path
    from jarvis_worker import main

    root = Path(main.APP_ROOT)
    target = root / "streamed-upload.bin"
    target.write_bytes(b"original")
    monkeypatch.setattr(main, "MAX_WORKSPACE_UPLOAD_BYTES", 4)

    accepted = client.post("/api/v1/files", files={"file": ("streamed-upload.bin", b"four", "application/octet-stream")})
    assert accepted.status_code == 200
    assert accepted.json()["size"] == 4
    assert target.read_bytes() == b"four"

    rejected = client.post("/api/v1/files", files={"file": ("streamed-upload.bin", b"five!", "application/octet-stream")})
    assert rejected.status_code == 413
    assert target.read_bytes() == b"four"
    assert not list(root.glob(".streamed-upload.bin.*.upload"))

def test_reject_path_traversal_and_arbitrary_shell():
    assert client.get("/api/v1/files/..%2Fsecret").status_code in (400, 404)
    assert client.post("/api/v1/commands", json={"command": "sh -c id"}).status_code == 403

def test_image_job_requires_provider_but_records_upload():
    r = client.post("/api/v1/3d/jobs", files={"image": ("ref.png", b"fake-image", "image/png")})
    assert r.status_code == 200
    assert r.json()["status"] == "needs_provider"

def test_agent_config_does_not_return_api_key():
    response = client.post("/api/v1/agent/config", json={
        "local_base_url": "http://127.0.0.1:8080/v1",
        "local_model": "tiny-local",
        "model_routes": {"chat": "fast-local", "scene": "qwen-scene", "review": "review-local"},
        "remote_base_url": "https://api.openai.com/v1",
        "remote_model": "gpt-4o-mini",
        "remote_api_key": "test-secret-key",
    })
    assert response.status_code == 200
    assert response.json()["remote_configured"] is False
    fetched = client.get("/api/v1/agent/config")
    assert fetched.status_code == 200
    assert fetched.json()["remote_key_set"] is False
    assert fetched.json()["model_routes"] == {
        "chat": "fast-local", "scene": "qwen-scene", "review": "review-local"
    }
    backward_compatible_save = client.post("/api/v1/agent/config", json={
        "local_base_url": "http://127.0.0.1:8080/v1", "local_model": "tiny-local"
    })
    assert backward_compatible_save.status_code == 200
    assert backward_compatible_save.json()["model_routes"] == fetched.json()["model_routes"]
    assert "test-secret-key" not in fetched.text

def test_local_model_endpoint_is_loopback_only():
    response = client.post("/api/v1/agent/config", json={
        "local_base_url": "https://example.com/v1", "local_model": "model",
    })
    assert response.status_code == 400
    assert "same device" in response.json()["detail"]

def test_openai_compatible_local_adapter_executes_request_and_bounds_response():
    import asyncio
    import json
    from jarvis_worker.agent import call_model

    seen = []
    class LocalModelTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            seen.append(request)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": '{"reply":"Built it","actions":[]}'}}]
            })

    result = asyncio.run(call_model(
        "http://127.0.0.1:8080/v1", "qwen-local", "",
        [{"role": "user", "content": "Create a scene"}], transport=LocalModelTransport(),
    ))
    assert result == '{"reply":"Built it","actions":[]}'
    assert str(seen[0].url) == "http://127.0.0.1:8080/v1/chat/completions"
    assert b"qwen-local" in seen[0].content
    request_payload = json.loads(seen[0].content)
    assert request_payload["max_tokens"] == 512
    assert request_payload["response_format"]["type"] == "json_schema"
    assert request_payload["response_format"]["schema"]["required"] == ["reply", "actions"]

    class OversizedModelTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx.Response(200, content=b" " * (1024 * 1024 + 1))

    with pytest.raises(ValueError, match="1 MiB"):
        asyncio.run(call_model(
            "http://localhost:8080/v1", "qwen-local", "",
            [{"role": "user", "content": "x"}], transport=OversizedModelTransport(),
        ))

    class SlowModelTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await asyncio.sleep(0.05)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": '{"reply":"Done","actions":[]}'}}]
            })

    async def concurrent_model_requests():
        first = asyncio.create_task(call_model(
            "http://127.0.0.1:8080/v1", "qwen-local", "",
            [{"role": "user", "content": "first"}], transport=SlowModelTransport(),
        ))
        await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="not queued"):
            await call_model(
                "http://127.0.0.1:8080/v1", "qwen-local", "",
                [{"role": "user", "content": "second"}], transport=LocalModelTransport(),
            )
        return await first

    assert asyncio.run(concurrent_model_requests()) == '{"reply":"Done","actions":[]}'

def test_skill_registry_enforces_schema_permissions_and_persists_enablement(tmp_path):
    import json
    from jarvis_worker.agent import build_skill_registry

    registry = build_skill_registry(tmp_path)
    denied = registry.execute("create_text_file", {"name": "safe.txt", "content": "x"}, set())
    assert denied["ok"] is False
    assert denied["error"] == "Skill permission denied"

    invalid = registry.execute("create_text_file", {
        "name": "safe.txt", "content": "x", "extra": "ignored?"
    }, {"workspace.write"})
    assert invalid["ok"] is False
    assert invalid["error"] == "Unknown skill argument"

    created = registry.execute("create_text_file", {
        "name": "safe.txt", "content": "persisted"
    }, {"workspace.write"})
    assert created["ok"] is True
    assert (tmp_path / "safe.txt").read_text() == "persisted"

    registry.set_enabled("create_text_file", False)
    reopened = build_skill_registry(tmp_path)
    disabled = reopened.execute("create_text_file", {
        "name": "blocked.txt", "content": "no"
    }, {"workspace.write"})
    assert disabled["ok"] is False
    assert not (tmp_path / "blocked.txt").exists()
    audit = json.loads((tmp_path / "skill-audit.json").read_text())
    assert [row["status"] for row in audit] == ["denied", "invalid", "completed", "denied"]


def test_skill_registry_validates_handler_output_and_audits_failure(tmp_path):
    import json
    from jarvis_worker.skills import Skill, SkillRegistry

    registry = SkillRegistry(tmp_path)
    registry.register(Skill(
        skill_id="bad-output", name="Bad output", description="test", version="1.0.0",
        input_schema={"type": "object", "properties": {}, "required": []},
        output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}},
                       "required": ["ok"]},
        required_permissions=(), timeout_seconds=1, documentation="test",
        handler=lambda _: {"ok": "yes"},
    ))
    result = registry.execute("bad-output", {}, set())
    assert result == {"ok": False, "error": "Skill returned an invalid result"}
    audit = json.loads((tmp_path / "skill-audit.json").read_text())
    assert audit[-1]["status"] == "failed"
    assert audit[-1]["error"] == "output_schema_invalid"


def test_skill_management_api_lists_and_disables_registered_skill():
    skills = client.get("/api/v1/skills")
    assert skills.status_code == 200
    rows = skills.json()["skills"]
    assert {row["skill_id"] for row in rows} >= {"create_spatial_scene", "delete_file"}
    skill = client.put("/api/v1/skills/create_text_file/state", json={"enabled": False})
    assert skill.status_code == 200
    assert skill.json()["skill"]["enabled"] is False
    restored = client.put("/api/v1/skills/create_text_file/state", json={"enabled": True})
    assert restored.status_code == 200

def test_end_to_end_local_model_skill_swarm_region_geometry_and_project(monkeypatch):
    import json
    from jarvis_worker import agent
    from jarvis_worker.main import APP_ROOT, PROJECTS, SWARM

    agent.save_config(APP_ROOT, {
        "local_base_url": "http://127.0.0.1:8080/v1", "local_model": "test-adapter",
    })
    async def test_model(_base, _model, _key, _messages):
        return json.dumps({
            "reply": "I planned the workshop blockout.",
            "actions": [{"tool": "create_spatial_scene", "arguments": {
                "name": "integrated_workshop", "description": "A compact workshop",
                "objects": [{"name": "Workbench", "type": "cube", "position": [1, 0, 1],
                             "size": [1, 0.5, 0.6], "color": [0.4, 0.25, 0.1, 1]}],
            }}],
        })
    monkeypatch.setattr(agent, "call_model", test_model)
    # Keep this deterministic adapter test independent of any live server on the phone.
    monkeypatch.setattr(SWARM, "model_review", None)

    response = client.post("/api/v1/agent/chat", json={
        "message": "Create a small workshop scene with one workbench"
    })
    assert response.status_code == 200, response.text
    payload = response.json()
    workflow = payload["workflow"]
    assert payload["provider"] == "local"
    assert workflow["status"] == "completed"
    assert workflow["swarm_status"] == "review"
    assert workflow["reasoning_available"] is False
    assert workflow["artifact"]["filename"].endswith(".glb")
    assert workflow["artifact"]["size"] > 20
    task = SWARM.get_task(workflow["task_id"])
    reports = {row["agent_id"]: row["result"] for row in task["subtasks"]}
    assert "Geometry Agent verified 1 persisted scene objects" in reports["geometry"]
    assert "Appearance Agent verified PBR" in reports["appearance"]
    assert "Quality Agent verified GLB v2 structure" in reports["quality"]

    project = PROJECTS.get(workflow["project_id"])
    assert project and project["version"] == 1 and project["status"] == "completed"
    region_id = next(item["result"]["region_id"] for item in payload["actions"]
                     if item.get("result", {}).get("type") == "spatial_scene")
    region = next(item for item in SWARM.list_region_work() if item["region_id"] == region_id)
    assert region["status"] == "complete" and region["progress"] == 100
    assert not any(item["region_id"] == region_id for item in SWARM.region_leases())
    downloaded = client.get(f"/api/v1/projects/{workflow['project_id']}/artifact")
    assert downloaded.status_code == 200 and downloaded.content[:4] == b"glTF"
    import struct
    json_length = struct.unpack_from("<I", downloaded.content, 12)[0]
    document = json.loads(downloaded.content[20:20 + json_length].decode().strip())
    assert len(document["nodes"]) == 1
    assert document["nodes"][0]["name"].endswith("_Workbench")
    artifact_path = APP_ROOT / project["artifact"]["path"]
    artifact_path.write_bytes(b"corrupt")
    tampered = client.get(f"/api/v1/projects/{workflow['project_id']}/artifact")
    assert tampered.status_code == 409

def test_project_catalog_survives_restart_and_versions_updates(tmp_path):
    from jarvis_worker.projects import ProjectCatalog

    first = ProjectCatalog(tmp_path)
    saved = first.save({"project_id": "project-1", "status": "incomplete", "goal": "Build"})
    reopened = ProjectCatalog(tmp_path)
    assert reopened.get("project-1")["version"] == 1
    updated = reopened.save({"project_id": "project-1", "status": "completed", "goal": "Build"})
    assert updated["version"] == 2
    assert ProjectCatalog(tmp_path).list()[0]["status"] == "completed"


def test_cpu_worker_creates_scene_package_without_model():
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT

    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})
    response = client.post("/api/v1/agent/chat", json={
        "message": "Create a small anime laboratory scene with a desk, chair and cinematic lighting"
    })
    assert response.status_code == 200
    data = response.json()
    assert data["provider"] == "local_worker_fallback"
    action = data["actions"][0]["result"]
    from pathlib import Path
    root = Path(__import__("jarvis_worker.main", fromlist=["APP_ROOT"]).APP_ROOT)
    project = Path(action["path"])
    assert (project / "scene_spec.json").is_file()
    assert (project / "scene_preview.obj").is_file()
    script = (project / "scene.py").read_text()
    compile(script, str(project / "scene.py"), "exec")
    assert action["object_count"] >= 10
    spatial_action = next(row["result"] for row in data["actions"] if row.get("result", {}).get("type") == "spatial_scene")
    assert spatial_action["created_objects"] >= 10
    glb = (root / spatial_action["glb_path"]).read_bytes()
    assert glb[:4] == b"glTF"
    live_scene = client.get("/api/v1/spatial/scene").json()
    assert len(live_scene["scene"]["objects"]) >= spatial_action["created_objects"]


def test_destructive_action_waits_for_approval():
    from pathlib import Path
    root = Path(__import__("jarvis_worker.main", fromlist=["APP_ROOT"]).APP_ROOT)
    target = root / "approval-test.txt"
    target.write_text("keep me")
    response = client.post("/api/v1/agent/chat", json={
        "message": "Delete approval-test.txt"
    })
    # No model is configured; deletion is not guessed by the deterministic fallback.
    from jarvis_worker.agent import execute_tool
    result = execute_tool(root, "delete_file", {"name": "approval-test.txt"})
    approval = result["pending_approval"]
    assert target.exists()
    decision = client.post(f"/api/v1/agent/approvals/{approval['approval_id']}", json={"approved": False})
    assert decision.status_code == 200
    assert target.exists()


def test_local_model_failure_never_calls_remote(monkeypatch):
    import asyncio
    from jarvis_worker import agent
    root = __import__("jarvis_worker.main", fromlist=["APP_ROOT"]).APP_ROOT
    agent.save_config(root, {
        "local_base_url": "http://127.0.0.1:8080/v1", "local_model": "local",
        "remote_base_url": "https://example.invalid/v1", "remote_model": "remote",
        "remote_api_key": "secret",
    })
    calls = []
    async def fake_call(base, model, key, messages):
        calls.append(model)
        if model == "local":
            raise RuntimeError("local server offline")
        return '{"reply":"Remote fallback answered","actions":[]}'
    monkeypatch.setattr(agent, "call_model", fake_call)
    result = asyncio.run(agent.handle_chat(root, agent.AgentChatRequest(message="Hello JARVIS")))
    assert calls == ["local"]
    assert result.get("provider") != "remote"
    assert "local" in " ".join(result.get("worker_trace", [])).lower() or result.get("reply")


def test_agent_config_persistence_is_atomic_private_and_local_only(tmp_path, monkeypatch):
    import json
    from jarvis_worker import agent

    monkeypatch.setattr(agent, "CONFIG_ROOT", tmp_path / "private")
    agent.save_config(tmp_path, {
        "local_base_url": "http://127.0.0.1:8080/v1", "local_model": "qwen-local",
        "model_routes": {"scene": "scene-model", "review": "review-model"},
        "remote_base_url": "https://ignored.example/v1", "remote_model": "ignored",
        "remote_api_key": "never-persist-this",
    })
    path = agent.config_path(tmp_path)
    saved = json.loads(path.read_text())
    assert saved["local_model"] == "qwen-local"
    assert saved["model_routes"] == {"scene": "scene-model", "review": "review-model"}
    assert saved["remote_api_key"] == ""
    assert list(path.parent.glob("*.tmp")) == []
    assert path.stat().st_mode & 0o777 == 0o600


def test_local_model_router_uses_task_specific_ids(monkeypatch, tmp_path):
    import asyncio
    from jarvis_worker import agent, main
    from jarvis_worker.spatial import SpatialEngine

    monkeypatch.setattr(agent, "CONFIG_ROOT", tmp_path / "private")
    agent.save_config(tmp_path, {
        "local_base_url": "http://127.0.0.1:8080/v1", "local_model": "default-model",
        "model_routes": {"chat": "chat-model", "scene": "scene-model", "review": "review-model"},
    })
    calls = []

    async def fake_call(base, model, key, messages):
        calls.append(model)
        return '{"reply":"Local route used","actions":[]}'

    monkeypatch.setattr(agent, "call_model", fake_call)
    monkeypatch.setattr(main, "call_model", fake_call)
    chat = asyncio.run(agent.handle_chat(
        tmp_path, agent.AgentChatRequest(message="Hello JARVIS")
    ))
    scene = asyncio.run(agent.handle_chat(
        tmp_path, agent.AgentChatRequest(message="Create a workshop scene"),
        spatial_engine=SpatialEngine(tmp_path),
    ))
    review = asyncio.run(main._swarm_local_model_review("Review this result", []))
    assert calls == ["chat-model", "scene-model", "review-model"]
    assert agent.routed_model({"local_model": "fallback", "model_routes": {"scene": ""}}, "scene") == "fallback"
    assert chat["provider"] == "local"
    assert scene["provider"] == "local"
    assert review == '{"reply":"Local route used","actions":[]}'


def test_local_model_routes_reject_unknown_task_types_and_overlong_ids():
    from jarvis_worker.agent import normalize_model_routes

    assert normalize_model_routes({"chat": " qwen ", "review": "reviewer"}) == {
        "chat": "qwen", "review": "reviewer"
    }
    with pytest.raises(ValueError):
        normalize_model_routes({"shell": "unsafe-route"})
    with pytest.raises(ValueError):
        normalize_model_routes({"scene": "x" * 201})
    with pytest.raises(ValueError):
        normalize_model_routes({"chat": "qwen\nwrong"})


def test_approved_delete_executes_only_after_approval():
    from pathlib import Path
    root = Path(__import__("jarvis_worker.main", fromlist=["APP_ROOT"]).APP_ROOT)
    target = root / "approved-delete-test.txt"
    target.write_text("delete only after approval")
    from jarvis_worker.agent import execute_tool
    result = execute_tool(root, "delete_file", {"name": target.name})
    approval = result["pending_approval"]
    assert target.exists()
    decision = client.post(f"/api/v1/agent/approvals/{approval['approval_id']}", json={"approved": True})
    assert decision.status_code == 200
    assert not target.exists()


def test_agent_secret_file_is_not_readable_through_workspace_tools():
    assert client.get("/api/v1/files/agent-settings.json").status_code == 403
    from pathlib import Path
    from jarvis_worker.agent import safe_workspace_path
    from fastapi import HTTPException
    root = Path(__import__("jarvis_worker.main", fromlist=["APP_ROOT"]).APP_ROOT)
    try:
        safe_workspace_path(root, "agent-settings.json")
        assert False, "private settings should be blocked"
    except HTTPException as exc:
        assert exc.status_code == 403



def test_swarm_api_coordinates_agents_offline():
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT
    save_config(APP_ROOT, {"local_base_url": "http://127.0.0.1:8080/v1", "local_model": ""})
    created = client.post("/api/v1/swarm/tasks", json={"goal": "Design an anime character with a rig"})
    assert created.status_code == 200
    task = created.json()
    assert task["execution_mode"] == "offline_coordination"
    assert task["reasoning_available"] is False
    assert any(item["agent_id"] == "rigging" for item in task["subtasks"])
    ran = client.post(f"/api/v1/swarm/tasks/{task['task_id']}/run")
    assert ran.status_code == 200
    result = ran.json()
    assert result["status"] == "review"
    assert result["review"]["status"] == "needs_local_model_review"
    assert client.get(f"/api/v1/swarm/tasks/{task['task_id']}/messages").status_code == 200


def test_swarm_rejects_invalid_task_and_unknown_task():
    assert client.post("/api/v1/swarm/tasks", json={"goal": "x"}).status_code == 422
    assert client.get("/api/v1/swarm/tasks/not-a-real-id").status_code == 404

def test_region_scheduler_api_returns_deterministic_capability_assignments():
    task = client.post("/api/v1/swarm/tasks", json={"goal": "Schedule a terrain build"}).json()
    response = client.post("/api/v1/swarm/regions/schedule", json={
        "region_id": "terrain-api", "bounds": {"min": [0, 0, 0], "max": [8, 4, 8]},
        "divisions": [2, 1, 1], "task_id": task["task_id"],
    })
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["acquired"] is True
    assert payload["region_count"] == 2
    assert [row["region_id"] for row in payload["assignments"]] == [
        "terrain-api/0/0/0", "terrain-api/1/0/0"
    ]
    assert all(row["agent_id"] == "geometry" for row in payload["assignments"])
    from jarvis_worker.main import SWARM
    for lease in payload["leases"]:
        SWARM.release_region_lease(lease["agent_id"], lease["region_id"], lease["lease_id"])

def test_swarm_agent_memory_is_available_after_run():
    created = client.post("/api/v1/swarm/tasks", json={"goal": "Plan character geometry"})
    task_id = created.json()["task_id"]
    client.post(f"/api/v1/swarm/tasks/{task_id}/run")
    memory = client.get("/api/v1/swarm/agents/geometry/memory")
    assert memory.status_code == 200
    assert memory.json()["entries"]

def test_character_forge_generates_real_local_glb_and_obj():
    response = client.post("/api/v1/character/generate", json={"character": "rem-inspired"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "generated"
    assert data["report"]["parts"] >= 15
    assert data["report"]["triangles"] >= 500
    job_id = data["job_id"]
    glb = client.get(f"/api/v1/character/{job_id}/jarvis_rem_character.glb")
    assert glb.status_code == 200
    assert glb.content[:4] == b"glTF"
    obj = client.get(f"/api/v1/character/{job_id}/jarvis_rem_character.obj")
    assert obj.status_code == 200
    assert b"o Head" in obj.content


def test_character_forge_rejects_unknown_preset():
    assert client.post("/api/v1/character/generate", json={"character": "unknown"}).status_code == 400


def test_character_forge_artifact_is_discoverable_and_reopenable_as_project():
    from jarvis_worker.main import APP_ROOT, PROJECTS

    response = client.post("/api/v1/character/generate", json={"character": "rem-inspired"})
    assert response.status_code == 200, response.text
    payload = response.json()
    job_id = payload["job_id"]
    project = PROJECTS.get(job_id)
    assert project is not None
    assert project["project_type"] == "character"
    assert project["status"] == "completed"
    assert project["artifact"]["filename"] == "jarvis_rem_character.glb"
    assert project["artifact"]["sha256"]
    assert project["skeleton_joints"] == 17
    listed = client.get("/api/v1/projects").json()["projects"]
    assert any(row.get("project_id") == job_id for row in listed)
    downloaded = client.get(f"/api/v1/projects/{job_id}/artifact")
    assert downloaded.status_code == 200
    assert downloaded.content[:4] == b"glTF"
    assert downloaded.content == (APP_ROOT / project["artifact"]["path"]).read_bytes()
    # The character-specific rigging export endpoint remains unchanged.
    direct = client.get(f"/api/v1/character/{job_id}/jarvis_rem_character.glb")
    assert direct.status_code == 200 and direct.content == downloaded.content


def test_character_forge_v07_exports_skinned_humanoid_glb():
    from pathlib import Path
    from jarvis_worker.character_forge import generate_character
    target = Path(tmp) / "forge-v07-rig-quality"
    report = generate_character(target)
    assert report["generator"].endswith("v0.7 procedural humanoid rigging")
    assert report["parts"] >= 30
    assert report["vertices"] >= 15000
    assert report["triangles"] >= 25000
    assert report["materials"] >= 14
    assert report["skeleton_joints"] == 17
    assert report["skinned_mesh_parts"] == report["parts"]
    assert report["animation_clips"] == 0
    assert "layered anime eyes with iris, pupils and highlights" in report["features"]
    assert "curved tapered hair locks and layered fringe" in report["features"]
    glb = (target / "jarvis_rem_character.glb").read_bytes()
    import struct, json
    magic, version, total = struct.unpack_from("<III", glb, 0)
    json_len, json_type = struct.unpack_from("<II", glb, 12)
    document = json.loads(glb[20:20 + json_len].decode().strip())
    assert magic == 0x46546C67 and version == 2 and total == len(glb)
    assert json_type == 0x4E4F534A
    assert len(document["meshes"]) >= 30
    assert all("NORMAL" in mesh["primitives"][0]["attributes"] for mesh in document["meshes"])
    assert all("JOINTS_0" in mesh["primitives"][0]["attributes"] and "WEIGHTS_0" in mesh["primitives"][0]["attributes"] for mesh in document["meshes"])
    assert len(document["skins"]) == 1
    assert len(document["skins"][0]["joints"]) == 17


def test_swarm_specialists_execute_concurrently_and_supervisor_reviews_last(tmp_path, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    monkeypatch.setattr(runtime, "_resource_snapshot", lambda: {
        "cpu_count": 8, "available_memory_mb": 4096, "memory_pressure": False,
        "max_agent_concurrency": 2, "max_task_concurrency": 2,
    })
    task = runtime.create_task("Design an anime character with reference image and rig")
    active = 0
    maximum_active = 0
    guard = threading.Lock()
    original = runtime._offline_work

    def measured(agent_id, goal, task_data):
        nonlocal active, maximum_active
        if agent_id == "supervisor":
            completed = [item["agent_id"] for item in task_data["subtasks"]
                         if item["agent_id"] != "supervisor" and item["status"] == "completed"]
            assert len(completed) == len(task_data["subtasks"]) - 1
            return original(agent_id, goal, task_data)
        with guard:
            active += 1
            maximum_active = max(maximum_active, active)
        try:
            time.sleep(0.04)
            return original(agent_id, goal, task_data)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(runtime, "_offline_work", measured)
    result = runtime.run_task(task["task_id"])
    assert result["status"] == "review"
    assert maximum_active > 1
    # A single task uses at most two specialist threads, leaving capacity for
    # a second task to progress under the shared four-agent budget.
    assert maximum_active <= 2
    assert all(item["status"] == "completed" for item in result["subtasks"])
    supervisor = next(item for item in result["subtasks"] if item["agent_id"] == "supervisor")
    assert "completed agent reports from" in supervisor["result"]


def test_swarm_agent_failure_isolated_without_losing_other_results(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a character with rig")
    original = runtime._offline_work

    def fail_geometry(agent_id, goal, task_data):
        if agent_id == "geometry":
            raise RuntimeError("simulated specialist failure")
        return original(agent_id, goal, task_data)

    monkeypatch.setattr(runtime, "_offline_work", fail_geometry)
    result = runtime.run_task(task["task_id"])
    statuses = {item["agent_id"]: item["status"] for item in result["subtasks"]}
    assert statuses["geometry"] == "blocked"
    assert statuses["design"] == "completed"
    assert result["status"] == "blocked"


def test_swarm_batch_runs_tasks_concurrently_with_shared_agent_limit(tmp_path, monkeypatch):
    import threading
    import time
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    monkeypatch.setattr(runtime, "_resource_snapshot", lambda: {
        "cpu_count": 8, "available_memory_mb": 4096, "memory_pressure": False,
        "max_agent_concurrency": 2, "max_task_concurrency": 2,
    })
    tasks = [runtime.create_task(f"Build character variation {i}") for i in range(3)]
    active = 0
    maximum_active = 0
    guard = threading.Lock()
    original = runtime._offline_work

    def measured(agent_id, goal, task_data):
        nonlocal active, maximum_active
        with guard:
            active += 1
            maximum_active = max(maximum_active, active)
        try:
            time.sleep(0.025)
            return original(agent_id, goal, task_data)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(runtime, "_offline_work", measured)
    result = runtime.run_tasks([task["task_id"] for task in tasks])
    assert result["requested"] == 3
    assert result["completed"] == 3
    assert result["failed"] == 0
    assert result["task_concurrency_limit"] == 2
    assert result["agent_concurrency_limit"] == 2
    assert maximum_active > 1
    assert maximum_active <= 2
    assert all(item["status"] == "review" for item in result["results"])


def test_swarm_batch_rejects_duplicate_or_oversized_requests(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a character")
    with pytest.raises(ValueError, match="Duplicate"):
        runtime.run_tasks([task["task_id"], task["task_id"]])
    with pytest.raises(ValueError, match="between 1 and 5"):
        runtime.run_tasks([])


def test_swarm_batch_api_runs_tasks_and_rejects_duplicates():
    first = client.post("/api/v1/swarm/tasks", json={"goal": "Plan a character scene"}).json()
    second = client.post("/api/v1/swarm/tasks", json={"goal": "Plan a 3D laboratory"}).json()
    response = client.post("/api/v1/swarm/tasks/run-batch", json={
        "task_ids": [first["task_id"], second["task_id"]]
    })
    assert response.status_code == 200
    assert response.json()["completed"] == 2
    duplicate = client.post("/api/v1/swarm/tasks/run-batch", json={
        "task_ids": [first["task_id"], first["task_id"]]
    })
    assert duplicate.status_code == 400

def test_spatial_glb_export_api_returns_binary_model():
    response = client.post("/api/v1/spatial/operations", json={
        "operation": "create_primitive", "type": "cube", "name": "ExportCube"
    })
    assert response.status_code == 200
    exported = client.get("/api/v1/spatial/export/glb")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("model/gltf-binary")
    assert exported.content[:4] == b"glTF"


def test_spatial_export_mesh_winding_matches_vertex_normals():
    from jarvis_worker.spatial.export import _geometry, ALLOWED_TYPES

    for kind in ALLOWED_TYPES:
        vertices, normals, indices = _geometry(kind)
        for offset in range(0, len(indices), 3):
            a, b, c = (vertices[indices[offset + i]] for i in range(3))
            ab = tuple(b[i] - a[i] for i in range(3))
            ac = tuple(c[i] - a[i] for i in range(3))
            cross = (
                ab[1] * ac[2] - ab[2] * ac[1],
                ab[2] * ac[0] - ab[0] * ac[2],
                ab[0] * ac[1] - ab[1] * ac[0],
            )
            if sum(value * value for value in cross) < 1e-10:
                continue
            average = tuple(
                sum(normals[indices[offset + j]][axis] for j in range(3)) / 3
                for axis in range(3)
            )
            assert sum(cross[axis] * average[axis] for axis in range(3)) > 0, kind


def test_spatial_export_supports_all_primitive_types(tmp_path):
    import json
    import struct
    from jarvis_worker.spatial.export import export_scene, ALLOWED_TYPES

    scene = {"objects": [
        {"id": str(i), "name": kind, "type": kind, "scale": [0.5, 0.7, 0.5],
         "transform": {"position": [i, 0, 0], "rotation": [0, 0, 0]},
         "material": {"base_color": [0.2, 0.4, 0.8, 1], "roughness": 0.4}}
        for i, kind in enumerate(sorted(ALLOWED_TYPES))
    ]}
    target = tmp_path / "all-primitives.glb"
    report = export_scene(scene, target)
    data = target.read_bytes()
    json_length = struct.unpack_from("<I", data, 12)[0]
    document = json.loads(data[20:20 + json_length].decode().strip())
    assert report["objects"] == len(ALLOWED_TYPES)
    assert len(document["nodes"]) == len(ALLOWED_TYPES)
    assert len(document["meshes"]) == len(ALLOWED_TYPES)
    assert all(node.get("rotation") and node.get("scale") for node in document["nodes"])


def test_local_model_discovery_api_returns_model_ids(monkeypatch):
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT

    save_config(APP_ROOT, {"local_base_url": "http://127.0.0.1:8080/v1", "local_model": ""})

    async def fake_probe(base_url):
        assert base_url == "http://127.0.0.1:8080/v1"
        return {
            "available": True,
            "models": ["qwen-local", "llama-local"],
            "model_metadata": [{"id": "qwen-local", "context_length": 2048,
                                "quantization": "Q4_K_M", "architecture": "qwen2",
                                "size_bytes": 491400032, "capabilities": ["completion"]}],
            "count": 2,
        }

    monkeypatch.setattr("jarvis_worker.main.probe_local_models", fake_probe)
    response = client.get("/api/v1/agent/local-models")
    assert response.status_code == 200
    assert response.json()["available"] is True
    assert response.json()["models"] == ["qwen-local", "llama-local"]
    assert response.json()["model_metadata"][0]["context_length"] == 2048
    assert response.json()["model_metadata"][0]["quantization"] == "Q4_K_M"


def test_local_model_probe_extracts_bounded_llama_cpp_metadata(monkeypatch):
    import asyncio
    from jarvis_worker import agent

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [
                {"id": "qwen-local", "meta": {"n_ctx": "2048", "n_ctx_train": 32768,
                    "n_params": "494032768", "size": 491400032, "ftype": "Q4_K_M",
                    "architecture": "qwen2"}, "capabilities": ["completion"]},
                {"id": "bad-metadata", "meta": {"n_ctx": -1, "size": "not-a-number"}},
                {"id": " "},
            ]}

    class FakeClient:
        def __init__(self, **kwargs):
            assert kwargs["follow_redirects"] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, endpoint):
            assert endpoint == "http://127.0.0.1:8080/v1/models"
            return FakeResponse()

    monkeypatch.setattr(agent.httpx, "AsyncClient", FakeClient)
    found = asyncio.run(agent.probe_local_models("http://127.0.0.1:8080/v1"))
    assert found["models"] == ["qwen-local", "bad-metadata"]
    assert found["model_metadata"][0] == {
        "id": "qwen-local", "context_length": 2048, "training_context_length": 32768,
        "parameter_count": 494032768, "size_bytes": 491400032, "quantization": "Q4_K_M",
        "architecture": "qwen2", "capabilities": ["completion"],
    }
    assert found["model_metadata"][1] == {"id": "bad-metadata"}


def test_agent_task_status_reloads_persisted_record_after_restart(monkeypatch):
    from jarvis_worker import main
    from jarvis_worker.swarm.runtime import SwarmRuntime

    created = client.post("/api/v1/agent/tasks", json={"task": "Summarize this local project"})
    assert created.status_code == 200
    task_id = created.json()["task_id"]
    monkeypatch.setattr(main, "SWARM", SwarmRuntime(main.APP_ROOT))
    restored = client.get(f"/api/v1/agent/tasks/{task_id}")
    assert restored.status_code == 200
    assert restored.json()["task"] == "Summarize this local project"
    assert restored.json()["status"] == "queued"


def test_agent_task_endpoints_run_the_persisted_swarm_task():
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT

    save_config(APP_ROOT, {"local_base_url": "http://127.0.0.1:8080/v1", "local_model": ""})
    created = client.post("/api/v1/agent/tasks", json={"task": "Coordinate a bounded local scene review"})
    assert created.status_code == 200
    task_id = created.json()["task_id"]
    assert len(created.json()["subtasks"]) >= 4
    completed = client.post(f"/api/v1/agent/tasks/{task_id}/run")
    assert completed.status_code == 200
    assert completed.json()["status"] == "review"
    current = client.get(f"/api/v1/agent/tasks/{task_id}")
    assert current.status_code == 200
    assert current.json()["status"] == "review"
    assert current.json()["task"] == "Coordinate a bounded local scene review"


def test_agent_task_reload_rejects_path_input_and_corrupt_records(tmp_path, monkeypatch):
    import json
    from jarvis_worker import main

    monkeypatch.setattr(main, "JOBS", tmp_path)
    assert main.load_agent_task("../../agent-settings.json") is None
    task_id = "11111111-1111-4111-8111-111111111111"
    (tmp_path / f"agent-{task_id}.json").write_text("{broken")
    assert main.load_agent_task(task_id) is None
    linked_id = "33333333-3333-4333-8333-333333333333"
    outside = tmp_path.parent / "outside-agent-record.json"
    outside.write_text(json.dumps({"task_id": linked_id, "task": "secret", "status": "queued", "created_at": 1}))
    try:
        (tmp_path / f"agent-{linked_id}.json").symlink_to(outside)
    except (OSError, NotImplementedError):
        pass
    else:
        assert main.load_agent_task(linked_id) is None


def test_agent_task_reload_marks_interrupted_work_blocked(tmp_path, monkeypatch):
    import json
    from jarvis_worker import main

    monkeypatch.setattr(main, "JOBS", tmp_path)
    task_id = "22222222-2222-4222-8222-222222222222"
    saved = {"task_id": task_id, "task": "Recover a task", "status": "running", "created_at": 1}
    path = tmp_path / f"agent-{task_id}.json"
    path.write_text(json.dumps(saved))
    restored = main.load_agent_task(task_id)
    assert restored["status"] == "blocked"
    assert "retry is required" in restored["note"]
    assert json.loads(path.read_text())["status"] == "blocked"


def test_agent_task_creation_obeys_persistent_record_cap(tmp_path, monkeypatch):
    from jarvis_worker import main
    from jarvis_worker.swarm import runtime as runtime_module
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    monkeypatch.setattr(main, "SWARM", runtime)
    monkeypatch.setattr(runtime_module, "MAX_PERSISTED_TASKS", 1)
    existing_id = "44444444-4444-4444-8444-444444444444"
    runtime.store.save_task({"task_id": existing_id, "goal": "archived task"})
    response = client.post("/api/v1/agent/tasks", json={"task": "Create one more task"})
    assert response.status_code == 503
    assert "storage is full" in response.json()["detail"]
    assert [row["task_id"] for row in runtime.store.list_tasks(100)] == [existing_id]


def test_local_model_discovery_api_reports_unavailable_without_cloud_fallback(monkeypatch):
    async def fail_probe(base_url):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr("jarvis_worker.main.probe_local_models", fail_probe)
    response = client.get("/api/v1/agent/local-models")
    assert response.status_code == 200
    assert response.json()["available"] is False
    assert response.json()["models"] == []
    assert response.json()["error"] == "ConnectError"


def test_swarm_uses_local_model_supervisor_after_specialists(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    calls = []

    async def local_review(goal, reports):
        calls.append((goal, reports))
        assert reports
        assert all(row["status"] == "completed" for row in reports)
        return "Review complete: specialist plans are consistent; next validate the exported mesh."

    runtime = SwarmRuntime(tmp_path, model_review=local_review)
    task = runtime.create_task("Create a character scene and review the geometry plan")
    result = runtime.run_task(task["task_id"])
    supervisor = next(row for row in result["subtasks"] if row["agent_id"] == "supervisor")
    assert len(calls) == 1
    assert supervisor["status"] == "completed"
    assert supervisor["result"].startswith("Local model review:")
    assert result["reasoning_available"] is True
    assert result["execution_mode"] == "local_model_supervised"
    assert result["review"]["status"] == "local_model_review_completed"
    assert "Visual quality remains unverified" in result["review"]["note"]


def test_swarm_falls_back_safely_when_local_model_review_fails(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    async def unavailable_review(goal, reports):
        raise RuntimeError("local model offline")

    runtime = SwarmRuntime(tmp_path, model_review=unavailable_review)
    task = runtime.create_task("Review a local 3D scene")
    result = runtime.run_task(task["task_id"])
    supervisor = next(row for row in result["subtasks"] if row["agent_id"] == "supervisor")
    assert "Coordination check:" in supervisor["result"]
    assert "deterministic coordination was used" in supervisor["result"]
    assert result["reasoning_available"] is False
    assert result["execution_mode"] == "offline_coordination"


def test_custom_local_scene_spec_builds_bounded_editable_glb(tmp_path):
    from jarvis_worker.agent import execute_tool
    from jarvis_worker.spatial import SpatialEngine

    engine = SpatialEngine(tmp_path)
    result = execute_tool(tmp_path, "create_spatial_scene", {
        "name": "CustomLab",
        "description": "A compact futuristic research lab",
        "objects": [
            {"name": "Bench", "type": "cube", "position": [0, 0.8, 0], "size": [1.2, 0.1, 0.5], "color": [0.3, 0.4, 0.5]},
            {"name": "Core", "type": "sphere", "position": [0, 1.4, 0], "size": [0.2, 0.2, 0.2], "color": [0.1, 0.8, 0.9, 1]},
            {"name": "Vessel", "type": "cylinder", "position": [0.5, 1.1, 0], "size": [0.1, 0.3, 0.1], "color": [0.2, 0.7, 0.6, 1]},
        ],
    }, engine)
    payload = result["result"]
    assert payload["preset"] == "custom_local_model_layout"
    assert payload["created_objects"] == 3
    assert payload["export"]["meshes"] == 3
    assert (tmp_path / payload["glb_path"]).read_bytes()[:4] == b"glTF"
    assert len(engine.snapshot()["scene"]["objects"]) == 3


def test_custom_local_scene_spec_rejects_invalid_or_oversized_objects(tmp_path):
    import pytest
    from jarvis_worker.agent import build_spatial_scene
    from jarvis_worker.spatial import SpatialEngine

    engine = SpatialEngine(tmp_path)
    with pytest.raises(ValueError, match="Unsupported custom primitive"):
        build_spatial_scene(tmp_path, "bad", "bad", engine, [{"name": "x", "type": "mesh"}])
    with pytest.raises(ValueError, match="limited to 32"):
        build_spatial_scene(tmp_path, "large", "large", engine, [{}] * 33)
    assert engine.snapshot()["scene"]["objects"] == []


def test_swarm_task_lock_registry_is_cleaned_after_concurrent_duplicate_runs(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import time
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a character and validate its geometry")
    original = runtime._offline_work

    def slightly_slow(agent_id, goal, task_data):
        time.sleep(0.01)
        return original(agent_id, goal, task_data)

    runtime._offline_work = slightly_slow
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(runtime.run_task, task["task_id"]) for _ in range(2)]
        results = [future.result() for future in futures]

    assert all(result["status"] == "review" for result in results)
    assert task["task_id"] not in runtime._task_locks
    messages = runtime.messages(task["task_id"])
    assert len(messages) == len(task["subtasks"]) + 1



def test_swarm_world_memory_is_shared_persistent_and_bounded_by_validation(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    first = runtime.record_world_fact(
        "geometry", "observation", "Main torso blockout occupies the central region.",
        task_id="task-123", entity_id="torso", confidence=0.9
    )
    second = runtime.record_world_fact(
        "design", "constraint", "Keep the silhouette narrow from the side view.",
        entity_id="character-root"
    )
    state = runtime.world_state()
    assert state["world_id"] == "main"
    assert state["version"] == 3
    assert [row["fact_id"] for row in state["facts"]] == [first["fact_id"], second["fact_id"]]

    restored = SwarmRuntime(tmp_path).world_state()
    assert restored["facts"] == state["facts"]
    with pytest.raises(ValueError, match="Unsupported"):
        runtime.record_world_fact("geometry", "unknown", "Bad fact")
    with pytest.raises(ValueError, match="1 to 1000"):
        runtime.record_world_fact("geometry", "observation", " ")
    with pytest.raises(KeyError, match="Agent"):
        runtime.record_world_fact("unknown-agent", "observation", "Bad agent")


def test_swarm_world_memory_api_shares_facts_between_agents():
    response = client.post("/api/v1/swarm/world/facts", json={
        "agent_id": "geometry", "kind": "artifact",
        "content": "GLB blockout exported to outputs/scene.glb",
        "task_id": "task-api", "entity_id": "scene-root", "confidence": 1.0
    })
    assert response.status_code == 200
    fact = response.json()
    world = client.get("/api/v1/swarm/world")
    assert world.status_code == 200
    assert world.json()["facts"][-1]["fact_id"] == fact["fact_id"]
    assert world.json()["facts"][-1]["agent_id"] == "geometry"
    invalid = client.post("/api/v1/swarm/world/facts", json={
        "agent_id": "geometry", "kind": "invented", "content": "Invalid fact"
    })
    assert invalid.status_code == 400



def test_swarm_resource_policy_caps_parallelism_under_memory_pressure(tmp_path, monkeypatch):
    import threading
    import time
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    monkeypatch.setattr(runtime, "_resource_snapshot", lambda: {
        "cpu_count": 8, "available_memory_mb": 900, "memory_pressure": True,
        "max_agent_concurrency": 1, "max_task_concurrency": 1,
    })
    task = runtime.create_task("Design a character with a reference image and rig")
    active = 0
    maximum_active = 0
    guard = threading.Lock()
    original = runtime._offline_work

    def measured(agent_id, goal, task_data):
        nonlocal active, maximum_active
        with guard:
            active += 1
            maximum_active = max(maximum_active, active)
        try:
            time.sleep(0.01)
            return original(agent_id, goal, task_data)
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(runtime, "_offline_work", measured)
    result = runtime.run_task(task["task_id"])
    assert result["status"] == "review"
    assert maximum_active == 1


def test_swarm_resource_policy_reduces_parallelism_for_cpu_and_thermal_pressure(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    monkeypatch.setattr("jarvis_worker.swarm.runtime.os.cpu_count", lambda: 8)
    monkeypatch.setattr(runtime, "_read_cpu_load_1m", lambda: 8.0)
    monkeypatch.setattr(runtime, "_read_thermal_celsius", lambda: 62.0)
    cpu_limited = runtime._resource_snapshot()
    assert cpu_limited["load_pressure"] is True
    assert cpu_limited["max_agent_concurrency"] == 1
    assert "high_cpu_load" in cpu_limited["pressure_reasons"]

    monkeypatch.setattr(runtime, "_read_cpu_load_1m", lambda: 0.5)
    monkeypatch.setattr(runtime, "_read_thermal_celsius", lambda: 79.0)
    thermal_limited = runtime._resource_snapshot()
    assert thermal_limited["thermal_pressure"] is True
    assert thermal_limited["max_task_concurrency"] == 1
    assert "high_device_temperature" in thermal_limited["pressure_reasons"]

    monkeypatch.setattr(runtime, "_read_thermal_celsius", lambda: None)
    cool = runtime._resource_snapshot()
    assert cool["load_pressure"] is False
    assert cool["thermal_pressure"] is False
    assert cool["max_agent_concurrency"] == (1 if cool["memory_pressure"] else 2)


def test_swarm_resource_limits_api_reports_bounded_budget():
    response = client.get("/api/v1/swarm/resources")
    assert response.status_code == 200
    payload = response.json()
    assert payload["max_agent_concurrency"] in (1, 2)
    assert payload["max_task_concurrency"] in (1, 2)
    assert payload["cpu_count"] >= 1


def test_swarm_retry_recovers_failed_agents_without_repeating_completed_work(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a character with rig")
    original = runtime._offline_work
    calls = {"geometry": 0, "design": 0}

    def fail_once(agent_id, goal, task_data):
        if agent_id == "geometry":
            calls["geometry"] += 1
            if calls["geometry"] == 1:
                raise RuntimeError("temporary geometry failure")
        if agent_id == "design":
            calls["design"] += 1
        return original(agent_id, goal, task_data)

    monkeypatch.setattr(runtime, "_offline_work", fail_once)
    first = runtime.run_task(task["task_id"])
    assert first["status"] == "blocked"
    assert next(row for row in first["subtasks"] if row["agent_id"] == "geometry")["status"] == "blocked"

    recovered = runtime.retry_task(task["task_id"])
    assert recovered["status"] == "review"
    assert recovered["retry_count"] == 1
    assert calls["geometry"] == 2
    assert calls["design"] == 1


def test_swarm_retry_limit_and_state_validation(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a character")
    with pytest.raises(ValueError, match="Only blocked tasks"):
        runtime.retry_task(task["task_id"])
    task["status"] = "blocked"
    task["retry_count"] = 3
    runtime.store.save_task(task)
    with pytest.raises(ValueError, match="retry limit"):
        runtime.retry_task(task["task_id"])
    with pytest.raises(ValueError, match="retry limit"):
        runtime.run_task(task["task_id"])


def test_swarm_run_api_returns_conflict_when_blocked_task_retry_budget_is_spent():
    task = client.post("/api/v1/swarm/tasks", json={"goal": "Check blocked task retry budget"}).json()
    stored = SWARM.get_task(task["task_id"])
    stored["status"] = "blocked"
    stored["retry_count"] = 3
    SWARM.store.save_task(stored)
    response = client.post(f"/api/v1/swarm/tasks/{task['task_id']}/run")
    assert response.status_code == 409
    assert "retry limit" in response.json()["detail"]


def test_swarm_restart_recovers_running_agents_and_preserves_completed_checkpoints(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Analyze a reference image and build a character")
    task["status"] = "running"
    vision = next(row for row in task["subtasks"] if row["agent_id"] == "vision")
    design = next(row for row in task["subtasks"] if row["agent_id"] == "design")
    vision["status"] = "completed"
    vision["result"] = "Persisted vision checkpoint"
    design["status"] = "running"
    runtime.store.save_task(task)

    restarted = SwarmRuntime(tmp_path)
    recovered = restarted.get_task(task["task_id"])
    statuses = {row["agent_id"]: row["status"] for row in recovered["subtasks"]}
    assert recovered["status"] == "blocked"
    assert statuses["vision"] == "completed"
    assert statuses["design"] == "blocked"
    assert "interrupted" in recovered["recovery_state"]
    assert "Persisted vision checkpoint" == next(
        row["result"] for row in recovered["subtasks"] if row["agent_id"] == "vision"
    )

    original = restarted._offline_work
    executed = []

    def track_resumed(agent_id, goal, task_data):
        executed.append(agent_id)
        return original(agent_id, goal, task_data)

    monkeypatch.setattr(restarted, "_offline_work", track_resumed)
    completed = restarted.run_task(task["task_id"])
    assert completed["status"] == "review"
    assert "vision" not in executed
    assert "design" in executed
    assert all(row["status"] == "completed" for row in completed["subtasks"])
    recovery_messages = [
        row for row in restarted.messages(task["task_id"])
        if "Worker restart recovered task" in row.get("content", "")
    ]
    assert len(recovery_messages) == 1


def test_swarm_restart_recovers_interrupted_tasks_beyond_first_page(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    old_task = runtime.create_task("Recover an older task beyond the first page")
    old_task["status"] = "running"
    old_task["subtasks"][0]["status"] = "running"
    runtime.store.save_task(old_task)
    for index in range(100):
        task = runtime.create_task(f"Newer task record {index:03d}")
        task["created_at"] += index + 1
        runtime.store.save_task(task)

    restarted = SwarmRuntime(tmp_path)
    recovered = restarted.get_task(old_task["task_id"])
    assert recovered["status"] == "blocked"
    assert recovered["subtasks"][0]["status"] == "blocked"
    assert recovered["recovery_state"] == "interrupted"


def test_swarm_agent_slot_wait_has_a_deadline(tmp_path, monkeypatch):
    import jarvis_worker.swarm.runtime as runtime_module
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    runtime._active_agent_slots = 2
    times = iter((10.0, 71.0))
    monkeypatch.setattr(runtime_module.time, "monotonic", lambda: next(times))
    with pytest.raises(TimeoutError, match="waiting for an agent execution slot"):
        with runtime._agent_slot():
            pass


def test_swarm_retry_api_recovers_blocked_task():
    task = client.post("/api/v1/swarm/tasks", json={"goal": "Build a character"})
    task_id = task.json()["task_id"]
    from jarvis_worker.main import SWARM
    from unittest.mock import patch
    original = SWARM._offline_work
    attempts = {"geometry": 0}

    def fail_once(agent_id, goal, task_data):
        if agent_id == "geometry":
            attempts["geometry"] += 1
            if attempts["geometry"] == 1:
                raise RuntimeError("temporary failure")
        return original(agent_id, goal, task_data)

    with patch.object(SWARM, "_offline_work", side_effect=fail_once):
        first = client.post(f"/api/v1/swarm/tasks/{task_id}/run")
        assert first.status_code == 200
        assert first.json()["status"] == "blocked"
        retry = client.post(f"/api/v1/swarm/tasks/{task_id}/retry")
    assert retry.status_code == 200
    assert retry.json()["status"] == "review"
    missing = client.post("/api/v1/swarm/tasks/missing/retry")
    assert missing.status_code == 404


def test_swarm_agent_lifecycle_persists_and_enforces_safe_transitions(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    assert runtime.agent_lifecycle("geometry")["status"] == "idle"
    runtime._begin_agent_work("geometry")
    with pytest.raises(ValueError, match="active work"):
        runtime.set_agent_lifecycle("geometry", "pause")
    runtime._end_agent_work("geometry")
    assert runtime.set_agent_lifecycle("geometry", "pause")["status"] == "paused"
    with pytest.raises(ValueError, match="Cannot pause"):
        runtime.set_agent_lifecycle("geometry", "pause")
    assert runtime.set_agent_lifecycle("geometry", "resume")["status"] == "idle"
    assert runtime.set_agent_lifecycle("geometry", "retire")["status"] == "retired"
    assert runtime.set_agent_lifecycle("geometry", "activate")["status"] == "idle"
    runtime.set_agent_lifecycle("geometry", "pause")
    restarted = SwarmRuntime(tmp_path)
    assert restarted.agent_lifecycle("geometry")["status"] == "paused"


def test_swarm_paused_agent_can_resume_without_repeating_completed_agents(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Analyze this reference image and build a character")
    runtime.set_agent_lifecycle("design", "pause")
    first = runtime.run_task(task["task_id"])
    first_statuses = {row["agent_id"]: row["status"] for row in first["subtasks"]}
    assert first_statuses["vision"] == "completed"
    assert first_statuses["design"] == "blocked"
    assert first["status"] == "blocked"

    runtime.set_agent_lifecycle("design", "resume")
    second = runtime.run_task(task["task_id"])
    second_statuses = {row["agent_id"]: row["status"] for row in second["subtasks"]}
    assert second["status"] == "review"
    assert all(status == "completed" for status in second_statuses.values())
    vision_messages = [
        row for row in runtime.messages(task["task_id"])
        if row.get("sender") == "vision"
    ]
    assert len(vision_messages) == 1


def test_swarm_agent_lifecycle_api_pause_resume_and_retire():
    paused = client.post("/api/v1/swarm/agents/appearance/pause")
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"
    listed = client.get("/api/v1/swarm/agents")
    appearance = next(row for row in listed.json()["agents"] if row["agent_id"] == "appearance")
    assert appearance["status"] == "paused"
    resumed = client.post("/api/v1/swarm/agents/appearance/resume")
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "idle"
    retired = client.post("/api/v1/swarm/agents/appearance/retire")
    assert retired.status_code == 200
    activated = client.post("/api/v1/swarm/agents/appearance/activate")
    assert activated.status_code == 200
    assert activated.json()["status"] == "idle"
    missing = client.post("/api/v1/swarm/agents/not-an-agent/pause")
    assert missing.status_code == 404
    invalid = client.post("/api/v1/swarm/agents/appearance/hibernate")
    assert invalid.status_code == 400


def test_swarm_world_memory_filters_by_task_entity_agent_kind_and_limit(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    runtime.record_world_fact("geometry", "observation", "Torso blockout", "task-a", "torso")
    runtime.record_world_fact("design", "constraint", "Narrow silhouette", "task-a", "character")
    runtime.record_world_fact("geometry", "artifact", "Mesh exported", "task-b", "torso")
    runtime.record_world_fact("appearance", "progress", "Materials planned", "task-b", "surface")

    assert [row["content"] for row in runtime.world_state(task_id="task-a")["facts"]] == [
        "Torso blockout", "Narrow silhouette"
    ]
    assert [row["content"] for row in runtime.world_state(entity_id="torso")["facts"]] == [
        "Torso blockout", "Mesh exported"
    ]
    assert [row["content"] for row in runtime.world_state(agent_id="geometry")["facts"]] == [
        "Torso blockout", "Mesh exported"
    ]
    assert [row["content"] for row in runtime.world_state(kind="constraint")["facts"]] == [
        "Narrow silhouette"
    ]
    limited = runtime.world_state(task_id="task-b", limit=1)
    assert limited["total_facts"] == 2
    assert len(limited["facts"]) == 1
    assert limited["facts"][0]["content"] == "Materials planned"


def test_swarm_world_memory_rejects_invalid_filters_and_limits(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    with pytest.raises(ValueError, match="between 1 and 200"):
        runtime.world_state(limit=0)
    with pytest.raises(ValueError, match="between 1 and 200"):
        runtime.world_state(limit=201)
    with pytest.raises(ValueError, match="Unsupported"):
        runtime.world_state(kind="unknown")
    with pytest.raises(ValueError, match="Invalid task_id"):
        runtime.world_state(task_id=" ")


def test_swarm_world_memory_api_supports_query_filters():
    for agent, kind, content, task, entity in [
        ("geometry", "observation", "API torso", "api-task-a", "torso"),
        ("design", "constraint", "API silhouette", "api-task-a", "character"),
        ("geometry", "artifact", "API export", "api-task-b", "torso"),
    ]:
        response = client.post("/api/v1/swarm/world/facts", json={
            "agent_id": agent, "kind": kind, "content": content,
            "task_id": task, "entity_id": entity,
        })
        assert response.status_code == 200

    filtered = client.get("/api/v1/swarm/world", params={
        "task_id": "api-task-a", "agent_id": "geometry", "limit": 1
    })
    assert filtered.status_code == 200
    assert filtered.json()["total_facts"] == 1
    assert [row["content"] for row in filtered.json()["facts"]] == ["API torso"]
    invalid = client.get("/api/v1/swarm/world", params={"kind": "unknown"})
    assert invalid.status_code == 400
    invalid_limit = client.get("/api/v1/swarm/world", params={"limit": 201})
    assert invalid_limit.status_code == 400


def test_swarm_dependency_scheduler_hands_off_shared_world_facts(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Analyze a reference image and build a character with rig")
    original = runtime._offline_work
    execution_order = []

    def inspect_dependencies(agent_id, goal, task_data):
        row = next(item for item in task_data["subtasks"] if item["agent_id"] == agent_id)
        for dependency in row.get("depends_on", []):
            dep = next(item for item in task_data["subtasks"] if item["agent_id"] == dependency)
            assert dep["status"] == "completed"
        if agent_id in ("geometry", "appearance", "rigging", "quality", "supervisor"):
            assert row["context_fact_ids"] or task_data.get("shared_world_context") is not None
        execution_order.append(agent_id)
        return original(agent_id, goal, task_data)

    monkeypatch.setattr(runtime, "_offline_work", inspect_dependencies)
    result = runtime.run_task(task["task_id"])
    assert result["status"] == "review"
    assert execution_order.index("vision") < execution_order.index("design")
    assert execution_order.index("design") < execution_order.index("geometry")
    assert execution_order.index("geometry") < execution_order.index("rigging")
    assert execution_order.index("quality") < execution_order.index("supervisor")
    facts = [fact for fact in runtime.world_state()["facts"] if fact.get("task_id") == task["task_id"]]
    assert {fact["agent_id"] for fact in facts} >= {
        "vision", "design", "geometry", "appearance", "rigging", "quality", "supervisor"
    }
    assert all(fact["kind"] == "progress" for fact in facts)


def test_swarm_dependency_failure_blocks_downstream_agents(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a character")
    original = runtime._offline_work
    started = []

    def fail_design(agent_id, goal, task_data):
        started.append(agent_id)
        if agent_id == "design":
            raise RuntimeError("design unavailable")
        return original(agent_id, goal, task_data)

    monkeypatch.setattr(runtime, "_offline_work", fail_design)
    result = runtime.run_task(task["task_id"])
    statuses = {row["agent_id"]: row["status"] for row in result["subtasks"]}
    assert statuses["design"] == "blocked"
    assert statuses["geometry"] == "blocked"
    assert statuses["appearance"] == "blocked"
    assert statuses["quality"] == "blocked"
    assert statuses["supervisor"] == "blocked"
    assert "geometry" not in started and "appearance" not in started
    assert result["status"] == "blocked"


def test_swarm_entity_leases_prevent_conflicting_agents_and_allow_expiry(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    first = runtime.acquire_entity_lease("geometry", "terrain/chunk-0", "task-a", 5)
    assert first["acquired"] is True
    blocked = runtime.acquire_entity_lease("appearance", "terrain/chunk-0", "task-b", 30)
    assert blocked["acquired"] is False
    assert blocked["lease"]["agent_id"] == "geometry"

    renewed = runtime.acquire_entity_lease("geometry", "terrain/chunk-0", "task-a", 30)
    assert renewed["acquired"] is True
    assert renewed["lease"]["lease_id"] == first["lease"]["lease_id"]
    assert runtime.release_entity_lease("appearance", "terrain/chunk-0", first["lease"]["lease_id"])["released"] is False
    assert runtime.release_entity_lease("geometry", "terrain/chunk-0", first["lease"]["lease_id"])["released"] is True

    second = runtime.acquire_entity_lease("appearance", "terrain/chunk-0", "task-b", 30)
    assert second["acquired"] is True
    assert len(runtime.entity_leases()) == 1


def test_swarm_entity_lease_api_validates_and_exposes_active_claims():
    acquired = client.post("/api/v1/swarm/leases", json={
        "agent_id": "geometry", "entity_id": "world/chunk-42",
        "task_id": "terrain-task", "ttl_seconds": 30
    })
    assert acquired.status_code == 200
    payload = acquired.json()
    assert payload["acquired"] is True
    assert payload["lease"]["entity_id"] == "world/chunk-42"
    visible = client.get("/api/v1/swarm/leases")
    assert visible.status_code == 200
    assert any(row["lease_id"] == payload["lease"]["lease_id"] for row in visible.json()["leases"])
    released = client.post("/api/v1/swarm/leases/release", json={
        "agent_id": "geometry", "entity_id": "world/chunk-42",
        "lease_id": payload["lease"]["lease_id"]
    })
    assert released.status_code == 200 and released.json()["released"] is True
    invalid = client.post("/api/v1/swarm/leases", json={
        "agent_id": "geometry", "entity_id": "x", "ttl_seconds": 301
    })
    assert invalid.status_code == 422



def test_swarm_entity_lease_arbitration_allows_only_one_concurrent_owner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    agents = ["orchestrator", "vision", "design", "geometry",
              "appearance", "rigging", "supervisor", "quality"]
    with ThreadPoolExecutor(max_workers=len(agents)) as pool:
        results = list(pool.map(
            lambda agent_id: runtime.acquire_entity_lease(
                agent_id, "terrain/shared-chunk", f"task-{agent_id}", 30
            ),
            agents
        ))
    assert sum(bool(result["acquired"]) for result in results) == 1
    assert len(runtime.entity_leases()) == 1



def test_swarm_region_leases_allow_adjacent_regions_but_block_overlap(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    left = runtime.acquire_region_lease(
        "geometry", "cell-left",
        {"min": [0, 0, 0], "max": [10, 10, 10]}, "task-a", 30
    )
    assert left["acquired"] is True
    adjacent = runtime.acquire_region_lease(
        "appearance", "cell-right",
        {"min": [10, 0, 0], "max": [20, 10, 10]}, "task-b", 30
    )
    assert adjacent["acquired"] is True
    overlap = runtime.acquire_region_lease(
        "rigging", "cell-overlap",
        {"min": [9, 2, 2], "max": [12, 8, 8]}, "task-c", 30
    )
    assert overlap["acquired"] is False
    assert overlap["lease"]["region_id"] == "cell-left"
    assert len(runtime.region_leases()) == 2


def test_swarm_region_lease_renewal_release_and_expiry(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime
    import jarvis_worker.swarm.runtime as runtime_module

    runtime = SwarmRuntime(tmp_path)
    clock = {"now": 1000}
    monkeypatch.setattr(runtime_module.time, "time", lambda: clock["now"])
    bounds = {"min": [-5, -5, -5], "max": [5, 5, 5]}
    first = runtime.acquire_region_lease("geometry", "region-a", bounds, "task-a", 5)
    renewed = runtime.acquire_region_lease("geometry", "region-a", bounds, "task-a", 30)
    assert renewed["acquired"] is True
    assert renewed["lease"]["lease_id"] == first["lease"]["lease_id"]
    assert runtime.release_region_lease("appearance", "region-a", first["lease"]["lease_id"])["released"] is False
    clock["now"] = 1031
    assert runtime.region_leases() == []
    reclaimed = runtime.acquire_region_lease(
        "appearance", "region-b", bounds, "task-b", 30
    )
    assert reclaimed["acquired"] is True


def test_swarm_region_lease_api_validates_bounds_and_lists_claims():
    acquired = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "terrain/0/0",
        "bounds": {"min": [0, 0, 0], "max": [16, 32, 16]},
        "task_id": "terrain-build", "ttl_seconds": 30
    })
    assert acquired.status_code == 200
    payload = acquired.json()
    assert payload["acquired"] is True
    listed = client.get("/api/v1/swarm/regions")
    assert listed.status_code == 200
    assert any(row["lease_id"] == payload["lease"]["lease_id"] for row in listed.json()["leases"])
    invalid = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "bad",
        "bounds": {"min": [0, 0, 0], "max": [0, 1, 1]}
    })
    assert invalid.status_code == 400
    released = client.post("/api/v1/swarm/regions/release", json={
        "agent_id": "geometry", "region_id": "terrain/0/0",
        "lease_id": payload["lease"]["lease_id"]
    })
    assert released.status_code == 200 and released.json()["released"] is True



def test_swarm_boundary_handoff_requires_live_region_owner_and_recipient_ack(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    bounds = {"min": [0, 0, 0], "max": [10, 10, 10]}
    lease = runtime.acquire_region_lease("geometry", "region-west", bounds, "task-1", 30)
    runtime.acquire_region_lease(
        "appearance", "region-east",
        {"min": [10, 0, 0], "max": [20, 10, 10]}, "task-1", 30
    )
    published = runtime.publish_boundary(
        "geometry", "appearance", "region-west", lease["lease"]["lease_id"],
        "edge-west-east", "x", "max", 10.0, [[0.0, 10.0], [0.0, 10.0]],
        {"material": "surface", "vertex_count": 24}, "task-1"
    )
    assert published["published"] is True
    boundary = published["boundary"]
    assert boundary["status"] == "pending"

    wrong_agent = runtime.acknowledge_boundary(
        boundary["boundary_id"], "rigging", "accepted"
    )
    assert wrong_agent["acknowledged"] is False
    assert wrong_agent["reason"] == "not_the_recipient"

    accepted = runtime.acknowledge_boundary(
        boundary["boundary_id"], "appearance", "accepted", "Surface edge aligned"
    )
    assert accepted["acknowledged"] is True
    assert accepted["boundary"]["status"] == "accepted"
    assert runtime.acknowledge_boundary(
        boundary["boundary_id"], "appearance", "rejected"
    )["reason"] == "already_decided"

    restarted = SwarmRuntime(tmp_path)
    rows = restarted.list_boundaries("appearance", "accepted")
    assert len(rows) == 1
    assert rows[0]["acknowledgement_note"] == "Surface edge aligned"


def test_swarm_boundary_publish_rejects_expired_or_foreign_lease(tmp_path, monkeypatch):
    import jarvis_worker.swarm.runtime as runtime_module
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    clock = {"now": 500}
    monkeypatch.setattr(runtime_module.time, "time", lambda: clock["now"])
    lease = runtime.acquire_region_lease(
        "geometry", "region-a",
        {"min": [0, 0, 0], "max": [5, 5, 5]}, "task-a", 5
    )
    foreign = runtime.publish_boundary(
        "appearance", "rigging", "region-a", lease["lease"]["lease_id"],
        "boundary-foreign", "z", "max", 5, [[0, 5], [0, 5]], {}
    )
    assert foreign["published"] is False
    assert foreign["reason"] == "active_region_lease_required"
    clock["now"] = 506
    expired = runtime.publish_boundary(
        "geometry", "appearance", "region-a", lease["lease"]["lease_id"],
        "boundary-expired", "z", "max", 5, [[0, 5], [0, 5]], {}
    )
    assert expired["published"] is False
    assert expired["reason"] == "active_region_lease_required"


def test_swarm_boundary_api_publishes_lists_and_acknowledges():
    lease_response = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "api-region",
        "bounds": {"min": [0, 0, 0], "max": [8, 8, 8]},
        "task_id": "api-task", "ttl_seconds": 30
    })
    assert lease_response.status_code == 200
    lease_id = lease_response.json()["lease"]["lease_id"]
    neighbor = client.post("/api/v1/swarm/regions", json={
        "agent_id": "appearance", "region_id": "api-neighbor",
        "bounds": {"min": [8, 0, 0], "max": [16, 8, 8]},
        "task_id": "api-task", "ttl_seconds": 30
    })
    assert neighbor.status_code == 200
    response = client.post("/api/v1/swarm/boundaries", json={
        "agent_id": "geometry", "recipient_agent_id": "appearance",
        "region_id": "api-region", "lease_id": lease_id,
        "boundary_id": "api-boundary", "axis": "x", "side": "max",
        "coordinate": 8, "span": [[0, 8], [0, 8]],
        "data": {"edge_hash": "abc123"}, "task_id": "api-task"
    })
    assert response.status_code == 200
    assert response.json()["published"] is True
    listed = client.get("/api/v1/swarm/boundaries", params={
        "agent_id": "appearance", "status": "pending"
    })
    assert listed.status_code == 200
    assert len(listed.json()["boundaries"]) == 1
    ack = client.post("/api/v1/swarm/boundaries/api-boundary/acknowledge", json={
        "agent_id": "appearance", "decision": "accepted", "note": "Matched"
    })
    assert ack.status_code == 200
    assert ack.json()["boundary"]["status"] == "accepted"


def test_swarm_boundary_api_rejects_invalid_geometry_and_decisions():
    invalid = client.post("/api/v1/swarm/boundaries", json={
        "agent_id": "geometry", "recipient_agent_id": "appearance",
        "region_id": "region", "lease_id": "missing", "boundary_id": "bad",
        "axis": "q", "side": "max", "coordinate": 1,
        "span": [[0, 1], [0, 1]], "data": {}
    })
    assert invalid.status_code == 400
    invalid_ack = client.post("/api/v1/swarm/boundaries/nope/acknowledge", json={
        "agent_id": "appearance", "decision": "maybe"
    })
    assert invalid_ack.status_code == 400



def test_swarm_region_partition_is_deterministic_and_covers_volume(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    bounds = {"min": [-8, 0, 10], "max": [8, 12, 18]}
    result = runtime.partition_region("world", bounds, [2, 3, 2])
    assert result["region_count"] == 12
    assert result["regions"][0]["region_id"] == "world/0/0/0"
    assert result["regions"][-1]["region_id"] == "world/1/2/1"
    assert result == runtime.partition_region("world", bounds, [2, 3, 2])
    assert result["regions"][0]["bounds"] == {
        "min": [-8.0, 0.0, 10.0], "max": [0.0, 4.0, 14.0]
    }
    assert result["regions"][-1]["bounds"]["max"] == [8.0, 12.0, 18.0]
    for i, left in enumerate(result["regions"]):
        for right in result["regions"][i + 1:]:
            assert not runtime.store._regions_overlap(left["bounds"], right["bounds"])


def test_swarm_region_partition_rejects_excessive_or_invalid_grids(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    bounds = {"min": [0, 0, 0], "max": [1, 1, 1]}
    with pytest.raises(ValueError, match="at most 512"):
        runtime.partition_region("world", bounds, [16, 16, 3])
    with pytest.raises(ValueError, match="three integers"):
        runtime.partition_region("world", bounds, [2, 0, 1])
    with pytest.raises(ValueError, match="Region id"):
        runtime.partition_region("", bounds, [1, 1, 1])


def test_swarm_region_partition_api_returns_stable_cell_ids():
    response = client.post("/api/v1/swarm/regions/partition", json={
        "region_id": "terrain", "bounds": {
            "min": [0, 0, 0], "max": [64, 32, 64]
        }, "divisions": [4, 2, 4]
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["region_count"] == 32
    assert payload["regions"][0]["region_id"] == "terrain/0/0/0"
    assert payload["regions"][-1]["region_id"] == "terrain/3/1/3"
    assert client.post("/api/v1/swarm/regions/partition", json={
        "region_id": "terrain", "bounds": {
            "min": [0, 0, 0], "max": [64, 32, 64]
        }, "divisions": [16, 16, 3]
    }).status_code == 400



def test_swarm_region_batch_claim_is_atomic_and_supports_parallel_cells(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    claims = [
        {"agent_id": "geometry", "region_id": "batch/0", "task_id": "build",
         "bounds": {"min": [0, 0, 0], "max": [10, 10, 10]}},
        {"agent_id": "appearance", "region_id": "batch/1", "task_id": "build",
         "bounds": {"min": [10, 0, 0], "max": [20, 10, 10]}},
        {"agent_id": "rigging", "region_id": "batch/2", "task_id": "build",
         "bounds": {"min": [20, 0, 0], "max": [30, 10, 10]}},
    ]
    result = runtime.acquire_region_batch(claims)
    assert result["acquired"] is True
    assert len(result["leases"]) == 3
    assert len(runtime.region_leases()) == 3
    renewed = runtime.acquire_region_batch(claims)
    assert renewed["acquired"] is True
    assert [row["lease_id"] for row in renewed["leases"]] == [
        row["lease_id"] for row in result["leases"]
    ]


def test_swarm_region_batch_conflict_leaves_no_partial_claims(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    first = runtime.acquire_region_lease(
        "geometry", "occupied",
        {"min": [5, 5, 5], "max": [15, 15, 15]}, "existing", 30
    )
    claims = [
        {"agent_id": "appearance", "region_id": "free-cell", "task_id": "new",
         "bounds": {"min": [0, 0, 0], "max": [4, 4, 4]}},
        {"agent_id": "rigging", "region_id": "blocked-cell", "task_id": "new",
         "bounds": {"min": [10, 10, 10], "max": [20, 20, 20]}},
    ]
    result = runtime.acquire_region_batch(claims)
    assert result["acquired"] is False
    assert result["reason"] == "region_already_reserved"
    assert len(runtime.region_leases()) == 1
    assert runtime.region_leases()[0]["lease_id"] == first["lease"]["lease_id"]


def test_swarm_region_batch_rejects_internal_overlap_and_duplicate_ids(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    base = {"agent_id": "geometry", "region_id": "cell", "task_id": "task",
            "bounds": {"min": [0, 0, 0], "max": [10, 10, 10]}}
    overlap = {**base, "agent_id": "appearance", "region_id": "cell-2",
               "bounds": {"min": [9, 0, 0], "max": [12, 10, 10]}}
    result = runtime.acquire_region_batch([base, overlap])
    assert result["acquired"] is False
    assert result["reason"] == "batch_regions_overlap"
    with pytest.raises(ValueError, match="Duplicate region ids"):
        runtime.acquire_region_batch([base, base])
    assert runtime.region_leases() == []


def test_swarm_region_batch_api_allocates_or_rejects_whole_batch():
    response = client.post("/api/v1/swarm/regions/batch", json={"claims": [
        {"agent_id": "geometry", "region_id": "api-batch/0",
         "bounds": {"min": [500000, 0, 0], "max": [500005, 5, 5]}},
        {"agent_id": "appearance", "region_id": "api-batch/1",
         "bounds": {"min": [500005, 0, 0], "max": [500010, 5, 5]}}
    ]})
    assert response.status_code == 200
    assert response.json()["acquired"] is True
    assert len(response.json()["leases"]) == 2
    invalid = client.post("/api/v1/swarm/regions/batch", json={"claims": []})
    assert invalid.status_code == 422



def test_swarm_boundary_handoff_requires_face_adjacent_recipient_and_valid_span(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    producer = runtime.acquire_region_lease(
        "geometry", "producer",
        {"min": [0, 0, 0], "max": [10, 10, 10]}, "task", 30
    )
    args = ("geometry", "appearance", "producer", producer["lease"]["lease_id"])
    base = ("boundary", "x", "max", 10, [[0, 10], [0, 10]], {})
    missing = runtime.publish_boundary(*args, *base)
    assert missing["published"] is False
    assert missing["reason"] == "adjacent_recipient_region_lease_required"

    runtime.acquire_region_lease(
        "appearance", "neighbor",
        {"min": [10, 0, 0], "max": [20, 10, 10]}, "task", 30
    )
    wrong_plane = runtime.publish_boundary(
        *args, "wrong-plane", "x", "max", 9, [[0, 10], [0, 10]], {}
    )
    assert wrong_plane["reason"] == "boundary_not_on_producer_face"
    outside_span = runtime.publish_boundary(
        *args, "outside-span", "x", "max", 10, [[-1, 10], [0, 10]], {}
    )
    assert outside_span["reason"] == "boundary_span_outside_shared_face"
    good = runtime.publish_boundary(
        *args, "good-boundary", "x", "max", 10, [[0, 10], [0, 10]], {}
    )
    assert good["published"] is True


def test_swarm_boundary_handoff_cannot_cross_task_leases(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    producer = runtime.acquire_region_lease(
        "geometry", "task-producer",
        {"min": [0, 0, 0], "max": [10, 10, 10]}, "task-one", 30
    )
    runtime.acquire_region_lease(
        "appearance", "task-neighbor",
        {"min": [10, 0, 0], "max": [20, 10, 10]}, "task-two", 30
    )
    result = runtime.publish_boundary(
        "geometry", "appearance", "task-producer", producer["lease"]["lease_id"],
        "cross-task-edge", "x", "max", 10, [[0, 10], [0, 10]], {}, "task-one"
    )
    assert result["published"] is False
    assert result["reason"] == "adjacent_recipient_region_lease_required"



def test_swarm_concurrent_region_batches_have_single_atomic_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    def batch(prefix, first_agent, second_agent):
        return runtime.acquire_region_batch([
            {"agent_id": first_agent, "region_id": f"{prefix}/0", "task_id": prefix,
             "bounds": {"min": [700000, 0, 0], "max": [700005, 5, 5]}},
            {"agent_id": second_agent, "region_id": f"{prefix}/1", "task_id": prefix,
             "bounds": {"min": [700005, 0, 0], "max": [700010, 5, 5]}},
        ])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda args: batch(*args),
            [("race-a", "geometry", "appearance"),
             ("race-b", "rigging", "quality")]
        ))
    assert sum(bool(result["acquired"]) for result in results) == 1
    assert len(runtime.region_leases()) == 2



def test_swarm_region_batch_normalizes_identifiers_before_renewal_and_duplicate_checks(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    bounds = {"min": [800000, 0, 0], "max": [800005, 5, 5]}
    first = runtime.acquire_region_batch([{
        "agent_id": "geometry", "region_id": "  normalized-region  ",
        "task_id": "  normalized-task  ", "bounds": bounds
    }])
    assert first["acquired"] is True
    lease = first["leases"][0]
    assert lease["region_id"] == "normalized-region"
    assert lease["task_id"] == "normalized-task"
    renewed = runtime.acquire_region_batch([{
        "agent_id": "geometry", "region_id": "normalized-region",
        "task_id": "normalized-task", "bounds": bounds
    }])
    assert renewed["leases"][0]["lease_id"] == lease["lease_id"]
    with pytest.raises(ValueError, match="Duplicate region ids"):
        runtime.acquire_region_batch([
            {"agent_id": "geometry", "region_id": "same", "bounds": {
                "min": [900000, 0, 0], "max": [900005, 5, 5]}},
            {"agent_id": "appearance", "region_id": " same ", "bounds": {
                "min": [900005, 0, 0], "max": [900010, 5, 5]}},
        ])



def test_swarm_region_progress_tracks_owner_state_and_rejects_invalid_transitions(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    lease = runtime.acquire_region_lease(
        "geometry", "progress-region",
        {"min": [1000000, 0, 0], "max": [1000010, 10, 10]}, "task", 30
    )
    lease_id = lease["lease"]["lease_id"]
    assert runtime.update_region_progress(
        "geometry", "progress-region", lease_id, "claimed", 0
    )["updated"] is True
    building = runtime.update_region_progress(
        "geometry", "progress-region", lease_id, "building", 35, "Blockout started"
    )
    assert building["region"]["progress"] == 35
    regression = runtime.update_region_progress(
        "geometry", "progress-region", lease_id, "building", 30
    )
    assert regression["updated"] is False
    assert regression["reason"] == "progress_cannot_decrease"
    assert runtime.update_region_progress(
        "geometry", "progress-region", lease_id, "ready", 100
    )["updated"] is True
    assert runtime.update_region_progress(
        "geometry", "progress-region", lease_id, "complete", 100
    )["updated"] is True
    invalid = runtime.update_region_progress(
        "geometry", "progress-region", lease_id, "building", 80
    )
    assert invalid["updated"] is False
    assert invalid["reason"] == "invalid_status_transition"
    foreign = runtime.update_region_progress(
        "appearance", "progress-region", lease_id, "building", 50
    )
    assert foreign["updated"] is False
    assert foreign["reason"] == "active_region_lease_required"
    rows = runtime.list_region_work(status="complete", agent_id="geometry")
    assert len(rows) == 1 and len(rows[0]["history"]) == 4


def test_swarm_region_progress_recovers_after_reclaim_without_inheriting_old_lease(tmp_path):
    import jarvis_worker.swarm.runtime as runtime_module
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    clock = {"now": 100}
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(runtime_module.time, "time", lambda: clock["now"])
    try:
        first = runtime.acquire_region_lease(
            "geometry", "reclaim-region",
            {"min": [1100000, 0, 0], "max": [1100010, 10, 10]}, "task-a", 5
        )
        first_id = first["lease"]["lease_id"]
        runtime.update_region_progress("geometry", "reclaim-region", first_id, "building", 45)
        clock["now"] = 106
        second = runtime.acquire_region_lease(
            "appearance", "reclaim-region",
            {"min": [1100000, 0, 0], "max": [1100010, 10, 10]}, "task-b", 30
        )
        second_id = second["lease"]["lease_id"]
        update = runtime.update_region_progress(
            "appearance", "reclaim-region", second_id, "claimed", 0
        )
        assert update["updated"] is True
        assert update["region"]["progress"] == 0
        assert update["region"]["lease_id"] == second_id
    finally:
        monkeypatch.undo()


def test_swarm_region_progress_api_updates_and_filters_work():
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "progress-api-region",
        "bounds": {"min": [1200000, 0, 0], "max": [1200010, 10, 10]},
        "task_id": "progress-api-task", "ttl_seconds": 30
    }).json()["lease"]
    update = client.post("/api/v1/swarm/regions/work", json={
        "agent_id": "geometry", "region_id": "progress-api-region",
        "lease_id": lease["lease_id"], "status": "building",
        "progress": 40, "note": "Terrain base generated"
    })
    assert update.status_code == 200
    assert update.json()["region"]["progress"] == 40
    listed = client.get("/api/v1/swarm/regions/work", params={
        "agent_id": "geometry", "status": "building"
    })
    assert listed.status_code == 200
    assert any(row["region_id"] == "progress-api-region" for row in listed.json()["regions"])
    invalid = client.post("/api/v1/swarm/regions/work", json={
        "agent_id": "geometry", "region_id": "progress-api-region",
        "lease_id": lease["lease_id"], "status": "complete", "progress": 75
    })
    assert invalid.status_code == 200
    assert invalid.json()["updated"] is False




def test_swarm_region_build_requires_live_lease_and_creates_editable_geometry():
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "build-region",
        "bounds": {"min": [2000000, 0, 0], "max": [2000010, 10, 10]},
        "task_id": "build-task", "ttl_seconds": 60
    }).json()["lease"]
    denied = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "appearance", "region_id": "build-region",
        "lease_id": lease["lease_id"], "operations": [{
            "operation": "create_primitive", "type": "cube",
            "transform": {"position": [2000001, 1, 1]}
        }]
    })
    assert denied.status_code == 409
    built = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "geometry", "region_id": "build-region",
        "lease_id": lease["lease_id"], "operations": [{
            "operation": "create_primitive", "type": "cube", "name": "SwarmCell",
            "transform": {"position": [2000001, 1, 1]},
        }]
    })
    assert built.status_code == 200
    assert built.json()["created"] == 1
    assert built.json()["objects"][0]["region"] == "build-region"
    events = client.get("/api/v1/spatial/scene").json()["recent_events"]
    assert any(event["worker"] == "geometry" and event["object_id"] == built.json()["objects"][0]["id"] for event in events)


def test_swarm_region_build_rejects_outside_geometry_without_partial_write():
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "bounded-build-region",
        "bounds": {"min": [2100000, 0, 0], "max": [2100010, 10, 10]},
        "ttl_seconds": 60
    }).json()["lease"]
    before = len(client.get("/api/v1/spatial/scene").json()["scene"]["objects"])
    response = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "geometry", "region_id": "bounded-build-region",
        "lease_id": lease["lease_id"], "operations": [
            {"operation": "create_primitive", "type": "cube",
             "transform": {"position": [2100001, 1, 1]}},
            {"operation": "create_primitive", "type": "sphere",
             "transform": {"position": [2200000, 1, 1]}}
        ]
    })
    assert response.status_code == 400
    after = len(client.get("/api/v1/spatial/scene").json()["scene"]["objects"])
    assert after == before


def test_swarm_region_build_generates_exportable_terrain_chunk():
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "terrain-build",
        "bounds": {"min": [2300000, 0, 0], "max": [2300100, 100, 100]},
        "ttl_seconds": 60
    }).json()["lease"]
    built = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "geometry", "region_id": "terrain-build",
        "lease_id": lease["lease_id"], "operations": [{
            "operation": "create_terrain_chunk", "name": "HillChunk",
            "parameters": {"width": 32, "depth": 32, "resolution": 24,
                           "amplitude": 4, "seed": 42},
            "transform": {"position": [2300050, 50, 50]}
        }]
    })
    assert built.status_code == 200
    assert built.json()["created"] == 1
    assert built.json()["objects"][0]["type"] == "terrain_chunk"
    exported = client.get("/api/v1/spatial/export/glb")
    assert exported.status_code == 200
    assert exported.content[:4] == b"glTF"


def test_terrain_chunk_rejects_unsafe_resolution():
    response = client.post("/api/v1/spatial/operations", json={
        "operation": "create_terrain_chunk",
        "parameters": {"resolution": 1000}
    })
    assert response.status_code == 400



def test_swarm_region_build_rejects_terrain_chunk_spilling_out_of_lease_without_partial_write():
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "terrain-footprint",
        "bounds": {"min": [2400000, 0, 0], "max": [2400100, 100, 100]},
        "ttl_seconds": 60
    }).json()["lease"]
    before = len(client.get("/api/v1/spatial/scene").json()["scene"]["objects"])
    response = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "geometry", "region_id": "terrain-footprint",
        "lease_id": lease["lease_id"], "operations": [
            {"operation": "create_primitive", "type": "cube",
             "transform": {"position": [2400001, 1, 1]}},
            {"operation": "create_terrain_chunk",
             "parameters": {"width": 32, "depth": 32, "resolution": 8},
             "transform": {"position": [2400005, 0, 50]}}
        ]
    })
    assert response.status_code == 400
    assert "footprint" in response.json()["detail"]
    after = len(client.get("/api/v1/spatial/scene").json()["scene"]["objects"])
    assert after == before


def test_swarm_region_build_checks_rotated_primitive_extent_before_commit():
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "primitive-extent",
        "bounds": {"min": [2600000, 0, 0], "max": [2600010, 10, 10]},
        "ttl_seconds": 60
    }).json()["lease"]
    before = len(client.get("/api/v1/spatial/scene").json()["scene"]["objects"])
    response = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "geometry", "region_id": "primitive-extent",
        "lease_id": lease["lease_id"], "operations": [{
            "operation": "create_primitive", "type": "cube",
            "parameters": {"size": [1, 1, 1]},
            "transform": {"position": [2600001.2, 5, 5], "rotation": [0, 0, 45]}
        }]
    })
    assert response.status_code == 400
    assert "geometry must fit" in response.json()["detail"]
    assert len(client.get("/api/v1/spatial/scene").json()["scene"]["objects"]) == before
    accepted = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "geometry", "region_id": "primitive-extent",
        "lease_id": lease["lease_id"], "operations": [{
            "operation": "create_primitive", "type": "cube",
            "parameters": {"size": [1, 1, 1]},
            "transform": {"position": [2600002, 5, 5], "rotation": [0, 0, 45]}
        }]
    })
    assert accepted.status_code == 200


def test_swarm_region_build_checks_terrain_height_range():
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "terrain-height",
        "bounds": {"min": [2700000, 0, 0], "max": [2700100, 10, 100]},
        "ttl_seconds": 60
    }).json()["lease"]
    before = len(client.get("/api/v1/spatial/scene").json()["scene"]["objects"])
    response = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "geometry", "region_id": "terrain-height",
        "lease_id": lease["lease_id"], "operations": [{
            "operation": "create_terrain_chunk",
            "parameters": {"width": 10, "depth": 10, "amplitude": 3},
            "transform": {"position": [2700050, 1, 50]}
        }]
    })
    assert response.status_code == 400
    assert "height range" in response.json()["detail"]
    assert len(client.get("/api/v1/spatial/scene").json()["scene"]["objects"]) == before


def test_swarm_assembly_requires_completed_regions_and_accepted_cross_agent_handoff():
    task = client.post("/api/v1/swarm/tasks", json={
        "goal": "Build and assemble adjacent bounded world regions"
    }).json()
    regions = [
        ("assembly-left", "geometry", {"min": [20000, 0, 0], "max": [20010, 10, 10]}, [20005, 5, 5]),
        ("assembly-right", "appearance", {"min": [20010, 0, 0], "max": [20020, 10, 10]}, [20015, 5, 5]),
    ]
    leases = {}
    for region_id, agent_id, bounds, position in regions:
        leases[region_id] = client.post("/api/v1/swarm/regions", json={
            "agent_id": agent_id, "region_id": region_id, "bounds": bounds,
            "task_id": task["task_id"], "ttl_seconds": 120,
        }).json()["lease"]
        built = client.post("/api/v1/swarm/regions/build", json={
            "agent_id": agent_id, "region_id": region_id,
            "lease_id": leases[region_id]["lease_id"],
            "operations": [{"operation": "create_primitive", "type": "cube",
                            "name": region_id, "parameters": {"size": [1, 1, 1]},
                            "transform": {"position": position}}],
        })
        assert built.status_code == 200, built.text
        for status in ("ready", "complete"):
            progress = client.post("/api/v1/swarm/regions/work", json={
                "agent_id": agent_id, "region_id": region_id,
                "lease_id": leases[region_id]["lease_id"],
                "status": status, "progress": 100,
            })
            assert progress.status_code == 200 and progress.json()["updated"]

    body = {"task_id": task["task_id"], "region_ids": [row[0] for row in regions]}
    waiting = client.post("/api/v1/swarm/regions/assemble", json=body)
    assert waiting.status_code == 409
    assert "accepted boundary handoff" in waiting.json()["detail"]

    published = client.post("/api/v1/swarm/boundaries", json={
        "agent_id": "geometry", "recipient_agent_id": "appearance",
        "region_id": "assembly-left", "lease_id": leases["assembly-left"]["lease_id"],
        "boundary_id": "assembly-shared-face", "axis": "x", "side": "max",
        "coordinate": 20010, "span": [[0, 10], [0, 10]], "task_id": task["task_id"],
    })
    assert published.status_code == 200 and published.json()["published"]
    acknowledged = client.post("/api/v1/swarm/boundaries/assembly-shared-face/acknowledge", json={
        "agent_id": "appearance", "decision": "accepted",
        "note": "Shared face construction metadata checked.",
    })
    assert acknowledged.status_code == 200 and acknowledged.json()["acknowledged"]

    boundary_path = SWARM.store.root / "boundaries.json"
    boundary_state = SWARM.store._read(boundary_path)
    accepted_boundary = next(
        row for row in boundary_state["boundaries"]
        if row.get("boundary_id") == "assembly-shared-face"
    )
    accepted_boundary["agent_id"] = "rigging"
    SWARM.store._write(boundary_path, boundary_state)
    stale_handoff = client.post("/api/v1/swarm/regions/assemble", json=body)
    assert stale_handoff.status_code == 409
    assert "accepted boundary handoff" in stale_handoff.json()["detail"]

    accepted_boundary["agent_id"] = "geometry"
    SWARM.store._write(boundary_path, boundary_state)
    assembled = client.post("/api/v1/swarm/regions/assemble", json=body)
    assert assembled.status_code == 200, assembled.text
    result = assembled.json()
    assert result["artifact"]["object_count"] == 2
    assert result["artifact"]["region_ids"] == body["region_ids"]
    assert "not welded" in result["note"]
    downloaded = client.get(f"/api/v1/projects/{task['task_id']}/artifact")
    assert downloaded.status_code == 200
    assert downloaded.content[:4] == b"glTF"


def test_swarm_region_build_rejects_invalid_terrain_dimensions():
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "terrain-invalid-footprint",
        "bounds": {"min": [2500000, 0, 0], "max": [2500100, 100, 100]},
        "ttl_seconds": 60
    }).json()["lease"]
    response = client.post("/api/v1/swarm/regions/build", json={
        "agent_id": "geometry", "region_id": "terrain-invalid-footprint",
        "lease_id": lease["lease_id"], "operations": [{
            "operation": "create_terrain_chunk",
            "parameters": {"width": -1, "depth": 16, "resolution": 8},
            "transform": {"position": [2500050, 0, 50]}
        }]
    })
    assert response.status_code == 400
    assert "positive numbers" in response.json()["detail"]

def test_adjacent_terrain_chunks_have_matching_world_space_edge_heights_and_normals():
    from jarvis_worker.spatial.export import _geometry

    common = {"width": 16, "depth": 16, "resolution": 16,
              "amplitude": 5, "seed": 73, "world_origin_z": 40}
    left_params = {**common, "world_origin_x": 100}
    right_params = {**common, "world_origin_x": 116}
    left_vertices, left_normals, _ = _geometry("terrain_chunk", left_params)
    right_vertices, right_normals, _ = _geometry("terrain_chunk", right_params)

    stride = common["resolution"] + 1
    for row in range(stride):
        left_index = row * stride + common["resolution"]
        right_index = row * stride
        assert left_vertices[left_index][1] == pytest.approx(
            right_vertices[right_index][1], abs=1e-12
        )
        for axis in range(3):
            assert left_normals[left_index][axis] == pytest.approx(
                right_normals[right_index][axis], abs=1e-12
            )


def test_terrain_chunk_persists_world_origin_from_transform():
    from pathlib import Path
    from jarvis_worker.spatial.engine import SpatialEngine

    engine = SpatialEngine(Path(tempfile.mkdtemp(prefix="terrain-origin-test-")))
    obj = engine.operation({
        "operation": "create_terrain_chunk",
        "parameters": {"width": 16, "depth": 16, "resolution": 8, "seed": 9},
        "transform": {"position": [120, 3, 40]}
    })
    assert obj["parameters"]["world_origin_x"] == 120
    assert obj["parameters"]["world_origin_z"] == 40

def test_swarm_batch_recovery_retries_blocked_tasks_and_preserves_completed_agents(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Build a small stylized character")
    completed = task["subtasks"][0]
    completed["status"] = "completed"
    completed["result"] = "Design checkpoint preserved"
    blocked = task["subtasks"][1]
    blocked["status"] = "blocked"
    blocked["result"] = "Temporary worker interruption"
    task["status"] = "blocked"
    task["retry_count"] = 0
    runtime.store.save_task(task)

    result = runtime.recover_tasks([task["task_id"]])
    assert result["requested"] == 1
    assert result["recovered"] == 1
    recovered = runtime.get_task(task["task_id"])
    assert recovered["status"] == "review"
    assert recovered["retry_count"] == 1
    assert recovered["subtasks"][0]["result"] == "Design checkpoint preserved"
    assert all(item["status"] == "completed" for item in recovered["subtasks"])


def test_swarm_batch_recovery_reports_missing_and_non_blocked_tasks(tmp_path):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    task = runtime.create_task("Prepare a simple scene")
    result = runtime.recover_tasks([task["task_id"], "missing-task"])
    assert result["recovered"] == 0
    assert result["failed"] == 2
    assert result["results"][0]["status"] == "not_recoverable"
    assert result["results"][1]["status"] == "not_found"


def test_swarm_batch_recovery_api_retries_selected_blocked_tasks():
    task = client.post("/api/v1/swarm/tasks", json={
        "goal": "Prepare a recovery test scene"
    }).json()
    stored = SWARM.get_task(task["task_id"])
    stored["status"] = "blocked"
    stored["retry_count"] = 0
    for item in stored["subtasks"]:
        item["status"] = "blocked"
        item["result"] = "Simulated interrupted worker"
    SWARM.store.save_task(stored)

    response = client.post("/api/v1/swarm/tasks/recover", json={
        "task_ids": [task["task_id"]]
    })
    assert response.status_code == 200
    assert response.json()["recovered"] == 1
    assert response.json()["results"][0]["status"] == "review"

def test_spatial_nano_build_house_swarm_glb_project_reopen_and_edit_sync():
    import json
    import struct
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT, PROJECTS, SWARM

    # Earlier API tests in this shared-workspace suite can leave manual region
    # leases active around the origin; release them so the scene build region
    # can be leased deterministically.
    for lease in list(SWARM.region_leases()):
        SWARM.release_region_lease(lease["agent_id"], lease["region_id"], lease["lease_id"])
    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})

    first_response = client.post("/api/v1/spatial/nano-build", json={"goal": "build house"})
    assert first_response.status_code == 200, first_response.text
    first = first_response.json()
    assert first["ok"] is True and first["mode"] == "agent_scene_workflow"
    first_workflow = first["workflow"]
    assert first_workflow["status"] == "completed" and first_workflow["has_scene"] is True
    assert first_workflow["preset"] == "house"
    first_id = first_workflow["project_id"]
    first_action = first["result"]
    assert first_action["preset"] == "house"
    first_objects = first_action["scene_snapshot"]["objects"]
    assert len(first_objects) == first_action["created_objects"] >= 20
    assert first_workflow["object_count"] == len(first_objects)
    names = {obj["name"] for obj in first_objects}
    assert any("RoofLeft" in name for name in names)
    assert all(not name.endswith(("Torso", "Head", "Pelvis", "EyeGuideL")) for name in names)

    task = SWARM.get_task(first_workflow["task_id"])
    assert task["status"] == "review"
    reports = {row["agent_id"]: row["result"] for row in task["subtasks"]}
    assert "Geometry Agent verified" in reports["geometry"]
    assert "Appearance Agent verified PBR" in reports["appearance"]
    assert "Quality Agent verified GLB v2 structure" in reports["quality"]
    region_id = first_action["region_id"]
    region = next(item for item in SWARM.list_region_work() if item["region_id"] == region_id)
    assert region["status"] == "complete" and region["progress"] == 100
    assert not any(item["region_id"] == region_id for item in SWARM.region_leases())

    project = PROJECTS.get(first_id)
    assert project["version"] == 1 and project["has_scene"] is True
    assert project["scene"]["object_count"] == len(first_objects)
    assert PROJECTS.get_scene(first_id)["objects"] == first_objects
    listed = client.get("/api/v1/projects").json()["projects"]
    assert any(row["project_id"] == first_id for row in listed)
    artifact = client.get(f"/api/v1/projects/{first_id}/artifact")
    assert artifact.status_code == 200 and artifact.content[:4] == b"glTF"
    json_length = struct.unpack_from("<I", artifact.content, 12)[0]
    document = json.loads(artifact.content[20:20 + json_length].decode().strip())
    assert len(document["nodes"]) == len(first_objects)
    assert any(node["name"].endswith("_RoofRight") for node in document["nodes"])

    second_response = client.post("/api/v1/spatial/nano-build", json={"goal": "build a modern house"})
    assert second_response.status_code == 200, second_response.text
    second_workflow = second_response.json()["workflow"]
    second_id = second_workflow["project_id"]
    assert second_id != first_id and second_workflow["status"] == "completed"
    second_objects = PROJECTS.get_scene(second_id)["objects"]
    assert {obj["id"] for obj in first_objects}.isdisjoint({obj["id"] for obj in second_objects})
    assert client.get("/api/v1/spatial/scene").json()["scene"]["scene_id"] == second_id

    opened = client.post(f"/api/v1/projects/{first_id}/open")
    assert opened.status_code == 200, opened.text
    opened_payload = opened.json()
    assert opened_payload["project_id"] == first_id
    assert opened_payload["snapshot"]["scene"]["scene_id"] == first_id
    assert [obj["id"] for obj in opened_payload["snapshot"]["scene"]["objects"]] == [obj["id"] for obj in first_objects]
    live = client.get("/api/v1/spatial/scene").json()["scene"]
    assert live["scene_id"] == first_id and len(live["objects"]) == len(first_objects)

    target = live["objects"][0]
    edited = client.post("/api/v1/spatial/operations", json={
        "operation": "rename", "object_id": target["id"], "name": "ProjectA_EditedWall",
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["active_project_id"] == first_id
    assert client.get(f"/api/v1/projects/{first_id}/scene").json()["scene"]["objects"][0]["name"] == "ProjectA_EditedWall"
    assert PROJECTS.get_scene(first_id)["objects"][0]["name"] == "ProjectA_EditedWall"
    assert PROJECTS.get_scene(second_id)["objects"][0]["name"] == second_objects[0]["name"]

    reopened_second = client.post(f"/api/v1/projects/{second_id}/open")
    assert reopened_second.status_code == 200
    assert [obj["id"] for obj in reopened_second.json()["snapshot"]["scene"]["objects"]] == [obj["id"] for obj in second_objects]
    assert reopened_second.json()["snapshot"]["scene"]["objects"][0]["name"] != "ProjectA_EditedWall"


def test_swarm_region_scheduler_matches_capabilities_and_respects_worker_availability(tmp_path, monkeypatch):
    from jarvis_worker.swarm.runtime import SwarmRuntime

    runtime = SwarmRuntime(tmp_path)
    monkeypatch.setattr(runtime, "_resource_snapshot", lambda: {
        "max_agent_concurrency": 2, "max_task_concurrency": 2,
        "available_memory_mb": 4096, "memory_pressure": False,
    })
    task = runtime.create_task("Construct a tiled terrain scene")
    bounds = {"min": [0, 0, 0], "max": [16, 8, 16]}
    scheduled = runtime.schedule_regions("terrain", bounds, [2, 1, 2], task["task_id"])
    assert scheduled["acquired"] is True
    assert scheduled["scheduler"] == "capability_load_balanced"
    assert scheduled["region_count"] == 4
    assert {row["agent_id"] for row in scheduled["assignments"]} == {"geometry"}
    assert len(runtime.region_leases()) == 4

    runtime.set_agent_lifecycle("geometry", "pause")
    unavailable = runtime.schedule_regions("other", bounds, [1, 1, 1], task["task_id"])
    assert unavailable["acquired"] is False
    assert unavailable["reason"] == "no_available_region_construction_agent"
    assert len(runtime.region_leases()) == 4



def test_invalid_requests_and_failed_build_do_not_corrupt_projects(monkeypatch):
    import jarvis_worker.agent as agent_module
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT, PROJECTS

    empty = client.post("/api/v1/spatial/nano-build", json={"goal": ""})
    assert empty.status_code == 422
    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})
    good = client.post("/api/v1/spatial/nano-build", json={"goal": "build a modern laboratory"})
    assert good.status_code == 200 and good.json()["ok"] is True, good.text
    good_id = good.json()["workflow"]["project_id"]
    before_scene = PROJECTS.get_scene(good_id)
    before_project = PROJECTS.get(good_id)

    monkeypatch.setattr(agent_module, "export_scene",
                        lambda _scene, _destination: (_ for _ in ()).throw(ValueError("simulated export failure")))
    failed = client.post("/api/v1/spatial/nano-build", json={"goal": "build a house"})
    assert failed.status_code == 200, failed.text
    payload = failed.json()
    assert payload["ok"] is False
    workflow = payload["workflow"]
    assert workflow["status"] == "incomplete"
    assert workflow["has_scene"] is False
    assert "simulated export failure" in (workflow["validation_error"] or "")
    failed_project = PROJECTS.get(workflow["project_id"])
    assert failed_project["status"] == "incomplete"
    assert failed_project["artifact"] is None
    assert PROJECTS.get_scene(workflow["project_id"]) is None
    # Existing completed project and its editable snapshot are untouched.
    assert PROJECTS.get(good_id)["status"] == "completed"
    assert PROJECTS.get_scene(good_id) == before_scene
    assert PROJECTS.get(good_id)["artifact"] == before_project["artifact"]


def test_project_lifecycle_edit_isolation_and_sync_rollback(monkeypatch):
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT, PROJECTS

    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})
    a = client.post("/api/v1/spatial/nano-build", json={"goal": "build a modern house"}).json()
    assert a["ok"] is True, a
    a_id = a["workflow"]["project_id"]
    b = client.post("/api/v1/spatial/nano-build", json={"goal": "build a workshop"}).json()
    assert b["ok"] is True, b
    b_id = b["workflow"]["project_id"]
    assert a_id != b_id

    # Open A, edit it, then build C without reopening A: A must not inherit C objects.
    opened = client.post(f"/api/v1/projects/{a_id}/open")
    assert opened.status_code == 200
    a_objects = opened.json()["snapshot"]["scene"]["objects"]
    target = a_objects[0]["id"]
    edited = client.post("/api/v1/spatial/operations", json={
        "operation": "rename", "object_id": target, "name": "A_EditedWall",
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["project_version"] == 2
    c = client.post("/api/v1/spatial/nano-build", json={"goal": "build a laboratory"}).json()
    assert c["ok"] is True, c
    c_id = c["workflow"]["project_id"]
    a_scene = client.get(f"/api/v1/projects/{a_id}/scene").json()["scene"]
    assert a_scene["objects"][0]["name"] == "A_EditedWall"
    assert {obj["id"] for obj in a_scene["objects"]}.isdisjoint(
        {obj["id"] for obj in PROJECTS.get_scene(c_id)["objects"]})

    # Open B, edit, reopen A and B: each keeps its own modifications.
    assert client.post(f"/api/v1/projects/{b_id}/open").status_code == 200
    b_obj = PROJECTS.get_scene(b_id)["objects"][0]
    assert client.post("/api/v1/spatial/operations", json={
        "operation": "rename", "object_id": b_obj["id"], "name": "B_EditedBench",
    }).status_code == 200
    reopened_a = client.post(f"/api/v1/projects/{a_id}/open")
    assert reopened_a.status_code == 200
    assert reopened_a.json()["snapshot"]["scene"]["objects"][0]["name"] == "A_EditedWall"
    reopened_b = client.post(f"/api/v1/projects/{b_id}/open")
    assert reopened_b.status_code == 200
    names_b = {obj["name"] for obj in reopened_b.json()["snapshot"]["scene"]["objects"]}
    assert "B_EditedBench" in names_b and "A_EditedWall" not in names_b

    # Snapshot and catalog stay consistent if the catalog write fails mid-edit.
    assert client.post(f"/api/v1/projects/{a_id}/open").status_code == 200
    before_scene = PROJECTS.get_scene(a_id)
    real_save = PROJECTS.save
    monkeypatch.setattr(PROJECTS, "save", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("catalog write failed")))
    strict_client = TestClient(app, raise_server_exceptions=False)
    failed_edit = strict_client.post("/api/v1/spatial/operations", json={
        "operation": "rename", "object_id": target, "name": "ShouldRollBack",
    })
    assert failed_edit.status_code == 500
    assert PROJECTS.get_scene(a_id) == before_scene
    assert client.get("/api/v1/spatial/scene").json()["scene"]["objects"][0]["name"] != "ShouldRollBack"
    monkeypatch.setattr(PROJECTS, "save", real_save)


def test_workflow_builds_custom_parented_objects_and_exports_hierarchy(monkeypatch):
    import json
    import struct
    from jarvis_worker import agent
    from jarvis_worker.main import APP_ROOT, PROJECTS, SWARM

    for lease in list(SWARM.region_leases()):
        SWARM.release_region_lease(lease["agent_id"], lease["region_id"], lease["lease_id"])
    agent.save_config(APP_ROOT, {
        "local_base_url": "http://127.0.0.1:8080/v1", "local_model": "test-adapter",
    })

    async def test_model(_base, _model, _key, _messages):
        return json.dumps({
            "reply": "Parented sign assembly planned.",
            "actions": [{"tool": "create_spatial_scene", "arguments": {
                "name": "parented_sign", "description": "A hanging sign on a post",
                "objects": [
                    {"name": "Sign", "type": "cube", "position": [1.5, 2.0, 0],
                     "size": [0.8, 0.5, 0.1], "rotation": [0, 30, 0],
                     "roughness": 0.3, "parent": "Post"},
                    {"name": "Post", "type": "cube", "position": [1.0, 1.0, 0],
                     "size": [0.2, 1.5, 0.2], "color": [0.3, 0.2, 0.1, 1]},
                    {"name": "Finial", "type": "sphere", "position": [1.0, 2.65, 0],
                     "size": [0.15, 0.15, 0.15], "parent": "Post"},
                ],
            }}],
        })

    monkeypatch.setattr(agent, "call_model", test_model)
    monkeypatch.setattr(SWARM, "model_review", None)
    response = client.post("/api/v1/agent/chat", json={
        "message": "Create a custom hanging sign scene with a parented post",
    })
    assert response.status_code == 200, response.text
    payload = response.json()
    workflow = payload["workflow"]
    assert payload["provider"] == "local"
    assert workflow["status"] == "completed", workflow
    assert workflow["has_scene"] is True
    scene = PROJECTS.get_scene(workflow["project_id"])
    by_name = {obj["name"]: obj for obj in scene["objects"]}
    assert set(by_name) == {"parented_sign_Post", "parented_sign_Sign", "parented_sign_Finial"}
    post, sign, finial = (by_name["parented_sign_Post"], by_name["parented_sign_Sign"],
                          by_name["parented_sign_Finial"])
    assert post.get("parent") is None
    assert sign["parent"] == post["id"]
    assert finial["parent"] == post["id"]
    assert sign["material"]["roughness"] == pytest.approx(0.3)
    assert post["material"]["base_color"][:3] == pytest.approx([0.3, 0.2, 0.1])
    assert sign["transform"]["rotation"] == [0, 30, 0]

    downloaded = client.get(f"/api/v1/projects/{workflow['project_id']}/artifact")
    assert downloaded.status_code == 200 and downloaded.content[:4] == b"glTF"
    json_length = struct.unpack_from("<I", downloaded.content, 12)[0]
    document = json.loads(downloaded.content[20:20 + json_length].decode().strip())
    assert len(document["nodes"]) == 3
    assert len(document["scenes"][0]["nodes"]) == 1
    root_index = document["scenes"][0]["nodes"][0]
    root = document["nodes"][root_index]
    assert root["name"] == "parented_sign_Post"
    child_names = {document["nodes"][index]["name"] for index in root["children"]}
    assert child_names == {"parented_sign_Sign", "parented_sign_Finial"}
    assert workflow["object_count"] == 3 and workflow["artifact"]["objects"] == 3
    reopened = client.post(f"/api/v1/projects/{workflow['project_id']}/open")
    assert reopened.status_code == 200
    assert len(reopened.json()["snapshot"]["scene"]["objects"]) == 3


def test_construction_workflow_rolls_back_on_region_appearance_and_lease_failures(monkeypatch):
    import jarvis_worker.main as main_module
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT, OUTPUTS, PROJECTS, SPATIAL, SWARM

    for lease in list(SWARM.region_leases()):
        SWARM.release_region_lease(lease["agent_id"], lease["region_id"], lease["lease_id"])
    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})
    good = client.post("/api/v1/spatial/nano-build", json={"goal": "build a workshop"}).json()
    assert good["ok"] is True, good
    good_id = good["workflow"]["project_id"]
    good_scene = PROJECTS.get_scene(good_id)
    good_artifact = PROJECTS.get(good_id)["artifact"]
    before_live = SPATIAL.snapshot()["scene"]
    assert before_live["scene_id"] == good_id

    def artifact_name(task_id):
        suffix = "".join(ch for ch in task_id if ch.isalnum() or ch in "_-")[:48]
        return f"jarvis_spatial_scene_{suffix}.glb"

    # 1. Region construction fails before reaching ready; partial primitives and leases roll back.
    real_update = SWARM.update_region_progress
    def fail_ready(agent_id, region_id, lease_id, status, progress, note=None):
        if agent_id == "geometry" and status == "ready":
            raise RuntimeError("simulated region completion failure")
        return real_update(agent_id, region_id, lease_id, status, progress, note)

    monkeypatch.setattr(SWARM, "update_region_progress", fail_ready)
    failed_region = client.post("/api/v1/spatial/nano-build", json={"goal": "build a house"}).json()
    monkeypatch.setattr(SWARM, "update_region_progress", real_update)
    assert failed_region["ok"] is False
    region_workflow = failed_region["workflow"]
    assert region_workflow["status"] == "incomplete"
    assert region_workflow["has_scene"] is False
    assert "simulated region completion failure" in (region_workflow["validation_error"] or "")
    region_task_id = region_workflow["task_id"]
    assert PROJECTS.get(region_workflow["project_id"])["artifact"] is None
    assert PROJECTS.get_scene(region_workflow["project_id"]) is None
    assert not (OUTPUTS / artifact_name(region_task_id)).exists()
    assert SPATIAL.snapshot()["scene"] == before_live
    assert not any(row["region_id"].startswith(f"scene/{region_task_id}")
                   for row in SWARM.region_leases())
    task = SWARM.get_task(region_task_id)
    assert task["status"] == "blocked"
    reports = {row["agent_id"]: row for row in task["subtasks"]}
    assert reports["geometry"]["status"] == "blocked"
    assert "simulated region completion failure" in reports["geometry"]["result"]
    assert reports["appearance"]["status"] != "completed"
    assert not any(row.get("task_id") == region_task_id and row.get("status") == "complete"
                   for row in SWARM.list_region_work())

    # 2. Appearance failure after mutating a material still rolls back the whole workflow.
    def failing_appearance(plan, task_id):
        first = next(row for row in SPATIAL.snapshot()["scene"]["objects"]
                     if row["name"].endswith("_Foundation"))
        SPATIAL.operation({
            "operation": "assign_material", "object_id": first["id"],
            "material": {"base_color": [1.0, 0.0, 0.0, 1.0], "roughness": 0.1},
            "worker": "appearance",
        })
        raise RuntimeError("simulated appearance failure")

    real_appearance = main_module._execute_scene_plan_appearance
    monkeypatch.setattr(main_module, "_execute_scene_plan_appearance", failing_appearance)
    failed_appearance = client.post("/api/v1/spatial/nano-build", json={"goal": "build a house"}).json()
    monkeypatch.setattr(main_module, "_execute_scene_plan_appearance", real_appearance)
    assert failed_appearance["ok"] is False
    appearance_workflow = failed_appearance["workflow"]
    assert appearance_workflow["status"] == "incomplete"
    assert appearance_workflow["has_scene"] is False
    assert "simulated appearance failure" in (appearance_workflow["validation_error"] or "")
    appearance_task_id = appearance_workflow["task_id"]
    assert PROJECTS.get(appearance_workflow["project_id"])["artifact"] is None
    assert PROJECTS.get_scene(appearance_workflow["project_id"]) is None
    assert not (OUTPUTS / artifact_name(appearance_task_id)).exists()
    assert SPATIAL.snapshot()["scene"] == before_live
    assert not any(row["region_id"].startswith(f"scene/{appearance_task_id}")
                   for row in SWARM.region_leases())
    assert list(OUTPUTS.glob(".*.quality.glb")) == []

    # 3. Lease contention exhaustion reports a concrete failure without touching the scene.
    real_batch = SWARM.acquire_region_batch
    monkeypatch.setattr(SWARM, "acquire_region_batch",
                        lambda claims: {"acquired": False, "reason": "batch_regions_overlap"})
    failed_lease = client.post("/api/v1/spatial/nano-build", json={"goal": "build a house"}).json()
    monkeypatch.setattr(SWARM, "acquire_region_batch", real_batch)
    assert failed_lease["ok"] is False
    lease_workflow = failed_lease["workflow"]
    lease_task_id = lease_workflow["task_id"]
    assert lease_workflow["status"] == "incomplete"
    assert "could not claim independent spatial regions" in (lease_workflow["validation_error"] or "")
    assert SPATIAL.snapshot()["scene"] == before_live
    assert not any(row["region_id"].startswith(f"scene/{lease_task_id}")
                   for row in SWARM.region_leases())
    assert PROJECTS.get(lease_workflow["project_id"])["artifact"] is None
    assert PROJECTS.get_scene(lease_workflow["project_id"]) is None

    # 4. Quality stage cannot persist its result after export: the GLB is removed and scene rolls back.
    from pathlib import Path

    real_write = main_module.atomic_write_json
    def failing_result_write(path, value):
        if (Path(path).name.startswith("jarvis_scene_result_")
                and isinstance(value, dict) and value.get("quality_complete")):
            raise OSError("simulated quality result persistence failure")
        return real_write(path, value)

    monkeypatch.setattr(main_module, "atomic_write_json", failing_result_write)
    failed_quality = client.post("/api/v1/spatial/nano-build", json={"goal": "build a house"}).json()
    monkeypatch.setattr(main_module, "atomic_write_json", real_write)
    assert failed_quality["ok"] is False
    quality_workflow = failed_quality["workflow"]
    quality_task_id = quality_workflow["task_id"]
    assert quality_workflow["status"] == "incomplete"
    assert quality_workflow["has_scene"] is False
    assert "simulated quality result persistence failure" in (quality_workflow["validation_error"] or "")
    assert not (OUTPUTS / artifact_name(quality_task_id)).exists()
    assert SPATIAL.snapshot()["scene"] == before_live
    assert PROJECTS.get(quality_workflow["project_id"])["artifact"] is None
    assert PROJECTS.get_scene(quality_workflow["project_id"]) is None

    # The previously completed project and its artifact remain intact after all failures.
    assert PROJECTS.get(good_id)["status"] == "completed"
    assert PROJECTS.get(good_id)["artifact"] == good_artifact
    assert PROJECTS.get_scene(good_id) == good_scene


def test_spatial_operations_scene_version_and_if_match_preconditions():
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT, PROJECTS, SWARM

    for lease in list(SWARM.region_leases()):
        SWARM.release_region_lease(lease["agent_id"], lease["region_id"], lease["lease_id"])
    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})
    built = client.post("/api/v1/spatial/nano-build", json={"goal": "build a workshop"}).json()
    assert built["ok"] is True, built
    project_id = built["workflow"]["project_id"]
    scene = client.get("/api/v1/spatial/scene").json()["scene"]
    assert scene["scene_id"] == project_id
    start_version = scene["version"]
    target = scene["objects"][0]["id"]

    malformed = client.post("/api/v1/spatial/operations",
                            json={"operation": "rename", "object_id": target, "name": "Bad"},
                            headers={"If-Match": "not-a-version"})
    assert malformed.status_code == 400
    zero = client.post("/api/v1/spatial/operations",
                       json={"operation": "rename", "object_id": target, "name": "Bad"},
                       headers={"If-Match": "0"})
    assert zero.status_code == 400
    conflicting = client.post("/api/v1/spatial/operations",
                              json={"operation": "rename", "object_id": target, "name": "Bad",
                                    "scene_version": start_version},
                              headers={"If-Match": str(start_version + 1)})
    assert conflicting.status_code == 400
    stale = client.post("/api/v1/spatial/operations",
                        json={"operation": "rename", "object_id": target, "name": "Stale"},
                        headers={"If-Match": f'"{start_version - 1}"'})
    assert stale.status_code == 409
    assert "version conflict" in stale.json()["detail"].lower()
    assert client.get("/api/v1/spatial/scene").json()["scene"]["version"] == start_version

    applied = client.post("/api/v1/spatial/operations",
                          json={"operation": "rename", "object_id": target, "name": "Versioned"},
                          headers={"If-Match": f'W/"v{start_version}"'})
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["scene_version"] == start_version + 1
    assert isinstance(body["project_version"], int) and body["project_version"] >= 2
    assert PROJECTS.get(project_id)["artifact"]["scene_version"] == start_version + 1
    assert PROJECTS.get_scene(project_id)["objects"][0]["name"] == "Versioned"

    stale_body = client.post("/api/v1/spatial/operations", json={
        "operation": "rename", "object_id": target, "name": "OldBody",
        "scene_version": start_version,
    })
    assert stale_body.status_code == 409
    live = client.get("/api/v1/spatial/scene").json()["scene"]
    assert live["version"] == start_version + 1
    assert live["objects"][0]["name"] == "Versioned"
    assert PROJECTS.get_scene(project_id)["objects"][0]["name"] == "Versioned"


def test_project_edit_refreshes_glb_artifact_and_rolls_back_on_export_failure(tmp_path, monkeypatch):
    import hashlib
    import json
    import struct
    import jarvis_worker.main as main_module
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT, OUTPUTS, PROJECTS, SWARM
    from jarvis_worker.spatial.export import validate_glb

    for lease in list(SWARM.region_leases()):
        SWARM.release_region_lease(lease["agent_id"], lease["region_id"], lease["lease_id"])
    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})
    built = client.post("/api/v1/spatial/nano-build", json={"goal": "build a house"}).json()
    assert built["ok"] is True, built
    project_id = built["workflow"]["project_id"]
    artifact_before = PROJECTS.get(project_id)["artifact"]
    scene = client.get("/api/v1/spatial/scene").json()["scene"]
    object_count = len(scene["objects"])

    def doc_from_bytes(raw):
        json_length = struct.unpack_from("<I", raw, 12)[0]
        return json.loads(raw[20:20 + json_length].decode("utf-8").strip())

    before_doc = doc_from_bytes((APP_ROOT / artifact_before["path"]).read_bytes())
    before_node = next(node for node in before_doc["nodes"] if node["name"].endswith("_FrontDoor"))
    door = next(obj for obj in scene["objects"] if obj["name"].endswith("_FrontDoor"))

    renamed = client.post("/api/v1/spatial/operations", json={
        "operation": "rename", "object_id": door["id"], "name": "Project_EditedDoor",
        "scene_version": scene["version"],
    })
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["project_version"] >= 2
    artifact_renamed = PROJECTS.get(project_id)["artifact"]
    assert artifact_renamed["sha256"] != artifact_before["sha256"]
    assert artifact_renamed["objects"] == object_count == artifact_renamed["object_count"]
    assert artifact_renamed["scene_version"] == renamed.json()["scene_version"]

    downloaded = client.get(f"/api/v1/projects/{project_id}/artifact")
    assert downloaded.status_code == 200
    assert hashlib.sha256(downloaded.content).hexdigest() == artifact_renamed["sha256"]
    assert len(downloaded.content) == artifact_renamed["size"]
    staged = tmp_path / "edited.glb"
    staged.write_bytes(downloaded.content)
    assert validate_glb(staged, expected_objects=object_count)["objects"] == object_count
    renamed_doc = doc_from_bytes(downloaded.content)
    renamed_node = next(node for node in renamed_doc["nodes"] if node["name"] == "Project_EditedDoor")
    assert renamed_node["translation"] == pytest.approx(before_node["translation"], abs=1e-6)

    moved = client.post("/api/v1/spatial/operations", json={
        "operation": "transform", "object_id": door["id"],
        "transform": {"position": [float(before_node["translation"][0]) + 0.5,
                                   float(before_node["translation"][1]),
                                   float(before_node["translation"][2])]},
        "scene_version": renamed.json()["scene_version"],
    })
    assert moved.status_code == 200, moved.text
    artifact_moved = PROJECTS.get(project_id)["artifact"]
    assert artifact_moved["sha256"] not in (artifact_before["sha256"], artifact_renamed["sha256"])
    downloaded_again = client.get(f"/api/v1/projects/{project_id}/artifact")
    assert hashlib.sha256(downloaded_again.content).hexdigest() == artifact_moved["sha256"]
    moved_doc = doc_from_bytes(downloaded_again.content)
    moved_node = next(node for node in moved_doc["nodes"] if node["name"] == "Project_EditedDoor")
    assert moved_node["translation"] == pytest.approx(
        [before_node["translation"][0] + 0.5, before_node["translation"][1],
         before_node["translation"][2]], abs=1e-5)

    # Failed edit export restores snapshot, catalog metadata and the previous GLB artifact.
    scene_before_failure = PROJECTS.get_scene(project_id)
    live_before_failure = client.get("/api/v1/spatial/scene").json()["scene"]
    other = next(obj for obj in scene_before_failure["objects"]
                 if obj["name"].endswith("_BackWall"))
    monkeypatch.setattr(main_module, "export_spatial_scene",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(
                            ValueError("simulated edit export failure")))
    failed = client.post("/api/v1/spatial/operations", json={
        "operation": "rename", "object_id": other["id"], "name": "ShouldNotStick",
    })
    assert failed.status_code == 400, failed.text
    assert "simulated edit export failure" in failed.json()["detail"]
    assert PROJECTS.get_scene(project_id) == scene_before_failure
    assert PROJECTS.get(project_id)["artifact"] == artifact_moved
    assert client.get("/api/v1/spatial/scene").json()["scene"] == live_before_failure
    assert hashlib.sha256((APP_ROOT / artifact_moved["path"]).read_bytes()).hexdigest() == artifact_moved["sha256"]
    assert list(OUTPUTS.glob(".*.edit.glb")) == []
    assert list(OUTPUTS.glob(".*.backup")) == []


def test_project_catalog_rejects_unsafe_ids_and_removes_trimmed_scene_files(tmp_path):
    from jarvis_worker.projects import ProjectCatalog

    catalog = ProjectCatalog(tmp_path)
    invalid_ids = [
        "", ".", "..", "bad\x00id", "bad\nid", "bad\rid", "bad\tid", "bad\x7fid",
        "bad/id", "bad\\id", "bad id", "bad:id", "-leading", ".hidden", "a" * 129,
        None, 7,
    ]
    for bad in invalid_ids:
        with pytest.raises(ValueError, match="Invalid project ID"):
            catalog.save_scene(bad, {"objects": []})
        with pytest.raises(ValueError, match="Invalid project ID"):
            catalog.save({"project_id": bad, "status": "completed"})
    assert not list(catalog.root.glob("*"))

    catalog.save_scene("trim-000", {"objects": [{"id": "old"}]})
    for index in range(101):
        catalog.save({"project_id": f"trim-{index:03d}", "status": "completed"})
    assert catalog.get("trim-000") is None
    assert catalog.get_scene("trim-000") is None
    assert not (catalog.root / "trim-000.scene.json").exists()
    assert len(catalog.list(100)) == 100
    catalog.save_scene("trim-100", {"objects": [{"id": "kept"}]})
    assert catalog.get_scene("trim-100")["objects"][0]["id"] == "kept"
    assert list(catalog.root.glob(".*.tmp")) == []
    assert list(catalog.root.glob(".*.scene.*.tmp")) == []

    assert client.get("/api/v1/projects/bad%00id").status_code == 404
    assert client.get("/api/v1/projects/" + "a" * 129).status_code == 404
    assert client.post("/api/v1/projects/" + "a" * 129 + "/open").status_code == 404


def test_spatial_operation_api_propagates_parent_scale_and_rejects_explicit_nulls():
    parent_response = client.post("/api/v1/spatial/operations", json={
        "operation": "create_primitive", "type": "cube", "name": "APIParentCube",
        "parameters": {"size": [1, 1, 1]}, "transform": {"position": [0, 0, 0]},
    })
    assert parent_response.status_code == 200, parent_response.text
    parent = parent_response.json()["object"]
    child_response = client.post("/api/v1/spatial/operations", json={
        "operation": "create_primitive", "type": "cube", "name": "APIChildCube",
        "parent": parent["id"], "parameters": {"size": [2, 1, 1]},
        "transform": {"position": [1, 0, 0]},
    })
    assert child_response.status_code == 200, child_response.text
    child = child_response.json()["object"]
    assert child["parent"] == parent["id"]
    assert child["scale"] == [2.0, 1.0, 1.0]

    duplicated = client.post("/api/v1/spatial/operations", json={
        "operation": "duplicate", "object_id": child["id"],
        "name": "APIChildScaled", "scale": [3, 2, 1],
    })
    assert duplicated.status_code == 200, duplicated.text
    clone = duplicated.json()["object"]
    assert clone["scale"] == [3.0, 2.0, 1.0]
    assert clone["parent"] == parent["id"]

    unlinked = client.post("/api/v1/spatial/operations", json={
        "operation": "set_parent", "object_id": child["id"], "parent": None,
    })
    assert unlinked.status_code == 200, unlinked.text
    assert unlinked.json()["object"]["parent"] is None
    unparented = client.post("/api/v1/spatial/operations", json={
        "operation": "create_primitive", "type": "cube", "name": "APINullParentCube",
        "parent": None,
    })
    assert unparented.status_code == 200, unparented.text
    assert unparented.json()["object"]["parent"] is None

    before_invalid = client.get("/api/v1/spatial/scene").json()["scene"]
    invalid_payloads = [
        ({"operation": "duplicate", "object_id": child["id"], "scale": None}, "Invalid scale"),
        ({"operation": "create_primitive", "type": "cube", "name": None}, "Object name"),
        ({"operation": "create_primitive", "type": None, "name": "APIBadType"}, "Unsupported primitive"),
        ({"operation": "set_parent", "object_id": child["id"]}, "required"),
        ({"operation": "create_primitive", "type": "cube", "name": "APIOrphan",
          "parent": "missing-parent-id"}, "Parent object not found"),
    ]
    for payload, expected_detail in invalid_payloads:
        response = client.post("/api/v1/spatial/operations", json=payload)
        assert response.status_code == 400, (payload, response.text)
        assert expected_detail in response.json()["detail"]
    assert client.get("/api/v1/spatial/scene").json()["scene"] == before_invalid


def test_spatial_export_routes_are_concurrency_safe_and_reject_malformed_scenes(monkeypatch):
    import copy
    from concurrent.futures import ThreadPoolExecutor
    import jarvis_worker.main as main_module
    from jarvis_worker.main import OUTPUTS, SPATIAL

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: main_module.spatial_export_glb(), range(4)))
    assert all(response.status_code == 200 for response in responses)
    assert all(response.body[:4] == b"glTF" for response in responses)
    assert len({response.body for response in responses}) == 1
    assert all(response.headers["x-jarvis-object-count"] == str(len(SPATIAL.snapshot()["scene"]["objects"]))
               for response in responses)
    assert list(OUTPUTS.glob(".jarvis_spatial_export_*.glb")) == []

    malformed = copy.deepcopy(SPATIAL.snapshot()["scene"])
    malformed["objects"] = [{
        "id": "bad-object", "name": "BadObject", "type": "cube", "scale": [1, 1, 1],
        "transform": {"position": None, "rotation": [0, 0, 0]},
    }]
    monkeypatch.setattr(SPATIAL, "snapshot", lambda: {"scene": malformed, "recent_events": []})
    glb_response = client.get("/api/v1/spatial/export/glb")
    assert glb_response.status_code == 400
    assert "Scene export failed" in glb_response.json()["detail"]
    obj_response = client.get("/api/v1/spatial/export/obj")
    assert obj_response.status_code == 409
    assert "invalid position" in obj_response.json()["detail"].lower()
    assert list(OUTPUTS.glob(".jarvis_spatial_export_*.glb")) == []


def test_project_edit_rolls_back_when_snapshot_save_fails(monkeypatch):
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT, PROJECTS, SWARM

    for lease in list(SWARM.region_leases()):
        SWARM.release_region_lease(lease["agent_id"], lease["region_id"], lease["lease_id"])
    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})
    built = client.post("/api/v1/spatial/nano-build", json={"goal": "build a workshop"}).json()
    assert built["ok"] is True, built
    project_id = built["workflow"]["project_id"]
    project_before = PROJECTS.get(project_id)
    snapshot_before = PROJECTS.get_scene(project_id)
    live_before = client.get("/api/v1/spatial/scene").json()["scene"]
    target = snapshot_before["objects"][0]["id"]

    monkeypatch.setattr(PROJECTS, "save_scene",
                        lambda *_a, **_k: (_ for _ in ()).throw(OSError("simulated snapshot disk failure")))
    strict_client = TestClient(app, raise_server_exceptions=False)
    failed = strict_client.post("/api/v1/spatial/operations", json={
        "operation": "rename", "object_id": target, "name": "ShouldNotPersist",
    })
    assert failed.status_code == 500
    assert PROJECTS.get(project_id) == project_before
    assert PROJECTS.get_scene(project_id) == snapshot_before
    assert client.get("/api/v1/spatial/scene").json()["scene"] == live_before
    artifact_path = APP_ROOT / project_before["artifact"]["path"]
    import hashlib
    assert hashlib.sha256(artifact_path.read_bytes()).hexdigest() == project_before["artifact"]["sha256"]


def test_multi_region_workflow_offsets_and_contains_geometry_inside_leases():
    import jarvis_worker.main as main_module
    from jarvis_worker.agent import save_config
    from jarvis_worker.main import APP_ROOT, PROJECTS, SWARM

    for lease in list(SWARM.region_leases()):
        SWARM.release_region_lease(lease["agent_id"], lease["region_id"], lease["lease_id"])
    save_config(APP_ROOT, {"local_base_url": "", "local_model": ""})
    origin = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": "multiregion-occupied-origin",
        "bounds": {"min": [-200, -20, -200], "max": [200, 200, 200]},
        "ttl_seconds": 120,
    })
    assert origin.status_code == 200, origin.text
    origin_lease = origin.json()["lease"]
    try:
        response = client.post("/api/v1/spatial/nano-build", json={
            "goal": "Arrange 24 cubes in a row",
        })
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["ok"] is True, payload
        workflow = payload["workflow"]
        assert workflow["status"] == "completed" and workflow["has_scene"] is True
        project_id = workflow["project_id"]
        scene = PROJECTS.get_scene(project_id)
        objects = scene["objects"]
        assert len(objects) == 24
        region_ids = {obj["region"] for obj in objects}
        assert len(region_ids) >= 2
        work_rows = [row for row in SWARM.list_region_work() if row["region_id"] in region_ids]
        assert {row["region_id"] for row in work_rows} == region_ids
        for row in work_rows:
            assert row["task_id"] == workflow["task_id"]
            assert row["status"] == "complete" and row["progress"] == 100
            assert row["bounds"]["min"][0] > 4000.0
        works_by_id = {row["region_id"]: row for row in work_rows}
        for obj in objects:
            assert main_module._object_fits_region(obj, works_by_id[obj["region"]]["bounds"])
        assert not any(row["region_id"].startswith(f"scene/{workflow['task_id']}")
                       for row in SWARM.region_leases())
        downloaded = client.get(f"/api/v1/projects/{project_id}/artifact")
        assert downloaded.status_code == 200 and downloaded.content[:4] == b"glTF"
    finally:
        SWARM.release_region_lease("geometry", origin_lease["region_id"], origin_lease["lease_id"])


def test_region_assembly_is_serialized_and_restores_failed_artifacts(monkeypatch):
    import re
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    import jarvis_worker.main as main_module
    from jarvis_worker.main import OUTPUTS, PROJECTS, SWARM

    with main_module._rate_lock:
        main_module._rate_events.clear()
    task = client.post("/api/v1/swarm/tasks", json={"goal": "Assemble concurrent test regions"}).json()
    task_id = task["task_id"]
    region_id = f"assemble-serialized-{task_id[:8]}"
    bounds = {"min": [41000, 0, 0], "max": [41010, 10, 10]}
    lease = client.post("/api/v1/swarm/regions", json={
        "agent_id": "geometry", "region_id": region_id, "bounds": bounds,
        "task_id": task_id, "ttl_seconds": 120,
    }).json()["lease"]
    try:
        built = client.post("/api/v1/swarm/regions/build", json={
            "agent_id": "geometry", "region_id": region_id, "lease_id": lease["lease_id"],
            "operations": [{
                "operation": "create_primitive", "type": "cube", "name": "AssemblyCube",
                "parameters": {"size": [1, 1, 1]},
                "transform": {"position": [41005, 5, 5]},
            }],
        })
        assert built.status_code == 200, built.text
        for status in ("ready", "complete"):
            progress = client.post("/api/v1/swarm/regions/work", json={
                "agent_id": "geometry", "region_id": region_id,
                "lease_id": lease["lease_id"], "status": status, "progress": 100,
            })
            assert progress.status_code == 200 and progress.json()["updated"]
        body = {"task_id": task_id, "region_ids": [region_id]}
        safe_task = re.sub(r"[^A-Za-z0-9_-]", "", task_id)[:48]
        destination = OUTPUTS / f"jarvis_region_assembly_{safe_task}.glb"
        assert not destination.exists()

        with monkeypatch.context() as context:
            context.setattr(PROJECTS, "save", lambda *_a, **_k: (_ for _ in ()).throw(
                RuntimeError("simulated catalog failure")))
            failed = client.post("/api/v1/swarm/regions/assemble", json=body)
        assert failed.status_code == 500
        assert "simulated catalog failure" in failed.json()["detail"]
        assert not destination.exists()
        assert PROJECTS.get(task_id) is None
        assert list(OUTPUTS.glob(f".jarvis_region_assembly_{safe_task}.glb.*")) == []

        real_export = main_module.export_spatial_scene
        active = {"count": 0, "max": 0}
        guard = threading.Lock()

        def slow_export(scene, target):
            with guard:
                active["count"] += 1
                active["max"] = max(active["max"], active["count"])
            time.sleep(0.05)
            try:
                return real_export(scene, target)
            finally:
                with guard:
                    active["count"] -= 1

        def assemble(_):
            with TestClient(app) as local_client:
                return local_client.post("/api/v1/swarm/regions/assemble", json=body)

        with monkeypatch.context() as context:
            context.setattr(main_module, "export_spatial_scene", slow_export)
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(assemble, range(2)))
        assert [response.status_code for response in responses] == [200, 200], [r.text for r in responses]
        assert active["max"] == 1
        saved = PROJECTS.get(task_id)
        assert saved["version"] == 2 and saved["reasoning_mode"] == "region_assembly"
        downloaded = client.get(f"/api/v1/projects/{task_id}/artifact")
        assert downloaded.status_code == 200 and downloaded.content[:4] == b"glTF"
        assert list(OUTPUTS.glob(f".jarvis_region_assembly_{safe_task}.glb.*")) == []
    finally:
        SWARM.release_region_lease("geometry", lease["region_id"], lease["lease_id"])
