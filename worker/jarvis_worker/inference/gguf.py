"""Lightweight GGUF header/metadata reader used for model validation and memory estimates.

It only parses the metadata section (never loads tensor data) so it is cheap and safe to call
on multi-gigabyte model files. Deep compatibility checking is performed when llama.cpp loads
the model.
"""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, BinaryIO

GGUF_MAGIC = b"GGUF"
SUPPORTED_VERSIONS = (2, 3)

_GGUF_TYPES = {
    0: ("B", 1),   # uint8
    1: ("b", 1),   # int8
    2: ("H", 2),   # uint16
    3: ("h", 2),   # int16
    4: ("I", 4),   # uint32
    5: ("i", 4),   # int32
    6: ("f", 4),   # float32
    7: ("?", 1),   # bool
    10: ("Q", 8),  # uint64
    11: ("q", 8),  # int64
    12: ("d", 8),  # float64
}

# GGUF file types with human-readable quantisation labels. llama.cpp compatibility is decided at load time.
FILE_TYPES = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1",
    10: "Q2_K", 11: "Q3_K_S", 12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M",
    16: "Q5_K_S", 17: "Q5_K_M", 18: "Q6_K", 19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S",
    22: "IQ3_XS", 23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL", 26: "IQ3_S", 27: "IQ3_M",
    28: "IQ2_S", 29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16",
}

MAX_STRING_BYTES = 8 * 1024 * 1024
MAX_ARRAY_ITEMS = 200_000


class GgufFormatError(ValueError):
    """The file is not a readable GGUF v2/v3 container."""


class _Reader:
    def __init__(self, stream: BinaryIO, size: int):
        self.stream = stream
        self.size = size

    def read(self, n: int) -> bytes:
        if n < 0 or self.stream.tell() + n > self.size:
            raise GgufFormatError("Unexpected end of file inside GGUF metadata")
        data = self.stream.read(n)
        if len(data) != n:
            raise GgufFormatError("Truncated GGUF file")
        return data

    def unpack(self, fmt: str) -> Any:
        size = struct.calcsize("<" + fmt)
        return struct.unpack("<" + fmt, self.read(size))[0]

    def string(self) -> str:
        length = self.unpack("Q")
        if length > MAX_STRING_BYTES:
            raise GgufFormatError("GGUF string exceeds safety limit")
        return self.read(length).decode("utf-8", errors="replace")

    def skip_array(self) -> int:
        """Skip an array whose item_type has not been read yet."""
        item_type = self.unpack("I")
        return self.skip_array_body(item_type)

    def skip_array_body(self, item_type: int) -> int:
        """Skip an array body (item count + items) after item_type was already read."""
        count = self.unpack("Q")
        if item_type == 8:
            for _ in range(count):
                length = self.unpack("Q")
                self.read(length) if length < 4096 else self._seek(length)
            return count
        if item_type in _GGUF_TYPES:
            fmt, width = _GGUF_TYPES[item_type]
            total = count * width
            if self.stream.tell() + total > self.size:
                raise GgufFormatError("Truncated GGUF array")
            self.stream.seek(total, 1)
            return count
        if item_type == 9:
            for _ in range(count):
                self.skip_array()
            return count
        raise GgufFormatError(f"Unknown GGUF array item type {item_type}")

    def _seek(self, n: int) -> None:
        if n < 0 or self.stream.tell() + n > self.size:
            raise GgufFormatError("Unexpected end of file inside GGUF metadata")
        self.stream.seek(n, 1)

    def value(self, vtype: int, *, depth: int = 0, collect: bool = True) -> Any:
        if vtype in _GGUF_TYPES:
            fmt, _ = _GGUF_TYPES[vtype]
            return self.unpack(fmt)
        if vtype == 8:
            return self.string()
        if vtype == 9:
            if depth > 4:
                raise GgufFormatError("GGUF arrays nested too deeply")
            item_type = self.unpack("I")
            count = self.unpack("Q")
            if count > MAX_ARRAY_ITEMS and not collect:
                # Skipping a huge scalar array without reading every element.
                if item_type in _GGUF_TYPES:
                    total = count * _GGUF_TYPES[item_type][1]
                    if self.stream.tell() + total > self.size:
                        raise GgufFormatError("Truncated GGUF array")
                    self.stream.seek(total, 1)
                    return {"__array_len__": count, "__items__": None}
                raise GgufFormatError("Unsupported large nested GGUF array")
            values = []
            limit = count if collect and count <= 256 else min(count, 16)
            for i in range(count):
                if item_type == 9:
                    item = self.value(item_type, depth=depth + 1, collect=collect and i < limit)
                elif item_type == 8:
                    s = self.string()
                    item = s if i < limit and collect else None
                elif item_type in _GGUF_TYPES:
                    fmt, _ = _GGUF_TYPES[item_type]
                    item = self.unpack(fmt)
                else:
                    raise GgufFormatError(f"Unknown GGUF array item type {item_type}")
                if collect and i < limit:
                    values.append(item)
            return {"__array_len__": count, "__items__": values if collect else None}
        raise GgufFormatError(f"Unknown GGUF metadata type {vtype}")


