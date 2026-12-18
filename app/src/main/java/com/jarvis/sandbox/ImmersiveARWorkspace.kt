package com.jarvis.sandbox

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import com.google.ar.core.Anchor
import com.google.ar.core.Config
import com.google.ar.core.Plane
import com.google.ar.core.TrackingState
import com.google.mediapipe.framework.image.MediaImageBuilder
import com.google.mediapipe.tasks.core.BaseOptions
import com.google.mediapipe.tasks.vision.core.ImageProcessingOptions
import com.google.mediapipe.tasks.vision.core.RunningMode
import com.google.mediapipe.tasks.vision.handlandmarker.HandLandmarker
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.ArrowBack
import androidx.compose.material.icons.filled.CenterFocusStrong
import androidx.compose.material.icons.filled.Handshake
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.platform.LocalContext
import io.github.sceneview.math.Position
import io.github.sceneview.math.Rotation
import io.github.sceneview.math.Scale
import io.github.sceneview.rememberViewNodeManager
import io.github.sceneview.rememberModelInstance
import io.github.sceneview.ar.ARSceneView
import io.github.sceneview.ar.node.AnchorNode
import io.github.sceneview.node.ViewNode
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import java.io.File
import java.io.FileInputStream
import java.net.HttpURLConnection
import java.net.URL
import java.nio.channels.FileChannel
import java.util.concurrent.Executors
import java.util.concurrent.RejectedExecutionException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import kotlin.math.hypot

private val ArPanel = Color(0xE61B2029)
private val ArAccent = Color(0xFF9ADCF0)
private val ArMuted = Color(0xFFADB6C2)
private val HandModelUrl = "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"

/**
 * ARCore-powered camera passthrough workspace.
 * ARCore supplies six-degree-of-freedom camera tracking, plane detection and optional depth.
 * Hand landmarks are inferred locally by MediaPipe after a one-time model download.
 */
