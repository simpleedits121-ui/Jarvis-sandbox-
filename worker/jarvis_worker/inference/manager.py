"""Model discovery, validation, memory-aware loading, switching and generation for the worker."""
from __future__ import annotations

import gc
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .backend import BackendStatus, InferenceBackend, LlamaCppBackend
from .gguf import GgufFormatError, read_gguf_metadata, summarize_gguf, validate_gguf_file
from .native import GenerationError, ModelLoadError, NativeLibraryError
from .resources import (
    GenerationGate, MemoryEstimator, choose_threads, process_rss_bytes, read_resources,
)


class InferenceError(RuntimeError):
    pass


class ModelNotFoundError(InferenceError):
    pass


class ModelValidationError(InferenceError):
    pass


class ModelImportError(InferenceError):
    pass


class ModelBusyError(InferenceError):
    pass


class NoModelLoadedError(InferenceError):
    pass


class GenerationBusyError(InferenceError):
    pass


class InsufficientMemoryError(InferenceError):
    def __init__(self, message: str, estimate: dict[str, Any] | None = None):
        super().__init__(message)
        self.estimate = estimate or {}


def _atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def fingerprint_file(path: Path) -> str:
    """Fast content fingerprint: sha256 over size marker + first 2 MiB + last 1 MiB."""
    h = hashlib.sha256()
    size = path.stat().st_size
    h.update(str(size).encode())
    with path.open("rb") as f:
        h.update(f.read(2 * 1024 * 1024))
        if size > 3 * 1024 * 1024:
            f.seek(-1024 * 1024, os.SEEK_END)
            h.update(f.read(1024 * 1024))
    return h.hexdigest()


def safe_file_name(name: str) -> str:
    base = Path(name).name
    stem = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(" .") or "model.gguf"
    if not stem.lower().endswith(".gguf"):
        stem += ".gguf"
    return stem[:120]


