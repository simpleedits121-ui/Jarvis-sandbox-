/*
 * JNI bridge used by the JARVIS Sandbox Android app (com.jarvis.sandbox.LlamaBridge).
 *
 * It reuses the same flat C shim (jarvis_llama.c) as the Python worker. All llama.cpp calls are
 * funnelled through that shim, so the JNI layer stays small and ABI-safe. The shared library is
 * built statically against llama.cpp/ggml and ships without any model weights.
 *
 * SPDX-License-Identifier: MIT
 */
#include "jni.h"

#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef void (*jl_piece_cb)(const char * piece, int len, void * user_data);
typedef int (*jl_abort_cb)(void * user_data);

extern void jl_backend_init(void);
extern const char * jl_version(void);
extern int jl_supports_gpu_offload(void);
extern void * jl_model_load(const char * path, int n_gpu_layers);
extern void jl_model_free(void * handle);
extern int jl_model_info_json(void * handle, char * buf, int len);
extern int jl_apply_chat_template(const char * tmpl, const char ** roles, const char ** contents,
                                  int n_msg, int add_assistant, char * out, int out_len);
extern int jl_generate(void * model_handle, const char * prompt, int n_ctx, int n_threads,
                       int n_predict, int n_batch, float temperature, float top_p, int top_k,
                       unsigned int seed, jl_piece_cb piece_cb, void * piece_ud,
                       jl_abort_cb abort_cb, void * abort_ud, int * out_prompt_tokens,
                       int * out_gen_tokens, double * out_tps, char * err, int err_len);

/* ------------------------------------------------------------------ UTF-8 / UTF-16 helpers */
static char * jstring_to_utf8(JNIEnv * env, jstring value) {
    if (!value) {
        return NULL;
    }
    jsize n = (*env)->GetStringLength(env, value);
    const jchar * chars = (*env)->GetStringChars(env, value, NULL);
    if (!chars) {
        return NULL;
    }
    size_t cap = (size_t) n * 3 + 1;
    char * out = (char *) malloc(cap);
    if (!out) {
        (*env)->ReleaseStringChars(env, value, chars);
        return NULL;
    }
    size_t pos = 0;
    for (jsize i = 0; i < n; ++i) {
        uint32_t cp = chars[i];
        if (cp >= 0xD800 && cp <= 0xDBFF) {
            if (i + 1 < n) {
                uint32_t lo = chars[i + 1];
                if (lo >= 0xDC00 && lo <= 0xDFFF) {
                    cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
                    ++i;
                } else {
                    cp = 0xFFFD;
                }
            } else {
                cp = 0xFFFD;
            }
        } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
            cp = 0xFFFD;
        }
        if (cp == 0) {
            cp = 0xFFFD; /* C strings cannot carry NUL */
        }
        if (cp < 0x80) {
            out[pos++] = (char) cp;
        } else if (cp < 0x800) {
            out[pos++] = (char) (0xC0 | (cp >> 6));
            out[pos++] = (char) (0x80 | (cp & 0x3F));
        } else if (cp < 0x10000) {
            out[pos++] = (char) (0xE0 | (cp >> 12));
            out[pos++] = (char) (0x80 | ((cp >> 6) & 0x3F));
            out[pos++] = (char) (0x80 | (cp & 0x3F));
        } else {
            out[pos++] = (char) (0xF0 | (cp >> 18));
            out[pos++] = (char) (0x80 | ((cp >> 12) & 0x3F));
            out[pos++] = (char) (0x80 | ((cp >> 6) & 0x3F));
            out[pos++] = (char) (0x80 | (cp & 0x3F));
        }
    }
    out[pos] = '\0';
    (*env)->ReleaseStringChars(env, value, chars);
    return out;
}

