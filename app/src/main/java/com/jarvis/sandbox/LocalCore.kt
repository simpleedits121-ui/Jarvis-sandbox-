package com.jarvis.sandbox

import java.io.File
import java.io.InputStream
import java.io.RandomAccessFile
import java.util.UUID
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow

/**
 * Pure Kotlin core for the on-device Part 1 intelligence features: GGUF container validation,
 * memory estimation and prompt helpers. No Android framework classes live here so the JVM unit
 * tests can exercise everything directly.
 */

data class ChatMessage(val role: String, val content: String)

data class GgufSummary(
    val version: Int,
    val tensorCount: Long,
    val architecture: String,
    val name: String,
    val quantization: String?,
    val fileType: Int?,
    val contextLength: Int,
    val blockCount: Int,
    val embeddingLength: Int,
    val headCount: Int,
    val headCountKv: Int,
    val vocabSize: Int?,
)

class GgufFormatException(message: String) : Exception(message)

class LocalModelException(message: String) : Exception(message)

private data class GgufArrayInfo(val count: Long)

private class LeReader(private val raf: RandomAccessFile, val size: Long) {
    private var pos: Long = 0L

    fun position(): Long = pos

    fun seek(target: Long) {
        if (target < 0 || target > size) throw GgufFormatException("Unexpected end of file inside GGUF metadata")
        raf.seek(target)
        pos = target
    }

    fun readBytes(n: Int): ByteArray {
        if (n < 0 || pos + n > size) throw GgufFormatException("Unexpected end of file inside GGUF metadata")
        val out = ByteArray(n)
        raf.readFully(out)
        pos += n
        return out
    }

    fun fixedAscii(n: Int): String = String(readBytes(n), Charsets.US_ASCII)

    fun u8(): Int = readBytes(1)[0].toInt() and 0xFF

    fun i8(): Int = readBytes(1)[0].toInt()

    fun u16(): Int = u8() or (u8() shl 8)

    fun i16(): Int {
        val b = readBytes(2)
        return ((b[0].toInt() and 0xFF) or (b[1].toInt() shl 8))
    }

    fun u32(): Long {
        val b = readBytes(4)
        return (b[0].toLong() and 0xFF) or ((b[1].toLong() and 0xFF) shl 8) or
            ((b[2].toLong() and 0xFF) shl 16) or ((b[3].toLong() and 0xFF) shl 24)
    }

    fun i32(): Int {
        val b = readBytes(4)
        return (b[0].toInt() and 0xFF) or ((b[1].toInt() and 0xFF) shl 8) or
            ((b[2].toInt() and 0xFF) shl 16) or (b[3].toInt() shl 24)
    }

    fun u64(): Long {
        val b = readBytes(8)
        var value = 0L
        for (i in 7 downTo 0) {
            value = (value shl 8) or (b[i].toLong() and 0xFF)
        }
        if (value < 0) throw GgufFormatException("GGUF integer exceeds supported range")
        return value
    }

    fun f32(): Float = Float.fromBits(i32())

    fun f64(): Double {
        val b = readBytes(8)
        var bits = 0L
        for (i in 7 downTo 0) {
            bits = (bits shl 8) or (b[i].toLong() and 0xFF)
        }
        return Double.fromBits(bits)
    }

    fun skip(n: Long) {
        if (n < 0 || n > size - pos) throw GgufFormatException("Unexpected end of file inside GGUF metadata")
        seek(pos + n)
    }

    fun string(): String {
        val length = u64()
        if (length > MAX_STRING_BYTES) throw GgufFormatException("GGUF string exceeds safety limit")
        return String(readBytes(length.toInt()), Charsets.UTF_8)
    }

    companion object {
        const val MAX_STRING_BYTES = 8L * 1024L * 1024L
        const val MAX_ARRAY_ITEMS = 2_000_000L
    }
}

object GgufValidator {
    private val fileTypes = mapOf(
        0 to "F32", 1 to "F16", 2 to "Q4_0", 3 to "Q4_1", 7 to "Q8_0", 8 to "Q5_0", 9 to "Q5_1",
        10 to "Q2_K", 11 to "Q3_K_S", 12 to "Q3_K_M", 13 to "Q3_K_L", 14 to "Q4_K_S", 15 to "Q4_K_M",
        16 to "Q5_K_S", 17 to "Q5_K_M", 18 to "Q6_K", 19 to "IQ2_XXS", 20 to "IQ2_XS", 21 to "Q2_K_S",
        22 to "IQ3_XS", 23 to "IQ3_XXS", 24 to "IQ1_S", 25 to "IQ4_NL", 26 to "IQ3_S", 27 to "IQ3_M",
        28 to "IQ2_S", 29 to "IQ2_M", 30 to "IQ4_XS", 31 to "IQ1_M", 32 to "BF16",
    )