@Composable
fun ImmersiveARWorkspace(onExit: () -> Unit, onOpenModule: (String) -> Unit = {}, holographicMode: Boolean = false, modelPath: String? = null) {
    val context = LocalContext.current
    val localModelPath = remember(modelPath) { modelPath?.takeIf { File(it).isFile } }
    val windowManager = rememberViewNodeManager()
    var roomAnchor by remember { mutableStateOf<Anchor?>(null) }
    var arStatus by remember { mutableStateOf("Starting ARCore • scan a flat surface") }
    var trackingStatus by remember { mutableStateOf("Waiting for camera tracking") }
    var handStatus by remember { mutableStateOf("Preparing offline hand model…") }
    var handPoint by remember { mutableStateOf<Offset?>(null) }
    var pinchActive by remember { mutableStateOf(false) }
    var selectedModule by remember { mutableIntStateOf(0) }
    var commandPosition by remember { mutableStateOf(Offset(-0.42f, 1.45f)) }
    var commandScale by remember { mutableFloatStateOf(1f) }
    var controlModelWithHands by remember { mutableStateOf(false) }
    var modelPosition by remember { mutableStateOf(Offset(0f, 0.38f)) }
    var modelScale by remember { mutableFloatStateOf(1f) }
    var modelReady by remember { mutableStateOf(false) }
    val landmarkerState = remember { mutableStateOf<HandLandmarker?>(null) }
    val worker = remember { Executors.newSingleThreadExecutor() }
    val frameBusy = remember { AtomicBoolean(false) }
    val lastInference = remember { AtomicLong(0L) }
    val lastPinch = remember { AtomicBoolean(false) }
    val lastPinchPoint = remember { java.util.concurrent.atomic.AtomicReference<Offset?>(null) }
    val lastTwoHandSpan = remember { java.util.concurrent.atomic.AtomicReference<Float?>(null) }
    val lastTracking = remember { java.util.concurrent.atomic.AtomicReference("") }
    val mainHandler = remember { Handler(Looper.getMainLooper()) }

    val detectorDisposed = remember { AtomicBoolean(false) }
    LaunchedEffect(Unit) {
        // Finish initialization even if this composable is leaving, so a detector
        // created by the blocking native setup can be closed instead of leaked.
        val detector = withContext(Dispatchers.IO + NonCancellable) {
            runCatching { createHandLandmarker(context) }.getOrNull()
        }
        if (detectorDisposed.get()) {
            runCatching { detector?.close() }
        } else {
            landmarkerState.value = detector
            modelReady = detector != null
            handStatus = if (detector != null) "Hand tracking ready • offline inference" else "Hand model unavailable • touch controls remain active"
        }
    }

    val latestRoomAnchor = rememberUpdatedState(roomAnchor)
    DisposableEffect(Unit) {
        onDispose {
            // Stop accepting new work, then release the detector on the same
            // single-thread executor that performs inference. This serializes
            // close() after any in-flight detect() call instead of racing native
            // MediaPipe state from the UI thread.
            detectorDisposed.set(true)
            val detectorToClose = landmarkerState.value
            runCatching {
                worker.execute {
                    runCatching { detectorToClose?.close() }
                }
            }
            worker.shutdown()
            latestRoomAnchor.value?.detach()
        }
    }

    BoxWithConstraints(Modifier.fillMaxSize().background(Color.Black)) {
        val screenWidth = maxWidth
        val screenHeight = maxHeight

        ARSceneView(
            modifier = Modifier.fillMaxSize(),
            viewNodeWindowManager = windowManager,
            planeRenderer = !holographicMode,
            sessionConfiguration = { session, config ->
                config.planeFindingMode = Config.PlaneFindingMode.HORIZONTAL_AND_VERTICAL
                // Plane tracking is sufficient for this workspace's anchors.
                // Leave depth reconstruction off and use ambient-only lighting to
                // reduce GPU bandwidth, camera processing and thermal pressure.
                config.depthMode = Config.DepthMode.DISABLED
                config.lightEstimationMode = Config.LightEstimationMode.AMBIENT_INTENSITY
            },
            onSessionUpdated = { _, frame ->
                if (roomAnchor == null && frame.camera.trackingState == TrackingState.TRACKING) {
                    val plane = frame.getUpdatedTrackables(Plane::class.java).firstOrNull {
                        it.type == Plane.Type.HORIZONTAL_UPWARD_FACING &&
                            it.trackingState == TrackingState.TRACKING
                    }
                    if (plane != null) {
                        runCatching { plane.createAnchor(plane.centerPose) }.onSuccess { anchor ->
                            roomAnchor = anchor
                            arStatus = "AR camera • room tracking active"
                        }
                    }
                }

                val tracking = frame.camera.trackingState.name
                if (lastTracking.getAndSet(tracking) != tracking) {
                    mainHandler.post { trackingStatus = "AR tracking • $tracking" }
                }

                val detector = landmarkerState.value
                val now = SystemClock.elapsedRealtime()
                if (!detectorDisposed.get() && detector != null && now - lastInference.get() >= 160L &&
                    frameBusy.compareAndSet(false, true)
                ) {
                    val cameraImage = runCatching { frame.acquireCameraImage() }.getOrNull()
                    if (cameraImage == null) {
                        frameBusy.set(false)
                    } else {
                        lastInference.set(now)
                        try {
                            worker.execute {
                            var mpImage: com.google.mediapipe.framework.image.MPImage? = null
                            try {
                                mpImage = MediaImageBuilder(cameraImage).build()
                                val options = ImageProcessingOptions.builder()
                                    .setRotationDegrees(0)
                                    .build()
                                val result = detector.detect(mpImage, options)
                                val allHands = result.landmarks()
                                val landmarks = allHands.firstOrNull()
                                if (landmarks != null && landmarks.size > 8) {
                                    val index = landmarks[8]
                                    val thumb = landmarks[4]
                                    val x = index.x().coerceIn(0f, 1f)
                                    val y = index.y().coerceIn(0f, 1f)
                                    val isPinching = hypot(index.x() - thumb.x(), index.y() - thumb.y()) < 0.055f
                                    val secondHand = allHands.getOrNull(1)
                                    val secondHandPinching = secondHand != null && secondHand.size > 8 &&
                                        hypot(
                                            secondHand[8].x() - secondHand[4].x(),
                                            secondHand[8].y() - secondHand[4].y()
                                        ) < 0.055f
                                    val isTwoHandScaling = isPinching && secondHandPinching
                                    val wasPinching = lastPinch.getAndSet(isPinching)
                                    val currentPoint = Offset(x, y)
                                    val previousPoint = if (isPinching && !isTwoHandScaling) {
                                        lastPinchPoint.getAndSet(currentPoint)
                                    } else {
                                        lastPinchPoint.getAndSet(null)
                                    }
                                    val twoHandSpan = if (isTwoHandScaling && secondHand != null) {
                                        val firstWrist = allHands[0][0]
                                        val secondWrist = secondHand[0]
                                        hypot(
                                            firstWrist.x() - secondWrist.x(),
                                            firstWrist.y() - secondWrist.y()
                                        )
                                    } else null
                                    mainHandler.post {
                                        if (isPinching && !isTwoHandScaling && wasPinching && previousPoint != null) {
                                            val dx = (currentPoint.x - previousPoint.x) * 1.8f
                                            val dy = (previousPoint.y - currentPoint.y) * 1.5f
                                            if (controlModelWithHands && localModelPath != null) {
                                                modelPosition = Offset(
                                                    (modelPosition.x + dx * 0.7f).coerceIn(-1.2f, 1.2f),
                                                    (modelPosition.y + dy * 0.7f).coerceIn(-0.1f, 1.5f)
                                                )
                                            } else {
                                                commandPosition = Offset(
                                                    (commandPosition.x + dx).coerceIn(-1.15f, 1.15f),
                                                    (commandPosition.y + dy).coerceIn(0.75f, 2.15f)
                                                )
                                            }
                                        }
                                        if (twoHandSpan != null) {
                                            val previousSpan = lastTwoHandSpan.getAndSet(twoHandSpan)
                                            if (previousSpan != null && previousSpan > 0.01f) {
                                                val factor = twoHandSpan / previousSpan
                                                if (controlModelWithHands && localModelPath != null) {
                                                    modelScale = (modelScale * factor).coerceIn(0.3f, 2.0f)
                                                } else {
                                                    commandScale = (commandScale * factor).coerceIn(0.65f, 1.5f)
                                                }
                                            }
                                        } else {
                                            lastTwoHandSpan.set(null)
                                        }
                                        handPoint = currentPoint
                                        pinchActive = isPinching
                                        handStatus = when {
                                            isTwoHandScaling -> "TWO-HAND PINCH • resize"
                                            isPinching -> "PINCH • move / select"
                                            else -> "Hand detected • point with index finger"
                                        }
                                        if (isPinching && !isTwoHandScaling && !wasPinching && !controlModelWithHands) {
                                            selectedModule = when {
                                                x < 0.34f -> 0
                                                x < 0.67f -> 1
                                                else -> 2
                                            }
                                        }
                                    }
                                } else {
                                    lastPinch.set(false)
                                    mainHandler.post {
                                        handPoint = null
                                        lastPinchPoint.set(null)
                                        lastTwoHandSpan.set(null)
                                        pinchActive = false
                                        handStatus = "Show your hand to the rear camera"
                                    }
                                }
                            } catch (_: Exception) {
                                // Camera frames can be temporarily unavailable while ARCore reconfigures.
                            } finally {
                                // Release MediaPipe's native image wrapper and the camera frame
                                // after every inference to avoid native-memory growth.
                                runCatching { mpImage?.close() }
                                runCatching { cameraImage.close() }
                                frameBusy.set(false)
                            }
                            }
                        } catch (_: RejectedExecutionException) {
                            // The workspace may be disposed between the frame check
                            // and enqueue; release the camera image and clear the gate.
                            runCatching { cameraImage.close() }
                            frameBusy.set(false)
                        }
                    }
                }
            },
            onSessionFailed = { error ->
                arStatus = "ARCore unavailable: ${error.message ?: "check Google Play Services for AR"}"
            },
            onTrackingFailureChanged = { reason ->
                if (reason != null) trackingStatus = "Tracking limited • ${reason.name}"
            }
        ) {
            roomAnchor?.let { anchor ->
                AnchorNode(anchor = anchor) {
                    localModelPath?.let { path ->
                        rememberModelInstance(modelLoader, fileLocation = "file://$path")?.let { instance ->
                            ModelNode(
                                modelInstance = instance,
                                scaleToUnits = 0.7f,
                                position = Position(modelPosition.x, modelPosition.y, -0.18f),
                                scale = Scale(x = modelScale, y = modelScale, z = modelScale),
                                isEditable = true,
                                autoAnimate = true,
                                apply = { isPositionEditable = true }
                            )
                        }
                    }
                    ViewNode(
                        windowManager = windowManager,
                        unlit = true,
                        position = Position(commandPosition.x, commandPosition.y, -0.35f),
                        rotation = Rotation(x = 0f, y = 0f, z = 0f)
                    ) {
                        Card(
                            modifier = Modifier.width(300.dp).height(176.dp).graphicsLayer {
                                scaleX = commandScale
                                scaleY = commandScale
                            },
                            shape = RoundedCornerShape(22.dp),
                            colors = CardDefaults.cardColors(containerColor = if (holographicMode) Color(0xD90B2440) else ArPanel)
                        ) {
                            Column(Modifier.fillMaxSize().padding(16.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                                Text("JARVIS • SPATIAL COMMAND", color = ArAccent, fontWeight = FontWeight.Black, fontSize = 14.sp)
                                Text("Room-anchored application surface", color = Color.White, fontSize = 12.sp)
                                Text("AI Command  •  Project Atlas  •  3D Forge", color = ArMuted, fontSize = 10.sp)
                                Text("Six-degree tracking active", color = ArAccent, fontSize = 10.sp)
                            }
                        }
                    }
                    ViewNode(
                        windowManager = windowManager,
                        unlit = true,
                        position = Position(0.72f, 1.22f, -0.42f),
                        rotation = Rotation(x = 0f, y = -12f, z = 0f)
                    ) {
                        Card(
                            modifier = Modifier.width(210.dp).height(132.dp),
                            shape = RoundedCornerShape(20.dp),
                            colors = CardDefaults.cardColors(containerColor = if (holographicMode) Color(0xD9123150) else Color(0xE91B2B40))
                        ) {
                            Column(Modifier.fillMaxSize().padding(13.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                                Text("PROJECT ATLAS", color = ArAccent, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                                Text("Architecture  •  Ready", color = Color.White, fontSize = 10.sp)
                                Text("Implementation  •  Active", color = Color.White, fontSize = 10.sp)
                                Text("Review  •  Queued", color = Color.White, fontSize = 10.sp)
                            }
                        }
                    }
                }
            }
        }

        Column(
            Modifier.align(Alignment.TopCenter).fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 10.dp)
                .clip(RoundedCornerShape(24.dp))
                .background(Color(0xD9161B23))
                .border(1.dp, Color.White.copy(alpha = 0.14f), RoundedCornerShape(24.dp))
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(5.dp)
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconButton(onClick = onExit) { Icon(Icons.Default.ArrowBack, "Exit immersive mode", tint = Color.White) }
                Column(Modifier.weight(1f)) {
                    Text("JARVIS IMMERSIVE", color = Color.White, fontWeight = FontWeight.Black, letterSpacing = 1.sp)
                    Text(if (holographicMode) "HOLOGRAPHIC UI • WORLD TRACKING • LOW POWER" else "ROOM SCALE • WORLD TRACKING • LOW POWER", color = ArAccent, fontSize = 9.sp)
                }
                Icon(Icons.Default.CenterFocusStrong, null, tint = ArAccent)
            }
            Text(arStatus, color = Color.White, fontSize = 11.sp)
            Text(trackingStatus, color = ArMuted, fontSize = 10.sp)
            Text(handStatus, color = if (modelReady) ArAccent else ArMuted, fontSize = 10.sp)
            Text(
                if (localModelPath != null) "Room-anchored GLB loaded • touch to move / rotate / scale"
                else "Export a Spatial Forge GLB to place a model in this room",
                color = ArAccent,
                fontSize = 9.sp
            )
            if (localModelPath != null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Switch(checked = controlModelWithHands, onCheckedChange = { controlModelWithHands = it })
                    Text(
                        if (controlModelWithHands) "Hands control GLB • pinch moves • two hands scale"
                        else "Hands control JARVIS panels • enable to control GLB",
                        color = ArMuted,
                        fontSize = 9.sp
                    )
                }
            }
        }

        handPoint?.let { point ->
            Box(
                Modifier.offset(
                    x = screenWidth * point.x - 14.dp,
                    y = screenHeight * point.y - 14.dp
                ).size(28.dp).clip(CircleShape)
                    .background(if (pinchActive) ArAccent.copy(alpha = 0.35f) else Color.Transparent)
            ) {
                Canvas(Modifier.fillMaxSize()) {
                    drawCircle(
                        color = ArAccent,
                        radius = size.minDimension * 0.42f,
                        style = androidx.compose.ui.graphics.drawscope.Stroke(width = 2.dp.toPx())
                    )
                    drawCircle(color = ArAccent, radius = 3.dp.toPx())
                }
            }
        }

        Column(
            Modifier.align(Alignment.BottomCenter).fillMaxWidth()
                .padding(horizontal = 14.dp, vertical = 10.dp)
                .clip(RoundedCornerShape(24.dp))
                .background(Color(0xE0161B23))
                .border(1.dp, Color.White.copy(alpha = 0.14f), RoundedCornerShape(24.dp))
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Text("HAND-SELECTABLE SPATIAL MODULES", color = ArAccent, fontSize = 9.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.sp)
            Row(horizontalArrangement = Arrangement.spacedBy(7.dp)) {
                listOf("AI COMMAND", "PROJECTS", "3D FORGE").forEachIndexed { index, name ->
                    Surface(
                        modifier = Modifier.weight(1f),
                        color = if (selectedModule == index) Color(0xFF244B64) else Color(0xFF17283A),
                        shape = RoundedCornerShape(12.dp),
                        onClick = { selectedModule = index; onOpenModule(listOf("Agent", "Swarm", "3D Lab")[index]) }
                    ) {
                        Text(name, color = if (selectedModule == index) ArAccent else Color.White, fontSize = 9.sp, fontWeight = FontWeight.Bold, modifier = Modifier.padding(vertical = 12.dp, horizontal = 5.dp))
                    }
                }
            }
            Text(
                if (pinchActive) "Pinch detected • module ${selectedModule + 1} selected" else "Point with index finger • pinch to select • tap modules as fallback",
                color = ArMuted,
                fontSize = 9.sp
            )
        }
    }
}

