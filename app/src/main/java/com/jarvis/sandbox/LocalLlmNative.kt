package com.jarvis.sandbox

internal object LocalLlmNative {
    init { System.loadLibrary("jarvis_llama") }
    external fun nativeLoad(path: String, contextSize: Int, threads: Int): Boolean
    external fun nativeGenerate(prompt: String, contextSize: Int, threads: Int, maxTokens: Int): String
    external fun nativeUnload()
}