    private fun scalarWidth(type: Int): Int? = when (type) {
        0, 1, 7 -> 1
        2, 3 -> 2
        4, 5, 6 -> 4
        10, 11, 12 -> 8
        else -> null
    }

    private fun skipArray(reader: LeReader, itemType: Int, count: Long, depth: Int) {
        if (depth > 8) throw GgufFormatException("GGUF arrays are nested too deeply")
        if (count < 0 || count > LeReader.MAX_ARRAY_ITEMS) throw GgufFormatException("GGUF array exceeds safety limit")
        when (val width = scalarWidth(itemType)) {
            null -> when (itemType) {
                8 -> {
                    repeat(count.toInt()) {
                        val length = reader.u64()
                        if (length > LeReader.MAX_STRING_BYTES) throw GgufFormatException("GGUF string exceeds safety limit")
                        reader.skip(length)
                    }
                }
                9 -> {
                    repeat(count.toInt()) {
                        val nestedType = reader.u32().toInt()
                        val nestedCount = reader.u64()
                        skipArray(reader, nestedType, nestedCount, depth + 1)
                    }
                }
                else -> throw GgufFormatException("Unknown GGUF array item type $itemType")
            }
            else -> {
                // Guard multiplication overflow before skipping fixed-width arrays in one seek.
                if (count > Long.MAX_VALUE / width) throw GgufFormatException("GGUF array size overflow")
                reader.skip(count * width)
            }
        }
    }

    private fun readValue(reader: LeReader, type: Int, depth: Int): Any? = when (type) {
        0 -> reader.u8().toLong()
        1 -> reader.i8().toLong()
        2 -> reader.u16().toLong()
        3 -> reader.i16().toLong()
        4 -> reader.u32()
        5 -> reader.i32().toLong()
        6 -> reader.f32()
        7 -> reader.u8() != 0
        8 -> reader.string()
        9 -> {
            val itemType = reader.u32().toInt()
            val count = reader.u64()
            skipArray(reader, itemType, count, depth + 1)
            GgufArrayInfo(count)
        }
        10 -> reader.u64()
        11 -> {
            reader.skip(8)
            null
        }
        12 -> reader.f64()
        else -> throw GgufFormatException("Unknown GGUF metadata type $type")
    }

    /** Parses and validates the GGUF header/metadata section; never reads tensor weights. */
    fun validate(file: File): GgufSummary {
        if (!file.isFile) throw GgufFormatException("Model file does not exist")
        if (file.length() < 24) throw GgufFormatException("File is too small to be GGUF")
        try {
            RandomAccessFile(file, "r").use { raf ->
                val reader = LeReader(raf, raf.length())
                if (reader.fixedAscii(4) != "GGUF") throw GgufFormatException("Not a GGUF file (bad magic)")
                val version = reader.u32()
                if (version != 2L && version != 3L) throw GgufFormatException("Unsupported GGUF version $version")
                val tensorCount = reader.u64()
                val kvCount = reader.u64()
                if (tensorCount <= 0L) throw GgufFormatException("GGUF declares no tensors")
                if (kvCount < 0L || kvCount > 1_000_000L) throw GgufFormatException("GGUF metadata count is implausible")
                val metadata = LinkedHashMap<String, Any?>()
                for (i in 0 until kvCount.toInt()) {
                    val key = reader.string()
                    val valueType = reader.u32().toInt()
                    metadata[key] = readValue(reader, valueType, 0)
                }
                val architecture = (metadata["general.architecture"] as? String)?.trim().orEmpty()
                if (architecture.isEmpty()) throw GgufFormatException("GGUF is missing general.architecture")
                val name = (metadata["general.name"] as? String)?.trim()?.ifEmpty { null }
                    ?: file.nameWithoutExtension
                val fileType = (metadata["general.file_type"] as? Number)?.toInt()
                fun intMeta(key: String): Int = (metadata[key] as? Number)?.toInt() ?: 0
                val vocab = (metadata["tokenizer.ggml.tokens"] as? GgufArrayInfo)?.count?.toInt()
                return GgufSummary(
                    version = version.toInt(),
                    tensorCount = tensorCount,
                    architecture = architecture,
                    name = name,
                    quantization = fileType?.let { fileTypes[it] ?: "type_$it" },
                    fileType = fileType,
                    contextLength = intMeta("$architecture.context_length"),
                    blockCount = intMeta("$architecture.block_count"),
                    embeddingLength = intMeta("$architecture.embedding_length"),
                    headCount = intMeta("$architecture.attention.head_count"),
                    headCountKv = intMeta("$architecture.attention.head_count_kv"),
                    vocabSize = vocab,
                )
            }
        } catch (e: GgufFormatException) {
            throw e
        } catch (e: Exception) {
            throw GgufFormatException("Could not read GGUF metadata: ${e.message ?: e.javaClass.simpleName}")
        }
    }
}

