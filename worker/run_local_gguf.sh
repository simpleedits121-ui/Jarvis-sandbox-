#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

fail() {
    printf 'JARVIS local model: %s\n' "$1" >&2
    exit 2
}

MODEL_PATH="${JARVIS_GGUF_MODEL:-}"
[[ -n "$MODEL_PATH" ]] || fail 'set JARVIS_GGUF_MODEL to a readable .gguf file.'
[[ -f "$MODEL_PATH" && -r "$MODEL_PATH" ]] || fail 'model file is missing or unreadable.'
case "$MODEL_PATH" in
    *.gguf) ;;
    *) fail 'model path must end in .gguf.' ;;
esac

SERVER_BIN="${JARVIS_LLAMA_SERVER_BIN:-llama-server}"
if [[ "$SERVER_BIN" == */* ]]; then
    [[ -x "$SERVER_BIN" ]] || fail 'configured llama-server executable is not executable.'
else
    command -v "$SERVER_BIN" >/dev/null 2>&1 || fail 'llama-server is not installed or not on PATH.'
fi

integer_in_range() {
    local value="$1" minimum="$2" maximum="$3" name="$4"
    [[ "$value" =~ ^[0-9]{1,6}$ ]] || fail "$name must be an integer."
    (( 10#$value >= minimum && 10#$value <= maximum )) || fail "$name must be between $minimum and $maximum."
}

PORT="${JARVIS_LLAMA_PORT:-8080}"
CONTEXT="${JARVIS_LLAMA_CONTEXT:-2048}"
THREADS="${JARVIS_LLAMA_THREADS:-$(nproc 2>/dev/null || printf '2')}"
if [[ "$THREADS" =~ ^[0-9]+$ ]] && (( THREADS > 4 )); then
    THREADS=4
fi
integer_in_range "$PORT" 1 65535 JARVIS_LLAMA_PORT
integer_in_range "$CONTEXT" 512 8192 JARVIS_LLAMA_CONTEXT
integer_in_range "$THREADS" 1 8 JARVIS_LLAMA_THREADS

MEMINFO_PATH="${JARVIS_MEMINFO_PATH:-/proc/meminfo}"
AVAILABLE_KIB="$(awk '$1 == "MemAvailable:" { print $2; exit }' "$MEMINFO_PATH" 2>/dev/null || true)"
[[ "$AVAILABLE_KIB" =~ ^[0-9]+$ ]] || fail 'cannot read available memory from /proc/meminfo.'
MODEL_BYTES="$(stat -c '%s' "$MODEL_PATH" 2>/dev/null)" || fail 'cannot read model file size.'
(( MODEL_BYTES > 0 )) || fail 'model file is empty.'
MODEL_KIB=$(( (MODEL_BYTES + 1023) / 1024 ))
MINIMUM_KIB=$(( MODEL_KIB * 120 / 100 ))
if (( AVAILABLE_KIB < MINIMUM_KIB )); then
    fail "insufficient available memory (${AVAILABLE_KIB} KiB); estimated minimum is ${MINIMUM_KIB} KiB (model size plus 20%)."
fi

printf 'Starting local GGUF inference on 127.0.0.1:%s (context=%s, threads=%s).\n' "$PORT" "$CONTEXT" "$THREADS"
printf 'If model discovery succeeds, select its reported ID in JARVIS Agent settings.\n'
exec "$SERVER_BIN" -m "$MODEL_PATH" --host 127.0.0.1 --port "$PORT" --ctx-size "$CONTEXT" --threads "$THREADS" --parallel 1 --poll 0 --n-gpu-layers 0
