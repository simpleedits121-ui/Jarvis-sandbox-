package com.jarvis.sandbox

import android.net.Uri
import android.view.MotionEvent
import android.view.View
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.video.spherical.SphericalGLSurfaceView
import java.lang.reflect.Field

/**
 * 360 video surface and the exact touch orientation used by its spherical renderer.
 * The Media3 touch tracker remains the owner of gesture handling; this listener mirrors
 * its accumulated yaw/pitch so Compose world-anchored app surfaces use the same camera.
 */
@Composable
fun Spatial360Video(
    uri: Uri?,
    modifier: Modifier = Modifier,
    onCameraRotation: (yawDegrees: Float, pitchDegrees: Float) -> Unit = { _, _ -> }
) {
    val context = LocalContext.current
    val player = remember(context) { ExoPlayer.Builder(context).build() }

    DisposableEffect(player) {
        onDispose { player.release() }
    }

    AndroidView(
        modifier = modifier,
        factory = { viewContext ->
            SphericalGLSurfaceView(viewContext).also { surface ->
                // Disable gyro so the mirrored touch orientation is the complete camera state.
                surface.setUseSensorRotation(false)
                val trackerField = SphericalGLSurfaceView::class.java.getDeclaredField("touchTracker").apply {
                    isAccessible = true
                }
                val tracker = trackerField.get(surface)
                val offsetField = tracker.javaClass.getDeclaredField("accumulatedTouchOffsetDegrees").apply {
                    isAccessible = true
                }
                surface.setOnTouchListener { view: View, event: MotionEvent ->
                    val touchMethod = tracker.javaClass.getDeclaredMethod("onTouch", View::class.java, MotionEvent::class.java).apply { isAccessible = true }
                    val handled = touchMethod.invoke(tracker, view, event) as Boolean
                    val offset = offsetField.get(tracker) as android.graphics.PointF
                    onCameraRotation(offset.x, offset.y)
                    handled
                }
                player.setVideoSurfaceView(surface)
            }
        },
        update = {
            val currentUri = player.currentMediaItem?.localConfiguration?.uri
            if (uri == null) {
                if (player.isPlaying) player.pause()
            } else if (currentUri != uri) {
                player.setMediaItem(MediaItem.fromUri(uri))
                player.prepare()
                player.playWhenReady = true
            }
        }
    )
}