data class MemoryEstimate(
    val weightsBytes: Long,
    val kvCacheBytes: Long,
    val computeBufferBytes: Long,
    val totalBytes: Long,
    val nCtx: Int,
    val nBatch: Int,
)

data class MemoryFit(
    val fits: Boolean,
    val nCtx: Int,
    val nBatch: Int,
    val estimate: MemoryEstimate,
    val usableAfterReserveBytes: Long,
    val notes: List<String>,
)

object MemoryEstimator {
    const val COMPUTE_BYTES_PER_BATCH_TOKEN_EMBD = 40L
    const val FIXED_OVERHEAD_BYTES = 48L * 1024L * 1024L
    const val DEFAULT_RESERVE_RATIO = 0.18

    fun estimate(
        weightsBytes: Long,
        nCtx: Int,
        nBatch: Int,
        nLayer: Int,
        nEmbd: Int,
        nHead: Int,
        nHeadKv: Int,
    ): MemoryEstimate {
        val ctx = max(1, nCtx).toLong()
        val batch = max(1, nBatch).toLong()
        val layers = max(0, nLayer).toLong()
        val embd = max(0, nEmbd).toLong()
        val heads = max(0, nHead).toLong()
        val headsKv = max(1L, if (nHeadKv > 0) nHeadKv.toLong() else heads)
        val headDim = if (heads > 0) embd / heads else 0L
        val kvBytes = if (layers > 0 && embd > 0) {
            2L * 2L * layers * ctx * headsKv * max(1L, headDim)
        } else {
            ctx * 256L * 1024L
        }
        val computeBytes = FIXED_OVERHEAD_BYTES + max(1L, batch) * max(1L, embd) * COMPUTE_BYTES_PER_BATCH_TOKEN_EMBD
        val total = weightsBytes.coerceAtLeast(0L) + kvBytes + computeBytes
        return MemoryEstimate(weightsBytes.coerceAtLeast(0L), kvBytes, computeBytes, total, nCtx, nBatch)
    }

    fun estimate(weightsBytes: Long, summary: GgufSummary, nCtx: Int, nBatch: Int): MemoryEstimate =
        estimate(
            weightsBytes = weightsBytes,
            nCtx = nCtx,
            nBatch = nBatch,
            nLayer = summary.blockCount,
            nEmbd = summary.embeddingLength,
            nHead = summary.headCount,
            nHeadKv = summary.headCountKv,
        )

    fun fit(
        weightsBytes: Long,
        summary: GgufSummary,
        requestedCtx: Int,
        nBatch: Int,
        availableBytes: Long,
        totalBytes: Long,
        reserveRatio: Double = DEFAULT_RESERVE_RATIO,
        hotThermal: Boolean = false,
        minCtx: Int = 512,
    ): MemoryFit {
        if (totalBytes <= 0L) throw LocalModelException("Total device memory is unknown")
        val notes = ArrayList<String>()
        var usable = (availableBytes * (1.0 - reserveRatio)).toLong()
        if (hotThermal) {
            usable = (usable * 0.9).toLong()
            notes += "Device is warm; keeping extra memory headroom."
        }
        val modelMaxCtx = if (summary.contextLength > 0) summary.contextLength else requestedCtx
        var ctx = requestedCtx.coerceIn(minCtx, max(minCtx, modelMaxCtx))
        var batch = if (nBatch > ctx) max(64, min(nBatch, ctx)) else nBatch
        var estimate = estimate(weightsBytes, summary, ctx, batch)
        while (estimate.totalBytes > usable && ctx > minCtx) {
            val newCtx = max(minCtx, ctx / 2)
            if (newCtx == ctx) break
            notes += "Reduced context from $ctx to $newCtx to fit available memory."
            ctx = newCtx
            if (batch > ctx) batch = max(64, min(batch, ctx))
            estimate = estimate(weightsBytes, summary, ctx, batch)
        }
        return MemoryFit(
            fits = estimate.totalBytes <= usable,
            nCtx = ctx,
            nBatch = batch,
            estimate = estimate,
            usableAfterReserveBytes = usable,
            notes = notes,
        )
    }

