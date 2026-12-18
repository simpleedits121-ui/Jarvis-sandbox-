package com.jarvis.sandbox

import android.content.Intent
import android.content.pm.PackageManager
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Apps
import androidx.compose.material.icons.filled.Launch
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

private data class LaunchableApp(val label: String, val packageName: String)

@Composable
fun InstalledAppsScreen() {
    val context = LocalContext.current
    var apps by remember { mutableStateOf<List<LaunchableApp>>(emptyList()) }
    var query by remember { mutableStateOf("") }
    var status by remember { mutableStateOf("Discovering launchable apps…") }

    LaunchedEffect(context.packageName) {
        val result = withContext(Dispatchers.IO) {
            runCatching {
                val intent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
                @Suppress("DEPRECATION")
                context.packageManager.queryIntentActivities(intent, PackageManager.MATCH_ALL)
                    .mapNotNull { resolve ->
                        val info = resolve.activityInfo ?: return@mapNotNull null
                        if (info.packageName == context.packageName) return@mapNotNull null
                        val label = resolve.loadLabel(context.packageManager).toString().trim()
                        if (label.isBlank()) null else LaunchableApp(label, info.packageName)
                    }
                    .distinctBy { it.packageName }
                    .sortedBy { it.label.lowercase() }
            }
        }
        result.onSuccess {
            apps = it
            status = "${it.size} launchable apps found on this device."
        }.onFailure {
            status = "App discovery unavailable: " + (it.message ?: "permission or system error")
        }
    }

    val filtered = remember(apps, query) {
        val term = query.trim().lowercase()
        if (term.isEmpty()) apps else apps.filter {
            it.label.lowercase().contains(term) || it.packageName.lowercase().contains(term)
        }
    }

    Column(Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(Icons.Default.Apps, contentDescription = null, tint = Color(0xFF55D6FF))
            Spacer(Modifier.width(9.dp))
            Column(Modifier.weight(1f)) {
                Text("INSTALLED APPLICATIONS", color = Color.White, style = MaterialTheme.typography.titleMedium)
                Text(status, color = Color(0xFF91A4BC), fontSize = 11.sp)
            }
        }
        OutlinedTextField(
            value = query,
            onValueChange = { query = it },
            modifier = Modifier.fillMaxWidth(),
            singleLine = true,
            label = { Text("Search apps or package names") }
        )
        Text(
            "Apps open through Android's normal launcher. They are not embedded inside JARVIS windows.",
            color = Color(0xFF91A4BC),
            fontSize = 10.sp
        )
        LazyColumn(
            modifier = Modifier.fillMaxSize(),
            verticalArrangement = Arrangement.spacedBy(7.dp),
            contentPadding = PaddingValues(bottom = 24.dp)
        ) {
            items(filtered, key = { it.packageName }) { app ->
                Card(
                    modifier = Modifier.fillMaxWidth().clickable {
                        val launch = context.packageManager.getLaunchIntentForPackage(app.packageName)
                        if (launch != null) {
                            launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            runCatching { context.startActivity(launch) }
                        }
                    },
                    shape = RoundedCornerShape(14.dp),
                    colors = CardDefaults.cardColors(containerColor = Color(0xFF111B2B))
                ) {
                    Row(
                        Modifier.fillMaxWidth().padding(13.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        Surface(shape = RoundedCornerShape(11.dp), color = Color(0xFF1B3042)) {
                            Icon(Icons.Default.Apps, null, tint = Color(0xFF9ADCF0), modifier = Modifier.padding(10.dp))
                        }
                        Spacer(Modifier.width(11.dp))
                        Column(Modifier.weight(1f)) {
                            Text(app.label, color = Color.White, fontSize = 13.sp)
                            Text(app.packageName, color = Color(0xFF91A4BC), fontSize = 9.sp)
                        }
                        Icon(Icons.Default.Launch, contentDescription = "Launch ${app.label}", tint = Color(0xFF55D6FF))
                    }
                }
            }
            if (filtered.isEmpty()) {
                item { Text("No matching apps.", color = Color(0xFF91A4BC), modifier = Modifier.padding(12.dp)) }
            }
        }
    }
}
