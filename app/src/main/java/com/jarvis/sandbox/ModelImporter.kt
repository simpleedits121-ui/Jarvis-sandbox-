package com.jarvis.sandbox

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** Copies a user-picked document into app-private storage through [LocalModelManager]. */
suspend fun importModelFromUri(context: Context, manager: LocalModelManager, uri: Uri): ModelEntry =
    withContext(Dispatchers.IO) {
        val resolver = context.contentResolver
        val displayName = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { cursor ->
            if (cursor.moveToFirst()) cursor.getString(0) else null
        } ?: "model-${System.currentTimeMillis()}.gguf"
        val input = resolver.openInputStream(uri)
            ?: throw LocalModelException("Could not open the selected document")
        input.use { stream -> manager.importStream(stream, displayName) }
    }
