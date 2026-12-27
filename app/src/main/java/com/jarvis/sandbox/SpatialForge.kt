package com.jarvis.sandbox

import androidx.compose.foundation.Canvas
import androidx.compose.ui.Alignment
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.FileDownload
import androidx.compose.material.icons.filled.RocketLaunch
import androidx.compose.material.icons.filled.UploadFile
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import org.json.JSONObject
import org.json.JSONArray
import java.net.URL
import io.github.sceneview.SceneView
import io.github.sceneview.rememberModelInstance
import android.os.Handler
import android.os.Looper
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.ui.platform.LocalContext
import kotlin.concurrent.thread
import kotlin.math.cos
import kotlin.math.sin
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive

private data class ForgePart(
    val id: String,
    val name: String,
    val type: String,
    val x: Float, val y: Float, val z: Float,
    val sx: Float, val sy: Float, val sz: Float,
    val region: String
)

private data class ForgeBotMesh(val id: String, val name: String, val revision: Int,
                                val faces: Int, val latestOperation: String, val canRollback: Boolean)

private class ForgeFaceBuffer {
    val coordinates = FloatArray(8)
    var depth: Float = 0f
    var color: Color = Color.White
}

private val forgeFaceDepthComparator = Comparator<ForgeFaceBuffer> { a, b ->
    a.depth.compareTo(b.depth)
}

private val FORGE_CUBE_VERTICES = listOf(
    floatArrayOf(-1f,-1f,-1f), floatArrayOf(1f,-1f,-1f),
    floatArrayOf(1f,1f,-1f), floatArrayOf(-1f,1f,-1f),
    floatArrayOf(-1f,-1f,1f), floatArrayOf(1f,-1f,1f),
    floatArrayOf(1f,1f,1f), floatArrayOf(-1f,1f,1f)
)

