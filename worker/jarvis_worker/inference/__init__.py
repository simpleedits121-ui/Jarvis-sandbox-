"""Local GGUF inference foundation for the JARVIS worker."""
from .backend import BackendStatus, InferenceBackend, LlamaCppBackend
from .manager import (
    GenerationBusyError, InferenceError, InferenceManager, InsufficientMemoryError, ModelBusyError,
    ModelImportError, ModelNotFoundError, ModelValidationError, NoModelLoadedError,
)
from .native import NativeLibraryError

__all__ = [
    "BackendStatus", "InferenceBackend", "LlamaCppBackend", "InferenceManager",
    "InferenceError", "ModelNotFoundError", "ModelValidationError", "ModelImportError",
    "ModelBusyError", "NoModelLoadedError", "GenerationBusyError", "InsufficientMemoryError",
    "NativeLibraryError",
]