    fun chooseThreads(cpuCount: Int): Int = when {
        cpuCount <= 2 -> max(1, cpuCount)
        else -> max(2, min(6, cpuCount - 1))
    }
}

object PromptFormatting {
    /** Deterministic ChatML fallback for models that do not ship a GGUF chat template. */
    fun chatml(messages: List<ChatMessage>): String {
        val out = StringBuilder()
        for (message in messages) {
            out.append("<|im_start|>").append(message.role).append('\n')
                .append(message.content).append("<|im_end|>\n")
        }
        out.append("<|im_start|>assistant\n")
        return out.toString()
    }

    fun estimateTokens(text: String): Int = if (text.isBlank()) 0 else (text.length / 4).coerceAtLeast(1)
}

object Formatting {
    fun bytes(value: Long): String {
        if (value < 1024) return "$value B"
        val units = arrayOf("KB", "MB", "GB", "TB")
        var scaled = value.toDouble()
        var index = -1
        while (scaled >= 1024.0 && index < units.lastIndex) {
            scaled /= 1024.0
            index += 1
        }
        val digits = if (scaled >= 100) 0 else 1
        return String.format(java.util.Locale.US, "%.${digits}f %s", scaled, units[index])
    }

    fun duration(millis: Long): String = when {
        millis < 1000 -> "${millis}ms"
        millis < 60_000 -> String.format(java.util.Locale.US, "%.1fs", millis / 1000.0)
        else -> "${millis / 60_000}m ${(millis % 60_000) / 1000}s"
    }
}

data class ModelEntry(
    val file: File,
    val summary: GgufSummary?,
    val valid: Boolean,
    val error: String?,
    val sizeBytes: Long,
)

/** Manages GGUF files inside the app-private models directory. No weights ship with the APK. */
class LocalModelManager(val modelsDir: File) {
    init {
        if (!modelsDir.exists()) modelsDir.mkdirs()
        if (!modelsDir.isDirectory) throw LocalModelException("Models directory is unavailable")
    }

    fun sanitizeName(raw: String?): String {
        val base = (raw ?: "").substringAfterLast('/').substringAfterLast('\\').trim()
        val cleaned = base.replace(Regex("[^A-Za-z0-9._-]"), "_").trim('.', '_')
        val stem = if (cleaned.lowercase().endsWith(".gguf")) cleaned.dropLast(5) else cleaned
        return "${stem.ifEmpty { "model" }}.gguf".take(120)
    }

    private fun uniqueTarget(name: String): File {
        var target = File(modelsDir, name)
        if (!target.exists()) return target
        val stem = if (name.lowercase().endsWith(".gguf")) name.dropLast(5) else name
        var suffix = 2
        while (true) {
            target = File(modelsDir, "$stem-$suffix.gguf")
            if (!target.exists()) return target
            suffix += 1
        }
    }

    fun listModels(): List<ModelEntry> {
        val files = modelsDir.listFiles { file -> file.isFile && file.name.lowercase().endsWith(".gguf") }
            ?.sortedBy { it.name.lowercase() } ?: emptyList()
        return files.map { file ->
            try {
                val summary = GgufValidator.validate(file)
                ModelEntry(file, summary, true, null, file.length())
            } catch (e: Exception) {
                ModelEntry(file, null, false, e.message ?: "Invalid GGUF file", file.length())
            }
        }
    }

    fun inspect(file: File): ModelEntry = try {
        ModelEntry(file, GgufValidator.validate(file), true, null, file.length())
    } catch (e: Exception) {
        ModelEntry(file, null, false, e.message ?: "Invalid GGUF file", file.length())
    }

    /** Copies a local file into the models directory after validating it; returns the stored entry. */
    fun importFile(source: File, displayName: String? = null): ModelEntry {
        if (!source.isFile) throw LocalModelException("Source model file does not exist")
        val needed = source.length() + 8L * 1024L * 1024L
        if (modelsDir.usableSpace in 1 until needed) {
            throw LocalModelException("Not enough free storage to copy this model")
        }
        source.inputStream().use { input ->
            return importStream(input, displayName ?: source.name)
        }
    }

