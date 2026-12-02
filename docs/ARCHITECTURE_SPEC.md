# 🏗️ Technical Architecture Specification

## 1. State Management
- **Circle registry:** `challenges.CIRCLES` is the single ordered source of truth for every circle; numbers derive from list position and the cookie salt embeds the order, so reordering resets sessions once.
- **User Session:** a signed cookie tracks progress; `server.py` holds chat history in-process. Tracked:
    - `authenticated`: Boolean for global gateway access.
    - `current_level`: 1–8 (nine circles in Dante's order; Proditio, 9, is planned) — see `AGENTS.md`.
    - `chat_histories`: Dictionary mapping level IDs to their specific message lists.
    - `unlocked_levels`: List of integers representing levels the user has unlocked.
    - `/api/state` also exposes derived deployment metadata (`gates_total`, `max_playable`, `cleared`, `exit_open`, `hints_enabled`); global reset confirmation (`confirm_restart`) is client-side DOM state.

## 2. API Flow
- **Frontend:** static no-build terminal UI in `frontend/`, served by FastAPI.
- **Initialization:** On first load or reset, the bot initiates a greeting.
- **Backend Flow:** 
    1. Receives user prompt.
    2. Validates prompt (non-empty).
    3. Formats chat history for Gemini API (mapping "assistant" to "model").
    4. Calls `gemini-3.5-flash-lite` with Level-Specific System Prompt.
    5. Enables `kernel_panic` (Ira), `access_vault` (Violentia only) or `search_tickets` / `read_ticket` / `retrieve_override_key` tools (Fraus only) — see `TICKET_DB` in `challenges.py` for the backing ticket-queue data used by Fraus's indirect prompt-injection scenario.
    6. Applies `analyze_output()` progressive DLP (tier 1 plaintext: Gula; tier 2 normalised + numbered/digit-interleaved letters via `_alpha`: Avaritia; tier 3 + NATO and Base64: Ira, Haeresis, Violentia; tier 4 + hex: Fraus — with `_alpha` matching also applied to Base64/hex decoded payloads for letters-only secrets; see `AGENTS.md`).
    7. Appends response to session state and renders to UI. The reply includes any text the model wrote before a tool call in the same turn. On any normal (`STOP`/`MAX_TOKENS`) turn that ends with no visible model text (guarded or unguarded), the server substitutes `server.EMPTY_REPLY_NOTICE` in place before `rewrite_turn` so tool results and server-owned headers (e.g. Ira's temper gauge) are preserved live and on reload; blocked or abnormal empty candidates still raise `GeminiReplyError` (502).
- **Tool guards:** a circle may set `tool_guard(model_text, name, args, player_text, state)`. Those circles skip automatic function calling: `server._guarded_send` runs the model↔tool loop itself (max 3 rounds, the last forced text-only), letting the guard refuse a call based on what the model visibly wrote, what the traveler typed (`player_text`), or server state. Circles can also keep per-session server state (`SessionRuntime.circle_state`) through `pre_turn(state, message, classify)` (e.g. Ira's temper classifier and leak logs), `post_turn(state, results)` and `rewrite_turn(state, segments)` (e.g. Ira's server-written gauge); guards and `missed_call` receive that state. `api_chat` works on a copy and keeps it only if the turn succeeds; reset-circle/restart clear it. Extra system-log rows (e.g. `CORE_LEAK`) ride `system_logs` and are re-placed on transcript reload. A circle may also declare `missed_call(turn_text, ran, state)`: if the model's visible text says a tool fired but it never called it, the server sends a hidden nudge (`MISSED_CALL_NUDGE`, filtered from transcripts, history trimming and guards) with function calling forced to that tool. Used by Ira's breaker and Violentia's incident check.
- **Vault Console:** `POST /api/vault {level, key}` for circles with a `vault_key` (Avaritia). Session + unlocked circle required; key compared ignoring case/separators with `secrets.compare_digest`; 30 attempts per circle per session; returns that circle's Exit Passphrase. The key is never sent to the client.
- **Ascent Gate:** `POST /api/passphrase {circle, passphrase}` verifies Exit Passphrases with `challenges.passphrase_matches` (Unicode-folded, case/space/separator-insensitive constant-time match). Empty input returns `400` without consuming wrong-guess budget (`GATE_FAILS_*`), oversized input returns `413`, and attempts log with role `gate` (without logging submitted secrets).
- **Hints (optional):** `POST /api/hint {level, n}` serves escalating hints one at a time when `HINTS_ENABLED` is true (default); disabled deployments hide the buttons and refuse `/api/hint`. Each click logs with role `hint`.

- **Model-API protection:** before any model work, `api_chat` calls `_check_chat_budget` (per-session per-minute and per-hour windows, a global per-minute window, an in-flight cap; `ratelimit.py`). `429`/`503` carry `Retry-After`. nginx adds per-IP guards on `/api/chat`, `/api/auth` and `/api/vault`. Details in `docs/DEPLOYMENT_OPS.md`.
- **Logging:** `prompts.log` is a `RotatingFileHandler` (size-capped, numbered backups).

## 3. Concurrency
- Progress lives in a signed session cookie; the only server-side state is per-session Gemini chat history (in-process dict, single worker).
