package com.jarvis.sandbox

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.CenterFocusStrong
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Layers
import androidx.compose.material.icons.filled.Remove
import androidx.compose.material.icons.filled.RestartAlt
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import org.json.JSONArray
import org.json.JSONObject
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.zIndex
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.platform.LocalDensity
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts

private val SpatialBg = Color(0xFF080A0F)
private val SpatialPanel = Color(0xB81B2029)
private val SpatialAccent = Color(0xFF9ADCF0)
private val SpatialMuted = Color(0xFFAEB6C2)

private data class FloatingPanel(
    val id: Int,
    val title: String,
    val subtitle: String,
    val kind: String,
    val x: Float,
    val y: Float,
    val scale: Float = 1f,
    val rotation: Float = 0f,
    val minimized: Boolean = false,
    val moduleName: String? = null,
    val returnX: Float? = null,
    val returnY: Float? = null
)

private val floatingPanelsSaver = androidx.compose.runtime.saveable.Saver<List<FloatingPanel>, String>(
    save = { panels ->
        JSONArray().apply {
            panels.forEach { panel ->
                put(JSONObject()
                    .put("id", panel.id)
                    .put("title", panel.title)
                    .put("subtitle", panel.subtitle)
                    .put("kind", panel.kind)
                    .put("x", panel.x.toDouble())
                    .put("y", panel.y.toDouble())
                    .put("scale", panel.scale.toDouble())
                    .put("rotation", panel.rotation.toDouble())
                    .put("minimized", panel.minimized)
                    .put("moduleName", panel.moduleName ?: "")
                    .put("returnX", panel.returnX?.toDouble() ?: JSONObject.NULL)
                    .put("returnY", panel.returnY?.toDouble() ?: JSONObject.NULL))
            }
        }.toString()
    },
    restore = { raw ->
        runCatching {
            val array = JSONArray(raw)
            buildList {
                val seenIds = HashSet<Int>()
                for (index in 0 until minOf(array.length(), 6)) {
                    val item = array.optJSONObject(index) ?: continue
                    val id = item.optInt("id")
                    val x = item.optDouble("x").toFloat()
                    val y = item.optDouble("y").toFloat()
                    val scale = item.optDouble("scale", 1.0).toFloat()
                    val rotation = item.optDouble("rotation").toFloat()
                    if (id <= 0 || !seenIds.add(id) || !x.isFinite() || !y.isFinite() ||
                        !scale.isFinite() || !rotation.isFinite()) continue
                    val kind = item.optString("kind").take(40)
                    if (kind.isBlank()) continue
                    add(FloatingPanel(
                        id = id,
                        title = item.optString("title").take(100),
                        subtitle = item.optString("subtitle").take(160),
                        kind = kind,
                        x = x.coerceIn(-180f, 180f),
                        y = y.coerceIn(-65f, 65f),
                        scale = scale.coerceIn(0.82f, 1.18f),
                        rotation = rotation.coerceIn(-18f, 18f),
                        minimized = item.optBoolean("minimized"),
                        moduleName = item.optString("moduleName").take(120).takeIf { it.isNotBlank() },
                        returnX = if (item.isNull("returnX")) null else item.optDouble("returnX").toFloat().takeIf { it.isFinite() },
                        returnY = if (item.isNull("returnY")) null else item.optDouble("returnY").toFloat().takeIf { it.isFinite() }
                    ))
                }
            }
        }.getOrDefault(emptyList())
    }
)

/**
 * Touch-first spatial desktop prototype.
 * Panels are independent surfaces that can be translated, scaled and rotated
 * with one- and two-finger gestures. This is a 2.5D screen-space workspace,
 * not room-anchored AR or a headset environment.
 */