private fun createHandLandmarker(context: Context): HandLandmarker {
    val model = File(context.filesDir, "spatial_models/hand_landmarker.task")
    model.parentFile?.mkdirs()
    if (!model.isFile || model.length() < 1_000_000L) {
        val connection = URL(HandModelUrl).openConnection() as HttpURLConnection
        connection.connectTimeout = 20_000
        connection.readTimeout = 45_000
        connection.instanceFollowRedirects = true
        try {
            connection.connect()
            check(connection.responseCode in 200..299) { "Hand model download failed: HTTP ${connection.responseCode}" }
            connection.inputStream.use { input -> model.outputStream().use { output -> input.copyTo(output) } }
        } finally {
            connection.disconnect()
        }
    }
    val buffer = FileInputStream(model).channel.use { channel ->
        channel.map(FileChannel.MapMode.READ_ONLY, 0, channel.size())
    }
    val base = BaseOptions.builder().setModelAssetBuffer(buffer).build()
    val options = HandLandmarker.HandLandmarkerOptions.builder()
        .setBaseOptions(base)
        .setRunningMode(RunningMode.IMAGE)
        .setNumHands(2)
        .setMinHandDetectionConfidence(0.55f)
        .setMinHandPresenceConfidence(0.5f)
        .setMinTrackingConfidence(0.5f)
        .build()
    return HandLandmarker.createFromOptions(context, options)
}
