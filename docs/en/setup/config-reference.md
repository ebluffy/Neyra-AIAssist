# `server/config.yaml` reference

`server/config.yaml` holds only the short root runtime config for the core (assistant, paths, pointers to layers).

## Key sections

- `assistant` — `name`, `persona_path` / `appearance_path` (persona pack), `system_prompt` fallback
- `paths.data_dir` — runtime data root (default `server/data` from repo root; override `NEYRA_DATA_DIR`)
- `agent.fast_path` — regex allowlist for home commands (off by default; publishes `home.*`; multi-client e2e → Stage 3+)
- `agent.brain.mode` — `auto` (brain only for tools/native vision/Deep Think), `off` (brain only for explicit Deep Think and native vision, no tool-intent) or `always` (every turn). Default `auto`.
- `agent.conversation_mode` in `server/config/agent.yaml` — global talk style: `default` (unchanged persona), `brief`, `detailed`, `technical`, or `no_jokes`. Missing means `default`; unknown values and incorrect types are rejected.
- Layer files under `server/config/` — defaults: `server/config/*.example.yaml`; full keys: `python server/scripts/regen_config_keys_md.py` from the repo root (prints to stdout):
  - `llm.yaml` — per-role **`talk_model`**, **`brain_model`**, **`memory_model`**, **`vision_model`** with **`provider`**; providers under **`llm.providers.<name>`**. No top-level `BACKEND` / `openrouter:` / `vision:`.
  - `memory.yaml`, `voice.yaml`, `agent.yaml`, `modules.yaml`, `runtime.yaml`

## Moved out of the root file

- `discord` → `server/modules/discord/config.yaml`
- `api`, `dashboard` → `server/config/server.yaml` (sections `api:` and `dashboard:`)
- Other plugin settings → `server/modules/<id>/config.yaml`

## Do not store in YAML

- API keys and tokens. Use `server/.env`.

## Plugin generation and background diary

Optional `llm.coder_model: {provider: aihope, model: your-model}` in
`config/llm.yaml` selects PluginBuilder's model. Omission uses brain_model and
its provider; a coder block without provider inherits brain's provider.
Endpoint, headers and credentials use the common provider resolver, without
an implicit OpenRouter route. File changes require restart.

`memory.diary_after_turn: true` schedules one diary entry per completed exchange,
replacing deprecated, ignored `llm.async_reflection.*` and emotional_layer diary
options. Their duplicate schedulers are removed. emotional_layer.enabled and
ltm_emotion_* still control optional LTM tone metadata. Process history and SQLite
diary context are owner/channel scoped. Legacy persona_in_brain and
persona_brain_max_chars are ignored: persona belongs to talk. Gateways that
support streamed usage can opt in with
`llm.providers.<name>.capabilities.supports_stream_usage: true`.

If the gateway has no `/v1/responses`, set
`llm.providers.<name>.capabilities.supports_responses: false`. Talk then uses
`/chat/completions`, persona warmup does not start, and `GET /v1/llm/sessions`
reports `warmup_state: unsupported`. A manual warmup answers 409
`responses_unsupported`. The default is `true`. The strings `"false"`/`"no"`/`0`
also mean false; unrecognized values are ignored with a warning.

The OpenCode CLI provider is enabled with `kind: cli`, `cli: opencode`,
`experimental: true`, and `cli_path` to a verified version. Keep the binary in
`<paths.data_dir>/cli-runtime/provider-runtimes/opencode/<platform>/<version>`:
OpenBot manages its own `provider-runtimes` and may remove that copy on update.
The core runs it in `bwrap`, strips tools from the request, and passes vision-lane images through
`opencode run -f`. Reasoning is set per role with
`llm.<role>_model.thinking_effort: "off"|low|medium|high|max`; `off`/`on` are
YAML 1.1 booleans, so quote `off`. OpenCode takes the variant in the model id
(`provider/model#variant`); DeepSeek exposes low/high/max,
so `medium` defaults to `high` and `off`/`default` add no variant. Override with
`llm.providers.<name>.variants`. Brain on CLI has no tools: with
`mcp_client.llm_tool_calls` or `desktop_agent.enabled` the core refuses to start
until brain uses another provider.

The LLM queue is global: `llm.max_concurrent_requests` (1–8, default 6) is how
many talk/brain/vision calls run at once (CLI and HTTP); `llm.queue_timeout_seconds` (1–120, default 15)
is how long a turn waits for a free slot. One user occupies at most one slot; the
queue is capped at 200 turns, and waiting longer than the timeout returns the
public `provider_busy` error. Background memory/reflection calls use a `bg:` bucket in the same pool with a
60 s timeout. They occupy the same slots: when the pool is full, a turn waits
or gets `provider_busy`, and memory writes are retried with backoff. Metrics (`active`, `queued`, `oldest_wait_seconds`) are exposed by
`/v1/llm/activity`.

## Changing the conversation mode

Set `agent.conversation_mode` in `server/config/agent.yaml` and restart, or apply it without restarting using an admin Bearer/dashboard session and `POST /v1/config/update`:

```json
{"updates": {"agent.conversation_mode": "technical"}}
```

The API persists the setting to `config/agent.yaml` and exposes it through `GET /v1/config/runtime`. Each turn snapshots its mode: updates affect subsequent turns, preserving the mode of an in-flight reply and its retries. No LLM rebind is needed. The dashboard selector is under Settings → Speech → Conversation mode → Save (currently Russian labels).

The hint applies to chat, streaming, context-overflow retries, and anti-repeat rewrites. It overrides persona style without changing brain/tools or memory rules. Full-lyrics output overrides brevity. This is model guidance, not a guarantee of wording; `llm.talk_model.reply_max_tokens` still limits the visible reply, so increase it explicitly for long detailed replies. For Responses, `max_output_tokens` is that cap plus `llm.talk_model.output_token_headroom` (default 2048), so reasoning and a plan do not spend the reply. `llm.talk_model.max_output_tokens` is an absolute ceiling. First-token retries share `llm.talk_model.turn_timeout_seconds`, which defaults to `timeout_seconds`.