private val FORGE_CUBE_FACES = listOf(
    listOf(0,1,2,3), listOf(4,7,6,5), listOf(0,4,5,1),
    listOf(1,5,6,2), listOf(2,6,7,3), listOf(4,0,3,7)
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SpatialForgeScreen(workerUrl: String, workerToken: String, onExportGlb: ((String, String?) -> Unit) -> Unit) {
    val context = LocalContext.current
    val requestScope = remember { WorkerRequestScope() }
    DisposableEffect(requestScope) { onDispose { requestScope.cancel() } }
    var goal by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("Construct a Rem-inspired humanoid blockout") }
    var status by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("Nano-Builder ready. Connect to the local Termux worker.") }
    var objects by remember { mutableStateOf(listOf<ForgePart>()) }
    var selectedObjectId by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf<String?>(null) }
    var exportedGlbPath by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf<String?>(null) }
    var events by remember { mutableStateOf(listOf<String>()) }
    var botStatus by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("BOT-001 status not checked") }
    var swarmStatus by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("Swarm status not checked") }
    var swarmConnection by remember { mutableStateOf("Connecting to worker…") }
    var swarmSnapshot by remember { mutableStateOf<JSONObject?>(null) }
    var selectedMeshRevision by remember { mutableIntStateOf(0) }
    val swarmPollInFlight = remember { java.util.concurrent.atomic.AtomicBoolean(false) }
    var botMeshes by remember { mutableStateOf(listOf<ForgeBotMesh>()) }
    var selectedBotMeshId by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf<String?>(null) }
    var pendingObjExport by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    var yaw by androidx.compose.runtime.saveable.rememberSaveable { mutableFloatStateOf(-0.55f) }
    var pitch by androidx.compose.runtime.saveable.rememberSaveable { mutableFloatStateOf(0.12f) }
    var zoom by androidx.compose.runtime.saveable.rememberSaveable { mutableFloatStateOf(1f) }

    LaunchedEffect(workerUrl, workerToken, selectedBotMeshId) {
        while (isActive) {
            if (swarmPollInFlight.compareAndSet(false, true)) {
                val meshId = selectedBotMeshId
                thread(name = "jarvis-swarm-status") {
                    val snapshot = runCatching {
                        agentHttp(workerUrl, "/api/v1/spatial/swarm", workerToken, "GET",
                            requestScope = requestScope, readTimeoutMs = 8_000)
                    }
                    val mesh = meshId?.let { id -> runCatching {
                        agentHttp(workerUrl, "/api/v1/spatial/meshes/$id", workerToken, "GET",
                            requestScope = requestScope, readTimeoutMs = 8_000).optJSONObject("mesh")
                            ?: error("Mesh data is missing")
                    } }
                    requestScope.postMain {
                        snapshot.onSuccess {
                            swarmSnapshot = it
                            swarmConnection = "Worker connected"
                        }.onFailure {
                            swarmConnection = "Worker unavailable: ${it.message ?: "connection failed"}"
                        }
                        mesh?.onSuccess { selectedMeshRevision = it.optInt("revision", selectedMeshRevision) }
                        swarmPollInFlight.set(false)
                    }
                }
            }
            delay(2_500)
        }
    }

    fun refresh() {
        busy = true
        thread {
            val r = runCatching { agentHttp(workerUrl, "/api/v1/spatial/scene", workerToken, "GET", requestScope = requestScope) }
            val botResult = runCatching { agentHttp(workerUrl, "/api/v1/spatial/bot-001", workerToken, "GET", requestScope = requestScope) }
            val swarmResult = runCatching { agentHttp(workerUrl, "/api/v1/spatial/swarm", workerToken, "GET", requestScope = requestScope) }
            requestScope.postMain {
                r.onSuccess { j ->
                    val scene = j.optJSONObject("scene")
                    val arr = scene?.optJSONArray("objects")
                    objects = (0 until minOf(arr?.length() ?: 0, 512)).mapNotNull { i ->
                        val o = arr?.optJSONObject(i) ?: return@mapNotNull null
                        val tr = o.optJSONObject("transform")
                        val pos = tr?.optJSONArray("position")
                        val scale = o.optJSONArray("scale")
                        ForgePart(
                            id = o.optString("id"), name = o.optString("name"), type = o.optString("type", "cube"),
                            x = (pos?.optDouble(0) ?: 0.0).toFloat(),
                            y = (pos?.optDouble(1) ?: 0.0).toFloat(),
                            z = (pos?.optDouble(2) ?: 0.0).toFloat(),
                            sx = (scale?.optDouble(0) ?: 0.3).toFloat().coerceAtLeast(0.02f),
                            sy = (scale?.optDouble(1) ?: 0.3).toFloat().coerceAtLeast(0.02f),
                            sz = (scale?.optDouble(2) ?: 0.3).toFloat().coerceAtLeast(0.02f),
                            region = o.optString("region", "general")
                        )
                    }
                    val ev = j.optJSONArray("recent_events")
                    events = (0 until (ev?.length() ?: 0)).mapNotNull { i ->
                        ev?.optJSONObject(i)?.let { "${it.optString("worker")}: ${it.optString("detail")}" }
                    }.takeLast(12).reversed()
                    val totalObjects = arr?.length() ?: 0
                    status = if (totalObjects > objects.size) {
                        "Local scene loaded • showing latest ${objects.size} of $totalObjects components"
                    } else {
                        "Local scene loaded • ${objects.size} editable components"
                    }
                }.onFailure { status = "Worker unavailable: ${it.message}" }
                botResult.onSuccess { json ->
                    val rows = json.optJSONArray("meshes")
                    botMeshes = (0 until (rows?.length() ?: 0)).mapNotNull { i ->
                        val row = rows?.optJSONObject(i) ?: return@mapNotNull null
                        val inspection = row.optJSONObject("inspection")
                        val operation = row.optJSONObject("latest_operation")
                        val operationLabel = if (operation == null) "no edits yet" else
                            "${operation.optString("type", "edit")} • revision ${operation.optInt("result_revision", 0)}"
                        ForgeBotMesh(row.optString("mesh_id"), row.optString("name"),
                            row.optInt("revision", 0), inspection?.optInt("face_count", 0) ?: 0,
                            operationLabel, row.optBoolean("can_rollback", false))
                    }
                    botStatus = "${json.optString("bot_id", "BOT-001")} • ${json.optString("status", "unknown")} • ${json.optInt("mesh_count", 0)} persisted meshes"
                }.onFailure { botStatus = "BOT-001 status unavailable: ${it.message}" }
                swarmResult.onSuccess { json ->
                    swarmStatus = "${json.optInt("logical_bot_count")} registered • ${json.optInt("active_workers")}/${json.optInt("max_active_workers")} active • ${json.optInt("queued_tasks")} queued • ${json.optInt("completed_tasks")} complete • ${json.optInt("failed_tasks")} failed"
                }.onFailure { swarmStatus = "Swarm status unavailable: ${it.message}" }
                busy = false
            }
        }
    }

    val objPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null && !busy) {
            busy = true
            thread {
                val imported = runCatching {
                    val objText = context.contentResolver.openInputStream(uri)?.bufferedReader()?.use { it.readText() }
                        ?: error("Could not read the selected OBJ")
                    require(objText.toByteArray(Charsets.UTF_8).size <= 8 * 1024 * 1024) { "OBJ exceeds 8 MiB" }
                    val name = uri.lastPathSegment?.substringAfterLast('/')?.removeSuffix(".obj")?.take(96).orEmpty().ifBlank { "Imported OBJ" }
                    val body = JSONObject().put("name", name).put("obj", objText)
                    agentHttp(workerUrl, "/api/v1/spatial/meshes/obj", workerToken, "POST", body, requestScope = requestScope)
                }
                requestScope.postMain {
                    imported.onSuccess { json ->
                        val mesh = json.optJSONObject("mesh")
                        selectedBotMeshId = mesh?.optString("mesh_id")
                        status = "OBJ imported • ${mesh?.optJSONObject("inspection")?.optInt("face_count", 0)} triangles • BOT-001 ready"
                    }.onFailure { status = "OBJ import failed: ${it.message}" }
                    busy = false
                    refresh()
                }
            }
        }
    }

    val objSavePicker = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("model/obj")) { uri ->
        val source = pendingObjExport
        pendingObjExport = null
        if (uri != null && source != null) {
            thread {
                val saved = runCatching {
                    context.contentResolver.openOutputStream(uri)?.bufferedWriter()?.use { it.write(source) }
                        ?: error("Could not write the selected document")
                }
                requestScope.postMain {
                    status = saved.fold({ "Edited BOT-001 mesh saved as OBJ" }, { "OBJ save failed: ${it.message}" })
                }
            }
        }
    }

    fun splitSelectedBotMesh() {
        val meshId = selectedBotMeshId ?: return
        if (busy) return
        val mesh = botMeshes.firstOrNull { it.id == meshId } ?: return
        busy = true
        thread {
            val result = runCatching {
                val full = agentHttp(workerUrl, "/api/v1/spatial/meshes/$meshId", workerToken, "GET", requestScope = requestScope)
                    .optJSONObject("mesh") ?: error("Mesh data is missing")
                val vertices = full.optJSONObject("geometry")?.optJSONArray("vertices") ?: error("Mesh vertices are missing")
                val mins = DoubleArray(3) { axis -> (0 until vertices.length()).minOf { vertices.getJSONArray(it).getDouble(axis) } - 0.001 }
                val maxs = DoubleArray(3) { axis -> (0 until vertices.length()).maxOf { vertices.getJSONArray(it).getDouble(axis) } + 0.001 }
                val bounds = JSONObject().put("min", JSONArray().put(mins[0]).put(mins[1]).put(mins[2]))
                    .put("max", JSONArray().put(maxs[0]).put(maxs[1]).put(maxs[2]))
                val body = JSONObject().put("face_index", 0).put("expected_revision", mesh.revision)
                    .put("position", JSONArray().put(0).put(0).put(0))
                    .put("rotation", JSONArray().put(0).put(0).put(0)).put("bounds", bounds)
                agentHttp(workerUrl, "/api/v1/spatial/meshes/$meshId/bot-001/split-face", workerToken, "POST", body, requestScope = requestScope)
            }
            requestScope.postMain {
                result.onSuccess { status = "BOT-001 split face 0 • revision ${it.optInt("revision")}" }
                    .onFailure { status = "BOT-001 edit failed: ${it.message}" }
                busy = false
                refresh()
            }
        }
    }

    fun exportSelectedBotMesh() {
        val meshId = selectedBotMeshId ?: return
        if (busy) return
        busy = true
        thread {
            val fetched = runCatching {
                val base = workerUrl.trim().trimEnd('/')
                val connection = URL("$base/api/v1/spatial/meshes/$meshId/export.obj").openConnection() as java.net.HttpURLConnection
                connection.connectTimeout = 8000
                connection.readTimeout = 30000
                try {
                    if (workerToken.isNotBlank()) connection.setRequestProperty("Authorization", "Bearer $workerToken")
                    val code = connection.responseCode
                    if (code !in 200..299) error("HTTP $code")
                    connection.inputStream.bufferedReader().use { it.readText() }
                } finally { connection.disconnect() }
            }
            requestScope.postMain {
                fetched.onSuccess { source ->
                    pendingObjExport = source
                    objSavePicker.launch("bot001_mesh.obj")
                }.onFailure { status = "OBJ export failed: ${it.message}" }
                busy = false
            }
        }
    }

    fun rollbackSelectedBotMesh() {
        val mesh = botMeshes.firstOrNull { it.id == selectedBotMeshId } ?: return
        if (busy || !mesh.canRollback) return
        busy = true
        thread {
            val result = runCatching {
                agentHttp(workerUrl, "/api/v1/spatial/meshes/${mesh.id}", workerToken, "GET", requestScope = requestScope)
                agentHttp(workerUrl, "/api/v1/spatial/meshes/${mesh.id}/bot-001/rollback", workerToken, "POST",
                    JSONObject().put("expected_revision", mesh.revision), requestScope = requestScope)
            }
            requestScope.postMain {
                result.onSuccess { status = "BOT-001 rollback committed • revision ${it.optInt("revision")}" }
                    .onFailure { status = "BOT-001 rollback failed: ${it.message}" }
                busy = false
                refresh()
            }
        }
    }

    fun runTenBotsOnSelectedMesh() {
        val meshId = selectedBotMeshId ?: return
        if (busy) return
        busy = true
        thread {
            val result = runCatching {
                val mesh = agentHttp(workerUrl, "/api/v1/spatial/meshes/$meshId", workerToken, "GET", requestScope = requestScope)
                    .optJSONObject("mesh") ?: error("Mesh data is missing")
                val geometry = mesh.optJSONObject("geometry") ?: error("Mesh geometry is missing")
                val vertices = geometry.optJSONArray("vertices") ?: error("Mesh vertices are missing")
                val faceIds = geometry.optJSONArray("face_ids") ?: error("Stable face IDs are missing")
                require(faceIds.length() >= 10) { "Import a mesh with at least 10 faces" }
                val mins = DoubleArray(3) { axis -> (0 until vertices.length()).minOf { vertices.getJSONArray(it).getDouble(axis) } - 0.001 }
                val maxs = DoubleArray(3) { axis -> (0 until vertices.length()).maxOf { vertices.getJSONArray(it).getDouble(axis) } + 0.001 }
                val ids = JSONArray().apply { for (i in 0 until 10) put(faceIds.getString(i)) }
                val bounds = JSONObject().put("min", JSONArray().put(mins[0]).put(mins[1]).put(mins[2]))
                    .put("max", JSONArray().put(maxs[0]).put(maxs[1]).put(maxs[2]))
                val body = JSONObject().put("face_ids", ids).put("bot_count", 10).put("bounds", bounds)
                agentHttp(workerUrl, "/api/v1/spatial/meshes/$meshId/swarm/construction", workerToken,
                    "POST", body, requestScope = requestScope, readTimeoutMs = 180_000)
            }
            requestScope.postMain {
                result.onSuccess { response ->
                    val run = response.optJSONObject("run")
                    status = "Ten-bot mesh run ${run?.optString("status")} • ${run?.optJSONArray("tasks")?.length() ?: 0} assigned operations"
                }.onFailure { status = "Ten-bot construction failed: ${it.message}" }
                busy = false
                refresh()
            }
        }
    }

    fun recoverLatestSwarmRun() {
        val latest = swarmSnapshot?.optJSONObject("latest_run") ?: return
        val runId = latest.optString("run_id").takeIf { it.isNotBlank() } ?: return
        val meshId = latest.optString("mesh_id").takeIf { it.isNotBlank() } ?: return
        if (busy) return
        busy = true
        thread {
            val result = runCatching {
                val mesh = agentHttp(workerUrl, "/api/v1/spatial/meshes/$meshId", workerToken,
                    "GET", requestScope = requestScope).optJSONObject("mesh")
                    ?: error("Mesh data is missing")
                val vertices = mesh.optJSONObject("geometry")?.optJSONArray("vertices")
                    ?: error("Mesh vertices are missing")
                require(vertices.length() > 0) { "Mesh has no vertices to bound recovery" }
                val mins = DoubleArray(3) { axis ->
                    (0 until vertices.length()).minOf { vertices.getJSONArray(it).getDouble(axis) } - 0.001
                }
                val maxs = DoubleArray(3) { axis ->
                    (0 until vertices.length()).maxOf { vertices.getJSONArray(it).getDouble(axis) } + 0.001
                }
                val bounds = JSONObject().put("min", JSONArray().put(mins[0]).put(mins[1]).put(mins[2]))
                    .put("max", JSONArray().put(maxs[0]).put(maxs[1]).put(maxs[2]))
                agentHttp(workerUrl, "/api/v1/spatial/swarm/runs/$runId/recover", workerToken,
                    "POST", JSONObject().put("bounds", bounds), requestScope = requestScope,
                    readTimeoutMs = 180_000)
            }
            requestScope.postMain {
                result.onSuccess { response ->
                    val run = response.optJSONObject("run")
                    status = "Swarm recovery ${run?.optString("status", "submitted")} • ${run?.optJSONArray("tasks")?.length() ?: 0} reassigned tasks"
                }.onFailure { status = "Swarm recovery failed: ${it.message}" }
                busy = false
                refresh()
            }
        }
    }

    fun runSceneOperation(body: JSONObject, successMessage: String, selectCreated: Boolean = false) {
        if (busy) return
        busy = true
        thread {
            val result = runCatching {
                agentHttp(workerUrl, "/api/v1/spatial/operations", workerToken, "POST", body, requestScope = requestScope)
            }
            requestScope.postMain {
                result.onSuccess { json ->
                    exportedGlbPath = null
                    status = successMessage
                    if (selectCreated) {
                        selectedObjectId = json.optJSONObject("object")?.optString("id")?.takeIf { it.isNotBlank() }
                    }
                }.onFailure { status = "Scene operation failed: ${it.message}" }
                busy = false
                refresh()
            }
        }
    }

    fun createPrimitive(type: String) {
        val ordinal = objects.size + 1
        val params = JSONObject()
        val dimensions = JSONArray().put(0.28).put(0.28).put(0.28)
        if (type == "sphere") params.put("radius", dimensions) else params.put("size", dimensions)
        val position = JSONArray().put(((ordinal % 4) - 1.5) * 0.65).put(0.35).put(0.0)
        val transform = JSONObject().put("position", position).put("rotation", JSONArray().put(0).put(0).put(0))
        val body = JSONObject().put("operation", "create_primitive").put("type", type)
            .put("name", "${type.replaceFirstChar { it.uppercase() }}_${ordinal}")
            .put("parameters", params).put("transform", transform)
        runSceneOperation(body, "Created $type • local scene updated", selectCreated = true)
    }

    fun nudgeSelected(dx: Float, dy: Float, dz: Float) {
        val part = objects.firstOrNull { it.id == selectedObjectId } ?: return
        val position = JSONArray().put(part.x + dx).put(part.y + dy).put(part.z + dz)
        val body = JSONObject().put("operation", "transform").put("object_id", part.id)
            .put("transform", JSONObject().put("position", position))
        runSceneOperation(body, "Moved ${part.name}")
    }

    fun deleteSelected() {
        val id = selectedObjectId ?: return
        val body = JSONObject().put("operation", "delete").put("object_id", id)
        selectedObjectId = null
        runSceneOperation(body, "Deleted selected component")
    }

    val latestSwarmRun = swarmSnapshot?.optJSONObject("latest_run")
    val swarmBots = swarmSnapshot?.optJSONArray("bots")
    val swarmTasks = latestSwarmRun?.optJSONArray("tasks")
    val completedSwarmTasks = (0 until (swarmTasks?.length() ?: 0)).count { index ->
        swarmTasks?.optJSONObject(index)?.optString("status") == "completed"
    }
    val failedSwarmTasks = (0 until (swarmTasks?.length() ?: 0)).count { index ->
        val taskStatus = swarmTasks?.optJSONObject(index)?.optString("status")
        taskStatus == "failed" || taskStatus == "blocked"
    }
    val runInterrupted = latestSwarmRun?.optString("status") == "interrupted"

    fun build() {
        busy = true
        status = "Construction workers are building..."
        thread {
            val r = runCatching {
                agentHttp(workerUrl, "/api/v1/spatial/nano-build", workerToken, "POST", JSONObject().put("goal", goal), requestScope = requestScope)
            }
            requestScope.postMain {
                r.onSuccess { j ->
                    exportedGlbPath = null
                    val result = j.optJSONObject("result")
                    status = "Build complete • ${result?.optInt("created", 0)} components created."
                    yaw = -0.55f; pitch = 0.12f; zoom = 1f
                }.onFailure { status = "Build failed: ${it.message}" }
                refresh()
            }
        }
    }

    Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(9.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
            Column(Modifier.weight(1f)) {
                Text("JARVIS SPATIAL FORGE", fontSize = 20.sp, fontWeight = FontWeight.Bold)
                Text("3D BLOCKOUT VIEWPORT • LOCAL WORKERS", color = Color(0xFF55D6FF), fontSize = 10.sp)
            }
            IconButton(onClick = { refresh() }, enabled = !busy) { Icon(Icons.Default.Refresh, "Refresh scene") }
        }
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF102438)), shape = RoundedCornerShape(18.dp)) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                Text("LIVE 3D SCENE", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold)
                val modelPath = exportedGlbPath
                if (modelPath != null) {
                    Box(Modifier.fillMaxWidth().height(270.dp)) {
                        key(modelPath) {
                            SceneView(modifier = Modifier.fillMaxSize()) {
                                rememberModelInstance(modelLoader, fileLocation = "file://$modelPath")?.let { instance ->
                                    ModelNode(modelInstance = instance, scaleToUnits = 1.0f)
                                }
                            }
                        }
                        Text("REAL GLB • FILAMENT", color = Color(0xFF55D6FF),
                            modifier = Modifier.align(Alignment.TopStart).padding(8.dp), fontSize = 10.sp)
                    }
                } else {
                    ForgeViewport(objects = remember(objects) { objects.takeLast(128) }, yaw = yaw, pitch = pitch, zoom = zoom,
                        onGesture = { dx, dy, scale ->
                            yaw += dx * 0.008f
                            pitch = (pitch + dy * 0.006f).coerceIn(-1.15f, 1.15f)
                            zoom = (zoom * scale).coerceIn(0.45f, 2.8f)
                        }, modifier = Modifier.fillMaxWidth().height(270.dp))
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text("Drag to orbit • Pinch to zoom", color = Color(0xFFB7C6D8), fontSize = 11.sp)
                    Text(
                        if (objects.size > 128) "Preview: 128 / ${objects.size}" else "${objects.size} parts",
                        color = Color(0xFF55D6FF), fontSize = 11.sp
                    )
                }
            }
        }
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF14283B))) {
            Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text("BOT-001 MESH", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold)
                OutlinedButton(onClick = { objPicker.launch(arrayOf("*/*")) },
                    enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Default.UploadFile, null); Spacer(Modifier.width(7.dp)); Text("Import OBJ for BOT-001")
                }
                OutlinedButton(onClick = { splitSelectedBotMesh() }, enabled = !busy && selectedBotMeshId != null,
                    modifier = Modifier.fillMaxWidth()) { Text("Split first face of selected mesh") }
                OutlinedButton(onClick = { exportSelectedBotMesh() }, enabled = !busy && selectedBotMeshId != null,
                    modifier = Modifier.fillMaxWidth()) { Text("Save selected mesh as OBJ") }
                OutlinedButton(onClick = { rollbackSelectedBotMesh() },
                    enabled = !busy && (botMeshes.firstOrNull { it.id == selectedBotMeshId }?.canRollback == true),
                    modifier = Modifier.fillMaxWidth()) { Text("Rollback latest BOT-001 edit") }
                OutlinedButton(onClick = { runTenBotsOnSelectedMesh() },
                    enabled = !busy && (botMeshes.firstOrNull { it.id == selectedBotMeshId }?.faces ?: 0) >= 10,
                    modifier = Modifier.fillMaxWidth()) { Text("Start 10-bot construction") }
                Text(swarmConnection,
                    color = if (swarmConnection == "Worker connected") Color(0xFF73E2AE) else Color(0xFFFFB36B),
                    fontSize = 11.sp)
                Text("${swarmSnapshot?.optInt("logical_bot_count", 0) ?: 0} registered • " +
                    "${swarmSnapshot?.optInt("active_workers", 0) ?: 0}/${swarmSnapshot?.optInt("max_active_workers", 0) ?: 0} active workers • " +
                    "${swarmSnapshot?.optInt("queued_tasks", 0) ?: 0} queued • " +
                    "${swarmSnapshot?.optInt("completed_tasks", 0) ?: 0} complete • " +
                    "${swarmSnapshot?.optInt("failed_tasks", 0) ?: 0} failed",
                    color = Color(0xFFB7C6D8), fontSize = 11.sp)
                Text("Selected mesh revision: r$selectedMeshRevision • latest run: ${latestSwarmRun?.optString("status") ?: "none"}",
                    color = Color(0xFFB7C6D8), fontSize = 11.sp)
                if (failedSwarmTasks > 0 || runInterrupted) {
                    OutlinedButton(onClick = { recoverLatestSwarmRun() }, enabled = !busy,
                        modifier = Modifier.fillMaxWidth()) {
                        Text(if (runInterrupted) "Recover interrupted run" else "Retry failed swarm tasks")
                    }
                }
                Text(swarmStatus, color = Color(0xFFB7C6D8), fontSize = 10.sp)
                if (botMeshes.isNotEmpty()) {
                    var expanded by remember { mutableStateOf(false) }
                    ExposedDropdownMenuBox(expanded = expanded, onExpandedChange = { expanded = it }) {
                        OutlinedTextField(value = botMeshes.firstOrNull { it.id == selectedBotMeshId }?.name ?: "Select imported mesh",
                            onValueChange = {}, readOnly = true, label = { Text("Imported mesh") },
                            trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded) },
                            modifier = Modifier.menuAnchor().fillMaxWidth())
                        ExposedDropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
                            botMeshes.forEach { mesh ->
                                DropdownMenuItem(text = { Text("${mesh.name} • r${mesh.revision}") }, onClick = {
                                    selectedBotMeshId = mesh.id
                                    expanded = false
                                })
                            }
                        }
                    }
                }
                Text("BOSS ORDER", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold)
                OutlinedTextField(value = goal, onValueChange = { goal = it.take(2000) }, modifier = Modifier.fillMaxWidth(), label = { Text("Construction objective") }, maxLines = 4)
                Button(onClick = { build() }, enabled = !busy && goal.length >= 3, modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Default.RocketLaunch, null); Spacer(Modifier.width(7.dp)); Text("Start Nano-Construction")
                }
                OutlinedButton(onClick = { onExportGlb { message, path -> status = message; exportedGlbPath = path } }, enabled = !busy && objects.isNotEmpty(), modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Default.FileDownload, null); Spacer(Modifier.width(7.dp)); Text("Export editable GLB")
                }
                Text(status, color = Color.White, fontSize = 12.sp)
            }
        }
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF102438))) {
            Column(Modifier.fillMaxWidth().padding(10.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                Text("PRIMITIVE PALETTE", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                    listOf("cube", "sphere", "cylinder").forEach { type ->
                        OutlinedButton(onClick = { createPrimitive(type) }, enabled = !busy, modifier = Modifier.weight(1f)) {
                            Text(type.replaceFirstChar { it.uppercase() }, fontSize = 9.sp)
                        }
                    }
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                    listOf("capsule", "plane").forEach { type ->
                        OutlinedButton(onClick = { createPrimitive(type) }, enabled = !busy, modifier = Modifier.weight(1f)) {
                            Text(type.replaceFirstChar { it.uppercase() }, fontSize = 9.sp)
                        }
                    }
                    Spacer(Modifier.weight(1f))
                }
                val selected = objects.firstOrNull { it.id == selectedObjectId }
                if (selected != null) {
                    Text("SELECTED • ${selected.name}", color = Color.White, fontSize = 10.sp)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        listOf("-X" to Triple(-0.1f,0f,0f), "+X" to Triple(0.1f,0f,0f),
                            "-Y" to Triple(0f,-0.1f,0f), "+Y" to Triple(0f,0.1f,0f),
                            "-Z" to Triple(0f,0f,-0.1f), "+Z" to Triple(0f,0f,0.1f)).take(3).forEach { (label, delta) ->
                            TextButton(onClick = { nudgeSelected(delta.first, delta.second, delta.third) }, enabled = !busy, modifier = Modifier.weight(1f)) { Text(label) }
                        }
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        listOf("-Y" to Triple(0f,-0.1f,0f), "+Y" to Triple(0f,0.1f,0f),
                            "-Z" to Triple(0f,0f,-0.1f), "+Z" to Triple(0f,0f,0.1f)).forEach { (label, delta) ->
                            TextButton(onClick = { nudgeSelected(delta.first, delta.second, delta.third) }, enabled = !busy, modifier = Modifier.weight(1f)) { Text(label) }
                        }
                        TextButton(onClick = { deleteSelected() }, enabled = !busy, modifier = Modifier.weight(1.2f)) { Text("Delete", color = Color(0xFFFF8A8A)) }
                    }
                }
            }
        }
        Text("SCENE COMPONENTS • ${objects.size} • TAP TO SELECT", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold)
        LazyColumn(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            item {
                Text("GEOMETRY NANOBOT • BOT-001", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold,
                    modifier = Modifier.padding(top = 6.dp))
                Text(botStatus, color = Color(0xFFB7C6D8), fontSize = 11.sp)
            }
            if (swarmBots != null && swarmBots.length() > 0) {
                item { Text("REGISTERED CONSTRUCTION BOTS", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold) }
                items((0 until minOf(swarmBots.length(), 20)).mapNotNull { swarmBots.optJSONObject(it) },
                    key = { "swarm-bot-${it.optString("bot_id")}" }) { bot ->
                    Text("${bot.optString("bot_id")} • ${bot.optString("status", "unknown")}",
                        color = if (bot.optString("status") == "active") Color(0xFF73E2AE) else Color(0xFFB7C6D8),
                        fontSize = 11.sp, modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp))
                }
            }
            if (latestSwarmRun != null && swarmTasks != null) {
                item {
                    val total = swarmTasks.length()
                    Text("LATEST RUN • ${latestSwarmRun.optString("run_id").take(8)} • " +
                        "$completedSwarmTasks/$total tasks complete • $failedSwarmTasks failed or blocked",
                        color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                    Text("Progress ${if (total == 0) 0 else completedSwarmTasks * 100 / total}% • " +
                        "recovery runs ${latestSwarmRun.optJSONArray("recovery_run_ids")?.length() ?: 0}",
                        color = Color(0xFFB7C6D8), fontSize = 11.sp)
                }
                items((0 until swarmTasks.length()).mapNotNull { swarmTasks.optJSONObject(it) },
                    key = { "swarm-task-${it.optString("task_id")}" }) { task ->
                    val taskStatus = task.optString("status", "unknown")
                    val taskError = task.optString("error").takeIf { it.isNotBlank() }
                    Text("${task.optString("bot_id")} → face ${task.optString("face_id").take(8)} " +
                        "• ${task.optString("region_id")} • $taskStatus" +
                        "${task.optInt("revision", 0).takeIf { it > 0 }?.let { " • mesh r$it" } ?: ""}" +
                        "${taskError?.let { " • $it" } ?: ""}",
                        color = if (taskStatus == "failed" || taskStatus == "blocked") Color(0xFFFF9999) else Color(0xFFB7C6D8),
                        fontSize = 10.sp, modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp))
                }
            }
            items(botMeshes.take(8), key = { "bot-${it.id}" }) { mesh ->
                Text("◈  ${mesh.name} • rev ${mesh.revision} • ${mesh.faces} faces • ${mesh.latestOperation}",
                    color = Color(0xFFD5E9F5), fontSize = 11.sp,
                    modifier = Modifier.padding(horizontal = 7.dp, vertical = 3.dp))
            }
            items(objects, key = { it.id }) { part ->
                Text("▣  ${part.name}  ·  ${part.type}",
                    color = if (part.id == selectedObjectId) Color(0xFF55D6FF) else Color.White,
                    modifier = Modifier.fillMaxWidth().clickable { selectedObjectId = part.id }.padding(horizontal = 7.dp, vertical = 5.dp),
                    fontSize = 13.sp)
            }
            if (events.isNotEmpty()) item { Text("WORKER ACTIVITY", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold) }
            items(events) { event -> Text("✦  $event", color = Color(0xFFB7C6D8), fontSize = 11.sp, modifier = Modifier.padding(5.dp)) }
        }
    }
}