@Composable
fun TouchSpatialWorkspace(
    wallpaperMode: Boolean = false,
    onOpenModule: (String) -> Unit = {},
    renderModule: @Composable (String) -> Unit = {},
    initialModule: String? = null,
    onInitialModuleConsumed: () -> Unit = {}
) {
    var nextId by rememberSaveable { mutableIntStateOf(1) }
    var focused by rememberSaveable { mutableIntStateOf(-1) }
    var panels by rememberSaveable(stateSaver = floatingPanelsSaver) {
        mutableStateOf(emptyList<FloatingPanel>())
    }
    var windowNotice by remember { mutableStateOf("") }
    val moduleStateHolder = androidx.compose.runtime.saveable.rememberSaveableStateHolder()
    val density = LocalDensity.current
    var panoramaUriText by rememberSaveable { mutableStateOf<String?>(null) }
    var cameraYaw by remember { mutableFloatStateOf(0f) }
    var cameraPitch by remember { mutableFloatStateOf(0f) }
    val panoramaPicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        panoramaUriText = uri?.toString()
    }
    var moduleMenuExpanded by remember { mutableStateOf(false) }
    // Keep derived window order/dock membership stable across unrelated UI updates
    // (for example menu and notice changes) instead of sorting/filtering each pass.
    val orderedPanels = remember(panels, focused) { panels.sortedBy { it.id == focused } }
    val minimizedPanels = remember(panels) { panels.filter { it.minimized } }

    fun openModule(module: String) {
        if (panels.size >= 6) {
            windowNotice = "Six-window limit reached. Close a window first."
            return
        }
        // A restored window list is authoritative: never reuse an ID if the
        // separately saved counter is stale or the state came from an older build.
        val id = maxOf(nextId, (panels.maxOfOrNull { it.id } ?: 0) + 1)
        nextId = id + 1
        panels = panels + FloatingPanel(
            id = id,
            title = module.uppercase(),
            subtitle = "ON-DEMAND APPLICATION",
            kind = "module",
            // Fixed world-space anchor: yaw and pitch, not screen coordinates.
            x = (((id - 1) * 55f + 12f + 180f) % 360f) - 180f,
            y = (((id - 1) % 3) - 1) * 12f,
            moduleName = module
        )
        focused = id
        windowNotice = ""
    }

    fun updatePanel(id: Int, transform: (FloatingPanel) -> FloatingPanel) {
        panels = panels.map { if (it.id == id) transform(it) else it }
    }

    LaunchedEffect(initialModule) {
        if (initialModule != null) {
            openModule(initialModule)
            onInitialModuleConsumed()
        }
    }

    Box(
        Modifier.fillMaxSize()
            .background(SpatialBg)
    ) {
        Spatial360Video(uri = panoramaUriText?.let(Uri::parse), modifier = Modifier.fillMaxSize(), onCameraRotation = { yaw, pitch ->
            cameraYaw = yaw
            cameraPitch = pitch.coerceIn(-75f, 75f)
        })

        Column(Modifier.fillMaxSize()) {
            Row(
                Modifier.align(Alignment.End).padding(top = 12.dp, end = 10.dp).clip(RoundedCornerShape(24.dp)).background(Color(0xD9161B23)).padding(horizontal = 8.dp, vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Column(Modifier.weight(1f)) {
                    Text(if (wallpaperMode) "AMBIENT DISPLAY" else "WORKSPACE CONTROLS", color = Color.White.copy(alpha = 0.92f), fontSize = 11.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 1.1.sp)
                    Text(if (wallpaperMode) "360° VIDEO • TOUCH TO LOOK" else "WORLD-ANCHORED APPS • MAX 6", color = SpatialMuted, fontSize = 9.sp, letterSpacing = 0.7.sp)
                }
                TextButton(onClick = { panoramaPicker.launch(arrayOf("video/*")) }) {
                    Text("360° VIDEO", color = SpatialAccent, fontSize = 9.sp, fontWeight = FontWeight.Bold)
                }
                IconButton(onClick = {
                    panels = panels.map { panel ->
                        panel.copy(
                            x = (((panel.id - 1) * 55f + 12f + 180f) % 360f) - 180f,
                            y = (((panel.id - 1) % 3) - 1) * 12f,
                            scale = 1f,
                            rotation = 0f,
                            minimized = false
                        )
                    }
                    focused = panels.lastOrNull()?.id ?: -1
                }) { Icon(Icons.Default.RestartAlt, "Reset layout", tint = SpatialAccent) }
                Box {
                    IconButton(onClick = { moduleMenuExpanded = true }) {
                        Icon(Icons.Default.Add, "Open application module", tint = SpatialAccent)
                    }
                    DropdownMenu(expanded = moduleMenuExpanded, onDismissRequest = { moduleMenuExpanded = false }) {
                        listOf("Apps", "Agent", "Swarm", "Spatial Forge", "Files", "File detail", "Terminal", "3D Lab", "Bridge").forEach { module ->
                            DropdownMenuItem(text = { Text(module) }, onClick = {
                                moduleMenuExpanded = false
                                openModule(module)
                            })
                        }
                    }
                }
            }

            BoxWithConstraints(Modifier.weight(1f).fillMaxWidth().padding(bottom = 6.dp)) {
                val maxWidthDp = maxWidth
                val maxHeightDp = maxHeight
                orderedPanels.forEach { panel ->
                    key(panel.id) {
                    val relativeYaw = (((panel.x - cameraYaw + 540f) % 360f) - 180f)
                    val relativePitch = panel.y - cameraPitch
                    val visibleInView = kotlin.math.abs(relativeYaw) < 58f && kotlin.math.abs(relativePitch) < 42f
                    if (!panel.minimized && visibleInView) {
                        // Size windows from the actual viewport. Fixed minimums caused
                        // overflow on narrow phones and short landscape workspaces.
                        val width = (maxWidthDp * 0.46f).coerceAtMost(340.dp).coerceAtLeast(1.dp)
                        val panelHeight = (maxHeightDp * 0.56f).coerceAtMost(430.dp).coerceAtLeast(1.dp)
                        // A window cannot be scaled beyond the current viewport. Clamp
                        // restored scale values too, since screen orientation may change.
                        val maxScale = minOf(1.18f, maxWidthDp.value / width.value, maxHeightDp.value / panelHeight.value).coerceAtLeast(0.82f)
                        val effectiveScale = panel.scale.coerceAtMost(maxScale)
                        // graphicsLayer scales around the card centre. Reserve half
                        // of any scale overflow on each edge so transformed windows stay visible.
                        val scaleOverflowX = width * ((effectiveScale - 1f).coerceAtLeast(0f) / 2f)
                        val scaleOverflowY = panelHeight * ((effectiveScale - 1f).coerceAtLeast(0f) / 2f)
                        val minPanelX = scaleOverflowX.value
                        val minPanelY = scaleOverflowY.value
                        val maxPanelX = (maxWidthDp - width - scaleOverflowX).coerceAtLeast(0.dp).value
                        val maxPanelY = (maxHeightDp - panelHeight - scaleOverflowY).coerceAtLeast(0.dp).value
                        val focal = maxWidthDp.value * 0.42f
                        val projectedCenterX = maxWidthDp.value / 2f + kotlin.math.tan(Math.toRadians(relativeYaw.toDouble())).toFloat() * focal
                        val projectedCenterY = maxHeightDp.value / 2f - kotlin.math.tan(Math.toRadians(relativePitch.toDouble())).toFloat() * focal
                        val panelX = (projectedCenterX - width.value / 2f).coerceIn(minPanelX, maxPanelX)
                        val panelY = (projectedCenterY - panelHeight.value / 2f).coerceIn(minPanelY, maxPanelY)
                        Card(
                            modifier = Modifier
                                 .offset(x = panelX.dp, y = panelY.dp)
                                .zIndex(if (panel.id == focused) 1f else 0f)
                                .width(width)
                                .height(panelHeight)
                                .graphicsLayer {
                                    scaleX = effectiveScale
                                    scaleY = effectiveScale
                                    rotationZ = panel.rotation
                                    shadowElevation = if (panel.id == focused) 6.dp.toPx() else 0f
                                }
                                .border(
                                    width = if (panel.id == focused) 1.dp else 0.6.dp,
                                    color = if (panel.id == focused) SpatialAccent.copy(alpha = 0.9f) else Color(0xFF9BA7B6).copy(alpha = 0.22f),
                                    shape = RoundedCornerShape(25.dp)
                                )
                                .pointerInput(panel.id) {
                                    detectTapGestures(onTap = {
                                        focused = panel.id
                                        // Promote the latest model, not the potentially stale
                                        // composition snapshot, so focus never rolls back a drag.
                                        val latest = panels.firstOrNull { it.id == panel.id } ?: panel
                                        panels = panels.filterNot { it.id == panel.id } + latest
                                    })
                                }
                                .pointerInput(panel.id, density) {
                                    detectTransformGestures { _, pan, zoomChange, rotationChange ->
                                        focused = panel.id
                                        updatePanel(panel.id) { current ->
                                            current.copy(
                                                x = (current.x + with(density) { pan.x.toDp().value } / maxWidthDp.value * 100f).coerceIn(-170f, 170f),
                                                y = (current.y - with(density) { pan.y.toDp().value } / maxHeightDp.value * 70f).coerceIn(-65f, 65f),
                                                scale = (current.scale * zoomChange).coerceIn(
                                                    0.82f,
                                                    minOf(1.18f, maxWidthDp.value / width.value, maxHeightDp.value / panelHeight.value).coerceAtLeast(0.82f)
                                                ),
                                                rotation = (current.rotation + rotationChange).coerceIn(-18f, 18f)
                                            )
                                        }
                                    }
                                },
                            shape = RoundedCornerShape(20.dp),
                            colors = CardDefaults.cardColors(containerColor = SpatialPanel)
                        ) {
                            Column(Modifier.fillMaxSize().padding(13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Icon(Icons.Default.Layers, null, tint = SpatialAccent, modifier = Modifier.size(17.dp))
                                    Spacer(Modifier.width(7.dp))
                                    Column(Modifier.weight(1f)) {
                                        Text(panel.title, color = Color.White, fontSize = 12.sp, fontWeight = FontWeight.Bold, letterSpacing = 0.7.sp)
                                        Text(panel.subtitle, color = SpatialMuted, fontSize = 9.sp)
                                    }
                                    IconButton(
                                        onClick = {
                                            updatePanel(panel.id) { it.copy(minimized = true) }
                                            if (focused == panel.id) focused = panels.lastOrNull { it.id != panel.id && !it.minimized }?.id ?: -1
                                        },
                                        modifier = Modifier.size(30.dp)
                                    ) { Icon(Icons.Default.Remove, "Minimize window", tint = SpatialMuted) }
                                    IconButton(
                                        onClick = {
                                            panels = panels.filterNot { it.id == panel.id }
                                            moduleStateHolder.removeState(panel.id.toString() + ":" + panel.moduleName)
                                            if (focused == panel.id) focused = panels.lastOrNull { !it.minimized }?.id ?: -1
                                        },
                                        modifier = Modifier.size(30.dp)
                                    ) { Icon(Icons.Default.Close, "Close window", tint = SpatialMuted) }
                                }
                                when (panel.kind) {
                                    "ai" -> {
                                        Row(horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                                            listOf("CHATGPT", "CLAUDE", "GEMINI").forEach {
                                                Surface(color = Color(0xFF20384D), shape = RoundedCornerShape(8.dp)) {
                                                    Text(it, color = SpatialAccent, fontSize = 8.sp, modifier = Modifier.padding(horizontal = 7.dp, vertical = 5.dp))
                                                }
                                            }
                                        }
                                        Text("One task • shared context • verified handoff", color = Color.White, fontSize = 11.sp)
                                        Text("Open the working AI workspace to chat and manage agents.", color = SpatialMuted, fontSize = 9.sp)
                                        TextButton(onClick = { openModule("Agent") }) { Text("OPEN AI COMMAND", color = SpatialAccent, fontSize = 9.sp) }
                                    }
                                    "project" -> {
                                        listOf("Architecture  •  Ready", "Implementation  •  In progress", "Tests & review  •  Queued").forEachIndexed { index, label ->
                                            Row(verticalAlignment = Alignment.CenterVertically) {
                                                Box(Modifier.size(6.dp).clip(RoundedCornerShape(50)).background(if (index == 1) SpatialAccent else Color(0xFF52728B)))
                                                Spacer(Modifier.width(8.dp))
                                                Text(label, color = Color.White, fontSize = 10.sp)
                                            }
                                        }
                                        TextButton(onClick = { openModule("Swarm") }) { Text("OPEN PROJECTS", color = SpatialAccent, fontSize = 9.sp) }
                                    }
                                    "viewport" -> {
                                        Box(Modifier.fillMaxWidth().weight(1f).clip(RoundedCornerShape(12.dp)).background(Color(0xFF091522)), contentAlignment = Alignment.Center) {
                                            Column(horizontalAlignment = Alignment.CenterHorizontally) { Text("3D SPACE  ◇", color = SpatialAccent, fontSize = 19.sp, fontWeight = FontWeight.Light, letterSpacing = 3.sp); TextButton(onClick = { openModule("3D Lab") }) { Text("OPEN 3D FORGE", color = SpatialAccent, fontSize = 9.sp) } }
                                        }
                                    }
                                    "module" -> {
                                        val module = panel.moduleName
                                        if (module != null) {
                                            Box(Modifier.fillMaxWidth().weight(1f)
                                                .clip(RoundedCornerShape(12.dp))
                                                .background(Color(0xFF091522)).padding(8.dp)) {
                                                if (panel.id == focused) {
                                                    moduleStateHolder.SaveableStateProvider(panel.id.toString() + ":" + module) {
                                                        renderModule(module)
                                                    }
                                                } else {
                                                    Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.Center,
                                                        horizontalAlignment = Alignment.CenterHorizontally) {
                                                        Text("PAUSED IN BACKGROUND", color = SpatialAccent, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                                        Text("Tap to bring this app forward. Its saved state is retained.", color = SpatialMuted, fontSize = 10.sp)
                                                    }
                                                }
                                            }
                                        }
                                    }
                                    else -> {
                                        Text("This is a movable workspace surface.", color = Color.White, fontSize = 11.sp)
                                        Text("Choose an application from the + launcher.", color = SpatialMuted, fontSize = 9.sp)
                                    }
                                }
                                Text("DRAG TO REPOSITION IN SPACE • PINCH TO SCALE • TWIST TO ROTATE", color = SpatialAccent.copy(alpha = 0.8f), fontSize = 7.sp, letterSpacing = 0.45.sp)
                            }
                        }
                    }
                    }
                }
            }
        }

        // Off-screen windows remain discoverable. Selecting an edge chip temporarily
        // brings a window into the current view while preserving its previous world anchor.
        val offscreenPanels = panels.filter { panel ->
            if (panel.minimized) false else {
                val yaw = (((panel.x - cameraYaw + 540f) % 360f) - 180f)
                val pitch = panel.y - cameraPitch
                kotlin.math.abs(yaw) >= 58f || kotlin.math.abs(pitch) >= 42f
            }
        }
        if (!wallpaperMode && offscreenPanels.isNotEmpty()) {
            Row(
                Modifier.align(Alignment.BottomCenter)
                    .padding(bottom = if (minimizedPanels.isNotEmpty()) 58.dp else 44.dp)
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 10.dp, vertical = 4.dp),
                horizontalArrangement = Arrangement.Center
            ) {
                offscreenPanels.forEach { panel ->
                    val yaw = (((panel.x - cameraYaw + 540f) % 360f) - 180f)
                    val direction = when {
                        kotlin.math.abs(yaw) >= 58f -> if (yaw < 0f) "←" else "→"
                        panel.y < cameraPitch -> "↑"
                        else -> "↓"
                    }
                    Surface(
                        color = Color(0xC91A2B3D),
                        shape = RoundedCornerShape(18.dp),
                        border = androidx.compose.foundation.BorderStroke(0.8.dp, SpatialAccent.copy(alpha = 0.55f))
                    ) {
                        TextButton(onClick = {
                            updatePanel(panel.id) {
                                it.copy(
                                    returnX = it.returnX ?: it.x,
                                    returnY = it.returnY ?: it.y,
                                    x = cameraYaw.coerceIn(-180f, 180f),
                                    y = cameraPitch.coerceIn(-65f, 65f)
                                )
                            }
                            focused = panel.id
                            windowNotice = panel.title + " brought into view. Use RETURN to restore its previous position."
                        }) {
                            Text(direction + "  " + panel.title, color = Color.White, fontSize = 10.sp, maxLines = 1)
                        }
                    }
                }
            }
        }

        // Restorable minimized windows stay in a compact dock.
        if (minimizedPanels.isNotEmpty()) {
            Row(
                Modifier.align(Alignment.BottomCenter).fillMaxWidth()
                    .background(Color(0xE9101D2C)).padding(8.dp),
                horizontalArrangement = Arrangement.spacedBy(7.dp)
            ) {
                minimizedPanels.forEach { panel ->
                    TextButton(onClick = {
                        updatePanel(panel.id) { it.copy(minimized = false) }
                        focused = panel.id
                    }) { Text(panel.title, color = SpatialAccent, fontSize = 9.sp) }
                }
            }
        }

        Surface(
            modifier = Modifier.align(Alignment.BottomEnd).padding(12.dp),
            color = Color(0xCC102438),
            shape = RoundedCornerShape(50)
        ) {
            Row(Modifier.padding(horizontal = 10.dp, vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(Icons.Default.CenterFocusStrong, null, tint = SpatialAccent, modifier = Modifier.size(13.dp))
                Spacer(Modifier.width(5.dp))
                Text(if (wallpaperMode) "AMBIENT PANORAMA" else if (windowNotice.isNotEmpty()) windowNotice else if (panels.isEmpty()) "LIGHTWEIGHT DESKTOP • OPEN AN APP FROM +" else "ROTATE VIEW • APPS ARE ANCHORED IN 360° SPACE", color = SpatialMuted, fontSize = 8.sp)
            }
        }
    }
}
