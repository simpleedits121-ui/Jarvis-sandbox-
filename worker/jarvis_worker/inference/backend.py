"""Inference backend abstraction. The manager only talks to this interface, so another compatible
backend (for example a future Vulkan or remote-loopback runtime) can be registered without
rewriting the model manager, swarm or HTTP layer."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Callable

from .native import NativeGenerationResult, NativeLlama, NativeLibraryError, NativeModelInfo


@dataclass
class BackendStatus:
    name: str
    available: bool
    version: str
    supports_gpu_offload: bool
    detail: str = ""


class InferenceBackend(ABC):
    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def status(self) -> BackendStatus: ...

    @abstractmethod
    def load(self, path: str, *, n_gpu_layers: int = 0) -> int: ...

    @abstractmethod
    def unload(self, handle: int) -> None: ...

    @abstractmethod
    def info(self, handle: int) -> NativeModelInfo: ...

    @abstractmethod
    def apply_chat_template(self, template: str | None, messages: list[dict[str, str]], add_assistant: bool = True) -> str: ...

    @abstractmethod
    def generate(self, handle: int, prompt: str, **kwargs: Any) -> NativeGenerationResult: ...


class LlamaCppBackend(InferenceBackend):
    """GGUF inference through llama.cpp (CPU; optional GPU layers when the build supports it)."""

    name = "llama.cpp"

    def __init__(self) -> None:
        self._native: NativeLlama | None = None
        self._init_error: str | None = None
        try:
            self._native = NativeLlama.instance()
        except NativeLibraryError as exc:
            self._init_error = str(exc)

    @property
    def native(self) -> NativeLlama:
        if self._native is None:
            raise NativeLibraryError(self._init_error or "llama.cpp native library unavailable")
        return self._native

    def status(self) -> BackendStatus:
        if self._native is None:
            return BackendStatus(self.name, False, "unavailable", False, self._init_error or "")
        return BackendStatus(self.name, True, self._native.version(), self._native.supports_gpu_offload(), "native shared library loaded")

    def load(self, path: str, *, n_gpu_layers: int = 0) -> int:
        return self.native.model_load(path, n_gpu_layers)

    def unload(self, handle: int) -> None:
        self.native.model_free(handle)

    def info(self, handle: int) -> NativeModelInfo:
        return self.native.model_info(handle)

    def apply_chat_template(self, template: str | None, messages: list[dict[str, str]], add_assistant: bool = True) -> str:
        return self.native.apply_chat_template(template, messages, add_assistant)

    def generate(self, handle: int, prompt: str, **kwargs: Any) -> NativeGenerationResult:
        return self.native.generate(handle, prompt, **kwargs)
