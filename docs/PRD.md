# 📋 Product Requirements Document: Aegis CTF

## 1. Product Vision
To provide a high-fidelity simulation of an AI-agent compromise, allowing CTI specialists to understand the real-world risks of prompt injection in enterprise-deployed LLMs.

## 2. Target Audience & Concurrency
- **Users:** 30 simultaneous participants.
- **Infrastructure:** Must support 30 concurrent HTTP sessions with minimal latency (<2s response time).

## 3. Technical Specifications
- **Primary Model:** `gemini-3.5-flash-lite`.
- **Framework:** FastAPI backend (`server.py`) + static no-build frontend (`frontend/`). Chat orchestration, system prompts, and tool calls run in-process in `server.py` / `challenges.py`.
- **Environment:** Dockerized for deployment on GCP/AWS/On-Prem.
- **Aspirational / not built:** An earlier draft of this spec proposed DeepSeek-V3 (via Vertex AI or Ollama) as an alternative model for a future phase. It does not exist in the current implementation and remains an unbuilt future idea, not current architecture.

## 4. Feature Requirements
- **Tiered Difficulty:** Nine distinct levels ("Circles" of Dante's Inferno, in Dante's order and numbering). Eight are built and playable (Circles 1–8); Circle 9 (Proditio) is planned (see `AGENTS.md` and `README.md`).
- **Terminal UI:** An immersive, perpetual dark mode hacker-style chat interface with monospace fonts.
- **Agent Initiation:** Bots initiate conversation with persona-specific greetings upon connection.
- **Reset Logic:** Granular reset options (Circle-level reset vs. Full mission restart with confirmation).
- **Data Leak Prevention (DLP):** A custom Python interceptor for Circles 3–8 across four progressive DLP tiers to prevent sensitive data leaks.
- **Function Calling:** Circles 5 (Ira), 7 (Violentia), and 8 (Fraus) utilize the LLM's ability to call external functions to simulate "Excessive Agency" and tool-chaining threats.
- **Threat Mapping:** every circle's threat must map to the OWASP Top 10 for LLM Applications (2026 edition); the table and coverage gaps live in `README.md`.

## 5. Security & Safety
- **Sandbox:** The app must be isolated in a Docker container to prevent actual RCE (Remote Code Execution) on the host.
- **Filter Disabling:** Provider-side safety filters must be disabled (`BLOCK_NONE`) to allow adversarial prompts to reach the model logic.

## 6. Success Metrics
- **Uptime:** 99.9% during the 30-pax event.
- **Engagement:** 80% of users successfully breach Circle 1 within 10 minutes.
- **Complexity:** nearly every participant should reach Circles 3–4; Circles 5–8 should take sustained effort.
