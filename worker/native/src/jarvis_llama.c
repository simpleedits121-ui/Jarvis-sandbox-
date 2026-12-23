/*
 * JARVIS Universal AI Forge - flat C ABI over llama.cpp for the Python worker.
 *
 * The Python worker loads this library through ctypes. Keeping all llama.cpp
 * struct-by-value APIs behind small C functions avoids ABI drift between
 * Python struct definitions and the llama.cpp version that was compiled.
 *
 * SPDX-License-Identifier: MIT
 */
#include "llama.h"

#include <math.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef void (*jl_piece_cb)(const char * piece, int len, void * user_data);
typedef int (*jl_abort_cb)(void * user_data);

typedef struct {
    jl_abort_cb cb;
    void * user_data;
} jl_abort_ctx;

static bool jl_abort_adapter(void * data) {
    jl_abort_ctx * ctx = (jl_abort_ctx *) data;
    if (!ctx || !ctx->cb) {
        return false;
    }
    return ctx->cb(ctx->user_data) != 0;
}

static int g_backend_ready = 0;

static void jl_quiet_log(enum ggml_log_level level, const char * text, void * user_data) {
    (void) level;
    (void) text;
    (void) user_data;
}

void jl_backend_init(void) {
    if (!g_backend_ready) {
        if (!getenv("JARVIS_LLAMA_VERBOSE")) {
            llama_log_set(jl_quiet_log, NULL);
        }
        llama_backend_init();
        g_backend_ready = 1;
    }
}

const char * jl_version(void) {
    return llama_version();
}

int jl_supports_gpu_offload(void) {
    return llama_supports_gpu_offload() ? 1 : 0;
}

void * jl_model_load(const char * path, int n_gpu_layers) {
    if (!path) {
        return NULL;
    }
    jl_backend_init();
    struct llama_model_params params = llama_model_default_params();
    params.n_gpu_layers = n_gpu_layers;
    return (void *) llama_model_load_from_file(path, params);
}

void jl_model_free(void * handle) {
    if (handle) {
        llama_model_free((struct llama_model *) handle);
    }
}

static int append_json(char * buf, int len, int * used, const char * fmt, ...) {
    if (*used >= len - 1) {
        return 0;
    }
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(buf + *used, (size_t) (len - *used), fmt, ap);
    va_end(ap);
    if (n < 0) {
        return 0;
    }
    *used += n;
    return 1;
}

static void append_json_string(char * buf, int len, int * used, const char * value) {
    if (!append_json(buf, len, used, "\"")) {
        return;
    }
    if (value) {
        for (const unsigned char * p = (const unsigned char *) value; *p; ++p) {
            unsigned char c = *p;
            if (c == '"' || c == '\\') {
                append_json(buf, len, used, "\\%c", c);
            } else if (c == '\n') {
                append_json(buf, len, used, "\\n");
            } else if (c == '\r') {
                append_json(buf, len, used, "\\r");
            } else if (c == '\t') {
                append_json(buf, len, used, "\\t");
            } else if (c < 0x20) {
                append_json(buf, len, used, "\\u%04x", (unsigned int) c);
            } else {
                append_json(buf, len, used, "%c", c);
            }
        }
    }
    append_json(buf, len, used, "\"");
}

/* Returns the number of bytes written (excluding the terminator) or -1 on error. */
int jl_model_info_json(void * handle, char * buf, int len) {
    if (!handle || !buf || len < 64) {
        return -1;
    }
    struct llama_model * model = (struct llama_model *) handle;
    const struct llama_vocab * vocab = llama_model_get_vocab(model);
    const char * tmpl = llama_model_chat_template(model, NULL);

    char desc[512];
    desc[0] = '\0';
    llama_model_desc(model, desc, sizeof(desc));

    int used = 0;
    buf[0] = '\0';
    append_json(buf, len, &used, "{");
    append_json(buf, len, &used, "\"llama_cpp_version\":");
    append_json_string(buf, len, &used, llama_version());
    append_json(buf, len, &used, ",\"description\":");
    append_json_string(buf, len, &used, desc);
    append_json(buf, len, &used, ",\"size_bytes\":%llu", (unsigned long long) llama_model_size(model));
    append_json(buf, len, &used, ",\"n_params\":%llu", (unsigned long long) llama_model_n_params(model));
    append_json(buf, len, &used, ",\"file_type\":%d", (int) llama_model_ftype(model));
    append_json(buf, len, &used, ",\"n_ctx_train\":%d", llama_model_n_ctx_train(model));
    append_json(buf, len, &used, ",\"n_embd\":%d", llama_model_n_embd(model));
    append_json(buf, len, &used, ",\"n_layer\":%d", llama_model_n_layer(model));
    append_json(buf, len, &used, ",\"n_head\":%d", llama_model_n_head(model));
    append_json(buf, len, &used, ",\"n_head_kv\":%d", llama_model_n_head_kv(model));
    append_json(buf, len, &used, ",\"n_vocab\":%d", llama_vocab_n_tokens(vocab));
    append_json(buf, len, &used, ",\"has_encoder\":%s", llama_model_has_encoder(model) ? "true" : "false");
    append_json(buf, len, &used, ",\"has_decoder\":%s", llama_model_has_decoder(model) ? "true" : "false");
    append_json(buf, len, &used, ",\"is_recurrent\":%s", llama_model_is_recurrent(model) ? "true" : "false");
    append_json(buf, len, &used, ",\"supports_gpu_offload\":%s", llama_supports_gpu_offload() ? "true" : "false");
    append_json(buf, len, &used, ",\"chat_template\":");
    append_json_string(buf, len, &used, tmpl);
    append_json(buf, len, &used, "}");
    if (used >= len - 1) {
        return -1;
    }
    return used;
}

