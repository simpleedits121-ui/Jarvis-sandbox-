package com.jarvis.sandbox

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.FileDownload
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Send
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private val AiBg = Color(0xFF080D16)
private val AiPanel = Color(0xFF111B2B)
private val AiPanelAlt = Color(0xFF0D1624)
private val AiAccent = Color(0xFF55D6FF)
private val AiMuted = Color(0xFF91A4BC)
private val AiGood = Color(0xFF71E6B0)
private val AiBad = Color(0xFFFF7B7B)
private val AiWarn = Color(0xFFFFC66D)

private const val LOCAL_SYSTEM_PROMPT =
    "You are JARVIS, a concise on-device assistant running through local llama.cpp. " +
        "If you are unsure, say so. Do not claim to run shell commands or use the network."

@Composable
fun LocalAiScreen(manager: LocalModelManager, engine: LocalInferenceEngine, chat: MutableList<ChatMessage>) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var entries by remember { mutableStateOf<List<ModelEntry>>(emptyList()) }
    var resources by remember { mutableStateOf<ResourceSnapshot?>(null) }
    var loaded by remember { mutableStateOf<LoadedModel?>(engine.loadedModel()) }
    var status by remember {
        mutableStateOf("No model is bundled. Import a GGUF into app-private storage to enable on-device reasoning.")
    }
    var busy by remember { mutableStateOf(false) }
    var input by remember { mutableStateOf("") }
    val state by engine.state.collectAsState()
    val generating = state.status == GenerationStatus.GENERATING

    fun refresh() {
        scope.launch {
            val (list, snapshot) = withContext(Dispatchers.IO) {
                val found = runCatching { manager.listModels() }.getOrElse { emptyList() }
                val res = runCatching { ResourceMonitor.read() }.getOrNull()
                found to res
            }
            entries = list
            resources = snapshot
            loaded = engine.loadedModel()
        }
    }

    LaunchedEffect(Unit) { refresh() }

    val importLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null && !busy && !generating) {
            busy = true
            status = "Importing and validating GGUF metadata..."
            scope.launch {
                val outcome = runCatching { importModelFromUri(context, manager, uri) }
                outcome.onSuccess { entry ->
                    status = "Imported ${entry.file.name} (${entry.summary?.quantization ?: "GGUF"}, ${Formatting.bytes(entry.sizeBytes)})"
                }.onFailure { error ->
                    status = "Import failed: ${error.message ?: "unknown error"}"
                }
                entries = withContext(Dispatchers.IO) { runCatching { manager.listModels() }.getOrDefault(entries) }
                resources = withContext(Dispatchers.IO) { runCatching { ResourceMonitor.read() }.getOrNull() }
                busy = false
            }
        }
    }

    fun loadEntry(entry: ModelEntry) {
        if (busy || generating) return
        busy = true
        status = "Checking memory and loading ${entry.file.name}..."
        scope.launch {
            val outcome = runCatching { withContext(Dispatchers.IO) { engine.loadModel(entry, requestedCtx = 2048) } }
            outcome.onSuccess { model ->
                loaded = model
                val notes = if (model.fitNotes.isNotEmpty()) " - ${model.fitNotes.last()}" else ""
                status = "Loaded ${model.displayName} - ctx ${model.nCtx}, ${model.nThreads} threads, " +
                    "${model.loadMs} ms, llama.cpp ${model.llamaCppVersion}$notes"
            }.onFailure { error ->
                status = "Load failed: ${error.message ?: "unknown error"}"
            }
            loaded = engine.loadedModel()
            resources = withContext(Dispatchers.IO) { runCatching { ResourceMonitor.read() }.getOrNull() }
            busy = false
        }
    }

    fun unloadModel() {
        if (busy || generating) return
        busy = true
        scope.launch {
            runCatching { withContext(Dispatchers.IO) { engine.unload() } }
                .onSuccess { status = "Model unloaded and native memory released." }
                .onFailure { status = "Unload failed: ${it.message ?: "unknown error"}" }
            loaded = engine.loadedModel()
            resources = withContext(Dispatchers.IO) { runCatching { ResourceMonitor.read() }.getOrNull() }
            busy = false
        }
    }

    fun deleteEntry(entry: ModelEntry) {
        if (busy || generating) return
        if (engine.loadedModel()?.file?.absolutePath == entry.file.absolutePath) {
            status = "Unload the model before deleting its file."
            return
        }
        busy = true
        scope.launch {
            runCatching { withContext(Dispatchers.IO) { manager.delete(entry.file) } }
                .onSuccess { deleted ->
                    status = if (deleted) "Deleted ${entry.file.name}" else "File was already removed."
                }
                .onFailure { status = "Delete failed: ${it.message ?: "unknown error"}" }
            entries = withContext(Dispatchers.IO) { runCatching { manager.listModels() }.getOrDefault(entries) }
            busy = false
        }
    }

    fun sendMessage() {
        val text = input.trim()
        val model = loaded
        if (model == null) {
            status = "Offline: load a local GGUF model before chatting. No fake model replies are generated."
            return
        }
        if (text.isEmpty() || busy || generating) return
        input = ""
        chat.add(ChatMessage("user", text))
        if (chat.size > 40) repeat(chat.size - 40) { chat.removeAt(0) }
        val history = listOf(ChatMessage("system", LOCAL_SYSTEM_PROMPT)) + chat.takeLast(8)
        scope.launch {
            val outcome = runCatching {
                engine.generateAsync(history, maxTokens = 256, temperature = 0.2f, topP = 0.9f, topK = 40)
            }
            val result = outcome.getOrElse { error ->
                GenerationState(status = GenerationStatus.ERROR, error = error.message ?: "generation failed")
            }
            val reply = when (result.status) {
                GenerationStatus.COMPLETED -> result.text.ifBlank { "(empty response)" }
                GenerationStatus.CANCELLED -> result.text.ifBlank { "(cancelled before first token)" }
                else -> "[local generation error] ${result.error ?: "unknown error"}"
            }
            chat.add(ChatMessage("assistant", reply))
            if (chat.size > 40) repeat(chat.size - 40) { chat.removeAt(0) }
            resources = withContext(Dispatchers.IO) { runCatching { ResourceMonitor.read() }.getOrNull() }
        }
    }

    Column(
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("Local AI", fontSize = 22.sp, fontWeight = FontWeight.Bold)
                Text("On-device GGUF inference via llama.cpp JNI", color = AiMuted, fontSize = 12.sp)
            }
            if (busy) CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp, color = AiAccent)
            IconButton(onClick = { refresh() }, enabled = !busy && !generating) {
                Icon(Icons.Default.Refresh, contentDescription = "Refresh", tint = AiAccent)
            }
        }

        ResourceCard(resources)
        NativeStatusCard()

        Card(colors = CardDefaults.cardColors(containerColor = AiPanel)) {
            Row(Modifier.padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                if (busy) CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp, color = AiAccent)
                if (busy) Spacer(Modifier.width(10.dp))
                Text(status, color = AiMuted, fontSize = 12.sp, modifier = Modifier.weight(1f))
            }
        }

        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("PRIVATE GGUF MODELS", color = AiAccent, fontWeight = FontWeight.Bold, fontSize = 12.sp, letterSpacing = 1.sp)
                Text("Stored in app-private files/models. Not bundled in the APK or git.", color = AiMuted, fontSize = 11.sp)
            }
            Button(
                onClick = { importLauncher.launch(arrayOf("*/*")) },
                enabled = !busy && !generating,
            ) {
                Icon(Icons.Default.FileDownload, null, Modifier.size(16.dp))
                Spacer(Modifier.width(6.dp))
                Text("Import")
            }
        }

        if (entries.isEmpty()) {
            Card(colors = CardDefaults.cardColors(containerColor = AiPanelAlt), modifier = Modifier.fillMaxWidth()) {
                Text(
                    "No GGUF models yet. Choose Import and pick a .gguf file from device storage. " +
                        "The file is copied privately, validated, then listed here.",
                    color = AiMuted, fontSize = 12.sp, modifier = Modifier.padding(14.dp),
                )
            }
        } else {
            entries.forEach { entry ->
                ModelCard(
                    entry = entry,
                    loaded = loaded,
                    busy = busy,
                    generating = generating,
                    onLoad = { loadEntry(entry) },
                    onUnload = { unloadModel() },
                    onDelete = { deleteEntry(entry) },
                )
            }
        }

        Spacer(Modifier.height(2.dp))
        Text("LOCAL CHAT", color = AiAccent, fontWeight = FontWeight.Bold, fontSize = 12.sp, letterSpacing = 1.sp)
        val activeModel = loaded
        if (activeModel == null) {
            Card(colors = CardDefaults.cardColors(containerColor = AiPanelAlt), modifier = Modifier.fillMaxWidth()) {
                Text(
                    "No local model loaded. Offline mode: the app will not fabricate an AI answer. " +
                        "Import and load a GGUF model, or use the Agent tab with the Termux worker.",
                    color = AiMuted, fontSize = 12.sp, modifier = Modifier.padding(14.dp),
                )
            }
        } else {
            Text(
                "Loaded: ${activeModel.summary.name} - ${activeModel.summary.quantization ?: "GGUF"} - " +
                    "ctx ${activeModel.nCtx} - ${activeModel.nThreads} threads",
                color = AiGood, fontSize = 11.sp,
            )
            if (chat.isEmpty() && !generating) {
                Text("Ask a question. Generation runs fully on this device.", color = AiMuted, fontSize = 12.sp)
            }
            chat.takeLast(20).forEach { message ->
                val isUser = message.role == "user"
                Card(
                    colors = CardDefaults.cardColors(containerColor = if (isUser) Color(0xFF17304A) else AiPanel),
                    shape = RoundedCornerShape(10.dp),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(Modifier.padding(10.dp)) {
                        Text(
                            if (isUser) "YOU" else "JARVIS (local)",
                            color = if (isUser) AiAccent else AiGood,
                            fontSize = 10.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.sp,
                        )
                        Spacer(Modifier.height(4.dp))
                        Text(message.content, fontSize = 13.sp, color = Color.White)
                    }
                }
            }
            if (generating) {
                Card(colors = CardDefaults.cardColors(containerColor = AiPanel), modifier = Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(10.dp)) {
                        Text("JARVIS is generating...", color = AiAccent, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                        Spacer(Modifier.height(4.dp))
                        Text(state.text + " |", fontSize = 13.sp, color = Color.White)
                    }
                }
            } else if (state.status != GenerationStatus.IDLE) {
                val line = buildString {
                    append(state.modelName ?: "local_gguf")
                    append(" - ").append(state.generatedTokens).append(" tokens")
                    append(" - ").append(String.format(java.util.Locale.US, "%.2f", state.tokensPerSecond)).append(" tok/s")
                    append(" - ").append(Formatting.duration(state.elapsedMs))
                    append(" - ").append(state.finishReason)
                    if (state.status == GenerationStatus.ERROR && state.error != null) append(" - ").append(state.error)
                }
                Text(line, color = if (state.status == GenerationStatus.ERROR) AiBad else AiMuted, fontSize = 11.sp)
            }
            Row(verticalAlignment = Alignment.Bottom) {
                OutlinedTextField(
                    value = input,
                    onValueChange = { input = it },
                    modifier = Modifier.weight(1f),
                    label = { Text("Message local model") },
                    enabled = !generating && !busy,
                    maxLines = 4,
                )
                Spacer(Modifier.width(8.dp))
                if (generating) {
                    OutlinedButton(onClick = { engine.cancel() }) { Text("Cancel") }
                } else {
                    Button(onClick = { sendMessage() }, enabled = input.isNotBlank() && !busy) {
                        Icon(Icons.Default.Send, null, Modifier.size(16.dp))
                    }
                }
            }
            Text(
                "Single-model engine: one generation at a time. Cancel stops the sampler between tokens. " +
                    "Model files and prompts stay on this device.",
                color = AiMuted, fontSize = 10.sp,
            )
        }
    }
}

