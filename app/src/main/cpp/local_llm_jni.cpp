#include <jni.h>
#include <android/log.h>
#include <llama.h>
#include <algorithm>
#include <mutex>
#include <string>
#include <vector>
#define TAG "JarvisLocalLLM"
#define LOGE(...) __android_log_print(ANDROID_LOG_ERROR, TAG, __VA_ARGS__)
static std::mutex g_mutex;
static llama_model * g_model = nullptr;

extern "C" JNIEXPORT jboolean JNICALL
Java_com_jarvis_sandbox_LocalLlmNative_nativeLoad(JNIEnv * env, jobject, jstring path, jint, jint) {
    const char * rawPath = env->GetStringUTFChars(path, nullptr);
    if (!rawPath) return JNI_FALSE;
    std::lock_guard<std::mutex> lock(g_mutex);
    if (g_model) { llama_model_free(g_model); g_model = nullptr; }
    llama_backend_init();
    llama_model_params params = llama_model_default_params();
    params.n_gpu_layers = 0;
    g_model = llama_model_load_from_file(rawPath, params);
    env->ReleaseStringUTFChars(path, rawPath);
    if (!g_model) { LOGE("Unable to load GGUF model"); return JNI_FALSE; }
    return JNI_TRUE;
}

extern "C" JNIEXPORT jstring JNICALL
Java_com_jarvis_sandbox_LocalLlmNative_nativeGenerate(JNIEnv * env, jobject, jstring prompt, jint contextSize, jint threads, jint maxTokens) {
    const char * rawPrompt = env->GetStringUTFChars(prompt, nullptr);
    if (!rawPrompt) return env->NewStringUTF("Prompt encoding failed.");
    std::string userText(rawPrompt);
    env->ReleaseStringUTFChars(prompt, rawPrompt);
    std::lock_guard<std::mutex> lock(g_mutex);
    if (!g_model) return env->NewStringUTF("No GGUF model is loaded.");
    llama_context_params cp = llama_context_default_params();
    cp.n_ctx = static_cast<uint32_t>(std::clamp(contextSize, 512, 8192));
    cp.n_batch = std::min<uint32_t>(cp.n_ctx, 512);
    cp.n_threads = std::clamp(threads, 1, 8);
    cp.n_threads_batch = cp.n_threads;
    llama_context * ctx = llama_init_from_model(g_model, cp);
    if (!ctx) return env->NewStringUTF("Could not allocate inference context. Reduce context size or use a smaller model.");
    std::string formatted;
    const char * tmpl = llama_model_chat_template(g_model);
    if (tmpl) {
        llama_chat_message message = {"user", userText.c_str()};
        int needed = llama_chat_apply_template(tmpl, &message, 1, true, nullptr, 0);
        if (needed > 0) {
            std::vector<char> buffer(static_cast<size_t>(needed) + 1);
            int written = llama_chat_apply_template(tmpl, &message, 1, true, buffer.data(), static_cast<int>(buffer.size()));
            if (written > 0) formatted.assign(buffer.data(), static_cast<size_t>(written));
        }
    }
    if (formatted.empty()) formatted = "User: " + userText + "\nAssistant:";
    int tokenCount = -llama_tokenize(llama_model_get_vocab(g_model), formatted.c_str(), static_cast<int32_t>(formatted.size()), nullptr, 0, true, true);
    if (tokenCount <= 0 || tokenCount > static_cast<int>(cp.n_ctx) - 8) {
        llama_free(ctx);
        return env->NewStringUTF("Prompt is too long for the selected context.");
    }
    std::vector<llama_token> tokens(static_cast<size_t>(tokenCount));
    tokenCount = llama_tokenize(llama_model_get_vocab(g_model), formatted.c_str(), static_cast<int32_t>(formatted.size()), tokens.data(), static_cast<int32_t>(tokens.size()), true, true);
    if (tokenCount < 0) { llama_free(ctx); return env->NewStringUTF("Prompt tokenization failed."); }
    tokens.resize(static_cast<size_t>(tokenCount));
    llama_batch batch = llama_batch_get_one(tokens.data(), static_cast<int32_t>(tokens.size()));
    if (llama_decode(ctx, batch) != 0) { llama_free(ctx); return env->NewStringUTF("Prompt evaluation failed. Try a smaller context or model."); }
    llama_sampler * sampler = llama_sampler_init_greedy();
    std::string output;
    std::vector<char> piece(512);
    for (int i = 0; i < std::clamp(maxTokens, 16, 1024); ++i) {
        llama_token token = llama_sampler_sample(sampler, ctx, -1);
        if (llama_vocab_is_eog(llama_model_get_vocab(g_model), token)) break;
        int n = llama_token_to_piece(llama_model_get_vocab(g_model), token, piece.data(), static_cast<int>(piece.size()), 0, true);
        if (n > 0) output.append(piece.data(), static_cast<size_t>(n));
        else if (n < 0) {
            piece.resize(static_cast<size_t>(-n));
            n = llama_token_to_piece(llama_model_get_vocab(g_model), token, piece.data(), static_cast<int>(piece.size()), 0, true);
            if (n > 0) output.append(piece.data(), static_cast<size_t>(n));
        }
        batch = llama_batch_get_one(&token, 1);
        if (llama_decode(ctx, batch) != 0) break;
    }
    llama_sampler_free(sampler);
    llama_free(ctx);
    return env->NewStringUTF(output.c_str());
}

extern "C" JNIEXPORT void JNICALL
Java_com_jarvis_sandbox_LocalLlmNative_nativeUnload(JNIEnv *, jobject) {
    std::lock_guard<std::mutex> lock(g_mutex);
    if (g_model) { llama_model_free(g_model); g_model = nullptr; }
}
