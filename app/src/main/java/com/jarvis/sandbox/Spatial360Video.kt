package com.jarvis.sandbox

import android.net.Uri
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.input.pointer.pointerInteropFilter
import android.view.MotionEvent
import androidx.media3.common.MediaItem
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.video.spherical.SphericalGLSurfaceView

/**
 * Media3 spherical renderer for equirectangular 360-degree video.
 * SphericalGLSurfaceView handles touch-driven yaw/pitch camera rotation.
 */
@Composable
fun Spatial360Video(uri: Uri?, modifier: Modifier = Modifier, onLookDelta: (Float, Float) -> Unit = {}) {
    val context = LocalContext.current
    val player = remember(context) { ExoPlayer.Builder(context).build() }

    DisposableEffect(player) {
        onDispose { player.release() }
    }

    AndroidView(
        modifier = modifier,
        factory = { viewContext ->
            SphericalGLSurfaceView(viewContext).also { surface ->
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
