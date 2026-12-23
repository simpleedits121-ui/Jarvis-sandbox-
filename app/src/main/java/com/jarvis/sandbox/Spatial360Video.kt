package com.jarvis.sandbox

import android.net.Uri
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.ui.Modifier
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.video.spherical.SphericalGLSurfaceView

/**
 * Equirectangular 360-degree video surface. Media3 maps the video onto an
 * inward-facing sphere; the user rotates the view by dragging the surface.
 */
@Composable
fun Spatial360Video(uri: Uri?, modifier: Modifier = Modifier) {
    AndroidView(
        modifier = modifier,
        factory = { context ->
            val surface = SphericalGLSurfaceView(context)
            surface.tag = "jarvis-360-surface"
            surface
        },
        update = { surface ->
            val current = surface.getTag(R.id.spatial_360_player) as? ExoPlayer
            if (uri == null) {
                current?.stop()
            } else if (current == null) {
                val player = ExoPlayer.Builder(surface.context).build()
                surface.setTag(R.id.spatial_360_player, player)
                player.setVideoSurfaceView(surface)
                player.setMediaItem(MediaItem.fromUri(uri))
                player.prepare()
                player.playWhenReady = true
            } else {
                val item = current.currentMediaItem?.localConfiguration?.uri
                if (item != uri) {
                    current.setMediaItem(MediaItem.fromUri(uri))
                    current.prepare()
                    current.playWhenReady = true
                }
            }
        }
    )
}
