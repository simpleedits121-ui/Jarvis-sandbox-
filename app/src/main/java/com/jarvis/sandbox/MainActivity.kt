package com.jarvis.sandbox

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private val Bg = Color(0xFF080D16)
private val Panel = Color(0xFF111B2B)
private val Accent = Color(0xFF55D6FF)
private val Muted = Color(0xFF91A4BC)

class MainActivity : ComponentActivity() {
    private lateinit var workspace: File

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        workspace = File(filesDir, "workspace").apply { mkdirs() }
        setContent { SandboxApp(workspace) }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SandboxApp(workspace: File) {
    val context = LocalContext.current
    val ioScope = rememberCoroutineScope()
    var page by remember { mutableStateOf("Home") }
    DisposableEffect(page) {
        val window = (context as Activity).window
        val controller = WindowInsetsControllerCompat(window, window.decorView)
        if (page == "Spatial OS") {
            WindowCompat.setDecorFitsSystemWindows(window, false)
            controller.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            controller.hide(WindowInsetsCompat.Type.systemBars())
        } else {
            controller.show(WindowInsetsCompat.Type.systemBars())
            WindowCompat.setDecorFitsSystemWindows(window, true)
        }
        onDispose {
            controller.show(WindowInsetsCompat.Type.systemBars())
            WindowCompat.setDecorFitsSystemWindows(window, true)
        }
    }
    var refresh by remember { mutableIntStateOf(0) }
    var selectedFile by remember { mutableStateOf<File?>(null) }
    var output by remember { mutableStateOf("JARVIS SANDBOX runtime ready. Type 'help' to see supported commands.") }
    var command by remember { mutableStateOf("") }
    var showConfirm by remember { mutableStateOf<File?>(null) }
    var workerUrl by remember { mutableStateOf("http://127.0.0.1:8765") }
    var workerToken by remember { mutableStateOf("") }
    var workerStatus by remember { mutableStateOf("Not checked") }
    var imageUri by remember { mutableStateOf<Uri?>(null) }
    var imageName by remember { mutableStateOf<String?>(null) }
    var threeDStatus by remember { mutableStateOf("Choose an image to begin.") }
    var threeDJobId by remember { mutableStateOf<String?>(null) }
    var threeDOutput by remember { mutableStateOf<String?>(null) }

    val imageLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null) {
            imageUri = uri
            imageName = "Reading image details…"
            threeDStatus = "Image selected. Test the worker, then request generation."
            ioScope.launch {
                val name = withContext(Dispatchers.IO) {
                    runCatching { queryName(context.contentResolver, uri) }.getOrNull()
                }
                imageName = name ?: "reference image"
            }
        }
    }

    val importLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null) {
            ioScope.launch {
                val result = withContext(Dispatchers.IO) {
                    runCatching {
                        val name = queryName(context.contentResolver, uri) ?: "import_${System.currentTimeMillis()}"
                        val safe = File(workspace, name).canonicalFile
                        require(safe.parentFile == workspace.canonicalFile)
                        val input = context.contentResolver.openInputStream(uri) ?: error("Unable to open selected file")
                        input.use { source -> safe.outputStream().use(source::copyTo) }
                        safe.name
                    }
                }
                result.onSuccess { name ->
                    refresh++
                    output = "Imported: $name"
                }.onFailure { output = "Import failed: ${it.message}" }
            }
        }
    }
    val exportLauncher = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri: Uri? ->
        val file = selectedFile
        if (uri != null && file != null && file.isFile) {
            ioScope.launch {
                val result = withContext(Dispatchers.IO) {
                    runCatching {
                        val destination = context.contentResolver.openOutputStream(uri) ?: error("Unable to open export destination")
                        destination.use { out -> file.inputStream().use { input -> input.copyTo(out) } }
                        file.name
                    }
                }
                result.onSuccess { output = "Exported: $it" }
                    .onFailure { output = "Export failed: ${it.message}" }
            }
        }
    }

    MaterialTheme(colorScheme = darkColorScheme(
        background = Bg, surface = Panel, primary = Accent,
        onBackground = Color.White, onSurface = Color.White
    )) {
        Scaffold(
            containerColor = Bg,
            topBar = {
                if (page != "Spatial OS") {
                    TopAppBar(
                        title = {
                            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                Text("J A R V I S", fontWeight = FontWeight.Bold, letterSpacing = 2.4.sp, fontSize = 15.sp)
                                Text(
                                    when (page) {
                                        "Home" -> "YOUR CREATIVE UNIVERSE"
                                        "Files" -> "PRIVATE LIBRARY"
                                        "Agent" -> "AI WORKSPACE"
                                        "Local AI" -> "OFFLINE MODEL RUNTIME"
                                        "Swarm" -> "MULTI-AGENT STUDIO"
                                        "3D Lab" -> "3D CREATION"
                                        "Terminal" -> "DEVELOPER CONSOLE"
                                        "Bridge" -> "DEVICE BRIDGE"
                                        else -> "SPATIAL STUDIO"
                                    },
                                    color = Muted, fontSize = 9.sp, letterSpacing = 1.5.sp
                                )
                            }
                        },
                        colors = TopAppBarDefaults.topAppBarColors(
                            containerColor = Bg,
                            titleContentColor = Color.White
                        ),
                        actions = {
                            IconButton(onClick = { page = "Spatial OS" }) {
                                Icon(Icons.Default.ViewInAr, "Open Spatial OS", tint = Color(0xFFB8DDF4))
                            }
                            Icon(Icons.Default.Shield, null, tint = Color(0xFF8EDBB5), modifier = Modifier.padding(end = 14.dp))
                        }
                    )
                }
            },
            bottomBar = {
                if (page != "Spatial OS") {
                    NavigationBar(
                        containerColor = Color(0xFF0B111B),
                        contentColor = Color.White,
                        tonalElevation = 0.dp,
                        windowInsets = NavigationBarDefaults.windowInsets
                    ) {
                        listOf("Home", "Files", "Agent", "Local AI", "Swarm", "Spatial OS").forEach { item ->
                            NavigationBarItem(
                                selected = page == item || (item == "Spatial OS" && page == "Spatial"),
                                onClick = { page = item },
                                icon = {
                                    Icon(when(item) {
                                        "Home" -> Icons.Default.Home
                                        "Files" -> Icons.Default.Folder
                                        "Agent" -> Icons.Default.AutoAwesome
                                        "Local AI" -> Icons.Default.Memory
                                        "Swarm" -> Icons.Default.Hub
                                        else -> Icons.Default.ViewInAr
                                    }, contentDescription = item, modifier = Modifier.size(21.dp))
                                },
                                label = { Text(if (item == "Spatial OS") "Spatial" else item, fontSize = 10.sp) },
                                colors = NavigationBarItemDefaults.colors(
                                    selectedIconColor = Color(0xFFB8DDF4),
                                    selectedTextColor = Color(0xFFB8DDF4),
                                    indicatorColor = Color(0xFF1B3042),
                                    unselectedIconColor = Muted,
                                    unselectedTextColor = Muted
                                )
                            )
                        }
                    }
                }
            },
        ) { padding ->
            Box(if (page == "Spatial OS") Modifier.fillMaxSize() else Modifier.fillMaxSize().padding(padding).padding(16.dp)) {
                when(page) {
                    "Home" -> HomeScreen(workspace, refresh, onNavigate = { page = it })
                    "Apps" -> InstalledAppsScreen()
                    "Files" -> FilesScreen(workspace, refresh, onImport = {
                        importLauncher.launch(arrayOf("*/*"))
                    }, onSelect = { selectedFile = it; page = "File detail" })
                    "File detail" -> FileDetailScreen(selectedFile, onBack = { page = "Files" }, onExport = {
                        selectedFile?.let { exportLauncher.launch(it.name) }
                    }, onDelete = { file ->
                        showConfirm = file
                    })
                    "Terminal" -> TerminalScreen(command, { command = it }, output, {
                        val submitted = command.take(2000)
                        command = ""
                        ioScope.launch {
                            val result = withContext(Dispatchers.IO) {
                                runSafeCommand(workspace, submitted)
                            }
                            output = result.takeLast(12000)
                            refresh++
                        }
                    })
                    "Agent" -> AgentScreen(workerUrl = workerUrl, workerToken = workerToken)
                    "Local AI" -> BoxCompanionScreen()
                    "Swarm" -> SwarmDashboard(workerUrl = workerUrl, workerToken = workerToken)
                    "Spatial" -> SpatialForgeScreen(workerUrl = workerUrl, workerToken = workerToken, workspace = workspace, onExportGlb = { callback -> downloadSpatialGlb(workerUrl, workerToken, workspace, callback) })
                    "Spatial OS" -> SpatialOSScreen(
                        modelPath = File(workspace, "jarvis_spatial_scene.glb").absolutePath,
                        onExit = { page = "Home" },
                        onOpenModule = { destination -> page = destination },
                        renderModule = { module ->
                            when (module) {
                                "Apps" -> InstalledAppsScreen()
                                "Agent" -> AgentScreen(workerUrl = workerUrl, workerToken = workerToken)
                                "Local AI" -> BoxCompanionScreen()
                                "Swarm" -> SwarmDashboard(workerUrl = workerUrl, workerToken = workerToken)
                                "Spatial Forge" -> SpatialForgeScreen(workerUrl = workerUrl, workerToken = workerToken, workspace = workspace, onExportGlb = { callback -> downloadSpatialGlb(workerUrl, workerToken, workspace, callback) })
                                "Files" -> FilesScreen(workspace, refresh,
                                    onImport = { importLauncher.launch(arrayOf("*/*")) },
                                    onSelect = { selectedFile = it })
                                "File detail" -> FileDetailScreen(selectedFile, onBack = {},
                                    onExport = { selectedFile?.let { exportLauncher.launch(it.name) } },
                                    onDelete = { showConfirm = it })
                                "Terminal" -> TerminalScreen(command, { command = it }, output, {
                                    val submitted = command.take(2000)
                                    command = ""
                                    ioScope.launch {
                                        val result = withContext(Dispatchers.IO) {
                                            runSafeCommand(workspace, submitted)
                                        }
                                        output = result.takeLast(12000)
                                        refresh++
                                    }
                                })
                                "3D Lab" -> ThreeDLabScreen(
                                    workerUrl = workerUrl,
                                    onWorkerUrlChange = { workerUrl = it },
                                    workerToken = workerToken,
                                    onWorkerTokenChange = { workerToken = it },
                                    imageName = imageName,
                                    connectionStatus = workerStatus,
                                    jobStatus = threeDStatus,
                                    hasJob = threeDJobId != null,
                                    hasOutput = threeDOutput != null,
                                    onChooseImage = { imageLauncher.launch(arrayOf("image/*")) },
                                    onCheckWorker = { checkWorker(workerUrl) { result -> workerStatus = result } },
                                    onGenerate = {
                                        val uri = imageUri
                                        if (uri != null) submitImageTo3d(context.contentResolver, uri, workerUrl, workerToken) { result ->
                                            threeDStatus = result
                                            threeDJobId = Regex("JOB_ID=([a-f0-9-]+)").find(result)?.groupValues?.getOrNull(1)
                                            threeDOutput = null
                                        }
                                    },
                                    onCheckJob = {
                                        val id = threeDJobId
                                        if (id != null) check3dJob(workerUrl, id, workerToken) { result, filename ->
                                            threeDStatus = result
                                            if (filename != null) threeDOutput = filename
                                        }
                                    },
                                    onDownloadOutput = {
                                        val id = threeDJobId
                                        val filename = threeDOutput
                                        if (id != null && filename != null) download3dOutput(workerUrl, id, filename, workspace, workerToken) { result ->
                                            threeDStatus = result
                                            refresh++
                                        }
                                    }
                                )
                                "Bridge" -> BridgeScreen(onImport = { importLauncher.launch(arrayOf("*/*")) })
                                else -> Text("Module unavailable: $module", color = Muted)
                            }
                        }
                    )
                    "Bridge" -> BridgeScreen(onImport = { importLauncher.launch(arrayOf("*/*")) })
                    "3D Lab" -> ThreeDLabScreen(
                        workerUrl = workerUrl,
                        onWorkerUrlChange = { workerUrl = it },
                        workerToken = workerToken,
                        onWorkerTokenChange = { workerToken = it },
                        imageName = imageName,
                        connectionStatus = workerStatus,
                        jobStatus = threeDStatus,
                        hasJob = threeDJobId != null,
                        hasOutput = threeDOutput != null,
                        onChooseImage = { imageLauncher.launch(arrayOf("image/*")) },
                        onCheckWorker = { checkWorker(workerUrl) { result -> workerStatus = result } },
                        onGenerate = {
                            val uri = imageUri
                            if (uri != null) submitImageTo3d(context.contentResolver, uri, workerUrl, workerToken) { result ->
                                threeDStatus = result
                                threeDJobId = Regex("JOB_ID=([a-f0-9-]+)").find(result)?.groupValues?.getOrNull(1)
                                threeDOutput = null
                            }
                        },
                        onCheckJob = {
                            val id = threeDJobId
                            if (id != null) check3dJob(workerUrl, id, workerToken) { result, filename ->
                                threeDStatus = result
                                if (filename != null) threeDOutput = filename
                            }
                        },
                        onDownloadOutput = {
                            val id = threeDJobId
                            val filename = threeDOutput
                            if (id != null && filename != null) download3dOutput(workerUrl, id, filename, workspace, workerToken) { result ->
                                threeDStatus = result
                                refresh++
                            }
                        }
                    )
                }
            }
        }
    }
    if (showConfirm != null) {
        AlertDialog(
            onDismissRequest = { showConfirm = null },
            title = { Text("Delete file?") },
            text = { Text("This permanently deletes ${showConfirm?.name} from the app workspace.") },
            confirmButton = {
                TextButton(onClick = {
                    showConfirm?.delete()
                    showConfirm = null
                    selectedFile = null
                    refresh++
                    page = "Files"
                }) { Text("Delete", color = Color.Red) }
            },
            dismissButton = { TextButton(onClick = { showConfirm = null }) { Text("Cancel") } }
        )
    }
}

