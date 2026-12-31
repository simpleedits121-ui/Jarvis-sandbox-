package com.jarvis.sandbox

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.FileDownload
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.RocketLaunch
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import io.github.sceneview.SceneView
import io.github.sceneview.rememberModelInstance
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import kotlin.concurrent.thread
import kotlin.math.cos
import kotlin.math.sin

private const val FORGE_MAX_PREVIEW_PARTS = 128
private const val FORGE_MAX_FACES = FORGE_MAX_PREVIEW_PARTS * 80
private const val MAX_GLB_DOWNLOAD_BYTES = 256L * 1024L * 1024L
private const val DEG_TO_RAD = (Math.PI / 180.0).toFloat()

private data class ForgePart(
    val id: String,
    val name: String,
    val type: String,
    val x: Float, val y: Float, val z: Float,
    val rx: Float, val ry: Float, val rz: Float,
    val sx: Float, val sy: Float, val sz: Float,
    val region: String,
    val cr: Float, val cg: Float, val cb: Float, val ca: Float,
    val roughness: Float
)

private data class ForgeProject(
    val projectId: String,
    val goal: String,
    val status: String,
    val projectType: String,
    val artifactFilename: String?,
    val artifactSize: Long,
    val projectTypeLabel: String,
    val validationError: String?,
    val createdAt: Long,
    val objectCount: Int?,
    val skeletonJoints: Int?,
    val hasScene: Boolean
)

private data class ForgeHistory(
    val label: String,
    val forward: JSONObject,
    val inverse: JSONObject
)

private data class ForgeMesh(
    val vertices: List<FloatArray>,
    val faces: List<IntArray>
)

private class ForgeFaceBuffer {
    val coordinates = FloatArray(8)
    var depth: Float = 0f
    var color: Color = Color.White
    var selected: Boolean = false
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
    intArrayOf(0,1,2,3), intArrayOf(4,7,6,5), intArrayOf(0,4,5,1),
    intArrayOf(1,5,6,2), intArrayOf(2,6,7,3), intArrayOf(4,0,3,7)
)

private fun buildForgeMesh(type: String): ForgeMesh {
    when (type) {
        "plane" -> return ForgeMesh(
            listOf(floatArrayOf(-1f,0f,-1f), floatArrayOf(1f,0f,-1f),
                floatArrayOf(1f,0f,1f), floatArrayOf(-1f,0f,1f)),
            listOf(intArrayOf(0,1,2,3))
        )
        "sphere", "capsule" -> {
            val segments = 10
            val rings = 8
            val vertices = ArrayList<FloatArray>()
            val faces = ArrayList<IntArray>()
            for (j in 0..rings) {
                val phi = Math.PI * j / rings
                val baseY = cos(phi).toFloat()
                val radius = sin(phi).toFloat()
                val offset = if (type == "capsule") (if (baseY >= 0f) 0.5f else -0.5f) else 0f
                for (i in 0 until segments) {
                    val theta = 2.0 * Math.PI * i / segments
                    vertices.add(floatArrayOf(
                        radius * cos(theta).toFloat(),
                        baseY + offset,
                        radius * sin(theta).toFloat()
                    ))
                }
            }
            for (j in 0 until rings) {
                for (i in 0 until segments) {
                    val a = j * segments + i
                    val b = j * segments + (i + 1) % segments
                    val c = (j + 1) * segments + (i + 1) % segments
                    val d = (j + 1) * segments + i
                    faces.add(intArrayOf(a, b, c, d))
                }
            }
            return ForgeMesh(vertices, faces)
        }
        "cylinder" -> {
            val sides = 12
            val vertices = ArrayList<FloatArray>()
            val faces = ArrayList<IntArray>()
            for (i in 0 until sides) {
                val angle = 2.0 * Math.PI * i / sides
                val x = cos(angle).toFloat()
                val z = sin(angle).toFloat()
                vertices.add(floatArrayOf(x, -1f, z))
                vertices.add(floatArrayOf(x, 1f, z))
            }
            val topCenter = vertices.size
            vertices.add(floatArrayOf(0f, 1f, 0f))
            val bottomCenter = vertices.size
            vertices.add(floatArrayOf(0f, -1f, 0f))
            for (i in 0 until sides) {
                val next = (i + 1) % sides
                val bottom = i * 2
                val top = i * 2 + 1
                val nextBottom = next * 2
                val nextTop = next * 2 + 1
                faces.add(intArrayOf(bottom, top, nextTop, nextBottom))
                faces.add(intArrayOf(topCenter, top, nextTop, nextTop))
                faces.add(intArrayOf(bottomCenter, nextBottom, bottom, bottom))
            }
            return ForgeMesh(vertices, faces)
        }
        else -> return ForgeMesh(FORGE_CUBE_VERTICES, FORGE_CUBE_FACES)
    }
}

private val forgeMeshes: Map<String, ForgeMesh> by lazy {
    mapOf(
        "cube" to ForgeMesh(FORGE_CUBE_VERTICES, FORGE_CUBE_FACES),
        "plane" to buildForgeMesh("plane"),
        "sphere" to buildForgeMesh("sphere"),
        "capsule" to buildForgeMesh("capsule"),
        "cylinder" to buildForgeMesh("cylinder"),
        "terrain_chunk" to ForgeMesh(FORGE_CUBE_VERTICES, FORGE_CUBE_FACES)
    )
}

private fun nullableString(json: JSONObject, key: String): String? =
    if (!json.has(key) || json.isNull(key)) null else json.optString(key).takeIf { it.isNotBlank() }

private fun parseForgePart(o: JSONObject): ForgePart? {
    val id = o.optString("id").takeIf { it.isNotBlank() } ?: return null
    val region = o.optString("region", "general")
    val tr = o.optJSONObject("transform")
    val pos = tr?.optJSONArray("position")
    val rot = tr?.optJSONArray("rotation")
    val scale = o.optJSONArray("scale")
    val material = o.optJSONObject("material")
    val color = material?.optJSONArray("base_color")
    val fallback = when {
        region.equals("head", ignoreCase = true) || region.equals("face_detail", ignoreCase = true) -> Color(0xFFFFC5A8)
        region.equals("limb", ignoreCase = true) -> Color(0xFF7BB7D8)
        else -> Color(0xFF55D6FF)
    }
    val cr = (if (color != null && color.length() >= 3) color.optDouble(0) else fallback.red.toDouble()).toFloat().coerceIn(0f, 1f)
    val cg = (if (color != null && color.length() >= 3) color.optDouble(1) else fallback.green.toDouble()).toFloat().coerceIn(0f, 1f)
    val cb = (if (color != null && color.length() >= 3) color.optDouble(2) else fallback.blue.toDouble()).toFloat().coerceIn(0f, 1f)
    val ca = (if (color != null && color.length() >= 4) color.optDouble(3) else 1.0).toFloat().coerceIn(0f, 1f)
    return ForgePart(
        id = id,
        name = o.optString("name", "Object").ifBlank { "Object" },
        type = o.optString("type", "cube"),
        x = (pos?.optDouble(0) ?: 0.0).toFloat(),
        y = (pos?.optDouble(1) ?: 0.0).toFloat(),
        z = (pos?.optDouble(2) ?: 0.0).toFloat(),
        rx = (rot?.optDouble(0) ?: 0.0).toFloat(),
        ry = (rot?.optDouble(1) ?: 0.0).toFloat(),
        rz = (rot?.optDouble(2) ?: 0.0).toFloat(),
        sx = (scale?.optDouble(0) ?: 0.3).toFloat().coerceAtLeast(0.001f),
        sy = (scale?.optDouble(1) ?: 0.3).toFloat().coerceAtLeast(0.001f),
        sz = (scale?.optDouble(2) ?: 0.3).toFloat().coerceAtLeast(0.001f),
        region = region,
        cr = cr, cg = cg, cb = cb, ca = ca,
        roughness = (material?.optDouble("roughness") ?: 0.7).toFloat().coerceIn(0f, 1f)
    )
}

