"""ctypes binding to the JARVIS llama.cpp shim (native/llama/libjarvis_llama.so)."""
from __future__ import annotations

import ctypes
import json
import os
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_PIECE_CB = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
_ABORT_CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p)


class NativeLibraryError(RuntimeError):
    pass


class ModelLoadError(RuntimeError):
    pass


class GenerationError(RuntimeError):
    pass


class GenerationCancelled(RuntimeError):
    pass


@dataclass
class NativeModelInfo:
    llama_cpp_version: str = ""
    description: str = ""
    size_bytes: int = 0
    n_params: int = 0
    file_type: int = -1
    n_ctx_train: int = 0
    n_embd: int = 0
    n_layer: int = 0
    n_head: int = 0
    n_head_kv: int = 0
    n_vocab: int = 0
    has_encoder: bool = False
    has_decoder: bool = False
    is_recurrent: bool = False
    supports_gpu_offload: bool = False
    chat_template: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class NativeGenerationResult:
    text: str
    prompt_tokens: int
    generated_tokens: int
    tokens_per_second: float
    cancelled: bool = False
    finish_reason: str = "stop"


def native_library_dir() -> Path:
    override = os.environ.get("JARVIS_LLAMA_LIB")
    if override:
        p = Path(override)
        return p if p.is_dir() else p.parent
    return Path(__file__).resolve().parent.parent.parent / "native" / "llama"