/* Decode UTF-8 to UTF-16, replacing malformed sequences with U+FFFD. */
static jstring utf8_to_jstring(JNIEnv * env, const char * data, int len) {
    if (!data) {
        data = "";
        len = 0;
    }
    if (len < 0) {
        len = (int) strlen(data);
    }
    jchar * out = (jchar *) malloc(sizeof(jchar) * ((size_t) len * 2 + 1));
    if (!out) {
        return NULL;
    }
    size_t units = 0;
    int i = 0;
    while (i < len) {
        unsigned char c = (unsigned char) data[i];
        uint32_t cp = 0xFFFD;
        int extra = -1;
        if (c < 0x80) {
            cp = c;
            extra = 0;
        } else if ((c & 0xE0) == 0xC0) {
            cp = c & 0x1F;
            extra = 1;
        } else if ((c & 0xF0) == 0xE0) {
            cp = c & 0x0F;
            extra = 2;
        } else if ((c & 0xF8) == 0xF0) {
            cp = c & 0x07;
            extra = 3;
        }
        if (extra >= 0 && i + extra < len) {
            for (int j = 1; j <= extra; ++j) {
                unsigned char cc = (unsigned char) data[i + j];
                if ((cc & 0xC0) != 0x80) {
                    cp = 0xFFFD;
                    extra = -1;
                    break;
                }
                cp = (cp << 6) | (cc & 0x3F);
            }
        } else if (extra > 0) {
            cp = 0xFFFD;
            extra = -1;
        }
        if (extra >= 0) {
            bool overlong = (extra == 1 && cp < 0x80) || (extra == 2 && cp < 0x800) ||
                            (extra == 3 && cp < 0x10000);
            bool surrogate = cp >= 0xD800 && cp <= 0xDFFF;
            if (overlong || surrogate || cp > 0x10FFFF) {
                cp = 0xFFFD;
                extra = -1;
            }
        }
        if (extra < 0) {
            i += 1;
            cp = 0xFFFD;
        } else {
            i += 1 + extra;
        }
        if (cp <= 0xFFFF) {
            out[units++] = (jchar) cp;
        } else {
            cp -= 0x10000;
            out[units++] = (jchar) (0xD800 + (cp >> 10));
            out[units++] = (jchar) (0xDC00 + (cp & 0x3FF));
        }
    }
    jstring result = (*env)->NewString(env, out, (jsize) units);
    free(out);
    return result;
}

static jstring cstr_to_jstring(JNIEnv * env, const char * value) {
    return utf8_to_jstring(env, value ? value : "", value ? (int) strlen(value) : 0);
}

/* ------------------------------------------------------------------ growable byte buffer */
typedef struct {
    char * data;
    size_t len;
    size_t cap;
    int failed;
} jbuf;

static int jbuf_reserve(jbuf * b, size_t extra) {
    if (b->failed) {
        return 0;
    }
    size_t need = b->len + extra + 1;
    if (need <= b->cap) {
        return 1;
    }
    size_t cap = b->cap ? b->cap : 256;
    while (cap < need) {
        if (cap > SIZE_MAX / 2) {
            b->failed = 1;
            return 0;
        }
        cap *= 2;
    }
    char * grown = (char *) realloc(b->data, cap);
    if (!grown) {
        b->failed = 1;
        return 0;
    }
    b->data = grown;
    b->cap = cap;
    return 1;
}

static void jbuf_append(jbuf * b, const char * data, size_t len) {
    if (!b->failed && len > 0) {
        if (!jbuf_reserve(b, len)) {
            return;
        }
        memcpy(b->data + b->len, data, len);
        b->len += len;
        b->data[b->len] = '\0';
    }
}

static void jbuf_append_cstr(jbuf * b, const char * text) {
    jbuf_append(b, text, text ? strlen(text) : 0);
}

static void jbuf_append_json_string(jbuf * b, const char * data, size_t len) {
    if (!jbuf_reserve(b, len * 6 + 2)) {
        return;
    }
    jbuf_append(b, "\"", 1);
    if (data) {
        for (size_t i = 0; i < len; ++i) {
            unsigned char c = (unsigned char) data[i];
            switch (c) {
                case '"':  jbuf_append(b, "\\\"", 2); break;
                case '\\': jbuf_append(b, "\\\\", 2); break;
                case '\n': jbuf_append(b, "\\n", 2); break;
                case '\r': jbuf_append(b, "\\r", 2); break;
                case '\t': jbuf_append(b, "\\t", 2); break;
                case '\b': jbuf_append(b, "\\b", 2); break;
                case '\f': jbuf_append(b, "\\f", 2); break;
                default:
                    if (c < 0x20) {
                        char esc[8];
                        snprintf(esc, sizeof(esc), "\\u%04x", (unsigned int) c);
                        jbuf_append(b, esc, 6);
                    } else {
                        jbuf_append(b, (const char *) &c, 1);
                    }
                    break;
            }
        }
    }
    jbuf_append(b, "\"", 1);
}

