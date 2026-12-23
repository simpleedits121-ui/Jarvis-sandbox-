package com.jarvis.sandbox

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.file.Files

class LocalCoreTest {
    private fun tempDir(): File = Files.createTempDirectory("jarvis-kotlin-test").toFile()

    private fun le(value: Long, bytes: Int): ByteArray =
        ByteArray(bytes) { index -> ((value shr (8 * index)) and 0xFF).toByte() }

    private fun ggufString(out: ByteArrayOutputStream, value: String) {
        val encoded = value.toByteArray(Charsets.UTF_8)
        out.write(le(encoded.size.toLong(), 8))
        out.write(encoded)
    }

    private fun kvString(out: ByteArrayOutputStream, key: String, value: String) {
        ggufString(out, key)
        out.write(le(8, 4))
        ggufString(out, value)
    }

    private fun kvU32(out: ByteArrayOutputStream, key: String, value: Long) {
        ggufString(out, key)
        out.write(le(4, 4))
        out.write(le(value, 4))
    }

    private fun kvStringArray(out: ByteArrayOutputStream, key: String, values: List<String>) {
        ggufString(out, key)
        out.write(le(9, 4)) // array
        out.write(le(8, 4)) // item type string
        out.write(le(values.size.toLong(), 8))
        values.forEach { ggufString(out, it) }
    }

    private fun makeGguf(
        architecture: String? = "llama",
        version: Int = 3,
        tensorCount: Int = 1,
        tokens: List<String> = listOf("a", "b", "c"),
    ): ByteArray {
        val meta = ByteArrayOutputStream()
        var count = 0
        if (architecture != null) {
            kvString(meta, "general.architecture", architecture)
            kvString(meta, "general.name", "Tiny Kotlin Test")
            kvU32(meta, "general.file_type", 15)
            kvU32(meta, "$architecture.context_length", 512)
            kvU32(meta, "$architecture.block_count", 4)
            kvU32(meta, "$architecture.embedding_length", 256)
            kvU32(meta, "$architecture.attention.head_count", 4)
            kvU32(meta, "$architecture.attention.head_count_kv", 2)
            kvStringArray(meta, "tokenizer.ggml.tokens", tokens)
            count = 9
        }
        val out = ByteArrayOutputStream()
        out.write("GGUF".toByteArray(Charsets.US_ASCII))
        out.write(le(version.toLong(), 4))
        out.write(le(tensorCount.toLong(), 8))
        out.write(le(count.toLong(), 8))
        out.write(meta.toByteArray())
        // Tensor info is not needed for metadata validation; pad the file so it is plausible.
        out.write(ByteArray(256))
        return out.toByteArray()
    }

    @Test
    fun ggufValidatorReadsMetadataAndSkipsTokenizerStrings() {
        val file = File(tempDir(), "tiny.gguf")
        file.writeBytes(makeGguf())
        val summary = GgufValidator.validate(file)
        assertEquals(3, summary.version)
        assertEquals(1L, summary.tensorCount)
        assertEquals("llama", summary.architecture)
        assertEquals("Tiny Kotlin Test", summary.name)
        assertEquals("Q4_K_M", summary.quantization)
        assertEquals(512, summary.contextLength)
        assertEquals(4, summary.blockCount)
        assertEquals(256, summary.embeddingLength)
        assertEquals(4, summary.headCount)
        assertEquals(2, summary.headCountKv)
        assertEquals(3, summary.vocabSize)
    }

