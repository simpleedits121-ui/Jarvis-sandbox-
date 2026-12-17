package com.jarvis.sandbox

import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Cameraswitch
import androidx.compose.material.icons.filled.TouchApp
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp

private enum class SpatialMode { TOUCH, IMMERSIVE }

@Composable
fun SpatialOSScreen() {
    var mode by remember { mutableStateOf(SpatialMode.TOUCH) }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(bottom = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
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
        Box(Modifier.fillMaxSize()) {
            when (mode) {
                SpatialMode.TOUCH -> TouchSpatialWorkspace()
                SpatialMode.IMMERSIVE -> ImmersiveARWorkspace(
                    onExit = { mode = SpatialMode.TOUCH }
                )
            }
        }
    }
}