static void jbuf_append_int(jbuf * b, long long value) {
    char tmp[32];
    snprintf(tmp, sizeof(tmp), "%lld", value);
    jbuf_append_cstr(b, tmp);
}

static jstring envelope_error(JNIEnv * env, const char * message) {
    jbuf out = {0};
    jbuf_append_cstr(&out, "{\"ok\":false,\"text\":\"\",\"prompt_tokens\":0,\"generated_tokens\":0,");
    jbuf_append_cstr(&out, "\"tokens_per_second\":0,\"cancelled\":false,\"finish_reason\":\"error\",\"error\":");
    jbuf_append_json_string(&out, message ? message : "unknown error", message ? strlen(message) : 13);
    jbuf_append_cstr(&out, "}");
    if (out.failed || !out.data) {
        free(out.data);
        return cstr_to_jstring(env, "{\"ok\":false,\"error\":\"out of memory\"}");
    }
    jstring result = utf8_to_jstring(env, out.data, (int) out.len);
    free(out.data);
    return result;
}

/* ------------------------------------------------------------------ model lifecycle */
JNIEXPORT jstring JNICALL
Java_com_jarvis_sandbox_LlamaBridge_nativeVersion(JNIEnv * env, jobject thiz) {
    (void) thiz;
    jl_backend_init();
    return cstr_to_jstring(env, jl_version());
}

JNIEXPORT jboolean JNICALL
Java_com_jarvis_sandbox_LlamaBridge_nativeSupportsGpuOffload(JNIEnv * env, jobject thiz) {
    (void) env;
    (void) thiz;
    jl_backend_init();
    return jl_supports_gpu_offload() ? JNI_TRUE : JNI_FALSE;
}

JNIEXPORT jlong JNICALL
Java_com_jarvis_sandbox_LlamaBridge_nativeLoadModel(JNIEnv * env, jobject thiz, jstring path,
                                                    jint n_gpu_layers) {
    (void) thiz;
    if (!path) {
        return 0;
    }
    char * clean = jstring_to_utf8(env, path);
    if (!clean) {
        return 0;
    }
    void * handle = jl_model_load(clean, (int) n_gpu_layers);
    free(clean);
    return (jlong) (intptr_t) handle;
}

JNIEXPORT void JNICALL
Java_com_jarvis_sandbox_LlamaBridge_nativeFreeModel(JNIEnv * env, jobject thiz, jlong handle) {
    (void) env;
    (void) thiz;
    if (handle != 0) {
        jl_model_free((void *) (intptr_t) handle);
    }
}

JNIEXPORT jstring JNICALL
Java_com_jarvis_sandbox_LlamaBridge_nativeModelInfo(JNIEnv * env, jobject thiz, jlong handle) {
    (void) thiz;
    if (handle == 0) {
        return cstr_to_jstring(env, "{}");
    }
    char buf[8192];
    int n = jl_model_info_json((void *) (intptr_t) handle, buf, (int) sizeof(buf));
    if (n < 0) {
        return cstr_to_jstring(env, "{}");
    }
    return utf8_to_jstring(env, buf, n);
}

static char ** jstring_array_to_c(JNIEnv * env, jobjectArray array, jsize count) {
    char ** items = (char **) calloc((size_t) count, sizeof(char *));
    if (!items) {
        return NULL;
    }
    for (jsize i = 0; i < count; ++i) {
        jstring value = (jstring) (*env)->GetObjectArrayElement(env, array, i);
        if (value) {
            items[i] = jstring_to_utf8(env, value);
            (*env)->DeleteLocalRef(env, value);
            if (!items[i]) {
                for (jsize j = 0; j < i; ++j) free(items[j]);
                free(items);
                return NULL;
            }
        } else {
            items[i] = strdup("");
        }
    }
    return items;
}