    @Test
    fun ggufValidatorRejectsBadMagicTruncatedAndMissingArchitecture() {
        val dir = tempDir()
        val badMagic = File(dir, "bad.gguf").apply { writeBytes("NOT_GGUF".toByteArray() + ByteArray(64)) }
        val magicError = runCatching { GgufValidator.validate(badMagic) }.exceptionOrNull()
        assertTrue(magicError is GgufFormatException && magicError.message!!.contains("magic", ignoreCase = true))

        val truncated = File(dir, "truncated.gguf")
        truncated.writeBytes("GGUF".toByteArray() + le(3, 4) + le(0, 8) + le(2, 8))
        assertTrue(runCatching { GgufValidator.validate(truncated) }.exceptionOrNull() is GgufFormatException)

        val missingArch = File(dir, "noarch.gguf").apply { writeBytes(makeGguf(architecture = null)) }
        val archError = runCatching { GgufValidator.validate(missingArch) }.exceptionOrNull()
        assertTrue(archError is GgufFormatException && archError.message!!.contains("architecture"))

        val noTensors = File(dir, "notensors.gguf").apply { writeBytes(makeGguf(tensorCount = 0)) }
        assertTrue(runCatching { GgufValidator.validate(noTensors) }.exceptionOrNull() is GgufFormatException)

        val badVersion = File(dir, "v1.gguf").apply { writeBytes(makeGguf(version = 1)) }
        assertTrue(runCatching { GgufValidator.validate(badVersion) }.exceptionOrNull() is GgufFormatException)
    }

    @Test
    fun memoryEstimatorFitsReducesContextAndChoosesThreads() {
        val summary = GgufSummary(3, 1, "llama", "Tiny", "Q4_K_M", 15, 4096, 24, 896, 14, 2, 151936)
        val weights = 500L * 1024 * 1024
        val comfortable = MemoryEstimator.fit(
            weightsBytes = weights, summary = summary, requestedCtx = 4096, nBatch = 128,
            availableBytes = 4L * 1024 * 1024 * 1024, totalBytes = 8L * 1024 * 1024 * 1024,
        )
        assertTrue(comfortable.fits)
        assertEquals(4096, comfortable.nCtx)
        assertTrue(comfortable.notes.isEmpty())
        assertTrue(comfortable.estimate.totalBytes > weights)
        assertTrue(comfortable.estimate.kvCacheBytes > 0)
        assertTrue(comfortable.estimate.computeBufferBytes >= MemoryEstimator.FIXED_OVERHEAD_BYTES)

        val tight = MemoryEstimator.fit(
            weightsBytes = weights, summary = summary, requestedCtx = 4096, nBatch = 128,
            availableBytes = 700L * 1024 * 1024, totalBytes = 8L * 1024 * 1024 * 1024,
        )
        assertTrue(tight.fits)
        assertEquals(1024, tight.nCtx)
        assertTrue(tight.nCtx < 4096)
        assertTrue(tight.notes.isNotEmpty())
        assertTrue(tight.estimate.totalBytes <= tight.usableAfterReserveBytes)

        val impossible = MemoryEstimator.fit(
            weightsBytes = 900L * 1024 * 1024, summary = summary, requestedCtx = 512, nBatch = 64,
            availableBytes = 750L * 1024 * 1024, totalBytes = 8L * 1024 * 1024 * 1024,
        )
        assertFalse(impossible.fits)
        assertEquals(512, impossible.nCtx)

        val hot = MemoryEstimator.fit(
            weightsBytes = weights, summary = summary, requestedCtx = 1024, nBatch = 64,
            availableBytes = 2L * 1024 * 1024 * 1024, totalBytes = 8L * 1024 * 1024 * 1024,
            hotThermal = true,
        )
        assertTrue(hot.fits)
        assertTrue(hot.notes.any { it.contains("warm", ignoreCase = true) })

        assertEquals(1, MemoryEstimator.chooseThreads(1))
        assertEquals(2, MemoryEstimator.chooseThreads(2))
        assertEquals(3, MemoryEstimator.chooseThreads(4))
        assertEquals(6, MemoryEstimator.chooseThreads(8))
        assertEquals(6, MemoryEstimator.chooseThreads(16))
    }

