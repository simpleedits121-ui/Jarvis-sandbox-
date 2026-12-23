package com.jarvis.sandbox

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.max
import kotlin.math.min

enum class GenerationStatus { IDLE, GENERATING, COMPLETED, CANCELLED, ERROR }

data class GenerationState(
    val status: GenerationStatus = GenerationStatus.IDLE,
    val text: String = "",
    val modelName: String? = null,
    val promptTokens: Int = 0,
    val generatedTokens: Int = 0,
    val tokensPerSecond: Double = 0.0,
    val elapsedMs: Long = 0,
    val finishReason: String = "",
    val error: String? = null,
)

data class LoadedModel(
    val handle: Long,
    val file: File,
    val info: JSONObject,
    val nCtx: Int,
    val nThreads: Int,
    val nBatch: Int,
    val summary: GgufSummary,
    val fitNotes: List<String>,
    val loadMs: Long,
) {
    val displayName: String get() = summary.name
    val chatTemplate: String?
        get() = if (info.isNull("chat_template")) null
        else info.optString("chat_template", "").takeIf { it.isNotBlank() }
    val nCtxTrain: Int get() = info.optInt("n_ctx_train", summary.contextLength)
    val llamaCppVersion: String get() = info.optString("llama_cpp_version", LlamaBridge.version)
}

/**
 * Single-model on-device inference engine: memory-aware load/switch, streaming token updates via
 * StateFlow, cooperative cancellation, and honest error states. No remote/cloud fallback.
 */
class LocalInferenceEngine(private val manager: LocalModelManager) {
    private val stateLock = Any()
    @Volatile
    private var loaded: LoadedModel? = null
    private val busyGeneration = AtomicBoolean(false)
    private val cancelFlag = AtomicBoolean(false)
    private val _state = MutableStateFlow(GenerationState())
    val state: StateFlow<GenerationState> = _state.asStateFlow()

    fun loadedModel(): LoadedModel? = loaded

    @Synchronized
    fun loadModel(
        entry: ModelEntry,
        requestedCtx: Int = 2048,
        requestedThreads: Int? = null,
        nBatch: Int = 128,
    ): LoadedModel {
        if (!LlamaBridge.isAvailable) {
            throw LocalModelException("Native inference library unavailable: ${LlamaBridge.loadError}")
        }
        val summary = entry.summary
        if (!entry.valid || summary == null) {
            throw LocalModelException(entry.error ?: "Model failed GGUF validation")
        }
        if (busyGeneration.get()) throw LocalModelException("Cannot switch models while generating")
        val snapshot = ResourceMonitor.read()
        val maxCtx = if (summary.contextLength > 0) summary.contextLength else requestedCtx
        val desiredCtx = requestedCtx.coerceIn(512, max(512, maxCtx))
        val desiredBatch = max(64, min(nBatch, desiredCtx))
        val fit = MemoryEstimator.fit(
            weightsBytes = entry.sizeBytes,
            summary = summary,
            requestedCtx = desiredCtx,
            nBatch = desiredBatch,
            availableBytes = snapshot.availableBytes,
            totalBytes = snapshot.totalBytes,
            hotThermal = snapshot.thermalState == "hot",
        )
        if (!fit.fits) {
            throw LocalModelException(
                "Not enough free memory to load this model at 512+ context " +
                    "(estimated ${Formatting.bytes(fit.estimate.totalBytes)}, " +
                    "usable ${Formatting.bytes(fit.usableAfterReserveBytes)}). Close apps and retry."
            )
        }
        val cpus = max(1, snapshot.cpuCount)
        val threads = (requestedThreads ?: MemoryEstimator.chooseThreads(cpus)).coerceIn(1, cpus)
        unloadInternal()
        val started = System.nanoTime()
        val handle = LlamaBridge.loadModel(entry.file.absolutePath, 0)
        if (handle == 0L) {
            throw LocalModelException("llama.cpp could not load this GGUF file (unsupported architecture or corrupt weights)")
        }
        val info = LlamaBridge.modelInfo(handle)
        val trainCtx = info.optInt("n_ctx_train", 0).takeIf { it > 0 } ?: fit.nCtx
        val effectiveCtx = min(fit.nCtx, trainCtx).coerceAtLeast(64)
        val effectiveBatch = max(64, min(fit.nBatch, effectiveCtx))
        val model = LoadedModel(
            handle = handle,
            file = entry.file,
            info = info,
            nCtx = effectiveCtx,
            nThreads = threads,
            nBatch = effectiveBatch,
            summary = summary,
            fitNotes = fit.notes,
            loadMs = (System.nanoTime() - started) / 1_000_000,
        )
        loaded = model
        _state.value = GenerationState(modelName = model.displayName)
        return model
    }

    @Synchronized
    fun unload() {
        if (busyGeneration.get()) throw LocalModelException("Cannot unload while generating; cancel first")
        unloadInternal()
    }

    private fun unloadInternal() {
        val current = loaded
        loaded = null
        if (current != null) {
            LlamaBridge.freeModel(current.handle)
        }
        _state.value = GenerationState()
    }