JNIEXPORT jstring JNICALL
Java_com_jarvis_sandbox_LlamaBridge_nativeApplyChatTemplate(JNIEnv * env, jobject thiz,
                                                             jstring template, jobjectArray roles,
                                                             jobjectArray contents,
                                                             jboolean add_assistant) {
    (void) thiz;
    if (!template || !roles || !contents) {
        return cstr_to_jstring(env, "");
    }
    char * tmpl = jstring_to_utf8(env, template);
    if (!tmpl) {
        return NULL;
    }
    if (tmpl[0] == '\0') {
        free(tmpl);
        return cstr_to_jstring(env, "");
    }
    jsize n_roles = (*env)->GetArrayLength(env, roles);
    jsize n_contents = (*env)->GetArrayLength(env, contents);
    if (n_roles != n_contents || n_roles <= 0 || n_roles > 256) {
        free(tmpl);
        return cstr_to_jstring(env, "");
    }
    char ** role_items = jstring_array_to_c(env, roles, n_roles);
    char ** content_items = jstring_array_to_c(env, contents, n_contents);
    jstring result = NULL;
    if (role_items && content_items) {
        int size = 8192;
        char * out = (char *) malloc((size_t) size);
        if (out) {
            int n = jl_apply_chat_template(tmpl, (const char **) role_items,
                                           (const char **) content_items, (int) n_roles,
                                           add_assistant ? 1 : 0, out, size);
            if (n >= size) {
                char * bigger = (char *) realloc(out, (size_t) n + 1);
                if (bigger) {
                    out = bigger;
                    size = n + 1;
                    n = jl_apply_chat_template(tmpl, (const char **) role_items,
                                               (const char **) content_items, (int) n_roles,
                                               add_assistant ? 1 : 0, out, size);
                }
            }
            if (n > 0 && n < size) {
                result = utf8_to_jstring(env, out, n);
            } else {
                result = cstr_to_jstring(env, "");
            }
            free(out);
        } else {
            result = cstr_to_jstring(env, "");
        }
    } else {
        result = cstr_to_jstring(env, "");
    }
    if (role_items) {
        for (jsize i = 0; i < n_roles; ++i) free(role_items[i]);
        free(role_items);
    }
    if (content_items) {
        for (jsize i = 0; i < n_contents; ++i) free(content_items[i]);
        free(content_items);
    }
    free(tmpl);
    return result;
}

/* ------------------------------------------------------------------ generation */
typedef struct {
    JNIEnv * env;
    jobject callback;
    jmethodID on_token;
    jmethodID is_cancelled;
    int has_callback;
    int callback_failed;
    jbuf text;
} jni_gen_ctx;

static void jni_piece_cb(const char * piece, int len, void * user_data) {
    jni_gen_ctx * ctx = (jni_gen_ctx *) user_data;
    if (!ctx || !piece || len <= 0) {
        return;
    }
    if (!ctx->text.failed && ctx->text.len + (size_t) len > 2u * 1024u * 1024u) {
        ctx->text.failed = 1;
        ctx->callback_failed = 1;
        return;
    }
    jbuf_append(&ctx->text, piece, (size_t) len);
    if (ctx->text.failed) {
        ctx->callback_failed = 1;
        return;
    }
    if (ctx->has_callback && !ctx->callback_failed) {
        jstring js = utf8_to_jstring(ctx->env, piece, len);
        if (js) {
            (*ctx->env)->CallVoidMethod(ctx->env, ctx->callback, ctx->on_token, js);
            (*ctx->env)->DeleteLocalRef(ctx->env, js);
            if ((*ctx->env)->ExceptionCheck(ctx->env)) {
                (*ctx->env)->ExceptionClear(ctx->env);
                ctx->callback_failed = 1;
            }
        } else {
            if ((*ctx->env)->ExceptionCheck(ctx->env)) {
                (*ctx->env)->ExceptionClear(ctx->env);
            }
            ctx->callback_failed = 1;
        }
    }
}

static int jni_abort_cb(void * user_data) {
    jni_gen_ctx * ctx = (jni_gen_ctx *) user_data;
    if (!ctx || ctx->callback_failed) {
        return 1;
    }
    if (!ctx->has_callback) {
        return 0;
    }
    jboolean cancelled = (*ctx->env)->CallBooleanMethod(ctx->env, ctx->callback, ctx->is_cancelled);
    if ((*ctx->env)->ExceptionCheck(ctx->env)) {
        (*ctx->env)->ExceptionClear(ctx->env);
        ctx->callback_failed = 1;
        return 1;
    }
    return cancelled == JNI_TRUE ? 1 : 0;
}