    @Test
    fun modelManagerImportsValidatesDedupesAndDeletesPrivately() {
        val root = tempDir()
        val modelsDir = File(root, "models")
        val manager = LocalModelManager(modelsDir)
        assertTrue(manager.listModels().isEmpty())

        val first = manager.importStream(makeGguf().inputStream(), "Crate Model.GGUF")
        assertTrue(first.valid)
        assertEquals("Crate_Model.gguf", first.file.name)
        assertEquals("Q4_K_M", first.summary?.quantization)
        assertEquals(modelsDir.canonicalFile, first.file.parentFile?.canonicalFile)
        assertTrue((modelsDir.listFiles() ?: emptyArray()).none { it.name.endsWith(".part") })

        val listed = LocalModelManager(modelsDir).listModels()
        assertEquals(1, listed.size)
        assertTrue(listed[0].valid)

        val duplicate = manager.importStream(makeGguf().inputStream(), "Crate Model.GGUF")
        assertEquals("Crate_Model-2.gguf", duplicate.file.name)
        assertEquals(2, manager.listModels().size)

        val invalidOutcome = runCatching {
            manager.importStream("junk data that is not gguf".byteInputStream(), "bad.gguf")
        }.exceptionOrNull()
        assertTrue(invalidOutcome is LocalModelException)
        assertNull(manager.listModels().firstOrNull { it.file.name == "bad.gguf" })
        assertTrue((modelsDir.listFiles() ?: emptyArray()).none { it.name.endsWith(".part") })

        val outside = File(root, "outside.gguf").apply { writeBytes(makeGguf()) }
        assertTrue(runCatching { manager.delete(outside) }.exceptionOrNull() is LocalModelException)
        assertTrue(manager.delete(first.file))
        assertFalse(first.file.exists())
        assertFalse(manager.delete(first.file))

        val sanitized = manager.sanitizeName("../../evil name.GGUF")
        assertFalse(sanitized.contains('/'))
        assertFalse(sanitized.contains('\\'))
        assertTrue(sanitized.lowercase().endsWith(".gguf"))
        assertNotNull(manager.inspect(duplicate.file).summary)
    }

    @Test
    fun resourceParsingThermalAndFormattingWorkOnPureInputs() {
        val mem = ResourceMonitor.parseMeminfo(
            "MemTotal:       8000000 kB\nMemAvailable:   4000000 kB\nSwapTotal: 1000 kB\nSwapFree: 500 kB\n"
        )
        assertEquals(8_000_000L * 1024, mem["MemTotal"])
        assertEquals(4_000_000L * 1024, mem["MemAvailable"])
        assertEquals(1_000L * 1024, mem["SwapTotal"])
        assertEquals(listOf(0.5, 0.25, 0.1), ResourceMonitor.parseLoadAverage("0.50 0.25 0.10 1/100 1234"))
        assertEquals(null to "unknown", ResourceMonitor.thermalFromReadings(emptyList()))
        val (coolTemp, coolState) = ResourceMonitor.thermalFromReadings(listOf(42000.0, 38.0))
        assertEquals(42.0, coolTemp!!, 0.001)
        assertEquals("normal", coolState)
        assertEquals("hot", ResourceMonitor.thermalFromReadings(listOf(75.0)).second)
        assertEquals("1.0 KB", Formatting.bytes(1024))
        assertEquals("500 MB", Formatting.bytes(500L * 1024 * 1024))
        assertEquals("1.2s", Formatting.duration(1200))
        assertEquals("250ms", Formatting.duration(250))
    }

    @Test
    fun chatmlFallbackIsDeterministic() {
        val prompt = PromptFormatting.chatml(
            listOf(ChatMessage("system", "Be brief."), ChatMessage("user", "Hello"))
        )
        assertEquals(
            "<|im_start|>system\nBe brief.<|im_end|>\n<|im_start|>user\nHello<|im_end|>\n<|im_start|>assistant\n",
            prompt,
        )
    }
}