def read_gguf_metadata(path: str | Path, *, keep_strings: bool = False) -> dict[str, Any]:
    """Parse GGUF header, metadata key/values and tensor index from *path*.

    Raises GgufFormatError for invalid files. Tensor data is never read.
    """
    p = Path(path)
    size = p.stat().st_size
    if size < 24:
        raise GgufFormatError("File is too small to be a GGUF model")
    with p.open("rb") as stream:
        reader = _Reader(stream, size)
        magic = reader.read(4)
        if magic != GGUF_MAGIC:
            raise GgufFormatError("Not a GGUF file (bad magic)")
        version = reader.unpack("I")
        if version not in SUPPORTED_VERSIONS:
            raise GgufFormatError(f"Unsupported GGUF version {version} (expected 2 or 3)")
        tensor_count = reader.unpack("Q")
        kv_count = reader.unpack("Q")
        if tensor_count > 1_000_000 or kv_count > 1_000_000:
            raise GgufFormatError("GGUF header counts are implausible")

        metadata: dict[str, Any] = {}
        skip_keys = (
            "tokenizer.ggml.tokens", "tokenizer.ggml.merges", "tokenizer.ggml.scores",
            "tokenizer.ggml.token_type", "tokenizer.ggml.token_type_count",
        )
        for _ in range(kv_count):
            key = reader.string()
            if len(key) > 512:
                raise GgufFormatError("GGUF metadata key is too long")
            vtype = reader.unpack("I")
            if vtype == 9 and key in skip_keys:
                # Large tokenizer tables: record the length only, never decode them here.
                item_type = reader.unpack("I")
                count = reader.skip_array_body(item_type)
                metadata[key] = {"__array_len__": count}
            else:
                metadata[key] = reader.value(vtype, collect=True)

        tensors = []
        max_end = 0
        alignment = metadata.get("general.alignment", 32)
        if not isinstance(alignment, int) or alignment <= 0 or alignment > 1024 * 1024:
            alignment = 32
        for _ in range(tensor_count):
            name = reader.string()[:256]
            n_dims = reader.unpack("I")
            if n_dims > 8:
                raise GgufFormatError("Tensor has too many dimensions")
            dims = [reader.unpack("Q") for _ in range(n_dims)]
            ggml_type = reader.unpack("I")
            offset = reader.unpack("Q")
            tensors.append({"name": name, "dims": dims, "type": ggml_type, "offset": offset})
            max_end = max(max_end, offset + 1)
        header_end = stream.tell()
        data_start = (header_end + alignment - 1) // alignment * alignment
        if tensor_count and len(tensors) > 0:
            smallest = min(t["offset"] for t in tensors)
            data_start = max(data_start, (header_end + alignment - 1) // alignment * alignment + smallest)
            if data_start > size:
                raise GgufFormatError("GGUF tensor data starts beyond end of file")
        if size < header_end:
            raise GgufFormatError("GGUF header is truncated")

    meta = dict(metadata)
    if not keep_strings:
        # Token arrays are large; keep only their observed length.
        for key in list(meta):
            if key.startswith("tokenizer.ggml.") and isinstance(meta[key], dict) and "__array_len__" in meta[key]:
                meta[key] = {"__array_len__": meta[key]["__array_len__"]}
    return {
        "path": str(p),
        "size_bytes": size,
        "gguf_version": version,
        "tensor_count": tensor_count,
        "metadata_count": kv_count,
        "header_end": header_end,
        "tensors": tensors,
        "metadata": meta,
    }


def summarize_gguf(parsed: dict[str, Any]) -> dict[str, Any]:
    """Extract the model facts needed by the manager, validation and planner prompt."""
    meta = parsed.get("metadata", {})
    arch = str(meta.get("general.architecture") or "")
    file_type = meta.get("general.file_type")
    file_type = file_type if isinstance(file_type, int) else None
    tokens = meta.get("tokenizer.ggml.tokens")
    vocab_size = None
    if isinstance(tokens, dict):
        vocab_size = tokens.get("__array_len__")
    elif isinstance(tokens, list):
        vocab_size = len(tokens)

    def as_int(key: str) -> int | None:
        value = meta.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    summary = {
        "architecture": arch or None,
        "name": str(meta.get("general.name") or ""),
        "basename": str(meta.get("general.basename") or ""),
        "size_label": str(meta.get("general.size_label") or ""),
        "file_type": file_type,
        "quantization": FILE_TYPES.get(file_type, f"type_{file_type}" if file_type is not None else None),
        "context_length": as_int(f"{arch}.context_length") if arch else None,
        "block_count": as_int(f"{arch}.block_count") if arch else None,
        "embedding_length": as_int(f"{arch}.embedding_length") if arch else None,
        "feed_forward_length": as_int(f"{arch}.feed_forward_length") if arch else None,
        "head_count": as_int(f"{arch}.attention.head_count") if arch else None,
        "head_count_kv": as_int(f"{arch}.attention.head_count_kv") if arch else None,
        "vocab_size": vocab_size,
        "tokenizer_model": meta.get("tokenizer.ggml.model"),
        "has_chat_template": bool(str(meta.get("tokenizer.chat_template") or "").strip()),
        "tensor_count": parsed.get("tensor_count", 0),
        "gguf_version": parsed.get("gguf_version"),
    }
    if not summary["head_count_kv"]:
        summary["head_count_kv"] = summary["head_count"]
    return summary


def validate_gguf_file(path: str | Path) -> dict[str, Any]:
    """Validate structure and return {"valid", "errors", "warnings", "summary"} without raising."""
    errors: list[str] = []
    warnings: list[str] = []
    summary: dict[str, Any] = {}
    try:
        p = Path(path)
        if not p.is_file():
            raise GgufFormatError("Model path does not exist or is not a regular file")
        if p.suffix.lower() != ".gguf":
            warnings.append("File does not use the .gguf extension")
        parsed = read_gguf_metadata(p)
        summary = summarize_gguf(parsed)
        if parsed["size_bytes"] < 1024 * 1024:
            errors.append("File is smaller than 1 MiB and cannot contain a usable language model")
        if parsed["tensor_count"] == 0:
            errors.append("Model contains no tensors")
        if not summary.get("architecture"):
            errors.append("Missing general.architecture metadata")
        if not summary.get("context_length"):
            errors.append("Missing context length metadata for architecture")
        if not summary.get("block_count") or not summary.get("embedding_length"):
            warnings.append("Layer/embedding metadata incomplete; llama.cpp will decide compatibility at load time")
        if not summary.get("has_chat_template"):
            warnings.append("No embedded chat template; JARVIS will fall back to ChatML formatting")
        summary["llama_small_model_warning"] = None
        if parsed["size_bytes"] > 8 * 1024 ** 3:
            warnings.append("Model is larger than 8 GiB and may exceed device memory")
    except (OSError, GgufFormatError, struct.error) as exc:
        errors.append(str(exc) or type(exc).__name__)
    return {"valid": not errors, "errors": errors, "warnings": warnings, "summary": summary}