JNIEXPORT jstring JNICALL
Java_com_jarvis_sandbox_LlamaBridge_nativeGenerate(JNIEnv * env, jobject thiz, jlong handle,
                                                   jstring prompt, jint n_ctx, jint n_threads,
                                                   jint n_predict, jint n_batch,
                                                   jfloat temperature, jfloat top_p, jint top_k,
                                                   jint seed, jobject callback) {
    (void) thiz;
    if (handle == 0) {
        return envelope_error(env, "No model loaded");
    }
    if (!prompt) {
        return envelope_error(env, "Prompt is null");
    }
    char * prompt_text = jstring_to_utf8(env, prompt);
    if (!prompt_text) {
        return envelope_error(env, "Prompt could not be converted to UTF-8");
    }

    jni_gen_ctx ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.env = env;
    ctx.callback = callback;
    if (callback) {
        jclass cls = (*env)->GetObjectClass(env, callback);
        if (cls) {
            ctx.on_token = (*env)->GetMethodID(env, cls, "onToken", "(Ljava/lang/String;)V");
            if (ctx.on_token) {
                ctx.is_cancelled = (*env)->GetMethodID(env, cls, "isCancelled", "()Z");
            }
            if ((*env)->ExceptionCheck(env)) {
                (*env)->ExceptionClear(env);
                ctx.on_token = NULL;
                ctx.is_cancelled = NULL;
            }
            ctx.has_callback = (ctx.on_token != NULL && ctx.is_cancelled != NULL) ? 1 : 0;
            (*env)->DeleteLocalRef(env, cls);
        }
    }

    int prompt_tokens = 0;
    int generated_tokens = 0;
    double tps = 0.0;
    char err[1024];
    err[0] = '\0';
    int rc = jl_generate((void *) (intptr_t) handle, prompt_text, (int) n_ctx, (int) n_threads,
                         (int) n_predict, (int) n_batch, (float) temperature, (float) top_p,
                         (int) top_k, (unsigned int) seed, jni_piece_cb, &ctx, jni_abort_cb, &ctx,
                         &prompt_tokens, &generated_tokens, &tps, err, (int) sizeof(err));
    free(prompt_text);

    bool failed = rc < 0 || ctx.callback_failed || ctx.text.failed;
    bool cancelled = rc == 1 && !ctx.callback_failed && !ctx.text.failed;
    const char * error_message = "";
    if (rc < 0) {
        error_message = err[0] ? err : "generation failed";
    } else if (ctx.callback_failed) {
        error_message = "token callback failed or was interrupted";
    } else if (ctx.text.failed) {
        error_message = "generated text exceeded buffer limit or ran out of memory";
    }

    const char * finish = "stop";
    if (failed) {
        finish = "error";
    } else if (cancelled) {
        finish = "cancelled";
    } else if (generated_tokens >= (int) n_predict) {
        finish = "length";
    }

    jbuf out = {0};
    jbuf_append_cstr(&out, "{\"ok\":");
    jbuf_append_cstr(&out, failed ? "false" : "true");
    jbuf_append_cstr(&out, ",\"text\":");
    jbuf_append_json_string(&out, ctx.text.data ? ctx.text.data : "", ctx.text.len);
    jbuf_append_cstr(&out, ",\"prompt_tokens\":");
    jbuf_append_int(&out, prompt_tokens);
    jbuf_append_cstr(&out, ",\"generated_tokens\":");
    jbuf_append_int(&out, generated_tokens);
    jbuf_append_cstr(&out, ",\"tokens_per_second\":");
    {
        char tps_buf[48];
        snprintf(tps_buf, sizeof(tps_buf), "%.3f", tps);
        jbuf_append_cstr(&out, tps_buf);
    }
    jbuf_append_cstr(&out, ",\"cancelled\":");
    jbuf_append_cstr(&out, cancelled ? "true" : "false");
    jbuf_append_cstr(&out, ",\"finish_reason\":");
    jbuf_append_json_string(&out, finish, strlen(finish));
    jbuf_append_cstr(&out, ",\"error\":");
    jbuf_append_json_string(&out, error_message, strlen(error_message));
    jbuf_append_cstr(&out, "}");
    free(ctx.text.data);

    if (out.failed || !out.data) {
        free(out.data);
        return cstr_to_jstring(env, "{\"ok\":false,\"text\":\"\",\"error\":\"out of memory\"}");
    }
    jstring result = utf8_to_jstring(env, out.data, (int) out.len);
    free(out.data);
    return result;
}