    fun cancel() {
        cancelFlag.set(true)
    }

    fun generate(
        messages: List<ChatMessage>,
        maxTokens: Int = 256,
        temperature: Float = 0.2f,
        topP: Float = 0.9f,
        topK: Int = 40,
        seed: Int? = null,
    ): GenerationState {
        val model = loaded ?: return GenerationState(
            status = GenerationStatus.ERROR,
            error = "No local model is loaded. Load a GGUF model first.",
        ).also { _state.value = it }
        if (!busyGeneration.compareAndSet(false, true)) {
            return GenerationState(
                status = GenerationStatus.ERROR,
                modelName = model.displayName,
                error = "Another generation is already running.",
            ).also { _state.value = it }
        }
        cancelFlag.set(false)
        val started = System.nanoTime()
        try {
            if (messages.isEmpty()) throw LocalModelException("Provide at least one message")
            val allowedRoles = setOf("system", "user", "assistant", "tool")
            val clean = messages.takeLast(32).map { message ->
                val role = message.role.lowercase()
                if (role !in allowedRoles) throw LocalModelException("Unsupported message role: ${message.role}")
                if (message.content.length > 32000) throw LocalModelException("Message content is too long")
                ChatMessage(role, message.content)
            }
            if (temperature < 0f || temperature > 2f) throw LocalModelException("temperature must be between 0 and 2")
            if (topP <= 0f || topP > 1f) throw LocalModelException("topP must be in (0, 1]")
            if (topK !in 0..200) throw LocalModelException("topK must be between 0 and 200")
            val budget = min(maxTokens.coerceIn(1, 1024), max(1, model.nCtx - 64))
            val template = model.chatTemplate
            var prompt = if (template != null) LlamaBridge.applyChatTemplate(template, clean, true) else ""
            if (prompt.isBlank()) prompt = PromptFormatting.chatml(clean)
            val seedValue = seed ?: ((System.currentTimeMillis() and 0x7FFFFFFFL).toInt())
            _state.value = GenerationState(
                status = GenerationStatus.GENERATING,
                text = "",
                modelName = model.displayName,
            )
            val callback = object : GenerationCallback {
                override fun onToken(piece: String) {
                    _state.update { current ->
                        if (current.status == GenerationStatus.GENERATING) {
                            current.copy(text = current.text + piece)
                        } else current
                    }
                }

                override fun isCancelled(): Boolean = cancelFlag.get()
            }
            val result = LlamaBridge.generate(
                handle = model.handle,
                prompt = prompt,
                nCtx = model.nCtx,
                nThreads = model.nThreads,
                nPredict = budget,
                nBatch = model.nBatch,
                temperature = temperature,
                topP = topP,
                topK = topK,
                seed = seedValue,
                callback = callback,
            )
            val elapsed = (System.nanoTime() - started) / 1_000_000
            val finalState = when {
                !result.ok -> GenerationState(
                    status = GenerationStatus.ERROR,
                    text = result.text,
                    modelName = model.displayName,
                    promptTokens = result.promptTokens,
                    generatedTokens = result.generatedTokens,
                    tokensPerSecond = result.tokensPerSecond,
                    elapsedMs = elapsed,
                    finishReason = result.finishReason.ifBlank { "error" },
                    error = result.error.ifBlank { "Generation failed" },
                )
                result.cancelled -> GenerationState(
                    status = GenerationStatus.CANCELLED,
                    text = result.text,
                    modelName = model.displayName,
                    promptTokens = result.promptTokens,
                    generatedTokens = result.generatedTokens,
                    tokensPerSecond = result.tokensPerSecond,
                    elapsedMs = elapsed,
                    finishReason = "cancelled",
                )
                else -> GenerationState(
                    status = GenerationStatus.COMPLETED,
                    text = result.text,
                    modelName = model.displayName,
                    promptTokens = result.promptTokens,
                    generatedTokens = result.generatedTokens,
                    tokensPerSecond = result.tokensPerSecond,
                    elapsedMs = elapsed,
                    finishReason = result.finishReason.ifBlank { "stop" },
                )
            }
            _state.value = finalState
            return finalState
        } catch (e: Exception) {
            val failed = GenerationState(
                status = GenerationStatus.ERROR,
                text = _state.value.text,
                modelName = model.displayName,
                elapsedMs = (System.nanoTime() - started) / 1_000_000,
                finishReason = "error",
                error = e.message ?: e.javaClass.simpleName,
            )
            _state.value = failed
            return failed
        } finally {
            busyGeneration.set(false)
        }
    }

    suspend fun generateAsync(
        messages: List<ChatMessage>,
        maxTokens: Int = 256,
        temperature: Float = 0.2f,
        topP: Float = 0.9f,
        topK: Int = 40,
        seed: Int? = null,
    ): GenerationState = withContext(Dispatchers.IO) {
        generate(messages, maxTokens, temperature, topP, topK, seed)
    }
}
