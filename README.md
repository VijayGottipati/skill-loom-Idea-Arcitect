# Minimalist Council — Skill‑Loom (Functional Intelligence)

[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
![FastAPI](https://img.shields.io/badge/FastAPI-API%20server-009688)
![SQLite](https://img.shields.io/badge/SQLite-DNA%20vault-003B57)
![License](https://img.shields.io/badge/license-MIT-green)

**One‑sentence pitch**: A full‑stack FastAPI app that turns “multi‑agent debates” into a **single‑thread functional pipeline** (“Skill‑Loom”) where each step is a **mutable skill** stored in a local SQLite “DNA Vault” and can be evolved by a Mirror loop.

---

## Table of contents

- [Overview](#overview)
- [Key features](#key-features)
- [Tech stack](#tech-stack)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Getting started](#getting-started)
- [Usage](#usage)
- [API reference (local)](#api-reference-local)
- [Skill DNA Vault (SQLite)](#skill-dna-vault-sqlite)
- [Mirror evolution](#mirror-evolution)
- [Build history & logs](#build-history--logs)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)

---

## Overview

### Why this exists
Most “agentic” systems become hard to debug because they rely on many agents talking to each other. This project pivots to **Functional Intelligence**:

- One orchestrator (Skill‑Loom) runs **sequential steps**.
- Each step is a **Skill** with its own mutable instructions (“Skill DNA”) stored in SQLite.
- A **Mirror** process can evolve skill instructions when they underperform.

### Problem it solves
- **Faster iteration**: single execution thread, explicit step boundaries.
- **Debuggability**: you can see exactly which skill failed and why.
- **Personalization**: skills can evolve toward your preferences over time.

### Target audience
- Builders prototyping “agentic” workflows who want **control and observability**.
- Developers who want **local‑first** LLM support (Ollama) with optional cloud fallbacks (Gemini/OpenAI).

---

## Key features

- **Skill‑Loom pipeline**: a single button/endpoint runs a structured sequence and produces a blueprint artifact.
- **Skill DNA Vault**: each skill’s instructions live in `agents/dna_vault.sqlite` (versioned).
- **Mirror evolution loop**:
  - Evaluates skill performance.
  - Attempts to rewrite skill instructions.
  - Uses an embedding drift‑guard (cosine similarity) to prevent prompt “persona drift”.
- **Full‑stack UI**: served from `static/` (HTML/CSS/JS) and calls the FastAPI endpoints.
- **Local logging**: emits session logs into `logs/` (no LangSmith).
- **Build history**: blueprint outputs are archived under `.build_history/`.

---

## Tech stack

| Category | Tools |
|---|---|
| Backend | FastAPI, Python |
| Web server | Uvicorn |
| Frontend | Vanilla HTML/CSS/JS (served from FastAPI `static/`) |
| Database | SQLite (Skill DNA Vault) |
| LLM provider (default) | Ollama (`LLM_PROVIDER=ollama`) |
| Optional LLM providers | Gemini (`LLM_PROVIDER=gemini`), OpenAI |
| HTTP | `httpx` |
| Vision intake | `pymupdf`, Pillow (+ llava / gemini‑flash / gpt‑4o depending on provider) |

---

## Architecture

### High‑level flow

1. UI calls the backend to run Skill‑Loom.
2. Skill‑Loom runs skills sequentially.
3. Each skill loads its “DNA” (mutable instructions) from SQLite.
4. The pipeline compiles a `PROJECT_BLUEPRINT.md`.
5. Mirror can evolve skills based on results (guarded by embeddings).

### Mermaid diagram

```mermaid
flowchart TD
  UI[static/index.html + static/app.js] -->|POST| API[/skill-loom/run/]
  API --> ORCH[Skill‑Loom Orchestrator]
  ORCH --> DNA[(SQLite DNA Vault)]
  ORCH --> LLM[LLM Provider\n(Ollama/Gemini/OpenAI)]
  ORCH --> BP[PROJECT_BLUEPRINT.md]
  BP --> ARCH[.build_history/ archive]
  ORCH -->|optional| MIRROR[/scope/evolve or /mirror/fox/evolve/]
  MIRROR --> DNA
```

---

## Repository layout

> This project intentionally keeps “source of truth” under `app/`.

- `app/`
  - `app/main.py`: FastAPI app + endpoints
  - `app/services/skill_loom.py`: Skill‑Loom orchestrator (pipeline)
  - `app/services/mirror_service.py`: Mirror evolution logic (drift guard, rewriting)
  - `app/schemas/*`: request/response schemas
  - `app/config.py`: env‑driven settings
- `static/`
  - `index.html`: UI
  - `app.js`: frontend logic calling API
  - `styles.css`: styling
- `agents/`
  - `dna_vault.sqlite`: Skill DNA vault (**not committed**)
- `logs/`: runtime logs (**not committed**)
- `.build_history/`: archived blueprints (**not committed**)

---

## Getting started

### Prerequisites
- **Python 3.11+**
- (Recommended) **virtual environment** tool
- **Ollama** (if using local models)

### 1) Clone & enter the project

```bash
git clone <your-repo-url>
cd "minimalist council"
```

### 2) Create a virtual env

```bash
python -m venv .venv
```

Activate it:

- PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

### 3) Install dependencies

```bash
pip install -r requirements.txt
```

### 4) Configure environment

Copy `.env.example` to `.env` and fill in what you need:

```bash
cp .env.example .env
```

### 5) Run the server

```bash
python -m uvicorn main:app --host 127.0.0.1 --port 8766 --reload
```

Open:
- `http://127.0.0.1:8766/`

---

## Usage

### Use the UI (recommended)
1. Start the server.
2. Open the UI in your browser.
3. Enter a prompt.
4. Click **Run Skill‑Loom (Single Thread)**.

### CLI-style API call (Skill‑Loom)

```bash
curl -X POST "http://127.0.0.1:8766/skill-loom/run" ^
  -H "Content-Type: application/json" ^
  -d "{\"session_id\":\"demo-1\",\"user_prompt\":\"build X\",\"project_name\":\"demo\",\"blueprint_version\":1,\"mode\":\"preview\"}"
```

> Tip: Use `mode="preview"` to validate wiring quickly. Use `mode="full"` to run LLM/search calls (slower).

---

## API reference (local)

### Health
- `GET /health` → `{ "status": "ok" }`

### Skill‑Loom
- `POST /skill-loom/run`
  - `mode`: `"preview"` or `"full"`
  - Output includes a blueprint and optional reports.

### Mirror (evolution)
- `POST /scope/evolve` (may be slow — full evolution pass)
- `POST /mirror/fox/evolve` (targeted evolution for Fox; used for validating the loop)

---

## Skill DNA Vault (SQLite)

### Where it lives
- `agents/dna_vault.sqlite` (ignored by git)
- Override path via env: `SQLITE_PATH`

### What’s stored
Each row stores mutable “Skill DNA”, including:
- `agent_id`
- `persona_trait` (anchor)
- `ideology` (mutable instructions)
- `version`
- `xp`

### Why it matters
The “skill prompt” is not hardcoded in code — it’s stored in SQLite. That means:
- you can evolve a skill without redeploying code
- you can version and compare skill changes
- you can run controlled experiments (A/B skill versions) later

---

## Mirror evolution

### What Mirror does
After runs, Mirror can attempt to improve skills by appending/rewriting instruction trailers.

### Drift guard (important)
Mirror is guarded by an **embedding similarity check** to avoid a skill drifting away from its intended persona.

- `scope_drift_threshold` lives in `app/config.py` (default `0.7`)
- If similarity < threshold, the update is rejected and no DNA is written

### Practical notes
- Full evolution (`/scope/evolve`) can be slow on local models.
- Targeted evolution endpoints are useful to validate the loop quickly.

---

## Build history & logs

### Blueprint output
- Latest blueprint is written to `PROJECT_BLUEPRINT.md`
- Archived copies are stored under `.build_history/` (ignored by git)

### Logs
All runtime logs go to `logs/` (ignored by git). This is the primary source for debugging:
- which session ran
- which endpoint was hit
- which pipeline step stalled

---

## Roadmap

- [x] Skill‑Loom pipeline endpoint (`/skill-loom/run`)
- [x] SQLite Skill DNA vault (`agents/dna_vault.sqlite`)
- [x] Local logs + build history archiving
- [x] Detailed “instruction trailers” for core skills (Fox/Apex/Anchor)
- [ ] Add dedicated UI for Mirror reports + “why rejected” explanations
- [ ] Add authentication + multi‑user DNA vault (optional)
- [ ] Add eval harness + regression tests for skill outputs

---

## Contributing

Contributions are welcome.

1. Fork the repo
2. Create your branch

```bash
git checkout -b feature/my-change
```

3. Make changes and run locally
4. Commit

```bash
git commit -m "Describe change"
```

5. Push and open a PR

---

## License

MIT (recommended). Add a `LICENSE` file before publishing if you want a standard OSS license.