@Composable
private fun ForgeViewport(
    objects: List<ForgePart>, yaw: Float, pitch: Float, zoom: Float,
    onGesture: (Float, Float, Float) -> Unit, modifier: Modifier = Modifier
) {
    val faceBuffer = remember { Array(128 * FORGE_CUBE_FACES.size) { ForgeFaceBuffer() } }
    val facePath = remember { Path() }
    val projectedX = remember { FloatArray(FORGE_CUBE_VERTICES.size) }
    val projectedY = remember { FloatArray(FORGE_CUBE_VERTICES.size) }
    val projectedDepth = remember { FloatArray(FORGE_CUBE_VERTICES.size) }
    val gridPoints = remember { FloatArray(8) }
    Canvas(modifier.pointerInput(Unit) {
        detectTransformGestures { _, pan, gestureZoom, _ -> onGesture(pan.x, pan.y, gestureZoom) }
    }) {
        drawRect(Color(0xFF071321))
        val cx = size.width / 2f
        val cy = size.height * 0.53f
        val unit = (size.height / 3.8f) * zoom
        // Rotation terms are constant for the whole frame; calculate them once.
        val cosYaw = cos(yaw)
        val sinYaw = sin(yaw)
        val cosPitch = cos(pitch)
        val sinPitch = sin(pitch)
        fun projectGridPoint(x0: Float, z0: Float, offset: Int) {
            val x = x0 * cosYaw - z0 * sinYaw
            val z = x0 * sinYaw + z0 * cosYaw
            val y = -z * sinPitch
            val depth = z * cosPitch
            val perspective = (4.8f / (4.8f + depth * 0.12f)).coerceIn(0.72f, 1.3f)
            gridPoints[offset] = cx + x * unit * perspective
            gridPoints[offset + 1] = cy - y * unit * perspective
        }
        // Reuse scalar scratch storage; avoid allocating a Pair and four Offset
        // values for every grid segment on every viewport redraw.
        for (i in -5..5) {
            val step = i * 0.25f
            projectGridPoint(step, -1.25f, 0)
            projectGridPoint(step, 1.25f, 2)
            projectGridPoint(-1.25f, step, 4)
            projectGridPoint(1.25f, step, 6)
            drawLine(Color(0x223D6B88), Offset(gridPoints[0], gridPoints[1]), Offset(gridPoints[2], gridPoints[3]), 1f)
            drawLine(Color(0x223D6B88), Offset(gridPoints[4], gridPoints[5]), Offset(gridPoints[6], gridPoints[7]), 1f)
        }
        var faceCount = 0
        objects.forEach { part ->
            // Avoid allocating a lowercase copy of the region string on every frame.
            val color = when {
                part.region.equals("head", ignoreCase = true) ||
                    part.region.equals("face_detail", ignoreCase = true) -> Color(0xFFFFC5A8)
                part.region.equals("limb", ignoreCase = true) -> Color(0xFF7BB7D8)
                else -> Color(0xFF55D6FF)
            }
            for (vertexIndex in FORGE_CUBE_VERTICES.indices) {
                val vertex = FORGE_CUBE_VERTICES[vertexIndex]
                val worldX = part.x + vertex[0] * part.sx
                val worldY = part.y + vertex[1] * part.sy
                val worldZ = part.z + vertex[2] * part.sz
                val rotatedX = worldX * cosYaw - worldZ * sinYaw
                val rotatedZ = worldX * sinYaw + worldZ * cosYaw
                val rotatedY = worldY * cosPitch - rotatedZ * sinPitch
                val depth = worldY * sinPitch + rotatedZ * cosPitch
                val perspective = (4.8f / (4.8f + depth * 0.12f)).coerceIn(0.72f, 1.3f)
                projectedX[vertexIndex] = cx + rotatedX * unit * perspective
                projectedY[vertexIndex] = cy - rotatedY * unit * perspective
                projectedDepth[vertexIndex] = depth
            }
            FORGE_CUBE_FACES.forEachIndexed { index, q ->
                val face = faceBuffer[faceCount++]
                var depth = 0f
                for (corner in 0..3) {
                    val vertexIndex = q[corner]
                    face.coordinates[corner * 2] = projectedX[vertexIndex]
                    face.coordinates[corner * 2 + 1] = projectedY[vertexIndex]
                    depth += projectedDepth[vertexIndex]
                }
                face.depth = depth * 0.25f
                val shade = when (index) { 0, 1 -> 0.72f; 2, 3 -> 1f; else -> 0.84f }
                face.color = Color(color.red * shade, color.green * shade, color.blue * shade, 0.94f)
            }
        }
        java.util.Arrays.sort(faceBuffer, 0, faceCount, forgeFaceDepthComparator)
        for (index in 0 until faceCount) {
            val face = faceBuffer[index]
            facePath.reset()
            facePath.moveTo(face.coordinates[0], face.coordinates[1])
            facePath.lineTo(face.coordinates[2], face.coordinates[3])
            facePath.lineTo(face.coordinates[4], face.coordinates[5])
            facePath.lineTo(face.coordinates[6], face.coordinates[7])
            facePath.close()
            drawPath(facePath, face.color)
            drawPath(facePath, Color(0xFF071321), style = Stroke(width = 1.1f))
        }
        if (objects.isEmpty()) {
            drawCircle(Color(0xFF55D6FF), radius = 5f, center = Offset(cx, cy))
        }
    }
}


fun downloadSpatialGlb(urlText: String, token: String, destination: java.io.File, callback: (String, String?) -> Unit) {
    thread {
        val result = runCatching {
            val base = urlText.trim().trimEnd('/')
            val connection = URL("$base/api/v1/spatial/export/glb").openConnection() as java.net.HttpURLConnection
            connection.connectTimeout = 8000
            connection.readTimeout = 60000
            try {
                if (token.isNotBlank()) connection.setRequestProperty("Authorization", "Bearer $token")
                val code = connection.responseCode
                if (code !in 200..299) {
                    val detail = connection.errorStream?.bufferedReader()?.use { it.readText() }.orEmpty()
                    error("HTTP $code: $detail")
                }
                val target = java.io.File(destination, "jarvis_spatial_scene.glb").canonicalFile
                require(target.parentFile == destination.canonicalFile)
                connection.inputStream.use { input -> target.outputStream().use(input::copyTo) }
                "Exported ${target.name} • ${target.length()} bytes" to target.absolutePath
            } finally {
                connection.disconnect()
            }
        }.getOrElse { "GLB export failed: ${it.message}" to null }
        Handler(Looper.getMainLooper()).post { callback(result.first, result.second) }
    }
}