@Composable
private fun NativeStatusCard() {
    val available = LlamaBridge.isAvailable
    Card(colors = CardDefaults.cardColors(containerColor = AiPanelAlt), modifier = Modifier.fillMaxWidth()) {
        Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier.size(9.dp).background(if (available) AiGood else AiBad, RoundedCornerShape(50)),
            )
            Spacer(Modifier.width(10.dp))
            Column {
                Text(
                    if (available) "llama.cpp backend ${LlamaBridge.version}" else "Native llama.cpp backend unavailable",
                    fontSize = 12.sp, fontWeight = FontWeight.Bold, color = if (available) Color.White else AiBad,
                )
                Text(
                    if (available) {
                        "CPU backend" + if (LlamaBridge.supportsGpuOffload) " + GPU offload available" else " (GPU offload not built in)"
                    } else {
                        LlamaBridge.loadError.ifBlank { "libjarvis_jni.so could not be loaded on this ABI." }
                    },
                    color = AiMuted, fontSize = 11.sp,
                )
            }
        }
    }
}

@Composable
private fun ResourceCard(snapshot: ResourceSnapshot?) {
    Card(colors = CardDefaults.cardColors(containerColor = AiPanel), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("DEVICE RESOURCES", color = AiAccent, fontWeight = FontWeight.Bold, fontSize = 11.sp, letterSpacing = 1.sp)
            if (snapshot == null) {
                Text("Sampling /proc resources...", color = AiMuted, fontSize = 12.sp)
            } else {
                val hot = snapshot.thermalState == "hot"
                Text(
                    "Memory available ${Formatting.bytes(snapshot.availableBytes)} / ${Formatting.bytes(snapshot.totalBytes)} " +
                        "(${String.format(java.util.Locale.US, "%.0f", snapshot.availableRatio * 100)}%)",
                    color = Color.White, fontSize = 12.sp,
                )
                Text(
                    "CPUs ${snapshot.cpuCount} - threads ${MemoryEstimator.chooseThreads(snapshot.cpuCount)} - " +
                        "load " + (if (snapshot.loadAverage.isEmpty()) "n/a" else String.format(java.util.Locale.US, "%.2f", snapshot.loadAverage.first())) +
                        " - thermal ${snapshot.thermalState}" +
                        (snapshot.thermalMaxCelsius?.let { String.format(java.util.Locale.US, " (%.1f C)", it) } ?: ""),
                    color = if (hot) AiWarn else AiMuted, fontSize = 11.sp,
                )
                Text(
                    "Loads reduce context automatically when free memory is tight (18% reserved).",
                    color = AiMuted, fontSize = 10.sp,
                )
            }
        }
    }
}