class InferenceManager:
    def __init__(
        self,
        workspace: Path,
        *,
        backend: InferenceBackend | None = None,
        estimator: MemoryEstimator | None = None,
        search_dirs: list[Path] | None = None,
        default_ctx: int | None = None,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.models_dir = self.workspace / "models"
        self.import_dir = self.models_dir / "imported"
        self.incoming_dir = self.models_dir / "incoming"
        for d in (self.models_dir, self.import_dir, self.incoming_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.registry_path = self.models_dir / "registry.json"
        self.backend: InferenceBackend = backend or LlamaCppBackend()
        self.estimator = estimator or MemoryEstimator()
        self.default_ctx = int(default_ctx or os.environ.get("JARVIS_DEFAULT_CTX", "2048"))
        self._lock = threading.RLock()
        self._gate = GenerationGate()
        self._state_lock = threading.Lock()
        self._handle: int | None = None
        self._loaded: dict[str, Any] | None = None
        self._last_generation: dict[str, Any] | None = None
        self._active_cancel: threading.Event | None = None
        self._recent_errors: list[dict[str, Any]] = []
        self._registry: dict[str, dict[str, Any]] = {}
        self._load_registry()
        self.search_dirs = self._compute_search_dirs(search_dirs)
        # Workspace models are always discovered; external folders only on explicit scan.
        self.scan_models(include_external=False, persist=False)

    # ------------------------------------------------------------------ paths / registry
    def _compute_search_dirs(self, extra: list[Path] | None) -> list[Path]:
        dirs: list[Path] = [self.models_dir]
        env = os.environ.get("JARVIS_MODEL_DIRS", "")
        for item in env.split(os.pathsep):
            if item.strip():
                dirs.append(Path(item).expanduser())
        for item in extra or []:
            dirs.append(Path(item).expanduser())
        if "JARVIS_MODEL_DIRS" not in os.environ and not extra:
            home_models = Path.home() / "models"
            if home_models.is_dir():
                dirs.append(home_models)
        out: list[Path] = []
        seen: set[Path] = set()
        for d in dirs:
            try:
                resolved = d.resolve()
            except OSError:
                continue
            if resolved not in seen:
                seen.add(resolved)
                out.append(resolved)
        return out

    def _is_within(self, path: Path, root: Path) -> bool:
        try:
            path.resolve().relative_to(root.resolve())
            return True
        except ValueError:
            return False

    def _is_within_allowed(self, path: Path) -> bool:
        return any(self._is_within(path, root) for root in self.search_dirs)

    def _load_registry(self) -> None:
        if not self.registry_path.is_file():
            return
        try:
            raw = json.loads(self.registry_path.read_text(encoding="utf-8"))
            models = raw.get("models", {}) if isinstance(raw, dict) else {}
            if isinstance(models, dict):
                self._registry = {k: v for k, v in models.items() if isinstance(v, dict) and v.get("path")}
        except (OSError, ValueError, TypeError):
            self._registry = {}

    def _save_registry(self) -> None:
        _atomic_write_json(self.registry_path, {"version": 1, "models": self._registry})

    def _record_error(self, code: str, message: str, **extra: Any) -> None:
        self._recent_errors.append({"at": int(time.time()), "code": code, "message": message[:500], **extra})
        self._recent_errors = self._recent_errors[-20:]

    def _register_path(self, path: Path, *, source: str, copy_of: str | None = None) -> dict[str, Any]:
        resolved = path.resolve()
        existing = self._find_by_path(resolved)
        stat = resolved.stat()
        if existing and existing.get("size_bytes") == stat.st_size and existing.get("mtime_ns") == stat.st_mtime_ns:
            return existing
        fingerprint = fingerprint_file(resolved)
        model_id = "m-" + fingerprint[:12]
        with self._lock:
            existing = self._registry.get(model_id)
            if existing is None:
                existing = self._find_by_fingerprint(fingerprint)
            if existing is not None:
                # Same content already known under another path; keep one record and point it at
                # the surviving file if the previously registered location disappeared.
                if not Path(existing["path"]).is_file():
                    existing["path"] = str(resolved)
                    existing["file_name"] = resolved.name
                    existing["mtime_ns"] = stat.st_mtime_ns
                    existing["source"] = source
                    self._save_registry()
                return existing
            validation = validate_gguf_file(resolved)
            try:
                parsed = read_gguf_metadata(resolved)
                summary = summarize_gguf(parsed)
            except (GgufFormatError, OSError) as exc:
                summary = {"error": str(exc)}
            name = resolved.stem
            record = {
                "model_id": model_id,
                "display_name": summary.get("name") or name,
                "file_name": resolved.name,
                "path": str(resolved),
                "size_bytes": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "fingerprint": fingerprint,
                "source": source,
                "imported_from": copy_of,
                "added_at": int(time.time()),
                "last_validated_at": int(time.time()),
                "metadata": summary,
                "validation": validation,
                "native_info": None,
            }
            self._registry[model_id] = record
            self._save_registry()
            return record

    def _find_by_path(self, path: Path) -> dict[str, Any] | None:
        target = str(path.resolve())
        for row in self._registry.values():
            try:
                if str(Path(row["path"]).resolve()) == target:
                    return row
            except OSError:
                continue
        return None

    def _find_by_fingerprint(self, fingerprint: str) -> dict[str, Any] | None:
        for row in self._registry.values():
            if row.get("fingerprint") == fingerprint:
                return row
        return None

    def _require(self, model_id: str) -> dict[str, Any]:
        row = self._registry.get(model_id)
        if not row:
            raise ModelNotFoundError(f"Model not found: {model_id}")
        return row

    # ------------------------------------------------------------------ discovery / import
    def scan_models(self, *, include_external: bool = True, persist: bool = True) -> dict[str, Any]:
        roots = self.search_dirs if include_external else [self.models_dir]
        added: list[str] = []
        checked = 0
        errors: list[dict[str, str]] = []
        with self._lock:
            before = set(self._registry)
            for root in roots:
                if not root.is_dir():
                    continue
                candidates: list[Path] = []
                try:
                    candidates.extend(root.glob("*.gguf"))
                    candidates.extend(root.glob("*/*.gguf"))
                except OSError:
                    continue
                for path in sorted(set(candidates)):
                    try:
                        if not path.is_file() or path.stat().st_size < 1024:
                            continue
                        if self._is_within(path, self.incoming_dir):
                            continue
                        checked += 1
                        self._register_path(path, source="workspace" if self._is_within(path, self.models_dir) else "scanned")
                    except (OSError, ValueError) as exc:
                        errors.append({"path": str(path), "error": str(exc)[:200]})
            if persist:
                self._save_registry()
            added = sorted(set(self._registry) - before)
        return {"checked": checked, "added": added, "total": len(self._registry), "errors": errors, "roots": [str(r) for r in roots]}

    def import_model(self, source_path: str | Path, *, copy: bool = True, label: str = "import") -> dict[str, Any]:
        source = Path(source_path).expanduser()
        try:
            resolved = source.resolve(strict=True)
        except OSError as exc:
            raise ModelImportError(f"Source model does not exist: {source}") from exc
        if not resolved.is_file():
            raise ModelImportError("Source model is not a regular file")
        if resolved.suffix.lower() != ".gguf":
            raise ModelImportError("Only .gguf model files can be imported")
        if not self._is_within_allowed(resolved):
            raise ModelImportError(
                "Source path is outside the allowed model directories: " + ", ".join(str(d) for d in self.search_dirs)
            )
        validation = validate_gguf_file(resolved)
        if not validation["valid"]:
            raise ModelValidationError("Invalid GGUF file: " + "; ".join(validation["errors"]))
        if Path(resolved).stat().st_size > 32 * 1024 ** 3:
            raise ModelImportError("Model file exceeds the 32 GiB import limit")
        if not copy:
            return self._register_path(resolved, source="imported-link")
        # Already imported from the same content? Avoid duplicate copies.
        self.scan_models(include_external=False, persist=False)
        fingerprint = fingerprint_file(resolved)
        with self._lock:
            existing = self._find_by_fingerprint(fingerprint)
            if existing and existing.get("size_bytes") == resolved.stat().st_size:
                expected = Path(existing["path"]).resolve()
                if self._is_within(expected, self.import_dir):
                    if expected != resolved:
                        expected.parent.mkdir(parents=True, exist_ok=True)
                        part = expected.with_name(expected.name + ".part")
                        try:
                            shutil.copyfile(resolved, part)
                            part.replace(expected)
                        except OSError as exc:
                            part.unlink(missing_ok=True)
                            raise ModelImportError(f"Could not copy model into workspace: {exc}") from exc
                        existing["mtime_ns"] = expected.stat().st_mtime_ns
                        self._save_registry()
                    return existing
        target = self.import_dir / safe_file_name(resolved.name)
        with self._lock:
            counter = 1
            while target.exists():
                try:
                    if target.stat().st_size == resolved.stat().st_size and fingerprint_file(target) == fingerprint:
                        return self._register_path(target, source="imported", copy_of=str(resolved))
                except OSError:
                    pass
                target = self.import_dir / f"{Path(safe_file_name(resolved.name)).stem}-{counter}.gguf"
                counter += 1
            part = target.with_name(target.name + ".part")
            try:
                shutil.copyfile(resolved, part)
                part.replace(target)
            except OSError as exc:
                part.unlink(missing_ok=True)
                raise ModelImportError(f"Could not copy model into workspace: {exc}") from exc
            try:
                return self._register_path(target, source="imported", copy_of=str(resolved))
            except Exception:
                target.unlink(missing_ok=True)
                raise

    def validate_model(self, model_id: str) -> dict[str, Any]:
        row = self._require(model_id)
        path = Path(row["path"])
        validation = validate_gguf_file(path)
        with self._lock:
            row["validation"] = validation
            row["last_validated_at"] = int(time.time())
            if path.is_file():
                try:
                    row["metadata"] = summarize_gguf(read_gguf_metadata(path))
                    row["size_bytes"] = path.stat().st_size
                except (GgufFormatError, OSError):
                    pass
            self._save_registry()
        return {"model_id": model_id, **validation}

    # ------------------------------------------------------------------ public listing
    def _public_record(self, row: dict[str, Any]) -> dict[str, Any]:
        loaded = self._loaded or {}
        return {
            "model_id": row["model_id"],
            "display_name": row.get("display_name") or row["file_name"],
            "file_name": row["file_name"],
            "size_bytes": row.get("size_bytes"),
            "source": row.get("source"),
            "added_at": row.get("added_at"),
            "imported": row.get("source") == "imported",
            "file_exists": Path(row["path"]).is_file(),
            "validation": row.get("validation", {}),
            "metadata": row.get("metadata", {}),
            "loaded": loaded.get("model_id") == row["model_id"],
        }

    def list_models(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = [self._public_record(r) for r in self._registry.values()]
        rows.sort(key=lambda r: (not r["loaded"], r["display_name"].lower()))
        return rows

    def get_model(self, model_id: str) -> dict[str, Any]:
        row = self._require(model_id)
        public = self._public_record(row)
        public["path"] = row["path"]
        public["fingerprint"] = row.get("fingerprint")
        public["llama_cpp_info"] = (row.get("native_info") if public["loaded"] else None)
        public["estimates"] = {
            "2048": self._estimate_for_record(row, 2048)["total_bytes"],
            "4096": self._estimate_for_record(row, 4096)["total_bytes"],
        }
        return public

    def _estimate_for_record(self, row: dict[str, Any], n_ctx: int, n_batch: int = 128) -> dict[str, Any]:
        meta = row.get("metadata") or {}
        dims = {
            "n_layer": meta.get("block_count"),
            "n_embd": meta.get("embedding_length"),
            "n_head": meta.get("head_count"),
            "n_head_kv": meta.get("head_count_kv"),
        }
        return self.estimator.estimate(int(row.get("size_bytes") or 0), n_ctx=n_ctx, n_batch=min(n_batch, n_ctx), **dims)

    def estimate_memory(self, model_id: str | None = None, n_ctx: int | None = None, n_batch: int | None = None) -> dict[str, Any]:
        resources = read_resources()
        if model_id is None:
            if not self._loaded:
                raise NoModelLoadedError("No model is loaded")
            model_id = self._loaded["model_id"]
        row = self._require(model_id)
        ctx = int(n_ctx or (self._loaded or {}).get("n_ctx") or self.default_ctx)
        batch = int(n_batch or min(128, ctx))
        meta = row.get("metadata") or {}
        dims = {
            "n_layer": meta.get("block_count"),
            "n_embd": meta.get("embedding_length"),
            "n_head": meta.get("head_count"),
            "n_head_kv": meta.get("head_count_kv"),
        }
        fit = self.estimator.fit(
            int(row.get("size_bytes") or 0), dims=dims, requested_ctx=ctx, n_batch=batch,
            available_bytes=resources["memory"]["available_bytes"],
            total_bytes=resources["memory"]["total_bytes"],
            model_max_ctx=meta.get("context_length") or ctx,
            hot_thermal=resources["thermal"]["state"] == "hot",
        )
        fit["model_id"] = model_id
        fit["resources"] = resources
        return fit

    # ------------------------------------------------------------------ load / unload / switch
    def _loaded_public(self) -> dict[str, Any] | None:
        loaded = self._loaded
        if not loaded:
            return None
        return {k: v for k, v in loaded.items() if k != "handle"}

    def _free_loaded(self) -> None:
        if self._handle is not None:
            try:
                self.backend.unload(self._handle)
            finally:
                self._handle = None
                self._loaded = None
                gc.collect()

    def load_model(
        self,
        model_id: str,
        *,
        n_ctx: int | None = None,
        n_threads: int | None = None,
        n_gpu_layers: int = 0,
        n_batch: int | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        with self._lock:
            if self._gate.active:
                raise ModelBusyError("Cannot change the loaded model while a generation is running")
            row = self._require(model_id)
            path = Path(row["path"])
            if not path.is_file():
                raise ModelValidationError(f"Model file is missing: {path}")
            validation = validate_gguf_file(path)
            if not validation["valid"] and not force:
                raise ModelValidationError("Model failed validation: " + "; ".join(validation["errors"]))
            meta = validation["summary"]
            with self._lock:
                row["validation"] = validation
                row["metadata"] = meta
                row["size_bytes"] = path.stat().st_size
            if self._loaded and self._loaded["model_id"] == model_id:
                return {"already_loaded": True, "loaded": self._loaded_public()}

            resources = read_resources()
            requested_ctx = int(n_ctx or self.default_ctx)
            model_max_ctx = int(meta.get("context_length") or requested_ctx)
            requested_ctx = min(requested_ctx, model_max_ctx)
            batch = int(n_batch or min(128, requested_ctx))
            dims = {
                "n_layer": meta.get("block_count"),
                "n_embd": meta.get("embedding_length"),
                "n_head": meta.get("head_count"),
                "n_head_kv": meta.get("head_count_kv"),
            }
            fit = self.estimator.fit(
                row["size_bytes"], dims=dims, requested_ctx=requested_ctx, n_batch=batch,
                available_bytes=resources["memory"]["available_bytes"],
                total_bytes=resources["memory"]["total_bytes"], model_max_ctx=model_max_ctx,
                hot_thermal=resources["thermal"]["state"] == "hot",
            )
            if not fit["fits"] and not force:
                message = (
                    f"Insufficient memory for {row['display_name']}: estimated {fit['total_bytes'] // (1024*1024)} MiB "
                    f"needed, {fit['usable_after_reserve_bytes'] // (1024*1024)} MiB usable after reserve."
                )
                self._record_error("insufficient_memory", message, model_id=model_id, estimate=fit)
                raise InsufficientMemoryError(message, fit)

            status = self.backend.status()
            if not status.available:
                message = f"Inference backend unavailable: {status.detail}"
                self._record_error("backend_unavailable", message)
                raise InferenceError(message)
            notes = list(fit["notes"])
            threads = int(n_threads or choose_threads(resources))
            threads = max(1, min(threads, resources["cpu_count"]))
            gpu_layers = int(n_gpu_layers or 0)
            if gpu_layers != 0 and not status.supports_gpu_offload:
                notes.append("Vulkan/GPU offload is not enabled in this build; using CPU inference.")
                gpu_layers = 0

            previous = self._loaded_public()
            self._free_loaded()
            rss_before = process_rss_bytes()
            started = time.perf_counter()
            try:
                handle = self.backend.load(str(path), n_gpu_layers=gpu_layers)
            except (ModelLoadError, NativeLibraryError, OSError) as exc:
                message = f"llama.cpp failed to load {path.name}: {exc}"
                self._record_error("model_load_failed", message, model_id=model_id)
                raise ModelLoadError(message) from exc
            load_seconds = round(time.perf_counter() - started, 3)
            try:
                info = self.backend.info(handle)
            except Exception:
                self.backend.unload(handle)
                raise
            rss_after = process_rss_bytes()
            self._handle = handle
            self._loaded = {
                "model_id": model_id,
                "display_name": row["display_name"],
                "path": str(path),
                "n_ctx": fit["n_ctx"],
                "n_batch": fit["n_batch"],
                "n_threads": threads,
                "n_gpu_layers": gpu_layers,
                "load_seconds": load_seconds,
                "loaded_at": int(time.time()),
                "estimate": fit,
                "rss_before_bytes": rss_before,
                "rss_after_bytes": rss_after,
                "chat_template": info.chat_template,
                "llama_cpp_info": {
                    "version": info.llama_cpp_version,
                    "description": info.description,
                    "n_params": info.n_params,
                    "size_bytes": info.size_bytes,
                    "file_type": info.file_type,
                    "n_ctx_train": info.n_ctx_train,
                    "n_embd": info.n_embd,
                    "n_layer": info.n_layer,
                    "n_head": info.n_head,
                    "n_head_kv": info.n_head_kv,
                    "n_vocab": info.n_vocab,
                    "has_encoder": info.has_encoder,
                    "is_recurrent": info.is_recurrent,
                },
                "notes": notes,
                "switched_from": previous["model_id"] if previous else None,
            }
            row["native_info"] = self._loaded["llama_cpp_info"]
            self._save_registry()
            return {"already_loaded": False, "loaded": self._loaded_public()}

    def unload_model(self) -> dict[str, Any]:
        with self._lock:
            if self._gate.active:
                raise ModelBusyError("Cannot unload the model while a generation is running")
            if not self._loaded:
                return {"unloaded": False, "loaded": None}
            model_id = self._loaded["model_id"]
            self._free_loaded()
            return {"unloaded": True, "model_id": model_id, "loaded": None}

    def switch_model(self, model_id: str, **params: Any) -> dict[str, Any]:
        return self.load_model(model_id, **params)

    def delete_model(self, model_id: str, *, delete_file: bool = False) -> dict[str, Any]:
        with self._lock:
            row = self._require(model_id)
            if self._loaded and self._loaded["model_id"] == model_id:
                if self._gate.active:
                    raise ModelBusyError("Cannot delete the loaded model during generation")
                self._free_loaded()
            path = Path(row["path"])
            file_deleted = False
            if delete_file:
                if not self._is_within_allowed(path):
                    raise ModelImportError("Refusing to delete a model outside allowed model directories")
                if path.is_file() and path.suffix.lower() == ".gguf":
                    path.unlink()
                    file_deleted = True
            self._registry.pop(model_id, None)
            self._save_registry()
            return {"deleted": model_id, "file_deleted": file_deleted}

    # ------------------------------------------------------------------ generation
    @staticmethod
    def _normalize_messages(messages: list[dict[str, Any]]) -> list[dict[str, str]]:
        if not isinstance(messages, list) or not messages:
            raise GenerationError("messages must be a non-empty list")
        if len(messages) > 64:
            raise GenerationError("Too many messages")
        clean: list[dict[str, str]] = []
        for item in messages:
            if not isinstance(item, dict):
                raise GenerationError("Each message must be an object")
            role = str(item.get("role", "")).strip().lower()
            content = item.get("content")
            if role not in ("system", "user", "assistant", "tool"):
                raise GenerationError(f"Unsupported message role: {role!r}")
            if not isinstance(content, str):
                raise GenerationError("Message content must be a string")
            if len(content) > 32000:
                raise GenerationError("Message content is too long")
            clean.append({"role": role, "content": content})
        return clean

    def _format_chat(self, messages: list[dict[str, str]]) -> tuple[str, str]:
        loaded = self._loaded or {}
        template = loaded.get("chat_template")
        if template:
            try:
                return self.backend.apply_chat_template(template, messages, True), "model_template"
            except Exception:
                pass
        parts = [f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages]
        parts.append("<|im_start|>assistant\n")
        return "".join(parts), "chatml_fallback"

    def generate(
        self,
        *,
        messages: list[dict[str, Any]] | None = None,
        prompt: str | None = None,
        max_tokens: int = 256,
        temperature: float = 0.2,
        top_p: float = 0.9,
        top_k: int = 40,
        seed: int | None = None,
        cancel_event: threading.Event | None = None,
        on_token: Callable[[str], None] | None = None,
        timeout_seconds: float | None = None,
        bypass_planner_bounds: bool = False,
    ) -> dict[str, Any]:
        """Run one generation. `bypass_planner_bounds` allows internal callers (planner) to pick
        their own token budgets; HTTP callers are bounded by the API model."""
        del bypass_planner_bounds
        with self._lock:
            if not self._loaded or self._handle is None:
                raise NoModelLoadedError("No model is loaded. Load a GGUF model first.")
            loaded = dict(self._loaded)
            handle = self._handle
        if not self._gate.try_acquire():
            raise GenerationBusyError("Another generation is already running")
        if cancel_event is None:
            cancel_event = threading.Event()
        with self._state_lock:
            self._active_cancel = cancel_event
        try:
            if messages is not None:
                clean = self._normalize_messages(messages)
                prompt_text, prompt_source = self._format_chat(clean)
            elif isinstance(prompt, str) and prompt.strip():
                prompt_text, prompt_source = prompt, "raw_prompt"
            else:
                raise GenerationError("Provide messages or a prompt")

            max_tokens = max(1, min(int(max_tokens), max(1, loaded["n_ctx"] - 64)))
            temperature = float(temperature)
            top_p = float(top_p)
            top_k = int(top_k)
            if not (0.0 <= temperature <= 2.0):
                raise GenerationError("temperature must be between 0 and 2")
            if not (0.0 < top_p <= 1.0):
                raise GenerationError("top_p must be in (0, 1]")
            if not (0 <= top_k <= 200):
                raise GenerationError("top_k must be between 0 and 200")
            timeout = float(timeout_seconds or os.environ.get("JARVIS_GENERATION_TIMEOUT", "900"))
            seed_value = int(seed if seed is not None else int(time.time() * 1000) & 0x7FFFFFFF) & 0xFFFFFFFF
            started = time.perf_counter()
            result = self.backend.generate(
                handle, prompt_text,
                n_ctx=int(loaded["n_ctx"]), n_threads=int(loaded["n_threads"]), n_predict=max_tokens,
                n_batch=int(loaded["n_batch"]), temperature=temperature, top_p=top_p, top_k=top_k,
                seed=seed_value, on_token=on_token, cancel_event=cancel_event,
                deadline_monotonic=time.monotonic() + timeout,
            )
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            record = {
                "model_id": loaded["model_id"],
                "prompt_source": prompt_source,
                "prompt_tokens": result.prompt_tokens,
                "generated_tokens": result.generated_tokens,
                "tokens_per_second": round(result.tokens_per_second, 3),
                "elapsed_ms": elapsed_ms,
                "cancelled": result.cancelled,
                "finish_reason": result.finish_reason,
                "at": int(time.time()),
            }
            with self._state_lock:
                self._last_generation = record
            return {"text": result.text, "cancelled": result.cancelled, "finish_reason": result.finish_reason, **{k: v for k, v in record.items() if k not in ("cancelled", "finish_reason")}}
        except GenerationError as exc:
            self._record_error("generation_failed", str(exc))
            raise
        finally:
            with self._state_lock:
                if self._active_cancel is cancel_event:
                    self._active_cancel = None
            self._gate.release()

    def request_cancel(self) -> bool:
        """Ask the currently running generation (if any) to stop at the next token check."""
        with self._state_lock:
            if self._active_cancel is None:
                return False
            self._active_cancel.set()
            return True

    def is_available(self) -> bool:
        with self._lock:
            return self._handle is not None and self._loaded is not None

    def loaded_model_id(self) -> str | None:
        with self._lock:
            return self._loaded["model_id"] if self._loaded else None

    def status(self) -> dict[str, Any]:
        backend: BackendStatus = self.backend.status()
        with self._lock:
            loaded = self._loaded_public()
            model_count = len(self._registry)
            recent_errors = list(self._recent_errors[-10:])
        with self._state_lock:
            last_generation = dict(self._last_generation) if self._last_generation else None
        return {
            "backend": {
                "name": backend.name,
                "available": backend.available,
                "version": backend.version,
                "supports_gpu_offload": backend.supports_gpu_offload,
                "detail": backend.detail,
                "acceleration": "cpu" if not self._loaded or not self._loaded.get("n_gpu_layers") else "gpu_offload",
            },
            "loaded": loaded,
            "generation_active": self._gate.active,
            "last_generation": last_generation,
            "model_count": model_count,
            "models_dir": str(self.models_dir),
            "search_dirs": [str(d) for d in self.search_dirs],
            "default_ctx": self.default_ctx,
            "recent_errors": recent_errors,
            "resources": read_resources(),
        }
