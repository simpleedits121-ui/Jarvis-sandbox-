package com.jarvis.sandbox

import org.json.JSONObject

interface GenerationCallback {
    fun onToken(piece: String)
    fun isCancelled(): Boolean
}

data class NativeGeneration(
    val ok: Boolean,
    val text: String,
    val promptTokens: Int,
    val generatedTokens: Int,
    val tokensPerSecond: Double,
    val cancelled: Boolean,
    val finishReason: String,
    val error: String,
)

/**
 * Thin Kotlin wrapper around the llama.cpp JNI bridge (libjarvis_jni.so).
 * No model weights are embedded in the library or APK; models are loaded from app-private files.
 */
object LlamaBridge {
    private val loadFailure: String? = try {
        runCatching { System.loadLibrary("c++_shared") }
        System.loadLibrary("jarvis_jni")
        null
    } catch (t: Throwable) {
        t.message ?: t.javaClass.simpleName
    }

    val isAvailable: Boolean get() = loadFailure == null
    val loadError: String get() = loadFailure ?: ""

    val version: String
        get() = if (!isAvailable) "unavailable" else runCatching { nativeVersion() }.getOrDefault("unavailable")

    val supportsGpuOffload: Boolean
        get() = isAvailable && runCatching { nativeSupportsGpuOffload() }.getOrDefault(false)

    external fun nativeVersion(): String
    external fun nativeSupportsGpuOffload(): Boolean
    external fun nativeLoadModel(path: String, nGpuLayers: Int): Long
    external fun nativeFreeModel(handle: Long)
    external fun nativeModelInfo(handle: Long): String
    external fun nativeApplyChatTemplate(
        template: String,
        roles: Array<String>,
        contents: Array<String>,
        addAssistant: Boolean,
    ): String
    external fun nativeGenerate(
        handle: Long,
        prompt: String,
        nCtx: Int,
        nThreads: Int,
        nPredict: Int,
        nBatch: Int,
        temperature: Float,
        topP: Float,
        topK: Int,
        seed: Int,
        callback: GenerationCallback?,
    ): String

    fun modelInfo(handle: Long): JSONObject {
        if (!isAvailable || handle == 0L) return JSONObject()
        return runCatching { JSONObject(nativeModelInfo(handle)) }.getOrDefault(JSONObject())
    }

    fun applyChatTemplate(template: String, messages: List<ChatMessage>, addAssistant: Boolean = true): String {
        if (!isAvailable || template.isBlank() || messages.isEmpty()) return ""
        val roles = Array(messages.size) { messages[it].role }
        val contents = Array(messages.size) { messages[it].content }
        return runCatching { nativeApplyChatTemplate(template, roles, contents, addAssistant) }.getOrDefault("")
    }

    fun loadModel(path: String, gpuLayers: Int = 0): Long {
        if (!isAvailable) return 0L
        return runCatching { nativeLoadModel(path, gpuLayers) }.getOrDefault(0L)
    }

    fun freeModel(handle: Long) {
        if (!isAvailable || handle == 0L) return
        runCatching { nativeFreeModel(handle) }
    }

    fun generate(
        handle: Long,
        prompt: String,
        nCtx: Int,
        nThreads: Int,
        nPredict: Int,
        nBatch: Int,
        temperature: Float,
        topP: Float,
        topK: Int,
        seed: Int,
        callback: GenerationCallback?,
    ): NativeGeneration {
        if (!isAvailable) {
            return NativeGeneration(false, "", 0, 0, 0.0, false, "error", "Native library unavailable: $loadError")
        }
        return try {
            val json = JSONObject(
                nativeGenerate(
                    handle, prompt, nCtx, nThreads, nPredict, nBatch, temperature, topP, topK, seed, callback,
                )
            )
            NativeGeneration(
                ok = json.optBoolean("ok", false),
                text = json.optString("text", ""),
                promptTokens = json.optInt("prompt_tokens", 0),
                generatedTokens = json.optInt("generated_tokens", 0),
                tokensPerSecond = json.optDouble("tokens_per_second", 0.0).let { if (it.isNaN()) 0.0 else it },
                cancelled = json.optBoolean("cancelled", false),
                finishReason = json.optString("finish_reason", "error"),
                error = json.optString("error", ""),
            )
        } catch (t: Throwable) {
            NativeGeneration(false, "", 0, 0, 0.0, false, "error", t.message ?: "JNI generation failed")
        }
    }
}