private fun parseForgeProject(j: JSONObject): ForgeProject? {
    val id = nullableString(j, "project_id") ?: return null
    val artifact = j.optJSONObject("artifact")
    val sku = artifact?.let { nullableString(it, "source") }
    val type = nullableString(j, "project_type")
        ?: if (sku == "character_forge") "character" else "spatial"
    return ForgeProject(
        projectId = id,
        goal = nullableString(j, "goal") ?: "Untitled project",
        status = nullableString(j, "status") ?: "unknown",
        projectType = type,
        artifactFilename = artifact?.let { nullableString(it, "filename") },
        artifactSize = artifact?.optLong("size", 0L) ?: 0L,
        projectTypeLabel = if (type == "character") "CHARACTER FORGE" else "SPATIAL FORGE",
        validationError = nullableString(j, "validation_error"),
        createdAt = j.optLong("created_at", 0L),
        objectCount = artifact?.let { a ->
            when {
                a.has("objects") -> a.optInt("objects")
                a.has("object_count") -> a.optInt("object_count")
                else -> null
            }
        },
        skeletonJoints = j.optInt("skeleton_joints", 0).takeIf { it > 0 },
        hasScene = j.optBoolean("has_scene", false) || j.optJSONObject("scene") != null
    )
}

private fun formatBytes(bytes: Long): String = when {
    bytes >= 1024L * 1024L -> String.format(java.util.Locale.US, "%.2f MB", bytes / (1024.0 * 1024.0))
    bytes >= 1024L -> String.format(java.util.Locale.US, "%.1f KB", bytes / 1024.0)
    else -> "$bytes B"
}

private fun formatVector(x: Float, y: Float, z: Float): String =
    String.format(java.util.Locale.US, "%.2f, %.2f, %.2f", x, y, z)

private fun colorHex(cr: Float, cg: Float, cb: Float): String =
    String.format(java.util.Locale.US, "#%02X%02X%02X",
        (cr.coerceIn(0f, 1f) * 255).toInt(),
        (cg.coerceIn(0f, 1f) * 255).toInt(),
        (cb.coerceIn(0f, 1f) * 255).toInt())

