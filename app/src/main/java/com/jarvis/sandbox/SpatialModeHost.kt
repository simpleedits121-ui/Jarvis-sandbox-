package com.jarvis.sandbox

import androidx.compose.animation.Crossfade
import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.BatterySaver
import androidx.compose.material.icons.filled.CameraAlt
import androidx.compose.material.icons.filled.TouchApp
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private enum class SpatialMode { TOUCH, IMMERSIVE }

private val ShellInk = Color(0xFFF5F7FB)
private val ShellMuted = Color(0xFFAAB6C7)
private val ShellAccent = Color(0xFF8DE7FF)
private val ShellGlass = Color(0xC9141D2A)

/**
 * Premium spatial shell. Touch mode never requests camera access; immersive mode
 * enters ARCore only after the user explicitly selects it.
 */
@Composable
fun SpatialOSScreen(onExit: () -> Unit = {}, onOpenModule: (String) -> Unit = {}) {
    var mode by remember { mutableStateOf(SpatialMode.TOUCH) }
    var batterySaver by remember { mutableStateOf(false) }
    var holographicMode by remember { mutableStateOf(false) }

    Box(
        Modifier.fillMaxSize().background(
            Brush.linearGradient(
                listOf(Color(0xFF05080E), Color(0xFF0C1725), Color(0xFF070B13))
            )
        )
    ) {
        Crossfade(targetState = mode, label = "spatial-mode") { activeMode ->
            when {
                activeMode == SpatialMode.TOUCH -> TouchSpatialWorkspace(onOpenModule = onOpenModule)
                batterySaver -> TouchSpatialWorkspace(wallpaperMode = true)
                else -> ImmersiveARWorkspace(
                    onExit = { mode = SpatialMode.TOUCH },
                    onOpenModule = onOpenModule,
                    holographicMode = holographicMode
                )
            }
        }

        if (mode == SpatialMode.TOUCH) Column(
            Modifier.align(Alignment.TopCenter).fillMaxWidth()
                .statusBarsPadding()
                .padding(horizontal = 14.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(9.dp)
        ) {
            Surface(
                modifier = Modifier.fillMaxWidth().border(
                    1.dp, Color.White.copy(alpha = 0.12f), RoundedCornerShape(26.dp)
                ),
                color = ShellGlass,
                shape = RoundedCornerShape(26.dp),
                tonalElevation = 0.dp,
                shadowElevation = 18.dp
            ) {
                Column(
                    Modifier.padding(horizontal = 14.dp, vertical = 12.dp)
                        .animateContentSize(),
                    verticalArrangement = Arrangement.spacedBy(11.dp)
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Surface(
                            modifier = Modifier.size(34.dp),
                            shape = RoundedCornerShape(12.dp),
                            color = ShellAccent.copy(alpha = 0.13f)
                        ) {
                            Box(contentAlignment = Alignment.Center) {
                                Text("J", color = ShellAccent, fontWeight = FontWeight.Black, fontSize = 19.sp)
                            }
                        }
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) {
                            Text(
                                "JARVIS",
                                color = ShellInk,
                                fontSize = 15.sp,
                                fontWeight = FontWeight.Bold,
                                letterSpacing = 2.2.sp
                            )
                            Text(
                                "SPATIAL ENVIRONMENT",
                                color = ShellMuted,
                                fontSize = 9.sp,
                                letterSpacing = 1.35.sp
                            )
                        }
                        Surface(shape = CircleShape, color = Color(0xFF173D36)) {
                            Row(
                                Modifier.padding(horizontal = 9.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp)
                            ) {
                                Box(Modifier.size(6.dp).clip(CircleShape).background(Color(0xFF68E5A3)))
                                Text("READY", color = Color(0xFF9AF0C0), fontSize = 9.sp, fontWeight = FontWeight.SemiBold)
                            }
                        }
                        Spacer(Modifier.width(6.dp))
                        IconButton(onClick = onExit, modifier = Modifier.size(34.dp)) {
                            Icon(Icons.Default.ArrowBack, "Exit spatial environment", tint = ShellMuted)
                        }
                    }

                    Row(
                        Modifier.fillMaxWidth().clip(RoundedCornerShape(17.dp))
                            .background(Color.White.copy(alpha = 0.055f)).padding(4.dp),
                        horizontalArrangement = Arrangement.spacedBy(5.dp)
                    ) {
                        ModeSegment(
                            modifier = Modifier.weight(1f),
                            selected = mode == SpatialMode.TOUCH,
                            label = "TouchSpatial",
                            icon = { Icon(Icons.Default.TouchApp, null, modifier = Modifier.size(16.dp)) },
                            onClick = { mode = SpatialMode.TOUCH }
                        )
                        ModeSegment(
                            modifier = Modifier.weight(1f),
                            selected = mode == SpatialMode.IMMERSIVE,
                            label = "Immersive AR",
                            icon = { Icon(Icons.Default.CameraAlt, null, modifier = Modifier.size(16.dp)) },
                            onClick = { mode = SpatialMode.IMMERSIVE }
                        )
                    }

                    if (mode == SpatialMode.IMMERSIVE) {
                        Row(
                            Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            FilterChip(
                                selected = batterySaver,
                                onClick = { batterySaver = !batterySaver },
                                label = { Text(if (batterySaver) "Camera off" else "Battery saver") },
                                leadingIcon = { Icon(Icons.Default.BatterySaver, null, modifier = Modifier.size(15.dp)) }
                            )
                            FilterChip(
                                selected = holographicMode,
                                onClick = { holographicMode = !holographicMode },
                                enabled = !batterySaver,
                                label = { Text(if (holographicMode) "Holographic" else "Room scale") }
                            )
                            Spacer(Modifier.weight(1f))
                            Text(
                                if (batterySaver) "LOW POWER" else "AR SESSION",
                                color = ShellAccent,
                                fontSize = 9.sp,
                                letterSpacing = 1.sp,
                                fontWeight = FontWeight.SemiBold
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun ModeSegment(
    modifier: Modifier,
    selected: Boolean,
    label: String,
    icon: @Composable () -> Unit,
    onClick: () -> Unit
) {
    Surface(
        modifier = modifier.height(42.dp),
        onClick = onClick,
        shape = RoundedCornerShape(13.dp),
        color = if (selected) Color(0xFF263B50) else Color.Transparent,
        border = if (selected) androidx.compose.foundation.BorderStroke(
            1.dp, ShellAccent.copy(alpha = 0.28f)
        ) else null
    ) {
        Row(
            Modifier.fillMaxSize().padding(horizontal = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center
        ) {
            CompositionLocalProvider(LocalContentColor provides if (selected) ShellAccent else ShellMuted) {
                icon()
                Spacer(Modifier.width(6.dp))
                Text(label, fontSize = 11.sp, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium)
            }
        }
    }
}
