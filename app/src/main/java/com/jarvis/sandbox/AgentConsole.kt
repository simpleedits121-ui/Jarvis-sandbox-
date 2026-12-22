package com.jarvis.sandbox

import android.os.Handler
import android.os.Looper
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Bolt
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Security
import androidx.compose.material.icons.filled.Send
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import kotlin.concurrent.thread

private data class AgentChatLine(val role: String, val content: String)
private data class AgentApproval(val id: String, val action: String, val reason: String)
private data class AgentSkill(val id: String, val name: String, val description: String, val enabled: Boolean)

@Composable
fun AgentScreen(workerUrl: String, workerToken: String) {
    val requestScope = remember { WorkerRequestScope() }
    DisposableEffect(requestScope) { onDispose { requestScope.cancel() } }
    val mainHandler = remember { Handler(Looper.getMainLooper()) }
    var localBase by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("http://127.0.0.1:8080/v1") }
    var localModel by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("") }
    var chatModelRoute by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("") }
    var sceneModelRoute by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("") }
    var reviewModelRoute by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("") }
    var detectedModels by remember { mutableStateOf<List<String>>(emptyList()) }
    var detectedModelDetails by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var modelProbeStatus by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("Local server not tested yet.") }
    var configOpen by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf(true) }
    var configStatus by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("Worker not checked. Start the Termux worker first.") }
    var skills by remember { mutableStateOf<List<AgentSkill>>(emptyList()) }
    var skillsStatus by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("Checking registered skills…") }
    var busy by remember { mutableStateOf(false) }
    var input by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("") }
    var provider by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("No model selected") }
    var trace by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("Local-only routing: local GGUF endpoint → deterministic CPU workers. No cloud fallback.") }
    val messages = androidx.compose.runtime.saveable.rememberSaveable(
        saver = androidx.compose.runtime.saveable.Saver<
            androidx.compose.runtime.snapshots.SnapshotStateList<AgentChatLine>, String
        >(
            save = { state ->
                JSONArray().apply {
                    state.forEach { put(JSONObject().put("role", it.role).put("content", it.content)) }
                }.toString()
            },
            restore = { raw ->
                mutableStateListOf<AgentChatLine>().apply {
                    val array = JSONArray(raw)
                    for (i in 0 until array.length()) {
                        val item = array.optJSONObject(i) ?: continue
                        add(AgentChatLine(item.optString("role"), item.optString("content")))
                    }
                }
            }
        )
    ) { mutableStateListOf<AgentChatLine>() }
    val approvals = androidx.compose.runtime.saveable.rememberSaveable(
        saver = androidx.compose.runtime.saveable.Saver<
            androidx.compose.runtime.snapshots.SnapshotStateList<AgentApproval>, String
        >(
            save = { state ->
                JSONArray().apply {
                    state.forEach { put(JSONObject().put("id", it.id).put("action", it.action).put("reason", it.reason)) }
                }.toString()
            },
            restore = { raw ->
                mutableStateListOf<AgentApproval>().apply {
                    val array = JSONArray(raw)
                    val start = (array.length() - 30).coerceAtLeast(0)
                    for (i in start until array.length()) {
                        val item = array.optJSONObject(i) ?: continue
                        add(AgentApproval(
                            item.optString("id").take(160),
                            item.optString("action").take(500),
                            item.optString("reason").take(2000)
                        ))
                    }
                }
            }
        )
    ) { mutableStateListOf<AgentApproval>() }

    // Bound restored chat state to keep long sessions lightweight.
    fun appendMessage(line: AgentChatLine) {
        messages.add(line.copy(content = line.content.take(6000)))
        while (messages.size > 60) messages.removeAt(0)
    }

    // Keep pending-approval UI and saved instance state bounded in long sessions.
    fun appendApproval(approval: AgentApproval) {
        approvals.removeAll { it.id == approval.id }
        approvals.add(approval.copy(
            id = approval.id.take(160),
            action = approval.action.take(500),
            reason = approval.reason.take(2000)
        ))
        while (approvals.size > 30) approvals.removeAt(0)
    }

    fun refreshApprovals() {
        if (!requestScope.isActive) return
        val base = workerUrl
        val token = workerToken
        thread {
            val result = runCatching {
                agentHttp(base, "/api/v1/agent/approvals", token, "GET", requestScope = requestScope)
            }
            requestScope.post(mainHandler) {
                approvals.clear()
                result.getOrNull()?.optJSONArray("approvals")?.let { array ->
                    for (i in 0 until array.length()) {
                        val item = array.optJSONObject(i) ?: continue
                        appendApproval(AgentApproval(
                            item.optString("approval_id"),
                            item.optString("action"),
                            item.optString("reason")
                        ))
                    }
                }
            }
        }
    }

    fun refreshSkills() {
        val base = workerUrl
        val token = workerToken
        thread {
            val result = runCatching { agentHttp(base, "/api/v1/skills", token, "GET", requestScope = requestScope) }
            requestScope.post(mainHandler) {
                result.onSuccess { json ->
                    val rows = json.optJSONArray("skills")
                    skills = if (rows == null) emptyList() else buildList {
                        for (index in 0 until rows.length()) {
                            val row = rows.optJSONObject(index) ?: continue
                            add(AgentSkill(row.optString("skill_id"), row.optString("name"),
                                row.optString("description"), row.optBoolean("enabled", true)))
                        }
                    }
                    skillsStatus = "${skills.size} trusted built-in skills registered"
                }.onFailure { skillsStatus = "Skill registry unavailable: ${it.message}" }
            }
        }
    }

    fun setSkillEnabled(skill: AgentSkill, enabled: Boolean) {
        val base = workerUrl
        val token = workerToken
        thread {
            val result = runCatching {
                agentHttp(base, "/api/v1/skills/${skill.id}/state", token, "PUT",
                    JSONObject().put("enabled", enabled), requestScope)
            }
            requestScope.post(mainHandler) {
                result.onSuccess { refreshSkills() }
                    .onFailure { skillsStatus = "Could not update ${skill.name}: ${it.message}" }
            }
        }
    }

    fun loadConfig() {
        busy = true
        val base = workerUrl
        val token = workerToken
        thread {
            val result = runCatching { agentHttp(base, "/api/v1/agent/config", token, "GET", requestScope = requestScope) }
            requestScope.post(mainHandler) {
                result.onSuccess { json ->
                    localBase = json.optString("local_base_url", localBase)
                    localModel = json.optString("local_model", localModel)
                    val routes = json.optJSONObject("model_routes")
                    chatModelRoute = routes?.optString("chat", "") ?: ""
                    sceneModelRoute = routes?.optString("scene", "") ?: ""
                    reviewModelRoute = routes?.optString("review", "") ?: ""
                    configStatus = "Connected • ${json.optString("strategy", "local-only")}" 
                }.onFailure { configStatus = "Worker unavailable: ${it.message}" }
                busy = false
            }
            if (requestScope.isActive) refreshApprovals()
            if (requestScope.isActive) refreshSkills()
        }
    }

    fun discoverLocalModels() {
        if (busy) return
        busy = true
        modelProbeStatus = "Checking the local OpenAI-compatible /models endpoint…"
        val base = workerUrl
        val token = workerToken
        thread {
            val result = runCatching {
                agentHttp(base, "/api/v1/agent/local-models", token, "GET", requestScope = requestScope)
            }
            requestScope.post(mainHandler) {
                result.onSuccess { json ->
                    val available = json.optBoolean("available", false)
                    val array = json.optJSONArray("models")
                    detectedModels = if (array == null) emptyList() else
                        (0 until minOf(array.length(), 100)).mapNotNull { i ->
                            array.optString(i).takeIf { it.isNotBlank() }
                        }
                    val metadata = json.optJSONArray("model_metadata")
                    detectedModelDetails = if (metadata == null) emptyMap() else buildMap {
                        for (i in 0 until minOf(metadata.length(), 100)) {
                            val item = metadata.optJSONObject(i) ?: continue
                            val id = item.optString("id")
                            if (id.isBlank()) continue
                            val parts = buildList {
                                item.optInt("context_length", 0).takeIf { it > 0 }?.let { add("context $it") }
                                item.optString("quantization").takeIf { it.isNotBlank() }?.let { add(it) }
                                item.optString("architecture").takeIf { it.isNotBlank() }?.let { add(it) }
                                item.optLong("size_bytes", 0).takeIf { it > 0 }?.let { add("${it / (1024 * 1024)} MiB") }
                            }
                            if (parts.isNotEmpty()) put(id, parts.joinToString(" • "))
                        }
                    }
                    modelProbeStatus = if (available) {
                        "Local server reachable • ${detectedModels.size} model IDs discovered"
                    } else {
                        "Local server unavailable • no cloud fallback • ${json.optString("error", "connection failed")}"
                    }
                    if (localModel.isBlank() && detectedModels.size == 1) localModel = detectedModels.first()
                }.onFailure { modelProbeStatus = "Discovery failed: ${it.message}" }
                busy = false
            }
        }
    }

    fun saveConfig() {
        busy = true
        val base = workerUrl
        val token = workerToken
        val localUrl = localBase
        val localId = localModel
        val routes = JSONObject()
        chatModelRoute.trim().takeIf { it.isNotEmpty() }?.let { routes.put("chat", it) }
        sceneModelRoute.trim().takeIf { it.isNotEmpty() }?.let { routes.put("scene", it) }
        reviewModelRoute.trim().takeIf { it.isNotEmpty() }?.let { routes.put("review", it) }
        thread {
            val body = JSONObject()
                .put("local_base_url", localUrl)
                .put("local_model", localId)
                .put("model_routes", routes)
            val result = runCatching { agentHttp(base, "/api/v1/agent/config", token, "POST", body, requestScope) }
            requestScope.post(mainHandler) {
                result.onSuccess { json ->
                    configStatus = "Saved local GGUF settings on this device • no cloud fallback"
                }.onFailure { configStatus = "Save failed: ${it.message}" }
                busy = false
            }
        }
    }

    fun sendMessage() {
        val prompt = input.trim()
        if (prompt.isEmpty() || busy) return
        appendMessage(AgentChatLine("user", prompt))
        input = ""
        busy = true
        val base = workerUrl
        val token = workerToken
        val history = JSONArray()
        messages.dropLast(1).takeLast(12).forEach { line ->
            history.put(JSONObject().put("role", line.role).put("content", line.content))
        }
        thread {
            val body = JSONObject().put("message", prompt).put("history", history)
            val result = runCatching {
                agentHttp(base, "/api/v1/agent/chat", token, "POST", body, requestScope,
                    readTimeoutMs = 160_000)
            }
            requestScope.post(mainHandler) {
                result.onSuccess { json ->
                    val reply = json.optString("reply", "Task completed.")
                    provider = json.optString("provider", "worker")
                    val actions = json.optJSONArray("actions")
                    val actionLines = mutableListOf<String>()
                    if (actions != null) {
                        for (i in 0 until actions.length()) {
                            val action = actions.optJSONObject(i) ?: continue
                            actionLines.add(action.optString("result", action.toString()))
                            val pending = action.optJSONObject("pending_approval")
                            if (pending != null) appendApproval(
                                AgentApproval(
                                    pending.optString("approval_id"),
                                    pending.optString("action"),
                                    pending.optString("reason")
                                )
                            )
                        }
                    }
                    val fallbackErrors = json.optJSONArray("fallback_errors")
                    val traceArray = json.optJSONArray("worker_trace")
                    val workflow = json.optJSONObject("workflow")
                    trace = buildString {
                        if (traceArray != null) for (i in 0 until traceArray.length()) append("• ").append(traceArray.optString(i)).append('\n')
                        if (workflow != null) {
                            append("• Project ").append(workflow.optString("project_id"))
                                .append(" • ").append(workflow.optString("status"))
                                .append(" • swarm ").append(workflow.optString("swarm_status")).append('\n')
                        }
                        if (fallbackErrors != null && fallbackErrors.length() > 0) {
                            append("Provider fallback details:\n")
                            for (i in 0 until fallbackErrors.length()) append("• ").append(fallbackErrors.optString(i)).append('\n')
                        }
                    }.ifBlank { "Task routed through $provider." }
                    val workflowSummary = if (workflow == null) "" else
                        "\n\nProject ${workflow.optString("project_id")} • ${workflow.optString("status")}" +
                            workflow.optJSONObject("artifact")?.let { "\nGLB: ${it.optString("filename")}" }.orEmpty()
                    appendMessage(AgentChatLine("assistant", reply +
                        (if (actionLines.isNotEmpty()) "\n\nWorker results:\n" + actionLines.joinToString("\n") else "") +
                        workflowSummary))
                    refreshApprovals()
                }.onFailure {
                    appendMessage(AgentChatLine("assistant", "I couldn't reach the local worker: ${it.message}. Start worker/run_termux.sh in Termux and retry."))
                }
                busy = false
            }
        }
    }

    fun decideApproval(id: String, approved: Boolean) {
        busy = true
        val base = workerUrl
        val token = workerToken
        thread {
            val body = JSONObject().put("approved", approved)
            val result = runCatching { agentHttp(base, "/api/v1/agent/approvals/$id", token, "POST", body, requestScope) }
            requestScope.post(mainHandler) {
                result.onSuccess { json ->
                    appendMessage(AgentChatLine("assistant", json.optString("result", if (approved) "Approved." else "Rejected.")))
                    approvals.removeAll { it.id == id }
                }.onFailure { configStatus = "Approval action failed: ${it.message}" }
                busy = false
                refreshApprovals()
            }
        }
    }

    LaunchedEffect(workerUrl, workerToken) { loadConfig() }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(12.dp)
    ) {
        Text("JARVIS SWARM", fontSize = 22.sp, fontWeight = FontWeight.Bold)
        Text("Local AI Director • Offline workers • Approval-controlled tools", color = Color(0xFF91A4BC), fontSize = 12.sp)
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF14283B)), shape = RoundedCornerShape(14.dp)) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.Bolt, tint = Color(0xFF55D6FF), contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text("LOCAL-FIRST ROUTER", fontWeight = FontWeight.Bold, color = Color(0xFF55D6FF))
                }
                Text("Local GGUF model → built-in CPU workers. Remote services are disabled.", color = Color(0xFFD3E3F0), fontSize = 12.sp)
                Text(configStatus, color = Color(0xFFB7C6D8), fontSize = 11.sp)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { loadConfig() }, enabled = !busy) {
                        Icon(Icons.Default.Refresh, null); Text(" Refresh")
                    }
                    TextButton(onClick = { configOpen = !configOpen }) { Text(if (configOpen) "Hide settings" else "Model settings") }
                }
            }
        }

        if (configOpen) {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF111B2B))) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                    Text("LOCAL MODEL (GGUF SERVER)", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                    OutlinedTextField(localBase, { localBase = it }, modifier = Modifier.fillMaxWidth(), label = { Text("Local OpenAI-compatible URL") }, singleLine = true)
                    OutlinedTextField(localModel, { localModel = it }, modifier = Modifier.fillMaxWidth(), label = { Text("Local model ID") }, supportingText = { Text("Choose a discovered model or enter the ID reported by llama.cpp") }, singleLine = true)
                    Text("Optional task routes override the default model ID. All routes use this loopback server and share one inference slot.", color = Color(0xFF91A4BC), fontSize = 10.sp)
                    OutlinedTextField(chatModelRoute, { chatModelRoute = it }, modifier = Modifier.fillMaxWidth(), label = { Text("Chat model ID (optional)") }, singleLine = true)
                    OutlinedTextField(sceneModelRoute, { sceneModelRoute = it }, modifier = Modifier.fillMaxWidth(), label = { Text("Scene planning model ID (optional)") }, singleLine = true)
                    OutlinedTextField(reviewModelRoute, { reviewModelRoute = it }, modifier = Modifier.fillMaxWidth(), label = { Text("Swarm review model ID (optional)") }, singleLine = true)
                    OutlinedButton(onClick = { discoverLocalModels() }, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                        Icon(Icons.Default.Refresh, null); Spacer(Modifier.width(7.dp)); Text("Discover local models")
                    }
                    Text(modelProbeStatus, color = Color(0xFFB7C6D8), fontSize = 10.sp)
                    detectedModels.take(8).forEach { modelId ->
                        Column(Modifier.fillMaxWidth()) {
                            TextButton(onClick = { localModel = modelId }, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                                Text(if (localModel == modelId) "✓  $modelId" else modelId, color = Color(0xFF55D6FF))
                            }
                            detectedModelDetails[modelId]?.let { detail ->
                                Text(detail, Modifier.padding(start = 12.dp, bottom = 4.dp), color = Color(0xFF91A4BC), fontSize = 9.sp)
                            }
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) {
                                TextButton(onClick = { chatModelRoute = modelId }, enabled = !busy) { Text("Use for chat", fontSize = 9.sp) }
                                TextButton(onClick = { sceneModelRoute = modelId }, enabled = !busy) { Text("Use for scenes", fontSize = 9.sp) }
                                TextButton(onClick = { reviewModelRoute = modelId }, enabled = !busy) { Text("Use for review", fontSize = 9.sp) }
                            }
                        }
                    }
                    Text("100% local mode: this app does not send prompts or files to cloud AI services.", color = Color(0xFF91A4BC), fontSize = 10.sp)
                    Button(onClick = { saveConfig() }, enabled = !busy, modifier = Modifier.fillMaxWidth()) { Text("Save local model settings") }
                }
            }
        }

        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF111B2B))) {
            Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                Text("TRUSTED SKILLS", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                Text(skillsStatus, color = Color(0xFF91A4BC), fontSize = 10.sp)
                skills.forEach { skill ->
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(skill.name, color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                            Text(skill.description, color = Color(0xFF91A4BC), fontSize = 10.sp)
                        }
                        Switch(checked = skill.enabled, onCheckedChange = { setSkillEnabled(skill, it) }, enabled = !busy)
                    }
                }
                Text("Only bundled, registered handlers run. Destructive tools still require approval.", color = Color(0xFF91A4BC), fontSize = 10.sp)
            }
        }

        Text("DIRECTOR CHAT", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
        if (messages.isEmpty()) {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF111B2B))) {
                Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Give JARVIS a task", fontWeight = FontWeight.Bold)
                    Text("Try: Create a small anime laboratory scene with a desk, chair, monitor, plant and cinematic camera movement.", color = Color(0xFFB7C6D8), fontSize = 12.sp)
                    Text("The first local worker build creates an OBJ preview and a Blender Python scene script. It does not yet reconstruct a real person from a selfie.", color = Color(0xFF91A4BC), fontSize = 11.sp)
                }
            }
        }
        messages.forEach { line ->
            Card(colors = CardDefaults.cardColors(containerColor = if (line.role == "user") Color(0xFF183149) else Color(0xFF111B2B))) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(if (line.role == "user") "YOU" else "JARVIS • $provider", color = Color(0xFF55D6FF), fontSize = 10.sp, fontWeight = FontWeight.Bold)
                    Text(line.content, color = Color.White, fontSize = 13.sp)
                }
            }
        }
        OutlinedTextField(input, { input = it }, modifier = Modifier.fillMaxWidth(), label = { Text("Tell JARVIS what to build or do") }, minLines = 2, maxLines = 5)
        Button(onClick = { sendMessage() }, enabled = !busy && input.isNotBlank(), modifier = Modifier.fillMaxWidth()) {
            if (busy) CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp) else Icon(Icons.Default.Send, null)
            Spacer(Modifier.width(8.dp)); Text("Send to JARVIS Director")
        }
        if (trace.isNotBlank()) {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF09121D))) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("WORKER TRACE", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 10.sp)
                    Text(trace, color = Color(0xFFB7F6D2), fontSize = 11.sp)
                }
            }
        }
        if (approvals.isNotEmpty()) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.Security, tint = Color(0xFFFFC66D), contentDescription = null)
                Spacer(Modifier.width(7.dp))
                Text("DESTRUCTIVE ACTION APPROVALS", color = Color(0xFFFFC66D), fontWeight = FontWeight.Bold, fontSize = 11.sp)
            }
            approvals.forEach { approval ->
                Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF2B2116))) {
                    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(approval.action, fontWeight = FontWeight.Bold)
                        Text(approval.reason, color = Color(0xFFE5D6C2), fontSize = 12.sp)
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(onClick = { decideApproval(approval.id, true) }, enabled = !busy) {
                                Icon(Icons.Default.CheckCircle, null); Text(" Approve")
                            }
                            OutlinedButton(onClick = { decideApproval(approval.id, false) }, enabled = !busy) { Text("Reject") }
                        }
                    }
                }
            }
        }
        Text("Safety: no unrestricted shell. File deletion, overwrites and Blender script execution require explicit approval.", color = Color(0xFF91A4BC), fontSize = 10.sp)
    }
}