@Composable
fun SpatialForgeScreen(
    workerUrl: String,
    workerToken: String,
    workspace: File,
    onExportGlb: ((String, String?) -> Unit) -> Unit
) {
    val requestScope = remember { WorkerRequestScope() }
    DisposableEffect(requestScope) { onDispose { requestScope.cancel() } }
    var goal by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("Build a modern house with pitched roof, door and windows") }
    var status by remember { mutableStateOf("Connecting to local Spatial Forge worker…") }
    var objects by remember { mutableStateOf(listOf<ForgePart>()) }
    var selectedObjectId by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf<String?>(null) }
    var previewGlbPath by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf<String?>(null) }
    var previewLabel by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("REAL GLB • FILAMENT") }
    var events by remember { mutableStateOf(listOf<String>()) }
    var busy by remember { mutableStateOf(false) }
    var sceneLoading by remember { mutableStateOf(false) }
    var sceneError by remember { mutableStateOf<String?>(null) }
    var sceneId by remember { mutableStateOf("main") }
    var sceneVersion by remember { mutableStateOf(1) }
    var totalSceneObjects by remember { mutableIntStateOf(0) }
    var yaw by androidx.compose.runtime.saveable.rememberSaveable { mutableFloatStateOf(-0.55f) }
    var pitch by androidx.compose.runtime.saveable.rememberSaveable { mutableFloatStateOf(0.12f) }
    var zoom by androidx.compose.runtime.saveable.rememberSaveable { mutableFloatStateOf(1f) }
    var projects by remember { mutableStateOf(listOf<ForgeProject>()) }
    var projectsLoading by remember { mutableStateOf(false) }
    var projectError by remember { mutableStateOf<String?>(null) }
    var selectedProjectId by remember { mutableStateOf<String?>(null) }
    var openingProjectId by remember { mutableStateOf<String?>(null) }
    var panelTab by androidx.compose.runtime.saveable.rememberSaveable { mutableStateOf("scene") }
    var undoStack by remember { mutableStateOf(listOf<ForgeHistory>()) }
    var redoStack by remember { mutableStateOf(listOf<ForgeHistory>()) }
    var showRenameDialog by remember { mutableStateOf(false) }
    var renameText by remember { mutableStateOf("") }

    fun applyScenePayload(j: JSONObject, updateStatus: Boolean = false) {
        val scene = j.optJSONObject("scene")
        val arr = scene?.optJSONArray("objects")
        val parsed = (0 until minOf(arr?.length() ?: 0, 512)).mapNotNull { i ->
            arr?.optJSONObject(i)?.let { parseForgePart(it) }
        }
        objects = parsed
        totalSceneObjects = arr?.length() ?: 0
        sceneId = nullableString(scene ?: JSONObject(), "scene_id") ?: "main"
        sceneVersion = scene?.optInt("version", 1) ?: 1
        if (selectedObjectId != null && parsed.none { it.id == selectedObjectId }) {
            selectedObjectId = null
        }
        val ev = j.optJSONArray("recent_events")
        events = (0 until (ev?.length() ?: 0)).mapNotNull { i ->
            ev?.optJSONObject(i)?.let { "${it.optString("worker")}: ${it.optString("detail")}" }
        }.takeLast(12).reversed()
        sceneError = null
        if (updateStatus) {
            status = if (totalSceneObjects > parsed.size) {
                "Local scene loaded • showing latest ${parsed.size} of $totalSceneObjects components"
            } else {
                "Local scene loaded • ${parsed.size} editable components"
            }
        }
    }

    fun refreshScene(showLoading: Boolean = true, updateStatus: Boolean = true) {
        if (showLoading) sceneLoading = true
        thread {
            val r = runCatching { agentHttp(workerUrl, "/api/v1/spatial/scene", workerToken, "GET", requestScope = requestScope) }
            requestScope.postMain {
                r.onSuccess { j ->
                    applyScenePayload(j, updateStatus)
                }.onFailure {
                    sceneError = "Worker unavailable: ${it.message ?: "network error"}"
                    status = "Worker unavailable: ${it.message ?: "network error"}"
                }
                sceneLoading = false
            }
        }
    }

    fun refreshProjects() {
        projectsLoading = true
        projectError = null
        thread {
            val r = runCatching { agentHttp(workerUrl, "/api/v1/projects?limit=50", workerToken, "GET", requestScope = requestScope) }
            requestScope.postMain {
                r.onSuccess { j ->
                    val arr = j.optJSONArray("projects")
                    projects = (0 until minOf(arr?.length() ?: 0, 100)).mapNotNull { i ->
                        arr?.optJSONObject(i)?.let { parseForgeProject(it) }
                    }
                    projectError = null
                }.onFailure {
                    projectError = "Could not load saved projects: ${it.message ?: "network error"}"
                }
                projectsLoading = false
            }
        }
    }

    fun pushHistory(entry: ForgeHistory) {
        undoStack = (undoStack + entry).takeLast(30)
        redoStack = emptyList()
    }

    fun runSceneOperation(
        body: JSONObject,
        successMessage: String,
        selectCreated: Boolean = false,
        clearPreview: Boolean = true,
        historyFor: ((JSONObject) -> ForgeHistory?)? = null,
        onSuccess: ((JSONObject) -> Unit)? = null,
        onFailure: (() -> Unit)? = null
    ) {
        if (busy || openingProjectId != null) return
        busy = true
        val expectedVersion = sceneVersion
        val payload = JSONObject(body.toString())
        if (expectedVersion >= 1) payload.put("scene_version", expectedVersion)
        thread {
            val result = runCatching {
                agentHttp(workerUrl, "/api/v1/spatial/operations", workerToken, "POST", payload, requestScope = requestScope)
            }
            requestScope.postMain {
                result.onSuccess { json ->
                    if (clearPreview) previewGlbPath = null
                    status = successMessage
                    val returnedVersion = json.optInt("scene_version", -1)
                    if (returnedVersion >= 1) sceneVersion = returnedVersion
                    if (selectCreated) {
                        selectedObjectId = json.optJSONObject("object")?.optString("id")?.takeIf { it.isNotBlank() }
                            ?: selectedObjectId
                    }
                    historyFor?.invoke(json)?.let { pushHistory(it) }
                    onSuccess?.invoke(json)
                }.onFailure {
                    val message = it.message ?: "network error"
                    status = if (message.contains("HTTP 409")) {
                        "Scene changed elsewhere — refreshed latest version; retry the edit."
                    } else {
                        "Scene operation failed: $message"
                    }
                    onFailure?.invoke()
                }
                busy = false
                refreshScene(showLoading = false, updateStatus = false)
            }
        }
    }

    fun replayHistory(entry: ForgeHistory, undo: Boolean) {
        if (busy || openingProjectId != null) return
        val body = if (undo) entry.inverse else entry.forward
        val message = if (undo) "Undid ${entry.label}" else "Redid ${entry.label}"
        runSceneOperation(
            body = body,
            successMessage = message,
            selectCreated = !undo && body.optString("operation") in setOf("create_primitive", "duplicate"),
            historyFor = null,
            onSuccess = { json ->
                var updated = entry
                if (body.optString("operation") in setOf("create_primitive", "duplicate")) {
                    val newId = json.optJSONObject("object")?.optString("id")
                    if (!newId.isNullOrBlank()) {
                        updated = entry.copy(inverse = JSONObject().put("operation", "delete").put("object_id", newId))
                    }
                }
                if (undo) redoStack = redoStack + updated else undoStack = undoStack + updated
            },
            onFailure = {
                if (undo) undoStack = undoStack + entry else redoStack = redoStack + entry
            }
        )
    }

    fun undo() {
        if (busy || openingProjectId != null) return
        val entry = undoStack.lastOrNull() ?: return
        undoStack = undoStack.dropLast(1)
        replayHistory(entry, undo = true)
    }

    fun redo() {
        if (busy || openingProjectId != null) return
        val entry = redoStack.lastOrNull() ?: return
        redoStack = redoStack.dropLast(1)
        replayHistory(entry, undo = false)
    }

    fun createPrimitive(type: String) {
        val ordinal = objects.size + 1
        val params = JSONObject()
        val dimensions = JSONArray().put(0.28).put(0.28).put(0.28)
        if (type == "sphere") params.put("radius", dimensions) else params.put("size", dimensions)
        val position = JSONArray().put(((ordinal % 4) - 1.5) * 0.65).put(0.35).put(0.0)
        val transform = JSONObject().put("position", position).put("rotation", JSONArray().put(0).put(0).put(0))
        val body = JSONObject().put("operation", "create_primitive").put("type", type)
            .put("name", "${type.replaceFirstChar { it.uppercase() }}_$ordinal")
            .put("parameters", params).put("transform", transform)
        runSceneOperation(
            body = body,
            successMessage = "Created $type • local scene updated",
            selectCreated = true,
            historyFor = { json ->
                val createdId = json.optJSONObject("object")?.optString("id").orEmpty()
                if (createdId.isBlank()) null else ForgeHistory(
                    label = "create $type",
                    forward = JSONObject(body.toString()),
                    inverse = JSONObject().put("operation", "delete").put("object_id", createdId)
                )
            }
        )
    }

    fun applySelectedTransform(
        forwardTransform: JSONObject,
        inverseTransform: JSONObject,
        label: String,
        successMessage: String
    ) {
        val part = objects.firstOrNull { it.id == selectedObjectId } ?: return
        val body = JSONObject().put("operation", "transform").put("object_id", part.id)
            .put("transform", forwardTransform)
        val inverse = JSONObject().put("operation", "transform").put("object_id", part.id)
            .put("transform", inverseTransform)
        runSceneOperation(
            body = body,
            successMessage = successMessage,
            historyFor = {
                ForgeHistory(label, JSONObject(body.toString()), JSONObject(inverse.toString()))
            }
        )
    }

    fun nudgeSelected(dx: Float, dy: Float, dz: Float) {
        val part = objects.firstOrNull { it.id == selectedObjectId } ?: return
        val moved = JSONObject().put("position", JSONArray().put(part.x + dx).put(part.y + dy).put(part.z + dz))
        val old = JSONObject().put("position", JSONArray().put(part.x).put(part.y).put(part.z))
        applySelectedTransform(moved, old, "move ${part.name}", "Moved ${part.name}")
    }

    fun rotateSelected(axis: String, delta: Float) {
        val part = objects.firstOrNull { it.id == selectedObjectId } ?: return
        val nx = if (axis == "x") part.rx + delta else part.rx
        val ny = if (axis == "y") part.ry + delta else part.ry
        val nz = if (axis == "z") part.rz + delta else part.rz
        val moved = JSONObject().put("rotation", JSONArray().put(nx).put(ny).put(nz))
        val old = JSONObject().put("rotation", JSONArray().put(part.rx).put(part.ry).put(part.rz))
        applySelectedTransform(moved, old, "rotate ${part.name}", "Rotated ${part.name} (${axis.uppercase()} ${delta.toInt()}°)")
    }

    fun scaleSelected(axis: String, factor: Float) {
        val part = objects.firstOrNull { it.id == selectedObjectId } ?: return
        val nx = if (axis == "x") (part.sx * factor).coerceIn(0.02f, 20f) else part.sx
        val ny = if (axis == "y") (part.sy * factor).coerceIn(0.02f, 20f) else part.sy
        val nz = if (axis == "z") (part.sz * factor).coerceIn(0.02f, 20f) else part.sz
        val moved = JSONObject().put("scale", JSONArray().put(nx).put(ny).put(nz))
        val old = JSONObject().put("scale", JSONArray().put(part.sx).put(part.sy).put(part.sz))
        applySelectedTransform(moved, old, "scale ${part.name}", "Scaled ${part.name} (${axis.uppercase()})")
    }

    fun assignMaterial(part: ForgePart, r: Float, g: Float, b: Float, roughness: Float, label: String) {
        val color = JSONArray().put(r).put(g).put(b).put(part.ca)
        val material = JSONObject().put("base_color", color).put("roughness", roughness)
        val body = JSONObject().put("operation", "assign_material").put("object_id", part.id)
            .put("material", material)
        val oldMaterial = JSONObject()
            .put("base_color", JSONArray().put(part.cr).put(part.cg).put(part.cb).put(part.ca))
            .put("roughness", part.roughness)
        val inverse = JSONObject().put("operation", "assign_material").put("object_id", part.id)
            .put("material", oldMaterial)
        runSceneOperation(
            body = body,
            successMessage = label,
            historyFor = {
                ForgeHistory("material ${part.name}", JSONObject(body.toString()), JSONObject(inverse.toString()))
            }
        )
    }

    fun duplicateSelected() {
        val part = objects.firstOrNull { it.id == selectedObjectId } ?: return
        val body = JSONObject().put("operation", "duplicate").put("object_id", part.id)
            .put("name", "${part.name} Copy".take(64))
        runSceneOperation(
            body = body,
            successMessage = "Duplicated ${part.name}",
            selectCreated = true,
            historyFor = { json ->
                val createdId = json.optJSONObject("object")?.optString("id").orEmpty()
                if (createdId.isBlank()) null else ForgeHistory(
                    label = "duplicate ${part.name}",
                    forward = JSONObject(body.toString()),
                    inverse = JSONObject().put("operation", "delete").put("object_id", createdId)
                )
            }
        )
    }

    fun renameSelected(newName: String) {
        val part = objects.firstOrNull { it.id == selectedObjectId } ?: return
        val clean = newName.trim().take(64)
        if (clean.isBlank() || clean == part.name) return
        val body = JSONObject().put("operation", "rename").put("object_id", part.id).put("name", clean)
        val inverse = JSONObject().put("operation", "rename").put("object_id", part.id).put("name", part.name)
        runSceneOperation(
            body = body,
            successMessage = "Renamed ${part.name} to $clean",
            historyFor = {
                ForgeHistory("rename ${part.name}", JSONObject(body.toString()), JSONObject(inverse.toString()))
            }
        )
    }

    fun deleteSelected() {
        if (busy || openingProjectId != null) return
        val id = selectedObjectId ?: return
        val body = JSONObject().put("operation", "delete").put("object_id", id)
        selectedObjectId = null
        undoStack = emptyList()
        redoStack = emptyList()
        runSceneOperation(body, "Deleted selected component")
    }

    fun build() {
        if (busy || openingProjectId != null) return
        busy = true
        status = "Swarm construction workflow running..."
        thread {
            val r = runCatching {
                agentHttp(
                    workerUrl, "/api/v1/agent/chat", workerToken, "POST",
                    JSONObject().put("message", goal), requestScope = requestScope,
                    readTimeoutMs = 160_000
                )
            }
            requestScope.postMain {
                r.onSuccess { j ->
                    previewGlbPath = null
                    undoStack = emptyList()
                    redoStack = emptyList()
                    val workflow = j.optJSONObject("workflow")
                    if (workflow == null) {
                        status = "Build failed: chat workflow returned no project"
                    } else {
                        val projectId = workflow.optString("project_id", "")
                        val validationError = nullableString(workflow, "validation_error")
                        val objectCount = workflow.optInt("object_count", 0)
                        val completed = workflow.optString("status") == "completed" && workflow.optBoolean("has_scene", false)
                        if (projectId.isNotBlank()) selectedProjectId = projectId
                        status = if (completed) {
                            "Build complete • $objectCount components • project ${projectId.take(8)}"
                        } else {
                            "Build incomplete: ${validationError ?: workflow.optString("status", "unknown")}"
                        }
                    }
                    yaw = -0.55f; pitch = 0.12f; zoom = 1f
                }.onFailure { status = "Build failed: ${it.message}" }
                busy = false
                refreshScene(showLoading = false, updateStatus = false)
                refreshProjects()
            }
        }
    }

    fun openProject(project: ForgeProject) {
        if (busy || openingProjectId != null) return
        selectedProjectId = project.projectId
        openingProjectId = project.projectId
        status = "Opening ${project.projectId.take(16)}…"
        val encodedId = java.net.URLEncoder.encode(project.projectId, "UTF-8")
        thread {
            val openResult = runCatching {
                agentHttp(
                    workerUrl, "/api/v1/projects/$encodedId/open", workerToken, "POST",
                    JSONObject(), requestScope = requestScope
                )
            }
            requestScope.postMain {
                openResult.onSuccess { j ->
                    val snapshot = j.optJSONObject("snapshot") ?: JSONObject()
                    applyScenePayload(snapshot, updateStatus = false)
                    previewGlbPath = null
                    selectedObjectId = null
                    undoStack = emptyList()
                    redoStack = emptyList()
                    panelTab = "scene"
                    val count = j.optInt("object_count", objects.size)
                    status = "Project ${project.projectId.take(8)} opened • $count editable components"
                    openingProjectId = null
                }.onFailure { openError ->
                    val filename = project.artifactFilename
                    val openMessage = openError.message ?: "no editable scene or GLB artifact"
                    val missingScene = openMessage.contains("HTTP 409")
                    if (filename.isNullOrBlank() || !missingScene) {
                        status = "Project reopen failed: $openMessage"
                        openingProjectId = null
                    } else {
                        status = "No editable scene snapshot; downloading ${filename}…"
                        thread {
                            val fallback = runCatching {
                                downloadProjectGlb(workerUrl, workerToken, project.projectId, workspace, requestScope)
                            }
                            requestScope.postMain {
                                fallback.onSuccess { file ->
                                    previewGlbPath = file.absolutePath
                                    previewLabel = "PROJECT GLB • ${project.projectId.take(16)}"
                                    status = "Reopened ${filename} • ${formatBytes(file.length())} as GLB preview (no editable scene)"
                                    panelTab = "scene"
                                }.onFailure {
                                    status = "Project reopen failed: ${it.message ?: "download error"}"
                                }
                                openingProjectId = null
                            }
                        }
                    }
                }
            }
        }
    }

    LaunchedEffect(workerUrl, workerToken) {
        refreshScene()
        refreshProjects()
    }

    val selected = objects.firstOrNull { it.id == selectedObjectId }

    Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("JARVIS SPATIAL FORGE", fontSize = 20.sp, fontWeight = FontWeight.Bold)
                Text("UNIVERSAL FORGE • PROJECTS + 3D EDITOR", color = Color(0xFF55D6FF), fontSize = 10.sp)
            }
            IconButton(onClick = {
                undoStack = emptyList(); redoStack = emptyList()
                refreshScene(); refreshProjects()
            }, enabled = !busy && !sceneLoading && !projectsLoading) {
                Icon(Icons.Default.Refresh, "Refresh scene and projects")
            }
        }
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF102438)), shape = RoundedCornerShape(18.dp)) {
            Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text("LIVE 3D SCENE", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                    Spacer(Modifier.weight(1f))
                    if (previewGlbPath != null) {
                        TextButton(onClick = { previewGlbPath = null }, contentPadding = PaddingValues(horizontal = 6.dp, vertical = 0.dp)) {
                            Text("Live viewport", fontSize = 10.sp)
                        }
                    }
                }
                val modelPath = previewGlbPath
                if (modelPath != null) {
                    Box(Modifier.fillMaxWidth().height(230.dp)) {
                        key(modelPath) {
                            SceneView(modifier = Modifier.fillMaxSize()) {
                                rememberModelInstance(modelLoader, fileLocation = "file://$modelPath")?.let { instance ->
                                    ModelNode(modelInstance = instance, scaleToUnits = 1.0f)
                                }
                            }
                        }
                        Text(previewLabel, color = Color(0xFF55D6FF),
                            modifier = Modifier.align(Alignment.TopStart).padding(8.dp), fontSize = 10.sp)
                    }
                } else if (sceneLoading && objects.isEmpty()) {
                    Box(Modifier.fillMaxWidth().height(230.dp), contentAlignment = Alignment.Center) {
                        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            CircularProgressIndicator(Modifier.size(26.dp), strokeWidth = 2.dp)
                            Text("Loading current scene…", color = Color(0xFFB7C6D8), fontSize = 11.sp)
                        }
                    }
                } else {
                    ForgeViewport(
                        objects = remember(objects) { objects.takeLast(FORGE_MAX_PREVIEW_PARTS) },
                        selectedId = selectedObjectId,
                        yaw = yaw, pitch = pitch, zoom = zoom,
                        onGesture = { dx, dy, scale ->
                            yaw += dx * 0.008f
                            pitch = (pitch + dy * 0.006f).coerceIn(-1.15f, 1.15f)
                            zoom = (zoom * scale).coerceIn(0.45f, 2.8f)
                        },
                        modifier = Modifier.fillMaxWidth().height(230.dp)
                    )
                    if (sceneError != null) {
                        Text(sceneError ?: "", color = Color(0xFFFF9A9A), fontSize = 11.sp)
                    }
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(
                        if (previewGlbPath != null) "Filament GLB preview • tap Live viewport to return"
                        else "Drag to orbit • Pinch to zoom • Tap a component below",
                        color = Color(0xFFB7C6D8), fontSize = 10.sp, modifier = Modifier.weight(1f)
                    )
                    Text(
                        if (objects.size > FORGE_MAX_PREVIEW_PARTS) "Preview: $FORGE_MAX_PREVIEW_PARTS / ${objects.size}" else "${objects.size} parts",
                        color = Color(0xFF55D6FF), fontSize = 10.sp
                    )
                }
                Text(
                    "Scene $sceneId v$sceneVersion • ${objects.size} of $totalSceneObjects components editable",
                    color = Color(0xFF91A4BC), fontSize = 10.sp
                )
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            if (panelTab == "scene") {
                Button(onClick = { panelTab = "scene" }, modifier = Modifier.weight(1f), contentPadding = PaddingValues(vertical = 6.dp)) {
                    Text("SCENE EDITOR", fontSize = 10.sp)
                }
                OutlinedButton(onClick = { panelTab = "projects"; refreshProjects() }, modifier = Modifier.weight(1f), contentPadding = PaddingValues(vertical = 6.dp)) {
                    Text("PROJECTS (${projects.size})", fontSize = 10.sp)
                }
            } else {
                OutlinedButton(onClick = { panelTab = "scene"; refreshScene(showLoading = false, updateStatus = false) }, modifier = Modifier.weight(1f), contentPadding = PaddingValues(vertical = 6.dp)) {
                    Text("SCENE EDITOR", fontSize = 10.sp)
                }
                Button(onClick = { panelTab = "projects"; refreshProjects() }, modifier = Modifier.weight(1f), contentPadding = PaddingValues(vertical = 6.dp)) {
                    Text("PROJECTS (${projects.size})", fontSize = 10.sp)
                }
            }
        }

        if (panelTab == "scene") {
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF14283B))) {
                Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("BOSS ORDER", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                    OutlinedTextField(
                        value = goal, onValueChange = { goal = it.take(2000) },
                        modifier = Modifier.fillMaxWidth(), label = { Text("Construction objective") }, maxLines = 2
                    )
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Button(onClick = { build() }, enabled = !busy && openingProjectId == null && goal.length >= 3, modifier = Modifier.weight(1f), contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp)) {
                            Icon(Icons.Default.RocketLaunch, null, Modifier.size(15.dp)); Spacer(Modifier.width(5.dp)); Text("Build", fontSize = 11.sp)
                        }
                        OutlinedButton(
                            onClick = { onExportGlb { message, path -> status = message; if (path != null) { previewGlbPath = path; previewLabel = "REAL GLB • FILAMENT" } } },
                            enabled = !busy && objects.isNotEmpty(), modifier = Modifier.weight(1f), contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp)
                        ) {
                            Icon(Icons.Default.FileDownload, null, Modifier.size(15.dp)); Spacer(Modifier.width(5.dp)); Text("Export GLB", fontSize = 11.sp)
                        }
                    }
                    Text(status, color = Color.White, fontSize = 11.sp)
                }
            }
            Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF102438))) {
                Column(Modifier.fillMaxWidth().padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("PRIMITIVE PALETTE", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 10.sp)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        listOf("cube", "sphere", "cylinder", "capsule", "plane").forEach { type ->
                            OutlinedButton(
                                onClick = { createPrimitive(type) },
                                enabled = !busy,
                                modifier = Modifier.weight(1f),
                                contentPadding = PaddingValues(horizontal = 2.dp, vertical = 4.dp)
                            ) {
                                Text(type.replaceFirstChar { it.uppercase() }.take(4), fontSize = 9.sp, maxLines = 1)
                            }
                        }
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
                        TextButton(onClick = { undo() }, enabled = !busy && undoStack.isNotEmpty(), contentPadding = PaddingValues(horizontal = 4.dp, vertical = 2.dp)) {
                            Text("Undo (${undoStack.size})", fontSize = 10.sp)
                        }
                        TextButton(onClick = { redo() }, enabled = !busy && redoStack.isNotEmpty(), contentPadding = PaddingValues(horizontal = 4.dp, vertical = 2.dp)) {
                            Text("Redo (${redoStack.size})", fontSize = 10.sp)
                        }
                        Spacer(Modifier.weight(1f))
                        Text(if (objects.isEmpty()) "Empty scene" else "Select a component below", color = Color(0xFF91A4BC), fontSize = 9.sp)
                    }
                }
            }
            if (selected != null) {
                Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF102438))) {
                    Column(Modifier.fillMaxWidth().padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text("SELECTED • ${selected.name}", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 10.sp, modifier = Modifier.weight(1f), maxLines = 1)
                            Text("${selected.type} • ${selected.region}", color = Color(0xFF91A4BC), fontSize = 9.sp, maxLines = 1)
                        }
                        Text(
                            "pos ${formatVector(selected.x, selected.y, selected.z)} • rot ${formatVector(selected.rx, selected.ry, selected.rz)}°",
                            color = Color(0xFFB7C6D8), fontSize = 9.sp
                        )
                        Text(
                            "scale ${formatVector(selected.sx, selected.sy, selected.sz)} • ${colorHex(selected.cr, selected.cg, selected.cb)} • roughness ${String.format(java.util.Locale.US, "%.2f", selected.roughness)}",
                            color = Color(0xFFB7C6D8), fontSize = 9.sp
                        )
                        Text("MOVE", color = Color(0xFF55D6FF), fontSize = 8.sp, fontWeight = FontWeight.Bold)
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(1.dp)) {
                            MiniForgeButton("-X", !busy) { nudgeSelected(-0.1f, 0f, 0f) }
                            MiniForgeButton("+X", !busy) { nudgeSelected(0.1f, 0f, 0f) }
                            MiniForgeButton("-Y", !busy) { nudgeSelected(0f, -0.1f, 0f) }
                            MiniForgeButton("+Y", !busy) { nudgeSelected(0f, 0.1f, 0f) }
                            MiniForgeButton("-Z", !busy) { nudgeSelected(0f, 0f, -0.1f) }
                            MiniForgeButton("+Z", !busy) { nudgeSelected(0f, 0f, 0.1f) }
                        }
                        Text("ROTATE (15°)", color = Color(0xFF55D6FF), fontSize = 8.sp, fontWeight = FontWeight.Bold)
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(1.dp)) {
                            MiniForgeButton("X-", !busy) { rotateSelected("x", -15f) }
                            MiniForgeButton("X+", !busy) { rotateSelected("x", 15f) }
                            MiniForgeButton("Y-", !busy) { rotateSelected("y", -15f) }
                            MiniForgeButton("Y+", !busy) { rotateSelected("y", 15f) }
                            MiniForgeButton("Z-", !busy) { rotateSelected("z", -15f) }
                            MiniForgeButton("Z+", !busy) { rotateSelected("z", 15f) }
                        }
                        Text("SCALE", color = Color(0xFF55D6FF), fontSize = 8.sp, fontWeight = FontWeight.Bold)
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(1.dp)) {
                            MiniForgeButton("X-", !busy) { scaleSelected("x", 0.9f) }
                            MiniForgeButton("X+", !busy) { scaleSelected("x", 1.1f) }
                            MiniForgeButton("Y-", !busy) { scaleSelected("y", 0.9f) }
                            MiniForgeButton("Y+", !busy) { scaleSelected("y", 1.1f) }
                            MiniForgeButton("Z-", !busy) { scaleSelected("z", 0.9f) }
                            MiniForgeButton("Z+", !busy) { scaleSelected("z", 1.1f) }
                        }
                        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text("MATERIAL", color = Color(0xFF55D6FF), fontSize = 8.sp, fontWeight = FontWeight.Bold)
                            val swatches = listOf(
                                floatArrayOf(0.95f, 0.95f, 0.95f),
                                floatArrayOf(0.33f, 0.84f, 1.0f),
                                floatArrayOf(0.24f, 0.48f, 0.95f),
                                floatArrayOf(0.25f, 0.78f, 0.52f),
                                floatArrayOf(0.95f, 0.72f, 0.28f),
                                floatArrayOf(0.92f, 0.36f, 0.36f),
                                floatArrayOf(0.65f, 0.45f, 0.92f),
                                floatArrayOf(0.42f, 0.46f, 0.52f)
                            )
                            swatches.forEach { rgb ->
                                Box(
                                    Modifier.size(22.dp)
                                        .background(Color(rgb[0], rgb[1], rgb[2]), RoundedCornerShape(5.dp))
                                        .clickable(enabled = !busy) {
                                            assignMaterial(selected, rgb[0], rgb[1], rgb[2], selected.roughness, "Colored ${selected.name}")
                                        }
                                )
                            }
                        }
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                            Text("Roughness", color = Color(0xFF91A4BC), fontSize = 9.sp)
                            MiniForgeButton("-", !busy) {
                                val next = (selected.roughness - 0.1f).coerceIn(0f, 1f)
                                assignMaterial(selected, selected.cr, selected.cg, selected.cb, next, "Roughness ${String.format(java.util.Locale.US, "%.2f", next)}")
                            }
                            Text(String.format(java.util.Locale.US, "%.2f", selected.roughness), color = Color.White, fontSize = 10.sp)
                            MiniForgeButton("+", !busy) {
                                val next = (selected.roughness + 0.1f).coerceIn(0f, 1f)
                                assignMaterial(selected, selected.cr, selected.cg, selected.cb, next, "Roughness ${String.format(java.util.Locale.US, "%.2f", next)}")
                            }
                            Spacer(Modifier.weight(1f))
                            MiniForgeButton("Duplicate", !busy) { duplicateSelected() }
                            MiniForgeButton("Rename", !busy) { renameText = selected.name; showRenameDialog = true }
                            MiniForgeButton("Delete", !busy, Color(0xFFFF8A8A)) { deleteSelected() }
                        }
                    }
                }
            }
            Text("SCENE COMPONENTS • ${objects.size} • TAP TO SELECT", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 10.sp)
            LazyColumn(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                if (objects.isEmpty() && !sceneLoading) {
                    item { Text("Scene is empty. Add a primitive or run a build.", color = Color(0xFF91A4BC), fontSize = 11.sp, modifier = Modifier.padding(6.dp)) }
                }
                items(objects, key = { it.id }) { part ->
                    val isSelected = part.id == selectedObjectId
                    Row(
                        Modifier.fillMaxWidth()
                            .background(if (isSelected) Color(0xFF173B55) else Color.Transparent, RoundedCornerShape(6.dp))
                            .clickable { selectedObjectId = part.id }
                            .padding(horizontal = 7.dp, vertical = 5.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Box(Modifier.size(10.dp).background(Color(part.cr, part.cg, part.cb), RoundedCornerShape(3.dp)))
                        Spacer(Modifier.width(6.dp))
                        Text("▣  ${part.name}", color = if (isSelected) Color(0xFF55D6FF) else Color.White, fontSize = 12.sp, modifier = Modifier.weight(1f))
                        Text("${part.type} • ${formatVector(part.x, part.y, part.z)}", color = Color(0xFF91A4BC), fontSize = 9.sp)
                    }
                }
                if (events.isNotEmpty()) item { Text("WORKER ACTIVITY", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 10.sp) }
                items(events) { event -> Text("✦  $event", color = Color(0xFFB7C6D8), fontSize = 10.sp, modifier = Modifier.padding(4.dp)) }
            }
        } else {
            LazyColumn(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                item {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Text("SAVED PROJECTS", color = Color(0xFF55D6FF), fontWeight = FontWeight.Bold, fontSize = 11.sp)
                        Spacer(Modifier.weight(1f))
                        if (projectsLoading) CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                        TextButton(onClick = { refreshProjects() }, enabled = !projectsLoading, contentPadding = PaddingValues(horizontal = 6.dp, vertical = 0.dp)) {
                            Text("Reload", fontSize = 10.sp)
                        }
                    }
                }
                item { Text(status, color = Color.White, fontSize = 11.sp) }
                val error = projectError
                if (error != null) {
                    item {
                        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF3A1C22))) {
                            Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                Text(error, color = Color(0xFFFFB4B4), fontSize = 11.sp)
                                OutlinedButton(onClick = { refreshProjects() }, enabled = !projectsLoading) { Text("Retry", fontSize = 10.sp) }
                            }
                        }
                    }
                }
                if (!projectsLoading && error == null && projects.isEmpty()) {
                    item {
                        Text(
                            "No saved projects yet. Build a scene from the Agent or Scene Editor, or generate a Character Forge character. Saved GLB artifacts will appear here.",
                            color = Color(0xFF91A4BC), fontSize = 11.sp, modifier = Modifier.padding(6.dp)
                        )
                    }
                }
                items(projects, key = { it.projectId }) { project ->
                    val isSelected = project.projectId == selectedProjectId
                    val isOpening = openingProjectId == project.projectId
                    Card(
                        modifier = Modifier.fillMaxWidth().clickable { selectedProjectId = project.projectId },
                        colors = CardDefaults.cardColors(containerColor = if (isSelected) Color(0xFF173B55) else Color(0xFF102438)),
                        border = if (isSelected) BorderStroke(1.dp, Color(0xFF55D6FF)) else null
                    ) {
                        Column(Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Text(project.goal, color = Color.White, fontWeight = FontWeight.Bold, fontSize = 12.sp, modifier = Modifier.weight(1f), maxLines = 2)
                                Spacer(Modifier.width(6.dp))
                                Text(project.status.uppercase(), color = Color(0xFF8EDBB5), fontSize = 9.sp, fontWeight = FontWeight.Bold)
                            }
                            Text("${project.projectTypeLabel} • ${project.projectId}", color = Color(0xFF91A4BC), fontSize = 9.sp, maxLines = 1)
                            val filename = project.artifactFilename
                            if (filename != null) {
                                val extras = buildList {
                                    add(formatBytes(project.artifactSize))
                                    project.objectCount?.let { add("$it objects") }
                                    project.skeletonJoints?.let { add("$it joints") }
                                    if (project.hasScene) add("editable scene")
                                }.joinToString(" • ")
                                Text("GLB: $filename • $extras", color = Color(0xFF55D6FF), fontSize = 10.sp)
                            } else if (project.hasScene) {
                                Text("Editable scene snapshot • no GLB artifact attached", color = Color(0xFF55D6FF), fontSize = 10.sp)
                            } else {
                                Text("No GLB artifact attached", color = Color(0xFFFFC28A), fontSize = 10.sp)
                            }
                            val validation = project.validationError
                            if (validation != null) {
                                Text("Note: $validation", color = Color(0xFFFF9A9A), fontSize = 9.sp, maxLines = 2)
                            }
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Button(
                                    onClick = { openProject(project) },
                                    enabled = (project.hasScene || !filename.isNullOrBlank()) && !busy && openingProjectId == null,
                                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp)
                                ) {
                                    if (isOpening) {
                                        CircularProgressIndicator(Modifier.size(12.dp), strokeWidth = 2.dp)
                                        Spacer(Modifier.width(6.dp))
                                    }
                                    Text(if (isOpening) "Opening…" else if (project.hasScene) "Open Scene" else "Reopen GLB", fontSize = 10.sp)
                                }
                                Spacer(Modifier.width(8.dp))
                                Text(
                                    if (project.projectType == "character") "Character Forge rig preserved in GLB"
                                    else "Spatial Forge artifact",
                                    color = Color(0xFF91A4BC), fontSize = 9.sp
                                )
                            }
                        }
                    }
                }
            }
        }
    }

    if (showRenameDialog) {
        AlertDialog(
            onDismissRequest = { showRenameDialog = false },
            title = { Text("Rename object") },
            text = {
                OutlinedTextField(
                    value = renameText,
                    onValueChange = { renameText = it.take(64) },
                    label = { Text("Object name") },
                    singleLine = true
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    val target = renameText
                    showRenameDialog = false
                    renameSelected(target)
                }, enabled = renameText.trim().isNotEmpty() && !busy) { Text("Rename") }
            },
            dismissButton = { TextButton(onClick = { showRenameDialog = false }) { Text("Cancel") } }
        )
    }
}

