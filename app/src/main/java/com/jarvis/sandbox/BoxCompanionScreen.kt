package com.jarvis.sandbox

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.OpenInNew
import androidx.compose.material.icons.filled.SmartToy
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp

/** Launches the pinned upstream Box app without forking its native application lifecycle. */
@Composable
fun BoxCompanionScreen() {
    val context = LocalContext.current
    val launchIntent = context.packageManager.getLaunchIntentForPackage("com.box.gallery")
    Column(verticalArrangement = Arrangement.spacedBy(14.dp)) {
        Text("JARVIS LOCAL AI", style = MaterialTheme.typography.headlineSmall)
        Text("Powered by Box, an open-source on-device AI suite. Supported models and tasks run locally on this device.", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Card(modifier = Modifier.fillMaxWidth(), colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceVariant)) {
            Column(modifier = Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text("Box Local AI", style = MaterialTheme.typography.titleMedium)
                Text("GGUF chat, LiteRT model support, local model management, voice and image workflows, and agent skills from the upstream project.", style = MaterialTheme.typography.bodySmall)
                if (launchIntent != null) {
                    Button(onClick = { context.startActivity(launchIntent) }, modifier = Modifier.fillMaxWidth()) {
                        androidx.compose.material3.Icon(Icons.Default.SmartToy, contentDescription = null)
                        Text("  Open Box Local AI")
                    }
                } else {
                    Text("The Box companion APK is not installed yet. Build it using the Box Companion Android workflow in this repository, then install the generated APK. JARVIS will detect it automatically.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    OutlinedButton(onClick = { context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://github.com/simpleedits121-ui/Jarvis-sandbox-/actions/workflows/box-companion-apk.yml"))) }, modifier = Modifier.fillMaxWidth()) {
                        androidx.compose.material3.Icon(Icons.Default.OpenInNew, contentDescription = null)
                        Text("  Open Box build workflow")
                    }
                }
            }
        }
        Text("Box remains independently packaged because upstream is a complete Android application with its own Application, Activity, dependency graph and native modules. JARVIS launches it as a companion.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