@Composable
fun HomeScreen(workspace: File, refresh: Int, onNavigate: (String) -> Unit) {
    var fileCount by remember(workspace) { mutableIntStateOf(0) }
    LaunchedEffect(workspace, refresh) {
        fileCount = withContext(Dispatchers.IO) {
            runCatching { workspace.walkTopDown().count { it.isFile } }.getOrDefault(0)
        }
    }
    val modules = listOf(
        Triple("Agent", "Your AI operator", Icons.Default.Psychology),
        Triple("Swarm", "Specialist agents", Icons.Default.Groups),
        Triple("3D Lab", "Create in 3D", Icons.Default.ViewInAr),
        Triple("Spatial", "Spatial canvas", Icons.Default.Hub),
        Triple("Files", "Private library", Icons.Default.Folder),
        Triple("Terminal", "Developer console", Icons.Default.Terminal),
        Triple("Apps", "Installed Android apps", Icons.Default.Apps)
    )
    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(start = 0.dp, end = 0.dp, top = 4.dp, bottom = 30.dp),
        verticalArrangement = Arrangement.spacedBy(25.dp)
    ) {
        item {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    Text("J A R V I S", color = Color.White, fontSize = 15.sp, fontWeight = FontWeight.Bold, letterSpacing = 3.sp)
                    Text("YOUR CREATIVE UNIVERSE", color = Muted, fontSize = 9.sp, letterSpacing = 1.8.sp)
                }
                Surface(shape = RoundedCornerShape(50), color = Color(0xFF14251F)) {
                    Row(Modifier.padding(horizontal = 11.dp, vertical = 7.dp), verticalAlignment = Alignment.CenterVertically) {
                        Box(Modifier.size(6.dp).background(Color(0xFF73D7A4), RoundedCornerShape(50)))
                        Spacer(Modifier.width(7.dp))
                        Text("ON DEVICE", color = Color(0xFF9CE5BD), fontSize = 9.sp, letterSpacing = 1.sp)
                    }
                }
            }
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("A universe of ideas.", color = Color.White, fontSize = 29.sp, lineHeight = 34.sp, fontWeight = FontWeight.Medium, letterSpacing = (-0.8).sp)
                Text("Everything you create, in one place.", color = Muted, fontSize = 13.sp)
                Card(
                    onClick = { onNavigate("Spatial OS") },
                    modifier = Modifier.fillMaxWidth().height(265.dp),
                    shape = RoundedCornerShape(28.dp),
                    colors = CardDefaults.cardColors(containerColor = Color(0xFF101B2A))
                ) {
                    Box(Modifier.fillMaxSize().background(
                        androidx.compose.ui.graphics.Brush.linearGradient(
                            colors = listOf(Color(0xFF182D45), Color(0xFF101B2C), Color(0xFF241D36)),
                            start = androidx.compose.ui.geometry.Offset(0f, 0f),
                            end = androidx.compose.ui.geometry.Offset(900f, 900f)
                        )
                    )) {
                        Box(Modifier.align(Alignment.TopEnd).offset(x = 40.dp, y = (-38).dp).size(220.dp)
                            .background(Color(0xFF5D9FC5).copy(alpha = 0.16f), RoundedCornerShape(110.dp)))
                        Box(Modifier.align(Alignment.CenterEnd).offset(x = 15.dp, y = 22.dp).size(155.dp)
                            .background(
                                androidx.compose.ui.graphics.Brush.radialGradient(
                                    listOf(Color(0xFF8BC8E8).copy(alpha = 0.28f), Color.Transparent)
                                ), RoundedCornerShape(100.dp)
                            ))
                        Column(
                            Modifier.fillMaxSize().padding(21.dp),
                            verticalArrangement = Arrangement.SpaceBetween
                        ) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Surface(shape = RoundedCornerShape(50), color = Color.White.copy(alpha = 0.10f)) {
                                    Text("FEATURED EXPERIENCE", Modifier.padding(horizontal = 11.dp, vertical = 7.dp),
                                        color = Color(0xFFC5E8FF), fontSize = 9.sp, letterSpacing = 1.2.sp)
                                }
                                Spacer(Modifier.weight(1f))
                                Icon(Icons.Default.OpenInFull, null, tint = Color.White.copy(alpha = 0.7f), modifier = Modifier.size(17.dp))
                            }
                            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text("SPATIAL OS", color = Color(0xFFB6DFFF), fontSize = 10.sp, letterSpacing = 2.4.sp, fontWeight = FontWeight.Bold)
                                Text("Step beyond\nthe screen.", color = Color.White, fontSize = 30.sp, lineHeight = 34.sp, fontWeight = FontWeight.Medium, letterSpacing = (-0.7).sp)
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text("Explore experience", color = Color.White, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                                    Spacer(Modifier.width(8.dp))
                                    Icon(Icons.Default.ArrowForward, null, tint = Color.White, modifier = Modifier.size(15.dp))
                                }
                            }
                        }
                    }
                }
            }
        }
        item {
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                WorkspaceMetric("YOUR FILES", fileCount.toString(), Icons.Default.Folder, Modifier.weight(1f))
                WorkspaceMetric("WORKSPACE", "PRIVATE", Icons.Default.Lock, Modifier.weight(1f))
                WorkspaceMetric("AI ENGINE", "LOCAL", Icons.Default.Memory, Modifier.weight(1f))
            }
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(13.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("YOUR STUDIO", color = Color.White, fontSize = 16.sp, fontWeight = FontWeight.SemiBold, letterSpacing = 0.2.sp)
                    Spacer(Modifier.weight(1f))
                    Text("7 SPACES", color = Muted, fontSize = 9.sp, letterSpacing = 1.2.sp)
                }
                androidx.compose.foundation.lazy.LazyRow(
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    contentPadding = PaddingValues(end = 4.dp)
                ) {
                    items(modules) { (name, desc, icon) ->
                        Card(
                            onClick = { onNavigate(name) },
                            modifier = Modifier.width(158.dp).height(178.dp),
                            shape = RoundedCornerShape(23.dp),
                            colors = CardDefaults.cardColors(containerColor = Color(0xFF121B29))
                        ) {
                            Box(Modifier.fillMaxSize()) {
                                Box(Modifier.align(Alignment.TopEnd).offset(x = 26.dp, y = (-25).dp).size(110.dp)
                                    .background(Accent.copy(alpha = 0.07f), RoundedCornerShape(60.dp)))
                                Column(Modifier.fillMaxSize().padding(15.dp), verticalArrangement = Arrangement.SpaceBetween) {
                                    Surface(shape = RoundedCornerShape(15.dp), color = Color.White.copy(alpha = 0.07f)) {
                                        Icon(icon, null, tint = Color(0xFFB8DDF4), modifier = Modifier.padding(11.dp).size(23.dp))
                                    }
                                    Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
                                        Text(name, color = Color.White, fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
                                        Text(desc, color = Muted, fontSize = 10.sp, maxLines = 1)
                                        Row(verticalAlignment = Alignment.CenterVertically) {
                                            Text("OPEN", color = Color(0xFFB8DDF4), fontSize = 9.sp, letterSpacing = 1.2.sp, fontWeight = FontWeight.Bold)
                                            Spacer(Modifier.width(5.dp))
                                            Icon(Icons.Default.ArrowForward, null, tint = Color(0xFFB8DDF4), modifier = Modifier.size(12.dp))
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        item {
            Surface(shape = RoundedCornerShape(20.dp), color = Color(0xFF101923)) {
                Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.Shield, null, tint = Color(0xFF8EDBB5), modifier = Modifier.size(20.dp))
                    Spacer(Modifier.width(12.dp))
                    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Text("YOUR SPACE. YOUR RULES.", color = Color.White, fontSize = 10.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.1.sp)
                        Text("Private workspace storage. Export only when you choose.", color = Muted, fontSize = 10.sp)
                    }
                }
            }
        }
    }
}

@Composable
private fun WorkspaceMetric(title: String, value: String, icon: androidx.compose.ui.graphics.vector.ImageVector, modifier: Modifier = Modifier) {
    Surface(modifier = modifier, shape = RoundedCornerShape(16.dp), color = Color(0xFF111C2A)) {
        Column(Modifier.padding(11.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
            Icon(icon, null, tint = Accent, modifier = Modifier.size(16.dp))
            Text(value, color = Color.White, fontSize = 13.sp, fontWeight = FontWeight.Bold, maxLines = 1)
            Text(title, color = Muted, fontSize = 8.sp, letterSpacing = 0.7.sp, maxLines = 1)
        }
    }
}

@Composable
fun StatCard(title: String, value: String, modifier: Modifier = Modifier) {
    Card(modifier, colors = CardDefaults.cardColors(containerColor = Panel)) {
        Column(Modifier.padding(14.dp)) {
            Text(title, color = Muted, fontSize = 10.sp, letterSpacing = 1.sp)
            Text(value, fontWeight = FontWeight.Bold, color = Accent)
        }
    }
}

private data class FileEntry(val file: File, val isDirectory: Boolean, val sizeBytes: Long)

@Composable
fun FilesScreen(workspace: File, refresh: Int, onImport: () -> Unit, onSelect: (File) -> Unit) {
    var files by remember(workspace) { mutableStateOf<List<FileEntry>>(emptyList()) }
    LaunchedEffect(workspace, refresh) {
        files = withContext(Dispatchers.IO) {
            runCatching {
                workspace.listFiles()?.sortedBy { it.name.lowercase() }?.map { file ->
                    FileEntry(file, file.isDirectory, if (file.isFile) file.length() else 0L)
                } ?: emptyList()
            }.getOrDefault(emptyList())
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("Workspace files", fontSize = 22.sp, fontWeight = FontWeight.Bold)
                Text("/workspace", color = Muted, fontSize = 12.sp)
            }
            Button(onClick = onImport) { Icon(Icons.Default.FileDownload, null); Text(" Import") }
        }
        if (files.isEmpty()) Text("No files yet. Import a model, image, source file or project archive.", color = Muted)
        LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            items(files, key = { it.file.absolutePath }) { entry ->
                val file = entry.file
                Card(colors = CardDefaults.cardColors(containerColor = Panel), modifier = Modifier.fillMaxWidth().clickable { onSelect(file) }) {
                    Row(Modifier.padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
                        Icon(if (entry.isDirectory) Icons.Default.Folder else Icons.Default.InsertDriveFile, null, tint = Accent)
                        Spacer(Modifier.width(12.dp))
                        Column(Modifier.weight(1f)) {
                            Text(file.name, fontWeight = FontWeight.Medium)
                            Text(if (entry.isDirectory) "Folder" else "${entry.sizeBytes} bytes", color = Muted, fontSize = 11.sp)
                        }
                        Icon(Icons.Default.ChevronRight, null, tint = Muted)
                    }
                }
            }
        }
    }
}

private data class FileDetailMetadata(val isDirectory: Boolean, val isFile: Boolean, val sizeBytes: Long, val extension: String)

@Composable
fun FileDetailScreen(file: File?, onBack: () -> Unit, onExport: () -> Unit, onDelete: (File) -> Unit) {
    var metadata by remember(file) { mutableStateOf<FileDetailMetadata?>(null) }
    LaunchedEffect(file) {
        metadata = withContext(Dispatchers.IO) {
            file?.let {
                runCatching {
                    FileDetailMetadata(it.isDirectory, it.isFile, if (it.isFile) it.length() else 0L, it.extension)
                }.getOrNull()
            }
        }
    }
    Column(verticalArrangement = Arrangement.spacedBy(14.dp)) {
        TextButton(onClick = onBack) { Text("← Back to files") }
        Text(file?.name ?: "No file selected", fontSize = 22.sp, fontWeight = FontWeight.Bold)
        Text(
            when {
                file == null -> ""
                metadata == null -> "Reading file details…"
                metadata!!.isDirectory -> "Directory"
                else -> "${metadata!!.sizeBytes} bytes • ${metadata!!.extension}"
            },
            color = Muted
        )
        if (metadata?.isFile == true) Button(onClick = onExport, modifier = Modifier.fillMaxWidth()) { Icon(Icons.Default.FileUpload, null); Text(" Export file") }
        if (file != null) OutlinedButton(onClick = { onDelete(file) }, modifier = Modifier.fillMaxWidth()) { Icon(Icons.Default.Delete, null); Text(" Delete") }
        Text("Files are stored in the app-private workspace. Export creates a copy; it does not move the original.", color = Muted, fontSize = 12.sp)
    }
}

@Composable
fun TerminalScreen(command: String, onCommand: (String) -> Unit, output: String, onRun: () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("Workspace terminal", fontSize = 22.sp, fontWeight = FontWeight.Bold)
        Text("Restricted command interpreter • no arbitrary shell execution", color = Muted, fontSize = 12.sp)
        Card(colors = CardDefaults.cardColors(containerColor = Color(0xFF05080D)), modifier = Modifier.weight(1f).fillMaxWidth()) {
            Text(output, Modifier.padding(14.dp), color = Color(0xFFB7F6D2), fontFamily = FontFamily.Monospace, fontSize = 12.sp)
        }
        Row(verticalAlignment = Alignment.CenterVertically) {
            OutlinedTextField(command.take(2000), { onCommand(it.take(2000)) }, modifier = Modifier.weight(1f), label = { Text("Command") }, singleLine = true)
            Spacer(Modifier.width(8.dp))
            Button(onClick = onRun) { Icon(Icons.Default.PlayArrow, null) }
        }
        Text("Try: help, pwd, ls, mkdir models, touch notes.txt, write notes.txt hello, cat notes.txt", color = Muted, fontSize = 11.sp)
    }
}