    /**
     * Streams a model (for example from a SAF Uri) into a private temporary file, validates the
     * GGUF header, then atomically moves it into place. Invalid files are removed, never listed.
     */
    fun importStream(input: InputStream, displayName: String?): ModelEntry {
        if (modelsDir.usableSpace in 1 until 8L * 1024L * 1024L) {
            throw LocalModelException("Not enough free storage in the models directory")
        }
        val safeName = sanitizeName(displayName)
        val temp = File(modelsDir, ".import-${UUID.randomUUID()}.part")
        try {
            temp.outputStream().use { output -> input.copyTo(output, DEFAULT_BUFFER_SIZE * 8) }
            if (temp.length() < 24L) throw GgufFormatException("File is too small to be GGUF")
            val summary = GgufValidator.validate(temp)
            val target = uniqueTarget(safeName)
            if (!temp.renameTo(target)) {
                temp.copyTo(target, overwrite = false)
                temp.delete()
            }
            return ModelEntry(target, summary, true, null, target.length())
        } catch (e: LocalModelException) {
            temp.delete()
            throw e
        } catch (e: Exception) {
            temp.delete()
            val reason = when (e) {
                is GgufFormatException -> e.message
                else -> e.message ?: e.javaClass.simpleName
            }
            throw LocalModelException("Import rejected: $reason")
        }
    }

    fun delete(file: File): Boolean {
        val canonical = file.canonicalFile
        if (canonical.parentFile != modelsDir.canonicalFile) {
            throw LocalModelException("Refusing to delete a file outside the models directory")
        }
        if (!canonical.isFile || !canonical.name.lowercase().endsWith(".gguf")) return false
        return canonical.delete()
    }
}

// ---------------------------------------------------------------------------- resources
data class ResourceSnapshot(
    val totalBytes: Long,
    val availableBytes: Long,
    val swapTotalBytes: Long,
    val swapFreeBytes: Long,
    val cpuCount: Int,
    val loadAverage: List<Double>,
    val thermalMaxCelsius: Double?,
    val thermalState: String,
    val sampledAtMs: Long,
) {
    val availableRatio: Double
        get() = if (totalBytes > 0) availableBytes.toDouble() / totalBytes.toDouble() else 0.0
}

object ResourceMonitor {
    fun parseMeminfo(text: String): Map<String, Long> {
        val result = HashMap<String, Long>()
        for (line in text.lineSequence()) {
            val parts = line.trim().split(Regex("\\s+"))
            if (parts.size >= 2 && parts[0].endsWith(":")) {
                val value = parts[1].toLongOrNull() ?: continue
                result[parts[0].dropLast(1)] = value * 1024L
            }
        }
        return result
    }

    fun parseLoadAverage(text: String): List<Double> =
        text.trim().split(Regex("\\s+")).take(3).mapNotNull { it.toDoubleOrNull() }

    fun thermalFromReadings(readings: List<Double>): Pair<Double?, String> {
        val valid = readings.mapNotNull { raw ->
            val normalised = if (raw > 1000.0) raw / 1000.0 else raw
            if (normalised > 0.0 && normalised < 200.0) normalised else null
        }
        val maxTemp = valid.maxOrNull() ?: return null to "unknown"
        val state = when {
            maxTemp < 60.0 -> "normal"
            maxTemp < 70.0 -> "warm"
            else -> "hot"
        }
        return maxTemp to state
    }

    fun read(): ResourceSnapshot {
        val mem = runCatching { parseMeminfo(File("/proc/meminfo").readText()) }.getOrDefault(emptyMap())
        val total = mem["MemTotal"] ?: 0L
        val available = mem["MemAvailable"] ?: mem["MemFree"] ?: 0L
        val load = runCatching { parseLoadAverage(File("/proc/loadavg").readText()) }.getOrDefault(emptyList())
        val thermalReadings = runCatching {
            File("/sys/class/thermal").listFiles()
                ?.filter { it.name.startsWith("thermal_zone") }
                ?.mapNotNull { zone -> runCatching { File(zone, "temp").readText().trim().toDouble() }.getOrNull() }
                ?: emptyList()
        }.getOrDefault(emptyList())
        val (maxTemp, thermalState) = thermalFromReadings(thermalReadings)
        val cpus = Runtime.getRuntime().availableProcessors().coerceAtLeast(1)
        return ResourceSnapshot(
            totalBytes = total,
            availableBytes = available,
            swapTotalBytes = mem["SwapTotal"] ?: 0L,
            swapFreeBytes = mem["SwapFree"] ?: 0L,
            cpuCount = cpus,
            loadAverage = load,
            thermalMaxCelsius = maxTemp,
            thermalState = thermalState,
            sampledAtMs = System.currentTimeMillis(),
        )
    }
}