@Composable
private fun RowScope.MiniForgeButton(
    label: String,
    enabled: Boolean,
    color: Color = Color(0xFFB8DDF4),
    onClick: () -> Unit
) {
    TextButton(
        onClick = onClick,
        enabled = enabled,
        modifier = Modifier.weight(if (label.length > 4) 1.8f else 1f),
        contentPadding = PaddingValues(horizontal = 2.dp, vertical = 1.dp)
    ) {
        Text(label, color = if (enabled) color else Color(0xFF5D6B7A), fontSize = 9.sp, maxLines = 1)
    }
}

@Composable
private fun ForgeViewport(
    objects: List<ForgePart>, selectedId: String?, yaw: Float, pitch: Float, zoom: Float,
    onGesture: (Float, Float, Float) -> Unit, modifier: Modifier = Modifier
) {
    val faceBuffer = remember { Array(FORGE_MAX_FACES) { ForgeFaceBuffer() } }
    val facePath = remember { Path() }
    val gridPoints = remember { FloatArray(8) }
    Canvas(modifier.pointerInput(Unit) {
        detectTransformGestures { _, pan, gestureZoom, _ -> onGesture(pan.x, pan.y, gestureZoom) }
    }) {
        drawRect(Color(0xFF071321))
        val cx = size.width / 2f
        val cy = size.height * 0.53f
        val unit = (size.height / 3.8f) * zoom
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
            val mesh = forgeMeshes[part.type.lowercase()] ?: forgeMeshes.getValue("cube")
            val cosRx = cos(part.rx * DEG_TO_RAD)
            val sinRx = sin(part.rx * DEG_TO_RAD)
            val cosRy = cos(part.ry * DEG_TO_RAD)
            val sinRy = sin(part.ry * DEG_TO_RAD)
            val cosRz = cos(part.rz * DEG_TO_RAD)
            val sinRz = sin(part.rz * DEG_TO_RAD)
            val projectedX = FloatArray(mesh.vertices.size)
            val projectedY = FloatArray(mesh.vertices.size)
            val projectedDepth = FloatArray(mesh.vertices.size)
            for (vertexIndex in mesh.vertices.indices) {
                val vertex = mesh.vertices[vertexIndex]
                val lx = vertex[0] * part.sx
                val ly = vertex[1] * part.sy
                val lz = vertex[2] * part.sz
                val y1 = ly * cosRx - lz * sinRx
                val z1 = ly * sinRx + lz * cosRx
                val x2 = lx * cosRy + z1 * sinRy
                val z2 = -lx * sinRy + z1 * cosRy
                val x3 = x2 * cosRz - y1 * sinRz
                val y3 = x2 * sinRz + y1 * cosRz
                val worldX = part.x + x3
                val worldY = part.y + y3
                val worldZ = part.z + z2
                val rotatedX = worldX * cosYaw - worldZ * sinYaw
                val rotatedZ = worldX * sinYaw + worldZ * cosYaw
                val rotatedY = worldY * cosPitch - rotatedZ * sinPitch
                val depth = worldY * sinPitch + rotatedZ * cosPitch
                val perspective = (4.8f / (4.8f + depth * 0.12f)).coerceIn(0.72f, 1.3f)
                projectedX[vertexIndex] = cx + rotatedX * unit * perspective
                projectedY[vertexIndex] = cy - rotatedY * unit * perspective
                projectedDepth[vertexIndex] = depth
            }
            val isSelected = part.id == selectedId
            mesh.faces.forEachIndexed { index, q ->
                if (faceCount >= faceBuffer.size) return@forEachIndexed
                val face = faceBuffer[faceCount++]
                var depth = 0f
                for (corner in 0..3) {
                    val vertexIndex = q[corner]
                    face.coordinates[corner * 2] = projectedX[vertexIndex]
                    face.coordinates[corner * 2 + 1] = projectedY[vertexIndex]
                    depth += projectedDepth[vertexIndex]
                }
                face.depth = depth * 0.25f
                val shade = when (index % 4) { 0 -> 0.72f; 1 -> 1f; 2 -> 0.84f; else -> 0.92f }
                face.color = Color(part.cr * shade, part.cg * shade, part.cb * shade, part.ca.coerceAtLeast(0.35f) * 0.94f)
                face.selected = isSelected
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
            drawPath(
                facePath,
                if (face.selected) Color(0xFFFFD166) else Color(0xFF071321),
                style = Stroke(width = if (face.selected) 1.8f else 1.0f)
            )
        }
        if (objects.isEmpty()) {
            drawCircle(Color(0xFF55D6FF), radius = 5f, center = Offset(cx, cy))
        }
    }
}