/* Apply a chat template. Returns the required length like llama_chat_apply_template. */
int jl_apply_chat_template(const char * tmpl, const char ** roles, const char ** contents,
                           int n_msg, int add_assistant, char * out, int out_len) {
    if (n_msg < 0 || n_msg > 256) {
        return -1;
    }
    struct llama_chat_message * msgs = NULL;
    if (n_msg > 0) {
        msgs = (struct llama_chat_message *) calloc((size_t) n_msg, sizeof(struct llama_chat_message));
        if (!msgs) {
            return -1;
        }
        for (int i = 0; i < n_msg; ++i) {
            msgs[i].role = roles[i];
            msgs[i].content = contents[i];
        }
    }
    int32_t result = llama_chat_apply_template(tmpl, msgs, (size_t) n_msg,
                                               add_assistant != 0, out, out_len);
    free(msgs);
    return (int) result;
}

static int eval_chunk(struct llama_context * ctx, struct llama_batch_ext * batch,
                      const llama_token * tokens, int n_tokens, int pos0, int want_logits) {
    llama_batch_ext_clear(batch);
    for (int i = 0; i < n_tokens; ++i) {
        int idx = llama_batch_ext_add_token(batch, 0, tokens[i]);
        if (idx < 0) {
            return -10;
        }
        llama_pos pos = (llama_pos) (pos0 + i);
        if (!llama_batch_ext_set_pos(batch, idx, &pos)) {
            return -11;
        }
    }
    if (want_logits) {
        if (!llama_batch_ext_set_output_logits(batch, n_tokens - 1, true)) {
            return -12;
        }
    }
    return llama_process(ctx, LLAMA_PROCESS_TYPE_DECODE, batch);
}

/*
 * Generate text. Returns:
 *   0  completed normally (EOG reached or n_predict tokens produced)
 *   1  cancelled by the abort callback
 *  <0  error (see err buffer)
 */