@Composable
fun BridgeScreen(onImport: () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(14.dp)) {
        Text("3D & Blender bridge", fontSize = 22.sp, fontWeight = FontWeight.Bold)
        Text("Exchange assets with Blender for Android using Android's document picker.", color = Muted)
        Card(colors = CardDefaults.cardColors(containerColor = Panel)) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Icon(Icons.Default.ViewInAr, tint = Accent, contentDescription = null, modifier = Modifier.size(36.dp))
                Text("Import Blender assets", fontWeight = FontWeight.Bold)
                Text("Bring .blend, .fbx, .obj, .glb, .gltf, textures and ZIP files into the JARVIS workspace.", color = Muted, fontSize = 12.sp)
                Button(onClick = onImport) { Text("Choose files") }
            }
        }
        Text("Current bridge: file exchange. Direct Blender automation, viewport control and model conversion require a separate Blender-side integration or a compatible local/PC worker; this starter does not pretend those APIs exist.", color = Muted, fontSize = 12.sp)
    }
}

private fun runSafeCommand(root: File, raw: String): String {
    val parts = raw.trim().split(Regex("\\s+"), limit = 3)
    if (parts.isEmpty() || parts[0].isBlank()) return "Enter a command."
    fun target(name: String): File {
        require(name.isNotBlank() && !name.contains("/") && !name.contains("\\"))
        val f = File(root, name).canonicalFile
        require(f.parentFile == root.canonicalFile) { "Only workspace root files are supported in v0.1." }
        return f
    }
    return try {
        when(parts[0]) {
            "help" -> listOf(
                "Commands:",
                "help",
                "pwd",
                "ls",
                "mkdir NAME",
                "touch NAME",
                "write NAME TEXT",
                "cat NAME",
                "rm NAME",
                "",
                "Only files in workspace root are supported."
            ).joinToString("\n")
            "pwd" -> "/workspace"
            "ls" -> root.list()?.sorted()?.joinToString("\n") ?: "(empty)"
            "mkdir" -> { require(parts.size >= 2); target(parts[1]).mkdir(); "Folder created: ${parts[1]}" }
            "touch" -> { require(parts.size >= 2); target(parts[1]).apply { if (!exists()) createNewFile() }; "File ready: ${parts[1]}" }
            "write" -> {
                require(parts.size == 3)
                val f = target(parts[1])
                f.writeText(parts[2])
                "Wrote ${f.length()} bytes to ${f.name}"
            }
            "cat" -> { require(parts.size >= 2); val f = target(parts[1]); require(f.isFile); f.readText().take(12000) }
            "rm" -> { require(parts.size >= 2); val f = target(parts[1]); require(f.exists() && f.isFile); f.delete(); "Deleted ${parts[1]}" }
            else -> "Command not allowed: ${parts[0]}. Type help."
        }
    } catch(e: Exception) { "Error: ${e.message ?: "operation failed"}" }
}

private fun queryName(resolver: android.content.ContentResolver, uri: Uri): String? {
    resolver.query(uri, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
        if (it.moveToFirst()) return it.getString(0)
    }
    return null
}