private fun readGlbHeaderValid(file: File): Boolean {
    if (!file.isFile || file.length() < 20L || file.length() > MAX_GLB_DOWNLOAD_BYTES) return false
    val header = ByteArray(12)
    file.inputStream().use { input ->
        if (input.read(header) != 12) return false
    }
    val magic = String(header, 0, 4, Charsets.US_ASCII)
    val version = (header[4].toInt() and 0xFF) or ((header[5].toInt() and 0xFF) shl 8) or
        ((header[6].toInt() and 0xFF) shl 16) or ((header[7].toInt() and 0xFF) shl 24)
    val length = (header[8].toLong() and 0xFF) or ((header[9].toLong() and 0xFF) shl 8) or
        ((header[10].toLong() and 0xFF) shl 16) or ((header[11].toLong() and 0xFF) shl 24)
    return magic == "glTF" && version == 2 && length == file.length()
}

private fun downloadGlbAtomically(
    urlText: String,
    token: String,
    destinationDir: File,
    filename: String,
    requestScope: WorkerRequestScope? = null
): File {
    destinationDir.mkdirs()
    val target = File(destinationDir, filename).canonicalFile
    require(target.parentFile == destinationDir.canonicalFile) { "Unsafe artifact destination" }
    val temporary = File(destinationDir, ".${target.name}.${System.nanoTime()}.part")
    val connection = URL(urlText).openConnection() as HttpURLConnection
    connection.connectTimeout = 8_000
    connection.readTimeout = 90_000
    try {
        if (token.isNotBlank()) connection.setRequestProperty("Authorization", "Bearer $token")
        requestScope?.track(connection)
        val code = connection.responseCode
        if (code !in 200..299) {
            val detail = connection.errorStream?.bufferedReader()?.use { it.readText().take(1000) }.orEmpty()
            error("HTTP $code: $detail")
        }
        var total = 0L
        connection.inputStream.use { input ->
            temporary.outputStream().use { output ->
                val buffer = ByteArray(64 * 1024)
                while (true) {
                    val read = input.read(buffer)
                    if (read < 0) break
                    total += read
                    if (total > MAX_GLB_DOWNLOAD_BYTES) error("GLB artifact exceeds 256 MB safety limit")
                    output.write(buffer, 0, read)
                }
            }
        }
        if (!readGlbHeaderValid(temporary)) error("Downloaded artifact is not a valid glTF 2.0 binary")
        try {
            Files.move(temporary.toPath(), target.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
        } catch (_: Exception) {
            Files.move(temporary.toPath(), target.toPath(), StandardCopyOption.REPLACE_EXISTING)
        }
        return target
    } finally {
        requestScope?.release(connection)
        connection.disconnect()
        if (temporary.exists()) temporary.delete()
    }
}

private fun downloadProjectGlb(
    workerUrl: String,
    token: String,
    projectId: String,
    workspace: File,
    requestScope: WorkerRequestScope
): File {
    require(Regex("[A-Za-z0-9][A-Za-z0-9._-]{0,127}").matches(projectId)) { "Invalid project id" }
    val base = workerUrl.trim().trimEnd('/')
    val projectDir = File(workspace, "projects").canonicalFile
    val filename = "${projectId}.glb"
    return downloadGlbAtomically(
        "$base/api/v1/projects/${java.net.URLEncoder.encode(projectId, "UTF-8")}/artifact",
        token,
        projectDir,
        filename,
        requestScope
    )
}

fun downloadSpatialGlb(urlText: String, token: String, destination: java.io.File, callback: (String, String?) -> Unit) {
    thread {
        val result = runCatching {
            val base = urlText.trim().trimEnd('/')
            val target = downloadGlbAtomically(
                "$base/api/v1/spatial/export/glb",
                token,
                destination,
                "jarvis_spatial_scene.glb"
            )
            "Exported ${target.name} • ${target.length()} bytes" to target.absolutePath
        }.getOrElse { "GLB export failed: ${it.message}" to null }
        android.os.Handler(android.os.Looper.getMainLooper()).post { callback(result.first, result.second) }
    }
}
