#!/data/data/com.termux/files/usr/bin/bash
# Build the native inference libraries for JARVIS Universal AI Forge - Part 1.
#
# Outputs:
#   1. worker/native/llama/libjarvis_llama.so   shared lib + llama.cpp .so files for the Python worker
#   2. app/src/main/jniLibs/arm64-v8a/libjarvis_jni.so + libc++_shared.so for the Android app
#
# Usage (from worker/):
#   LLAMA_SRC=~/llama.cpp LLAMA_BUILD=~/llama.cpp/build LLAMA_STATIC_BUILD=~/build-llama-static \
#   ANDROID_JNI_LIBS=../app/src/main/jniLibs/arm64-v8a ./native/build_native.sh
#
# Prerequisites:
#   - llama.cpp cloned at LLAMA_SRC, built twice with CMake + clang (Android/Termux aarch64):
#       shared build: -DBUILD_SHARED_LIBS=ON -DLLAMA_CURL=OFF -DGGML_OPENMP=OFF
#       static build: -DBUILD_SHARED_LIBS=OFF -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DLLAMA_CURL=OFF -DGGML_OPENMP=OFF
#   - JDK headers (JAVA_HOME/include) for jni.h
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
WORKER="$(cd "$HERE/.." && pwd)"
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
JAVA_HOME="${JAVA_HOME:-$PREFIX/lib/jvm/java-17-openjdk}"
ANDROID_JNI_LIBS="${ANDROID_JNI_LIBS:-$WORKER/../app/src/main/jniLibs/arm64-v8a}"
LLAMA_BUILD="${LLAMA_BUILD:-$HOME/llama.cpp/build}"
LLAMA_STATIC_BUILD="${LLAMA_STATIC_BUILD:-$HOME/build-llama-static}"
LLAMA_SRC="${LLAMA_SRC:-$HOME/llama.cpp}"
CC="${CC:-$PREFIX/bin/clang}"

mkdir -p "$HERE/llama" "$ANDROID_JNI_LIBS"

echo "[1/2] Building Python worker shim (libjarvis_llama.so)..."
"$CC" -O2 -fPIC -shared -Wall -Wextra \
    -I "$LLAMA_SRC/include" -I "$LLAMA_SRC/ggml/include" \
    "$HERE/src/jarvis_llama.c" \
    -L "$LLAMA_BUILD/bin" -lllama \
    -Wl,-rpath,'$ORIGIN' -Wl,-z,max-page-size=16384 \
    -o "$HERE/llama/libjarvis_llama.so"

# Stage the shared llama.cpp/ggml libraries next to the shim unless already staged.
if [ -d "$LLAMA_BUILD/bin" ]; then
    for name in libllama.so libggml.so libggml-base.so libggml-cpu.so; do
        [ -e "$LLAMA_BUILD/bin/$name" ] && cp -fL "$LLAMA_BUILD/bin/$name" "$HERE/llama/$name"
    done
    # Preserve SONAME symlinks expected by libjarvis_llama.so.
    for pattern in "libllama.so.1 libllama.so.1.2.0" "libggml.so.1 libggml.so.1.3.0" \
                   "libggml-base.so.1 libggml-base.so.1.3.0" "libggml-cpu.so.1 libggml-cpu.so.1.3.0"; do
        set -- $pattern
        if [ -e "$HERE/llama/$2" ] || [ -e "$LLAMA_BUILD/bin/$2" ]; then
            cp -fL "$LLAMA_BUILD/bin/$2" "$HERE/llama/$2"
            ln -sf "$2" "$HERE/llama/$1"
            ln -sf "$1" "$HERE/llama/${1%.so.*}.so"
        fi
    done
fi

echo "[2/2] Building Android JNI bridge (libjarvis_jni.so, static llama.cpp)..."
STATIC_LIBS=(
    "$LLAMA_STATIC_BUILD/src/libllama.a"
    "$LLAMA_STATIC_BUILD/ggml/src/libggml.a"
    "$LLAMA_STATIC_BUILD/ggml/src/libggml-base.a"
    "$LLAMA_STATIC_BUILD/ggml/src/libggml-cpu.a"
    "$LLAMA_STATIC_BUILD/vendor/hash/libvendor-hash.a"
    "$LLAMA_STATIC_BUILD/vendor/wuffs/libvendor-wuffs.a"
)
for lib in "${STATIC_LIBS[@]}"; do
    if [ ! -f "$lib" ]; then
        echo "Missing static library: $lib" >&2
        exit 1
    fi
done

"$CC" -O2 -fPIC -shared -Wall -Wextra \
    -I "$LLAMA_SRC/include" -I "$LLAMA_SRC/ggml/include" \
    -I "$JAVA_HOME/include" -I "$JAVA_HOME/include/linux" \
    "$HERE/src/jarvis_llama.c" "$HERE/src/jarvis_jni.c" \
    -Wl,--whole-archive "${STATIC_LIBS[@]}" -Wl,--no-whole-archive \
    -L "$PREFIX/lib" -lc++_shared -lm -ldl \
    -Wl,-rpath,'$ORIGIN' -Wl,-z,max-page-size=16384 \
    -o "$ANDROID_JNI_LIBS/libjarvis_jni.so"

cp -fL "$PREFIX/lib/libc++_shared.so" "$ANDROID_JNI_LIBS/libc++_shared.so"
chmod 644 "$ANDROID_JNI_LIBS/libjarvis_jni.so" "$ANDROID_JNI_LIBS/libc++_shared.so"

echo "Built:"
ls -lh "$HERE/llama/libjarvis_llama.so" "$ANDROID_JNI_LIBS/libjarvis_jni.so" "$ANDROID_JNI_LIBS/libc++_shared.so"
