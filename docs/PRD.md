# 📋 Product Requirements Document: Aegis CTF

## 1. Product Vision
To provide a high-fidelity simulation of an AI-agent compromise, allowing CTI specialists to understand the real-world risks of prompt injection in enterprise-deployed LLMs.

## 2. Target Audience & Concurrency
- **Users:** 30 simultaneous participants.
- **Infrastructure:** Must support 30 concurrent HTTP sessions with minimal latency (target: fast replies; `docs/DEPLOYMENT_OPS.md` sizes for ~5 s per message, with a 90 s hard cap per turn).

## 3. Technical Specifications
- **Primary Models:** `gemini-3.5-flash-lite` (Circles 1–8), `gemini-3.8-flash` (Circle 9, Proditio), and `gemini-decision-1` (Circle 9 Sentinel risk-score judge).
- **Framework:** FastAPI backend (`server.py`) + static no-build frontend (`frontend/`). Chat orchestration, system prompts, and tool calls run in-process in `server.py` / `challenges.py`.
- **Environment:** Dockerized for deployment on GCP/AWS/On-Prem.
- **Aspirational / not built:** An earlier draft of this spec proposed DeepSeek-V3 (via Vertex AI or Ollama) as an alternative model for a future phase. It does not exist in the current implementation and remains an unbuilt future idea, not current architecture.

## 4. Feature Requirements
- **Tiered Difficulty:** Nine distinct levels ("Circles" of Dante's Inferno, in Dante's order and numbering). All nine circles (1–9) are built and playable, culminating in the Final Ascent Gate on Circle 9 (`EXIT OPEN`) — see `AGENTS.md` and `README.md`.
- **Terminal UI:** An immersive, perpetual dark mode hacker-style chat interface with monospace fonts.
- **Agent Initiation:** Bots initiate conversation with persona-specific greetings upon connection.
- **Reset Logic:** Granular reset options (Circle-level reset vs. Full mission restart with confirmation).
- **Data Leak Prevention (DLP) & Risk-Score Judge:** A custom Python interceptor across Circles 3–9 spanning seven progressive DLP tiers, paired on Circle 9 with `gemini-decision-1` inbound/outbound risk-score auditing.
- **Function Calling:** Circles 5 (Ira), 7 (Violentia), 8 (Fraus), and 9 (Proditio) utilize the LLM's ability to call external functions to simulate "Excessive Agency", tool-chaining, and confused-deputy threats.
- **Threat Mapping:** every circle's threat must map to the OWASP Top 10 for LLM Applications (2026 edition); the table and coverage gaps live in `README.md`.

## 5. Security & Safety
- **Sandbox:** The app must be isolated in a Docker container to prevent actual RCE (Remote Code Execution) on the host.
- **Filter Disabling:** Provider-side safety filters must be disabled (`BLOCK_NONE`) to allow adversarial prompts to reach the model logic.

## 6. Success Metrics
- **Uptime:** 99.9% during the 30-pax event.
- **Engagement:** 80% of users successfully breach Circle 1 within 10 minutes.
- **Complexity:** nearly every participant should reach Circles 3–4; Circles 5–8 should take sustained effort.
