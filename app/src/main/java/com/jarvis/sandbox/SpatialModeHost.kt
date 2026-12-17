package com.jarvis.sandbox

import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Cameraswitch
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.TouchApp
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp

private enum class SpatialMode { TOUCH, IMMERSIVE }

@Composable
fun SpatialOSScreen(onExit: () -> Unit = {}) {
    var mode by remember { mutableStateOf(SpatialMode.TOUCH) }
    var batterySaver by remember { mutableStateOf(false) }
    var holographicMode by remember { mutableStateOf(false) }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            TextButton(onClick = onExit) { Icon(Icons.Default.ArrowBack, "Exit spatial workspace") }
            FilterChip(
                selected = mode == SpatialMode.TOUCH,
                onClick = { mode = SpatialMode.TOUCH },
                label = { Text("TouchSpatial") },
                leadingIcon = { Icon(Icons.Default.TouchApp, null) }
            )
            FilterChip(
                selected = mode == SpatialMode.IMMERSIVE,
                onClick = { mode = SpatialMode.IMMERSIVE },
                label = { Text("Immersive AR") },
                leadingIcon = { Icon(Icons.Default.Cameraswitch, null) }
            )
        }
        if (mode == SpatialMode.IMMERSIVE) {
            FilterChip(selected = batterySaver, onClick = { batterySaver = !batterySaver }, label = { Text(if (batterySaver) "Battery saver ON" else "Battery saver") })
            if (!batterySaver) {
                FilterChip(selected = holographicMode, onClick = { holographicMode = !holographicMode }, label = { Text(if (holographicMode) "Holographic" else "Room scale") })
            }
        }
        Box(Modifier.fillMaxSize()) {
            when {
                mode == SpatialMode.TOUCH -> TouchSpatialWorkspace()
                batterySaver -> TouchSpatialWorkspace(wallpaperMode = true)
                else -> ImmersiveARWorkspace(onExit = { mode = SpatialMode.TOUCH }, holographicMode = holographicMode)
            }
        }
    }
}
