package com.jarvis.sandbox

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Memory
import androidx.compose.material.icons.filled.Send
import androidx.compose.material.icons.filled.UploadFile
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

private data class LocalChatMessage(val role: String, val text: String)

@Composable
fun LocalLlmScreen(workspace: File) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val modelDir = remember { File(context.filesDir, "models").apply { mkdirs() } }
    var models by remember { mutableStateOf(modelDir.listFiles()?.filter { it.isFile && it.extension.equals("gguf", true) } ?: emptyList()) }
    var selected by remember { mutableStateOf(models.firstOrNull()) }
    var loaded by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("Import a GGUF model stored on this device.") }
    var prompt by remember { mutableStateOf("") }
    var contextSize by remember { mutableIntStateOf(2048) }
    var threads by remember { mutableIntStateOf(4) }
    var maxTokens by remember { mutableIntStateOf(256) }
    val messages = remember { mutableStateListOf<LocalChatMessage>() }

    val importModel = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null) {
            busy = true
            status = "Copying model into private app storage…"
            scope.launch {
                val result = withContext(Dispatchers.IO) {
                    runCatching {
                        val displayName = localModelDisplayName(context.contentResolver, uri) ?: "model.gguf"
                        require(displayName.endsWith(".gguf", ignoreCase = true)) { "Choose a .gguf model file." }
                        val safeName = displayName.substringAfterLast('/').substringAfterLast('\\').replace(Regex("[^A-Za-z0-9._-]"), "_")
                        val destination = File(modelDir, safeName).canonicalFile
                        require(destination.parentFile == modelDir.canonicalFile)
                        context.contentResolver.openInputStream(uri)?.use { input ->
                            destination.outputStream().buffered().use { output -> input.copyTo(output) }
                        } ?: error("Android could not open the selected file.")
                        destination
                    }
                }
                result.onSuccess { file ->
                    models = modelDir.listFiles()?.filter { it.isFile && it.extension.equals("gguf", true) } ?: emptyList()
                    selected = file
                    status = "Imported ${file.name} • ${"%.2f".format(file.length() / 1073741824.0)} GiB"
                }.onFailure { status = "Import failed: ${it.message}" }
                busy = false
            }
        }
    }

    fun unloadModel() {
        if (loaded) runCatching { LocalLlmNative.nativeUnload() }
        loaded = false
    }
    fun loadModel(file: File) {
        if (busy) return
        busy = true
        status = "Loading model into RAM. Large models may take time…"
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                runCatching { LocalLlmNative.nativeLoad(file.absolutePath, contextSize, threads) }
            }
            result.onSuccess {
                loaded = it
                status = if (it) "Model loaded • inference stays on this device" else "Model load failed. Check available RAM and GGUF compatibility."
                if (it) messages.clear()
            }.onFailure { status = "Runtime error: ${it.message}" }
            busy = false
        }
    }
    fun send() {
        val text = prompt.trim()
        if (text.isEmpty() || !loaded || busy) return
        prompt = ""
        messages.add(LocalChatMessage("user", text))
        val conversation = messages.takeLast(12).joinToString("\n") { "${it.role}: ${it.text}" }
        busy = true
        status = "Generating locally…"
        scope.launch {
            val result = withContext(Dispatchers.IO) {
                runCatching { LocalLlmNative.nativeGenerate(conversation, contextSize, threads, maxTokens) }
            }
            result.onSuccess { messages.add(LocalChatMessage("assistant", it.ifBlank { "(No text returned by model.)" })) }
                .onFailure { messages.add(LocalChatMessage("assistant", "Inference error: ${it.message}")) }
            status = "Ready • offline inference"
            busy = false
        }
    }
    DisposableEffect(loaded) {
        onDispose { if (loaded) runCatching { LocalLlmNative.nativeUnload() } }
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Default.Memory, tint = Color(0xFF55D6FF), contentDescription = null)
            Spacer(Modifier.width(8.dp))
            Text("ON-DEVICE LLM", fontWeight = FontWeight.Bold, fontSize = 19.sp)
        }
        Text("GGUF inference • llama.cpp • no server • no cloud fallback", color = Color(0xFF91A4BC), fontSize = 11.sp)
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF112235)), shape = RoundedCornerShape(16.dp)) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                Text("MODEL LIBRARY", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                Text("Models are copied into JARVIS private storage. They remain available offline and are not uploaded.", fontSize = 12.sp, color = Color(0xFFB7C6D8))
                OutlinedButton(onClick = { importModel.launch(arrayOf("*/*")) }, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Default.UploadFile, null); Spacer(Modifier.width(7.dp)); Text("Import GGUF model")
                }
                if (models.isEmpty()) Text("No GGUF models imported yet.", color = Color(0xFF91A4BC), fontSize = 12.sp)
                models.forEach { file ->
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        RadioButton(selected = selected == file, onClick = { selected = file; if (loaded) unloadModel() }, enabled = !busy)
                        Column(Modifier.weight(1f)) {
                            Text(file.name, fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                            Text("${"%.2f".format(file.length() / 1073741824.0)} GiB", color = Color(0xFF91A4BC), fontSize = 10.sp)
                        }
                        if (selected == file && loaded) Text("LOADED", color = Color(0xFF8EDBB5), fontSize = 10.sp, fontWeight = FontWeight.Bold)
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(onClick = { selected?.let { loadModel(it) } }, enabled = selected != null && !busy, modifier = Modifier.weight(1f)) { Text(if (loaded) "Reload model" else "Load model") }
                    OutlinedButton(onClick = { unloadModel(); status = "Model unloaded." }, enabled = loaded && !busy) { Text("Unload") }
                }
                Text(status, color = Color(0xFFB7F6D2), fontSize = 11.sp)
            }
        }
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF111B2B))) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("INFERENCE SETTINGS", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                Text("Context length: $contextSize tokens", fontSize = 12.sp)
                Slider(value = contextSize.toFloat(), onValueChange = { contextSize = it.toInt() }, valueRange = 512f..4096f, steps = 6, enabled = !loaded && !busy)
                Text("CPU threads: $threads", fontSize = 12.sp)
                Slider(value = threads.toFloat(), onValueChange = { threads = it.toInt() }, valueRange = 1f..8f, steps = 6, enabled = !loaded && !busy)
                Text("Maximum response: $maxTokens tokens", fontSize = 12.sp)
                Slider(value = maxTokens.toFloat(), onValueChange = { maxTokens = it.toInt() }, valueRange = 64f..1024f, steps = 14, enabled = !busy)
            }
        }
        Text("LOCAL CHAT", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
        messages.forEach { line ->
            Card(colors = CardDefaults.cardColors(containerColor = if (line.role == "user") Color(0xFF183149) else Color(0xFF111B2B))) {
                Column(Modifier.padding(12.dp)) {
                    Text(if (line.role == "user") "YOU" else "LOCAL MODEL", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 10.sp)
                    Text(line.text, color = Color.White, fontSize = 13.sp)
                }
            }
        }
        OutlinedTextField(prompt, { prompt = it }, modifier = Modifier.fillMaxWidth(), label = { Text("Message the local model") }, minLines = 2, maxLines = 5, enabled = loaded && !busy)
        Button(onClick = { send() }, enabled = loaded && !busy && prompt.isNotBlank(), modifier = Modifier.fillMaxWidth()) {
            if (busy) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp) else Icon(Icons.Default.Send, null)
            Spacer(Modifier.width(8.dp)); Text("Generate offline")
        }
        Text("CPU-only baseline in this build. Performance depends on model size, quantization, RAM and thermal limits. GPU acceleration is not enabled yet.", color = Color(0xFF91A4BC), fontSize = 10.sp)
    }
}


private fun localModelDisplayName(resolver: android.content.ContentResolver, uri: Uri): String? {
    resolver.query(uri, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
        if (cursor.moveToFirst()) return cursor.getString(0)
    }
    return null
}