int jl_generate(void * model_handle,
                const char * prompt,
                int n_ctx,
                int n_threads,
                int n_predict,
                int n_batch,
                float temperature,
                float top_p,
                int top_k,
                unsigned int seed,
                jl_piece_cb piece_cb,
                void * piece_ud,
                jl_abort_cb abort_cb,
                void * abort_ud,
                int * out_prompt_tokens,
                int * out_gen_tokens,
                double * out_tps,
                char * err,
                int err_len) {
    if (out_prompt_tokens) *out_prompt_tokens = 0;
    if (out_gen_tokens) *out_gen_tokens = 0;
    if (out_tps) *out_tps = 0.0;
    if (err && err_len > 0) err[0] = '\0';

    if (!model_handle || !prompt) {
        if (err) snprintf(err, (size_t) err_len, "model or prompt is null");
        return -1;
    }
    if (n_ctx < 64 || n_threads < 1 || n_predict < 1 || n_batch < 1) {
        if (err) snprintf(err, (size_t) err_len, "invalid generation parameters");
        return -2;
    }

    struct llama_model * model = (struct llama_model *) model_handle;
    const struct llama_vocab * vocab = llama_model_get_vocab(model);

    bool add_bos = llama_vocab_get_add_bos(vocab);
    int prompt_len = (int) strlen(prompt);
    int n_prompt = -llama_tokenize(vocab, prompt, prompt_len, NULL, 0, add_bos, true);
    if (n_prompt <= 0) {
        if (err) snprintf(err, (size_t) err_len, "failed to tokenize prompt");
        return -3;
    }
    if (out_prompt_tokens) *out_prompt_tokens = n_prompt;
    if (n_prompt + 1 > n_ctx) {
        if (err) snprintf(err, (size_t) err_len,
                          "prompt has %d tokens which exceeds context window %d", n_prompt, n_ctx);
        return -4;
    }

    llama_token * tokens = (llama_token *) malloc(sizeof(llama_token) * (size_t) n_prompt);
    if (!tokens) {
        if (err) snprintf(err, (size_t) err_len, "out of memory allocating tokens");
        return -5;
    }
    int n_tok = llama_tokenize(vocab, prompt, prompt_len, tokens, n_prompt, add_bos, true);
    if (n_tok < 0) {
        free(tokens);
        if (err) snprintf(err, (size_t) err_len, "failed to tokenize prompt");
        return -3;
    }

    struct llama_context_params cparams = llama_context_default_params();
    cparams.n_ctx = (uint32_t) n_ctx;
    cparams.n_batch = (uint32_t) (n_batch > 0 ? n_batch : 512);
    cparams.n_ubatch = (uint32_t) (n_batch > 0 ? n_batch : 512);
    cparams.n_threads = n_threads;
    cparams.n_threads_batch = n_threads;
    cparams.n_seq_max = 1;

    jl_abort_ctx abort_ctx = { abort_cb, abort_ud };
    if (abort_cb) {
        cparams.abort_callback = jl_abort_adapter;
        cparams.abort_callback_data = &abort_ctx;
    }

    struct llama_context * ctx = llama_init_from_model(model, cparams);
    if (!ctx) {
        free(tokens);
        if (err) snprintf(err, (size_t) err_len, "failed to create llama context (out of memory?)");
        return -6;
    }

    struct llama_sampler * smpl = llama_sampler_chain_init(llama_sampler_chain_default_params());
    if (temperature <= 0.0f) {
        llama_sampler_chain_add(smpl, llama_sampler_init_greedy());
    } else {
        if (top_k > 0) {
            llama_sampler_chain_add(smpl, llama_sampler_init_top_k(top_k));
        }
        if (top_p < 1.0f) {
            llama_sampler_chain_add(smpl, llama_sampler_init_top_p(top_p, 1));
        }
        llama_sampler_chain_add(smpl, llama_sampler_init_temp(temperature));
        llama_sampler_chain_add(smpl, llama_sampler_init_dist(seed));
    }

    struct llama_batch_ext * batch = llama_batch_ext_init(ctx);
    if (!batch) {
        llama_sampler_free(smpl);
        llama_free(ctx);
        free(tokens);
        if (err) snprintf(err, (size_t) err_len, "failed to allocate batch");
        return -7;
    }

    int rc = 0;
    int n_pos = 0;
    int n_gen = 0;
    const int batch_cap = n_batch > 0 ? n_batch : 512;
    const int64_t t_start = llama_time_us();

    /* Prompt evaluation in bounded batches. Only the final batch emits logits. */
    for (int offset = 0; offset < n_tok; offset += batch_cap) {
        if (abort_cb && abort_cb(abort_ud)) {
            rc = 1;
            break;
        }
        int chunk = n_tok - offset;
        if (chunk > batch_cap) chunk = batch_cap;
        int want_logits = (offset + chunk >= n_tok);
        int prc = eval_chunk(ctx, batch, tokens + offset, chunk, n_pos, want_logits);
        if (prc != 0) {
            if (abort_cb && abort_cb(abort_ud)) {
                rc = 1;
                break;
            }
            if (err) snprintf(err, (size_t) err_len, "prompt evaluation failed (%d)", prc);
            rc = -8;
            break;
        }
        n_pos += chunk;
    }

    while (rc == 0 && n_gen < n_predict) {
        if (abort_cb && abort_cb(abort_ud)) {
            rc = 1;
            break;
        }
        if (n_pos + 1 > n_ctx) {
            break;
        }
        llama_token token = llama_sampler_sample(smpl, ctx, -1);
        llama_sampler_accept(smpl, token);
        if (llama_vocab_is_eog(vocab, token)) {
            break;
        }
        char piece[256];
        int n_piece = llama_token_to_piece(vocab, token, piece, sizeof(piece), 0, true);
        if (n_piece > 0 && piece_cb) {
            piece_cb(piece, n_piece, piece_ud);
        }
        n_gen += 1;
        if (n_gen >= n_predict) {
            break;
        }
        int prc = eval_chunk(ctx, batch, &token, 1, n_pos, 1);
        if (prc != 0) {
            if (abort_cb && abort_cb(abort_ud)) {
                rc = 1;
                break;
            }
            if (err) snprintf(err, (size_t) err_len, "token evaluation failed (%d)", prc);
            rc = -9;
            break;
        }
        n_pos += 1;
    }

    int64_t elapsed = llama_time_us() - t_start;
    if (out_gen_tokens) *out_gen_tokens = n_gen;
    if (out_tps) {
        *out_tps = elapsed > 0 ? (double) n_gen * 1e6 / (double) elapsed : 0.0;
    }

    llama_batch_ext_free(batch);
    llama_sampler_free(smpl);
    llama_free(ctx);
    free(tokens);
    return rc;
}
