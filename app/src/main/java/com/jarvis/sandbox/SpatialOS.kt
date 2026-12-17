package com.jarvis.sandbox

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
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
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.zIndex
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.platform.LocalDensity
import kotlin.math.roundToInt

private val SpatialBg = Color(0xFF080A0F)
private val SpatialPanel = Color(0xE61B2029)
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
    val moduleName: String? = null
)

/**
 * Touch-first spatial desktop prototype.
 * Panels are independent surfaces that can be translated, scaled and rotated
 * with one- and two-finger gestures. This is a 2.5D screen-space workspace,
 * not room-anchored AR or a headset environment.
 */
@Composable
fun TouchSpatialWorkspace(wallpaperMode: Boolean = false, onOpenModule: (String) -> Unit = {}, renderModule: @Composable (String) -> Unit = {}) {
    var nextId by remember { mutableIntStateOf(4) }
    var focused by remember { mutableIntStateOf(1) }
    var panels by remember {
        mutableStateOf(
            listOf(
                FloatingPanel(1, "AI COMMAND", "Multi-model collaboration", "ai", 16f, 18f),
                FloatingPanel(2, "PROJECT ATLAS", "Tasks • milestones • files", "project", 74f, 225f, 0.94f, -3f),
                FloatingPanel(3, "SPATIAL VIEWPORT", "3D workspace preview", "viewport", 24f, 430f, 0.88f, 2f)
            )
        )
    }
    val density = LocalDensity.current
    var wallpaperYaw by remember { mutableFloatStateOf(0f) }
    var wallpaperPitch by remember { mutableFloatStateOf(0f) }
    var moduleMenuExpanded by remember { mutableStateOf(false) }

    fun updatePanel(id: Int, transform: (FloatingPanel) -> FloatingPanel) {
        panels = panels.map { if (it.id == id) transform(it) else it }
    }

    fun openModule(module: String) {
        val id = nextId++
        panels = panels + FloatingPanel(id, module.uppercase(), "LIVE APPLICATION", "module", 16f, 28f, moduleName = module)
        focused = id
    }

    val moduleStateHolder = androidx.compose.runtime.saveable.rememberSaveableStateHolder()

    Box(
        Modifier.fillMaxSize()
            .background(SpatialBg)
    ) {
        Canvas(Modifier.fillMaxSize().pointerInput(Unit) {
            detectDragGestures { change, drag ->
                change.consume()
                // Manual touch look controls; the phone gyroscope is never used.
                wallpaperYaw = (wallpaperYaw + drag.x * 0.18f) % 360f
                wallpaperPitch = (wallpaperPitch + drag.y * 0.12f).coerceIn(-55f, 55f)
            }
        }) {
            drawRect(Brush.verticalGradient(listOf(Color(0xFF07182A), Color(0xFF102D45), Color(0xFF050B17))))
            val parallaxX = wallpaperYaw / 360f * size.width * 0.42f
            val parallaxY = wallpaperPitch / 110f * size.height * 0.16f
            rotate(wallpaperYaw * 0.12f, pivot = center) {
                drawCircle(Color(0xFF39C8FF).copy(alpha = 0.12f), radius = size.minDimension * 0.62f,
                    center = center.copy(x = center.x + size.width * 0.30f - parallaxX * 0.45f, y = center.y + parallaxY * 0.35f))
                drawCircle(Color(0xFF7C65D8).copy(alpha = 0.11f), radius = size.minDimension * 0.43f,
                    center = center.copy(x = center.x - size.width * 0.32f - parallaxX, y = center.y - size.height * 0.12f + parallaxY))
                drawCircle(Color(0xFF67DFFF).copy(alpha = 0.20f), radius = size.minDimension * 0.22f,
                    center = center.copy(x = center.x + size.width * 0.02f - parallaxX * 0.2f, y = center.y + size.height * 0.30f + parallaxY * 0.6f))
            }
            val step = 34.dp.toPx()
            var x = (parallaxX % step) - step
            while (x < size.width) {
                var y = (parallaxY % step) - step
                while (y < size.height) {
                    drawCircle(Color(0xFF8BA0B6).copy(alpha = 0.07f), radius = 0.8.dp.toPx(),
                        center = androidx.compose.ui.geometry.Offset(x, y))
                    y += step
                }
                x += step
            }
            drawCircle(SpatialAccent.copy(alpha = 0.045f), radius = size.minDimension * 0.42f,
                center = center.copy(x = center.x - parallaxX * 0.08f, y = center.y + parallaxY * 0.08f))
        }

        Column(Modifier.fillMaxSize()) {
            Row(
                Modifier.align(Alignment.End).padding(top = 62.dp, end = 10.dp).clip(RoundedCornerShape(24.dp)).background(Color(0xD9161B23)).padding(horizontal = 8.dp, vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Column(Modifier.weight(1f)) {
                    Text(if (wallpaperMode) "AMBIENT DISPLAY" else "WORKSPACE CONTROLS", color = Color.White.copy(alpha = 0.92f), fontSize = 11.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 1.1.sp)
                    Text(if (wallpaperMode) "CAMERA OFF • LOW POWER" else "WINDOWS • SPACES • LAYOUT", color = SpatialMuted, fontSize = 9.sp, letterSpacing = 0.7.sp)
                }
                IconButton(onClick = {
                    panels = panels.map { it.copy(x = 16f, y = when (it.id) { 1 -> 18f; 2 -> 225f; else -> 430f }, scale = 1f, rotation = 0f, minimized = false) }
                    focused = 1
                }) { Icon(Icons.Default.RestartAlt, "Reset layout", tint = SpatialAccent) }
                Box {
                    IconButton(onClick = { moduleMenuExpanded = true }) {
                        Icon(Icons.Default.Add, "Open application module", tint = SpatialAccent)
                    }
                    DropdownMenu(expanded = moduleMenuExpanded, onDismissRequest = { moduleMenuExpanded = false }) {
                        listOf("Agent", "Swarm", "Spatial Forge", "Files", "File detail", "Terminal", "3D Lab", "Bridge").forEach { module ->
                            DropdownMenuItem(text = { Text(module) }, onClick = {
                                moduleMenuExpanded = false
                                openModule(module)
                            })
                        }
                    }
                }
            }

            BoxWithConstraints(Modifier.fillMaxSize().padding(bottom = 6.dp)) {
                val maxWidthDp = maxWidth
                panels.sortedBy { it.id == focused }.forEach { panel ->
                    if (!panel.minimized) {
                        val width = (maxWidthDp - 28.dp).coerceIn(230.dp, 420.dp)
                        val panelHeight = if (panel.kind == "module") 520.dp else if (panel.id == focused) 190.dp else 176.dp
                        Card(
                            modifier = Modifier
                                 .offset(x = panel.x.dp, y = panel.y.dp)
                                .zIndex(if (panel.id == focused) 1f else 0f)
                                .width(width)
                                .height(panelHeight)
                                .graphicsLayer {
                                    scaleX = panel.scale
                                    scaleY = panel.scale
                                    rotationZ = panel.rotation
                                    shadowElevation = if (panel.id == focused) 24.dp.toPx() else 10.dp.toPx()
                                }
                                .border(
                                    width = if (panel.id == focused) 1.dp else 0.6.dp,
                                    color = if (panel.id == focused) SpatialAccent.copy(alpha = 0.9f) else Color(0xFF9BA7B6).copy(alpha = 0.22f),
                                    shape = RoundedCornerShape(25.dp)
                                )
                                .pointerInput(panel.id) {
                                    detectTapGestures(onTap = {
                                        focused = panel.id
                                        panels = panels.filterNot { it.id == panel.id } + panel
                                    })
                                }
                                .pointerInput(panel.id, density) {
                                    detectTransformGestures { _, pan, zoomChange, rotationChange ->
                                        focused = panel.id
                                        updatePanel(panel.id) { current ->
                                            current.copy(
                                                x = (current.x + with(density) { pan.x.toDp().value }).coerceIn(0f, (maxWidthDp - width).coerceAtLeast(0.dp).value),
                                                y = (current.y + with(density) { pan.y.toDp().value }).coerceIn(0f, (maxHeight - panelHeight).coerceAtLeast(0.dp).value),
                                                scale = (current.scale * zoomChange).coerceIn(0.68f, 1.35f),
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
                                        },
                                        modifier = Modifier.size(30.dp)
                                    ) { Icon(Icons.Default.Remove, "Minimize window", tint = SpatialMuted) }
                                    IconButton(
                                        onClick = {
                                            panels = panels.filterNot { it.id == panel.id }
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
                                                    moduleStateHolder.SaveableStateProvider(panel.id.toString()) {
                                                        renderModule(module)
                                                    }
                                                } else {
                                                    Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.Center,
                                                        horizontalAlignment = Alignment.CenterHorizontally) {
                                                        Text("MODULE SUSPENDED", color = SpatialAccent, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                                        Text("Tap this window to resume its content.", color = SpatialMuted, fontSize = 10.sp)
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
                                Text("DRAG TO MOVE  •  PINCH TO SCALE  •  TWIST TO ROTATE", color = SpatialAccent.copy(alpha = 0.8f), fontSize = 7.sp, letterSpacing = 0.45.sp)
                            }
                        }
                    }
                }
            }
        }

        // Restorable minimized windows stay in a compact dock.
        val minimized = panels.filter { it.minimized }
        if (minimized.isNotEmpty()) {
            Row(
                Modifier.align(Alignment.BottomCenter).fillMaxWidth()
                    .background(Color(0xE9101D2C)).padding(8.dp),
                horizontalArrangement = Arrangement.spacedBy(7.dp)
            ) {
                minimized.forEach { panel ->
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
                Text(if (wallpaperMode) "AMBIENT PANORAMA" else "2.5D TOUCH MODE • PAN EMPTY SPACE TO LOOK", color = SpatialMuted, fontSize = 8.sp)
            }
        }
    }
}