internal class WorkerRequestScope {
    @Volatile private var cancelled = false
    private val connections = java.util.concurrent.ConcurrentHashMap.newKeySet<HttpURLConnection>()
    val isActive: Boolean get() = !cancelled

    fun track(connection: HttpURLConnection) {
        if (cancelled) {
            connection.disconnect()
            throw java.util.concurrent.CancellationException("Module is no longer active")
        }
        connections.add(connection)
        if (cancelled && connections.remove(connection)) {
            connection.disconnect()
            throw java.util.concurrent.CancellationException("Module is no longer active")
        }
    }

    fun release(connection: HttpURLConnection) { connections.remove(connection) }

    fun cancel() {
        cancelled = true
        connections.toList().forEach { connection ->
            if (connections.remove(connection)) runCatching { connection.disconnect() }
        }
    }

    fun post(handler: Handler, action: () -> Unit) {
        handler.post { if (isActive) action() }
    }

    fun postMain(action: () -> Unit) {
        Handler(Looper.getMainLooper()).post { if (isActive) action() }
    }
}

internal fun agentHttp(
    baseUrl: String,
    path: String,
    token: String,
    method: String,
    body: JSONObject? = null,
    requestScope: WorkerRequestScope,
    readTimeoutMs: Int = 20_000
): JSONObject {
    val base = baseUrl.trim().trimEnd('/')
    val connection = (URL(base + path).openConnection() as HttpURLConnection).apply {
        requestMethod = method
        connectTimeout = 5000
        readTimeout = readTimeoutMs.coerceIn(5_000, 180_000)
        setRequestProperty("Accept", "application/json")
        if (token.isNotBlank()) setRequestProperty("Authorization", "Bearer $token")
        if (body != null) {
            doOutput = true
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
        }
    }
    requestScope.track(connection)
    try {
        if (!requestScope.isActive) throw java.util.concurrent.CancellationException("Module is no longer active")
        if (body != null) connection.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
        val code = connection.responseCode
        val stream = if (code in 200..299) connection.inputStream else connection.errorStream
        val text = stream?.bufferedReader()?.use { it.readText() } ?: "{}"
        if (code !in 200..299) throw IllegalStateException("HTTP $code: $text")
        return JSONObject(text)
    } finally {
        requestScope.release(connection)
        connection.disconnect()
    }
}