@Composable
private fun ModelCard(
    entry: ModelEntry,
    loaded: LoadedModel?,
    busy: Boolean,
    generating: Boolean,
    onLoad: () -> Unit,
    onUnload: () -> Unit,
    onDelete: () -> Unit,
) {
    val isLoaded = loaded?.file?.absolutePath == entry.file.absolutePath
    Card(colors = CardDefaults.cardColors(containerColor = AiPanelAlt), modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(entry.file.name, fontWeight = FontWeight.Bold, fontSize = 13.sp, color = Color.White)
                    val summary = entry.summary
                    if (summary != null) {
                        Text(
                            "${summary.quantization ?: "GGUF"} - ${summary.architecture} - " +
                                "${summary.contextLength} ctx train - ${Formatting.bytes(entry.sizeBytes)}",
                            color = AiMuted, fontSize = 11.sp,
                        )
                        Text(
                            "layers ${summary.blockCount}, embd ${summary.embeddingLength}, heads ${summary.headCount}/${summary.headCountKv}, " +
                                "vocab ${summary.vocabSize ?: "?"}",
                            color = AiMuted, fontSize = 10.sp,
                        )
                    } else {
                        Text("${Formatting.bytes(entry.sizeBytes)} - invalid GGUF", color = AiBad, fontSize = 11.sp)
                    }
                }
                if (isLoaded) {
                    Box(Modifier.size(9.dp).background(AiGood, RoundedCornerShape(50)))
                }
            }
            if (!entry.valid) {
                Text(entry.error ?: "Invalid GGUF file", color = AiBad, fontSize = 11.sp)
            }
            if (isLoaded && loaded != null) {
                Text(
                    "Loaded - ctx ${loaded.nCtx}, threads ${loaded.nThreads}, batch ${loaded.nBatch}",
                    color = AiGood, fontSize = 11.sp,
                )
                if (loaded.fitNotes.isNotEmpty()) {
                    Text(loaded.fitNotes.joinToString(" "), color = AiWarn, fontSize = 10.sp)
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                if (isLoaded) {
                    OutlinedButton(onClick = onUnload, enabled = !busy && !generating) { Text("Unload") }
                } else {
                    Button(onClick = onLoad, enabled = !busy && !generating && entry.valid) { Text("Load") }
                }
                TextButton(
                    onClick = onDelete,
                    enabled = !busy && !generating && !isLoaded,
                ) {
                    Icon(Icons.Default.Delete, null, Modifier.size(16.dp), tint = if (isLoaded) AiMuted else AiBad)
                    Spacer(Modifier.width(4.dp))
                    Text("Delete", color = if (isLoaded) AiMuted else AiBad)
                }
            }
        }
    }
}
