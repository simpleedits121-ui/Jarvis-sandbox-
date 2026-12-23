"""Resource-aware helpers for the local inference engine.

All figures are estimates derived from GGUF metadata and /proc where available; they are used to
make loading decisions, not as guarantees. Real memory use is measured again after loading.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any


def _read_meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                try:
                    info[parts[0][:-1]] = int(parts[1]) * 1024  # kB -> bytes
                except ValueError:
                    continue
    except OSError:
        pass
    return info


def _read_thermal() -> dict[str, Any]:
    zones: list[float] = []
    for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        try:
            raw = (zone / "temp").read_text().strip()
            temp = float(raw)
            if temp > 1000:
                temp /= 1000.0
            if 0 < temp < 200:
                zones.append(round(temp, 1))
        except (OSError, ValueError):
            continue
    max_temp = max(zones) if zones else None
    state = "unknown"
    if max_temp is not None:
        state = "normal" if max_temp < 60 else ("warm" if max_temp < 70 else "hot")
    return {"celsius": zones, "max_celsius": max_temp, "state": state}


def read_resources() -> dict[str, Any]:
    mem = _read_meminfo()
    total = mem.get("MemTotal", 0)
    available = mem.get("MemAvailable", mem.get("MemFree", 0))
    swap_total = mem.get("SwapTotal", 0)
    swap_free = mem.get("SwapFree", 0)
    try:
        load = [float(x) for x in Path("/proc/loadavg").read_text().split()[:3]]
    except (OSError, ValueError):
        load = []
    return {
        "memory": {
            "total_bytes": total,
            "available_bytes": available,
            "used_bytes": max(0, total - available),
            "swap_total_bytes": swap_total,
            "swap_free_bytes": swap_free,
            "available_ratio": round(available / total, 3) if total else None,
        },
        "cpu_count": os.cpu_count() or 1,
        "load_average": load,
        "thermal": _read_thermal(),
        "measured_at": int(time.time()),
    }


def process_rss_bytes() -> int | None:
    try:
        pages = int(Path("/proc/self/statm").read_text().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


def choose_threads(resources: dict[str, Any] | None = None) -> int:
    res = resources or read_resources()
    cpus = int(res.get("cpu_count") or 1)
    # Leave headroom for Android UI and the worker event loop.
    if cpus <= 2:
        return max(1, cpus)
    return max(2, min(6, cpus - 1))


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


class MemoryEstimator:
    """Conservative heuristic for model + KV cache + compute buffers."""

    # Heuristic tuned against llama.cpp CPU runs of small (0.5B-3B) transformer models.
    COMPUTE_BYTES_PER_BATCH_TOKEN_EMBD = 40  # bytes per (batch token * embedding dimension)
    FIXED_OVERHEAD_BYTES = 48 * 1024 * 1024

    def __init__(self, reserve_ratio: float = 0.18):
        self.reserve_ratio = reserve_ratio

    def estimate(
        self,
        weights_bytes: int,
        *,
        n_ctx: int,
        n_batch: int,
        n_layer: int | None,
        n_embd: int | None,
        n_head: int | None,
        n_head_kv: int | None,
    ) -> dict[str, Any]:
        layers = int(n_layer or 0)
        embd = int(n_embd or 0)
        heads = int(n_head or 0)
        heads_kv = int(n_head_kv or heads or 0)
        head_dim = (embd // heads) if heads else 0
        # K and V caches stored as f16 (2 bytes) per layer, position, key/value head and head dim.
        kv_bytes = 2 * 2 * layers * max(1, n_ctx) * max(1, heads_kv) * max(1, head_dim) if layers and embd else int(n_ctx * 256 * 1024)
        compute_bytes = self.FIXED_OVERHEAD_BYTES + max(1, n_batch) * max(1, embd) * self.COMPUTE_BYTES_PER_BATCH_TOKEN_EMBD
        total = weights_bytes + kv_bytes + compute_bytes
        return {
            "weights_bytes": weights_bytes,
            "kv_cache_bytes": kv_bytes,
            "compute_buffer_bytes": compute_bytes,
            "fixed_overhead_bytes": self.FIXED_OVERHEAD_BYTES,
            "total_bytes": total,
            "n_ctx": n_ctx,
            "n_batch": n_batch,
            "method": "heuristic_from_gguf_metadata",
        }

    def fit(
        self,
        weights_bytes: int,
        *,
        dims: dict[str, int | None],
        requested_ctx: int,
        n_batch: int,
        available_bytes: int,
        total_bytes: int,
        min_ctx: int = 512,
        model_max_ctx: int | None = None,
        hot_thermal: bool = False,
    ) -> dict[str, Any]:
        """Choose a context size that fits the available memory. Returns estimate + decision."""
        notes: list[str] = []
        if total_bytes <= 0:
            raise ValueError("Total memory is unknown")
        usable = int(available_bytes * (1.0 - self.reserve_ratio))
        if hot_thermal:
            usable = int(usable * 0.9)
            notes.append("Device is warm; keeping extra memory headroom.")
        max_ctx = int(model_max_ctx or requested_ctx)
        ctx = _clamp(int(requested_ctx), min_ctx, max_ctx)
        if n_batch > ctx:
            n_batch = max(64, min(n_batch, ctx))
        estimate = self.estimate(weights_bytes, n_ctx=ctx, n_batch=n_batch, **dims)
        while estimate["total_bytes"] > usable and ctx > min_ctx:
            new_ctx = max(min_ctx, ctx // 2)
            if new_ctx == ctx:
                break
            notes.append(f"Reduced context from {ctx} to {new_ctx} to fit available memory.")
            ctx = new_ctx
            if n_batch > ctx:
                n_batch = max(64, min(n_batch, ctx))
            estimate = self.estimate(weights_bytes, n_ctx=ctx, n_batch=n_batch, **dims)
        fits = estimate["total_bytes"] <= usable
        return {
            **estimate,
            "n_ctx": ctx,
            "n_batch": n_batch,
            "available_bytes": available_bytes,
            "usable_after_reserve_bytes": usable,
            "reserve_ratio": self.reserve_ratio,
            "fits": fits,
            "notes": notes,
            "thermal_limited": hot_thermal,
        }


class GenerationGate:
    """Single-generation gate so memory and CPU are not oversubscribed."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = False

    def try_acquire(self) -> bool:
        with self._lock:
            if self._active:
                return False
            self._active = True
            return True

    def release(self) -> None:
        with self._lock:
            self._active = False

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active