def _preload_cxx() -> None:
    """Termux links llama.cpp against libc++_shared.so; make sure the loader can find it."""
    for candidate in (
        Path(sys.prefix) / "lib" / "libc++_shared.so",
        Path("/data/data/com.termux/files/usr/lib/libc++_shared.so"),
    ):
        if candidate.is_file():
            try:
                ctypes.CDLL(str(candidate), mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass
            return


class NativeLlama:
    """Singleton wrapper; loading the shared library is process-global."""

    _instance: "NativeLlama | None" = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self._lib: ctypes.CDLL | None = None
        self._bind()

    @classmethod
    def instance(cls) -> "NativeLlama":
        with cls._instance_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _bind(self) -> None:
        lib_dir = native_library_dir()
        lib_path = Path(os.environ.get("JARVIS_LLAMA_LIB", "")) if os.environ.get("JARVIS_LLAMA_LIB", "").endswith((".so", ".so.1")) else None
        if lib_path is None:
            _preload_cxx()
            lib_path = lib_dir / "libjarvis_llama.so"
        if not lib_path.is_file():
            raise NativeLibraryError(
                f"Native inference library not found at {lib_path}. Run worker/native/build_native.sh."
            )
        try:
            lib = ctypes.CDLL(str(lib_path))
        except OSError as exc:
            raise NativeLibraryError(f"Could not load native inference library: {exc}") from exc

        lib.jl_version.restype = ctypes.c_char_p
        lib.jl_version.argtypes = []
        lib.jl_backend_init.restype = None
        lib.jl_backend_init.argtypes = []
        lib.jl_supports_gpu_offload.restype = ctypes.c_int
        lib.jl_supports_gpu_offload.argtypes = []
        lib.jl_model_load.restype = ctypes.c_void_p
        lib.jl_model_load.argtypes = [ctypes.c_char_p, ctypes.c_int]
        lib.jl_model_free.restype = None
        lib.jl_model_free.argtypes = [ctypes.c_void_p]
        lib.jl_model_info_json.restype = ctypes.c_int
        lib.jl_model_info_json.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        lib.jl_apply_chat_template.restype = ctypes.c_int
        lib.jl_apply_chat_template.argtypes = [
            ctypes.c_char_p, ctypes.POINTER(ctypes.c_char_p), ctypes.POINTER(ctypes.c_char_p),
            ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
        ]
        lib.jl_generate.restype = ctypes.c_int
        lib.jl_generate.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_float, ctypes.c_float, ctypes.c_int, ctypes.c_uint,
            _PIECE_CB, ctypes.c_void_p, _ABORT_CB, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_double),
            ctypes.c_void_p, ctypes.c_int,
        ]
        self._lib = lib
        lib.jl_backend_init()

    @property
    def lib(self) -> ctypes.CDLL:
        if self._lib is None:
            raise NativeLibraryError("Native library is not initialized")
        return self._lib

    def version(self) -> str:
        value = self.lib.jl_version()
        return value.decode("utf-8", "replace") if value else "unknown"

    def supports_gpu_offload(self) -> bool:
        return bool(self.lib.jl_supports_gpu_offload())

    def model_load(self, path: str, n_gpu_layers: int = 0) -> int:
        handle = self.lib.jl_model_load(str(path).encode("utf-8"), int(n_gpu_layers))
        if not handle:
            raise ModelLoadError(
                "llama.cpp could not load this model. It may be corrupt, use an unsupported architecture, "
                "be quantised in an incompatible format, or the device may be out of memory."
            )
        return int(handle)

    def model_free(self, handle: int) -> None:
        if handle:
            self.lib.jl_model_free(ctypes.c_void_p(handle))

    def model_info(self, handle: int) -> NativeModelInfo:
        size = 1 << 20
        buf = ctypes.create_string_buffer(size)
        written = self.lib.jl_model_info_json(ctypes.c_void_p(handle), buf, size)
        if written < 0:
            raise GenerationError("Could not read model metadata from llama.cpp")
        raw = json.loads(buf.value.decode("utf-8", "replace"))
        info = NativeModelInfo(
            llama_cpp_version=str(raw.get("llama_cpp_version") or ""),
            description=str(raw.get("description") or ""),
            size_bytes=int(raw.get("size_bytes") or 0),
            n_params=int(raw.get("n_params") or 0),
            file_type=int(raw.get("file_type") if raw.get("file_type") is not None else -1),
            n_ctx_train=int(raw.get("n_ctx_train") or 0),
            n_embd=int(raw.get("n_embd") or 0),
            n_layer=int(raw.get("n_layer") or 0),
            n_head=int(raw.get("n_head") or 0),
            n_head_kv=int(raw.get("n_head_kv") or 0),
            n_vocab=int(raw.get("n_vocab") or 0),
            has_encoder=bool(raw.get("has_encoder")),
            has_decoder=bool(raw.get("has_decoder")),
            is_recurrent=bool(raw.get("is_recurrent")),
            supports_gpu_offload=bool(raw.get("supports_gpu_offload")),
            chat_template=raw.get("chat_template") or None,
        )
        return info

    def apply_chat_template(self, template: str | None, messages: list[dict[str, str]], add_assistant: bool = True) -> str:
        roles = [str(m.get("role", "user")).encode("utf-8") for m in messages]
        contents = [str(m.get("content", "")).encode("utf-8") for m in messages]
        role_arr = (ctypes.c_char_p * len(roles))(*roles) if roles else None
        content_arr = (ctypes.c_char_p * len(contents))(*contents) if contents else None
        tmpl = template.encode("utf-8") if template else None
        size = max(4096, sum(len(c) for c in contents) + 2048 * len(messages) + 2048)
        for _ in range(3):
            out = ctypes.create_string_buffer(size)
            n = self.lib.jl_apply_chat_template(
                tmpl, role_arr, content_arr, len(messages), 1 if add_assistant else 0, out, size
            )
            if n < 0:
                raise GenerationError("Chat template could not be applied")
            if n < size:
                return out.value.decode("utf-8", "replace")
            size = n + 256
        raise GenerationError("Chat template output exceeded expected size")

    def generate(
        self,
        handle: int,
        prompt: str,
        *,
        n_ctx: int,
        n_threads: int,
        n_predict: int,
        n_batch: int = 128,
        temperature: float = 0.2,
        top_p: float = 0.9,
        top_k: int = 40,
        seed: int = 0,
        on_token: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
        deadline_monotonic: float | None = None,
    ) -> NativeGenerationResult:
        pieces: list[str] = []
        callback_error: list[BaseException] = []

        def _on_piece(piece_ptr: int, length: int, _user: int) -> None:
            if length <= 0 or not piece_ptr:
                return
            try:
                piece = ctypes.string_at(piece_ptr, length).decode("utf-8", "replace")
                pieces.append(piece)
                if on_token is not None:
                    on_token(piece)
            except BaseException as exc:  # never let a Python exception unwind through C
                callback_error.append(exc)

        def _should_abort(_user: int) -> int:
            if cancel_event is not None and cancel_event.is_set():
                return 1
            if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
                return 1
            return 0

        piece_cb = _PIECE_CB(_on_piece)
        abort_cb = _ABORT_CB(_should_abort)
        out_prompt = ctypes.c_int(0)
        out_gen = ctypes.c_int(0)
        out_tps = ctypes.c_double(0.0)
        err = ctypes.create_string_buffer(1024)
        prompt_bytes = prompt.encode("utf-8")
        rc = self.lib.jl_generate(
            ctypes.c_void_p(handle), prompt_bytes, int(n_ctx), int(n_threads), int(n_predict), int(n_batch),
            float(temperature), float(top_p), int(top_k), int(seed) & 0xFFFFFFFF,
            piece_cb, None, abort_cb, None,
            ctypes.byref(out_prompt), ctypes.byref(out_gen), ctypes.byref(out_tps), err, len(err),
        )
        if callback_error:
            raise GenerationError(f"token callback failed: {callback_error[0]}")
        message = err.value.decode("utf-8", "replace") if err.value else ""
        if rc < 0:
            raise GenerationError(message or f"generation failed (code {rc})")
        return NativeGenerationResult(
            text="".join(pieces),
            prompt_tokens=int(out_prompt.value),
            generated_tokens=int(out_gen.value),
            tokens_per_second=float(out_tps.value),
            cancelled=(rc == 1),
            finish_reason="cancelled" if rc == 1 else ("length" if int(out_gen.value) >= n_predict else "stop"),
        )
