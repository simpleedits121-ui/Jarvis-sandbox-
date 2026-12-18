package com.jarvis.sandbox

import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.CameraAlt
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.TouchApp
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.IntOffset
import kotlin.math.roundToInt
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private enum class SpatialMode { TOUCH, IMMERSIVE }

private val ShellAccent = Color(0xFF8DE7FF)
private val ShellMuted = Color(0xFFAAB6C7)
private val ShellGlass = Color(0xD9141D2A)

/**
 * Compact spatial mode switcher. TouchSpatial is camera-free; AR is started
 * only after explicit user selection. The launcher can be collapsed at any time.
 */
@Composable
fun SpatialOSScreen(modelPath: String? = null, onExit: () -> Unit = {}, onOpenModule: (String) -> Unit = {}, renderModule: @Composable (String) -> Unit = {}) {
    var mode by rememberSaveable { mutableStateOf(SpatialMode.TOUCH) }
    var launcherVisible by rememberSaveable { mutableStateOf(true) }
    var launcherX by rememberSaveable { mutableFloatStateOf(0f) }
    var launcherY by rememberSaveable { mutableFloatStateOf(0f) }
    var pendingModule by remember { mutableStateOf<String?>(null) }
    val spatialStateHolder = androidx.compose.runtime.saveable.rememberSaveableStateHolder()

    Box(Modifier.fillMaxSize().background(Color(0xFF05080E))) {
        // Do not crossfade heavyweight camera/AR surfaces: only one spatial
        // runtime is composed at a time, avoiding overlapping camera + canvas work.
        if (mode == SpatialMode.TOUCH) {
            spatialStateHolder.SaveableStateProvider("touch-workspace") {
                TouchSpatialWorkspace(
                    onOpenModule = onOpenModule,
                    renderModule = renderModule,
                    initialModule = pendingModule,
                    onInitialModuleConsumed = { pendingModule = null }
                )
            }
        } else {
            ImmersiveARWorkspace(
                modelPath = modelPath,
                onExit = { mode = SpatialMode.TOUCH },
                onOpenModule = { module ->
                    // Keep AR module launches inside Spatial OS: return to the
                    // touch workspace and open the selected module as a window.
                    pendingModule = module
                    mode = SpatialMode.TOUCH
                }
            )
        }

        if (launcherVisible) {
            Surface(
                modifier = Modifier.align(Alignment.TopCenter)
                    .offset { IntOffset(launcherX.roundToInt(), launcherY.roundToInt()) }
                    .pointerInput(Unit) { detectDragGestures { change, drag -> change.consume(); launcherX += drag.x; launcherY += drag.y } }
                    .statusBarsPadding()
                    .padding(top = 6.dp, start = 12.dp, end = 12.dp)
                    .border(1.dp, Color.White.copy(alpha = 0.13f), RoundedCornerShape(24.dp)),
                color = ShellGlass,
                shape = RoundedCornerShape(24.dp),
                shadowElevation = 12.dp
            ) {
                Row(
                    Modifier.height(48.dp).padding(horizontal = 7.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp)
                ) {
                    Text("J", color = ShellAccent, fontWeight = FontWeight.Black, fontSize = 17.sp,
                        modifier = Modifier.padding(horizontal = 7.dp))
                    ModeChip(
                        selected = mode == SpatialMode.TOUCH,
                        label = "Touch",
                        icon = { Icon(Icons.Default.TouchApp, null, modifier = Modifier.size(15.dp)) },
                        onClick = { mode = SpatialMode.TOUCH }
                    )
                    ModeChip(
                        selected = mode == SpatialMode.IMMERSIVE,
                        label = "AR",
                        icon = { Icon(Icons.Default.CameraAlt, null, modifier = Modifier.size(15.dp)) },
                        onClick = { mode = SpatialMode.IMMERSIVE }
                    )
                    IconButton(onClick = onExit, modifier = Modifier.size(34.dp)) {
                        Icon(Icons.Default.ArrowBack, "Exit spatial workspace", tint = ShellMuted)
                    }
                    IconButton(onClick = { launcherVisible = false }, modifier = Modifier.size(30.dp)) {
                        Icon(Icons.Default.ExpandMore, "Hide launcher", tint = ShellMuted)
                    }
                }
            }
        } else {
            Surface(
                modifier = Modifier.align(Alignment.TopEnd).statusBarsPadding().padding(12.dp),
                color = ShellGlass,
                shape = CircleShape,
                border = androidx.compose.foundation.BorderStroke(1.dp, Color.White.copy(alpha = 0.14f))
            ) {
                TextButton(onClick = { launcherVisible = true }, contentPadding = PaddingValues(horizontal = 13.dp, vertical = 5.dp)) {
                    Text("JARVIS  •  MENU", color = ShellAccent, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

@Composable
private fun ModeChip(
    selected: Boolean,
    label: String,
    icon: @Composable () -> Unit,
    onClick: () -> Unit
) {
    Surface(
        onClick = onClick,
        shape = RoundedCornerShape(16.dp),
        color = if (selected) Color(0xFF263B50) else Color.Transparent,
        border = if (selected) androidx.compose.foundation.BorderStroke(1.dp, ShellAccent.copy(alpha = 0.28f)) else null
    ) {
        Row(
            Modifier.padding(horizontal = 11.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(5.dp)
        ) {
            CompositionLocalProvider(LocalContentColor provides if (selected) ShellAccent else ShellMuted) {
                icon()
                Text(label, fontSize = 11.sp, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium)
            }
        }
    }
}
