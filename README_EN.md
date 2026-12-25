<p align="center">
  <img src="https://github.com/user-attachments/assets/31038275-88c1-4a37-85c8-a493c906eef5" alt="RoleLens Logo" height="58" />
  &nbsp;&nbsp;
  <img src="https://github.com/user-attachments/assets/b0cde9d1-52d1-4d3a-81e9-05874730a4ed" alt="职镜" height="44" />
</p>

<h1 align="center">RoleLens (职镜)</h1>

<p align="center">
  <strong>Open-source AI Job Matching, Privacy-First Resume Diagnostics &amp; Mock Interview Copilot</strong>
</p>

<p align="center">
  <a href="./README.md">简体中文</a> | English
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/React-18%20%2B%20TypeScript-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React 18 + TypeScript" />
  <img src="https://img.shields.io/badge/PostgreSQL%2016-pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL 16 + pgvector" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-00C48C?style=flat-square" alt="MIT License" /></a>
  <a href="http://47.110.32.97"><img src="https://img.shields.io/badge/Live%20Demo-Try%20Now-059669?style=flat-square" alt="Live Demo" /></a>
</p>

<p align="center">
  <a href="http://47.110.32.97"><strong>🚀 Live Demo: http://47.110.32.97</strong></a><br />
  <sub>Public HTTP trial environment with built-in local PII redaction (names, phones, emails, and addresses are stripped before calling external LLMs)</sub>
</p>

<p align="center">
  <img src="https://github.com/user-attachments/assets/cafb88f8-48a4-43fc-9c0b-6eed46a6cb6e" alt="RoleLens end-to-end demo" width="900" />
</p>

---

## Core Feature Preview

<table>
  <tr>
    <td width="33%" align="center">
      <strong>Hybrid Search &amp; Explainable Matching</strong><br /><br />
      <img src="https://github.com/user-attachments/assets/59efb57f-615b-4aac-b183-356d84991641" alt="Job recommendations and match evidence drawer" width="100%" /><br />
      <sub>3-dimension score breakdown, eligibility gates, and verbatim JD evidence highlights</sub>
    </td>
    <td width="33%" align="center">
      <strong>Streaming AI Copilot</strong><br /><br />
      <img src="https://github.com/user-attachments/assets/61f1dce8-163c-4bb9-8fe0-f4daf05186f8" alt="Streaming AI Copilot drawer" width="100%" /><br />
      <sub>Real-time SSE diagnostics, resume tailoring, skill-gap analysis, and cover letters</sub>
    </td>
    <td width="33%" align="center">
      <strong>Curated Campus Interview Bank</strong><br /><br />
      <img src="https://github.com/user-attachments/assets/a3b36648-f4d1-4e0b-bae2-2407956846ac" alt="Company interview question bank" width="100%" /><br />
      <sub>44 curated real questions across 10 leading tech companies &amp; 3-round mock interviews</sub>
    </td>
  </tr>
</table>

---

## 5 Engineering Highlights

| Pillar | Design &amp; Engineering Benefit |
| :--- | :--- |
| **🔒 Local Resume PII Redaction** | Names, phone numbers, emails, IDs, and addresses are stripped locally upon PDF/DOCX/text parsing. Delivery contact cards are rehydrated strictly in the browser—**sensitive data never enters LLM prompts or vector indexes**. |
| **🧊 Cold / Hot Path Separation** | Zero background scrapers, schedulers, or synchronous extraction on the production host. An external stateless `worker/` (local or GitHub Actions) pushes verified records and 1024-d embeddings via `HMAC-SHA256` signed batches. |
| **⚡ Application-Layer Inference Optimization** | `bm25s` + `pgvector` 1024-d RRF hybrid retrieval with `Qwen/Qwen3-Reranker-8B` (graceful RRF fallback on timeout), bounded `rec_cache`, and Copilot static prefix alignment for **Prefix Caching** with bounded sliding history. |
| **🪶 Ultra-Lean 2C2G Footprint** | Single-worker `FastAPI` (`--workers 1`), tuned `PostgreSQL 16` (`shared_buffers=192MB`, `max_connections=30`), and pre-built static frontend served by Nginx—**total resident container RAM stays ~443–468 MiB with 2,058 live jobs**. |
| **🎯 Grounded Interview Prep** | Multi-major coverage across 10 job categories (zero CS bias), 44 curated campus interview questions from 10 top companies, 3-round contextual follow-up mock interviews, and STAR answer frameworks. |

---

## System Architecture

```mermaid
flowchart TB
    subgraph OFFLINE["Offline Stateless Worker Plane (Local / GitHub Actions)"]
        W1["Multi-Source Scrapers (Universities / SOEs / Tech / Public Feeds)"]
        W2["Block-Aware Cleaning & Immutable Chunking (Empty-Text Short-Circuit)"]
        W3["qwen3.7-plus Structured Extraction + EvidenceVerifier"]
        W4["Qwen/Qwen3-Embedding-8B (1024-d Vectors)"]
        W1 --> W2 --> W3 --> W4
    end

    subgraph ONLINE["Online 2C2G Serving Plane (Alibaba Cloud ECS)"]
        FE["React 18 + Vite Static Bundle"]
        NGX["Nginx (Static Assets + Unbuffered SSE Proxy)"]
        API["FastAPI Single Worker (--workers 1)"]
        ING["HMAC-SHA256 Verified Idempotent Ingest"]
        DB["PostgreSQL 16 + pgvector (1024-d)"]
        BM25["bm25s Lexical Index (2.9 MB on Disk)"]
        RRF["Hybrid Recall + RRF Fusion"]
        RRK["Qwen/Qwen3-Reranker-8B (Timeout Fallback to RRF)"]
        CACHE["Bounded rec_cache"]
        CP["Copilot SSE Streaming (Prefix Caching + Sliding Window)"]

        FE --> NGX --> API
        API --> ING --> DB
        API --> DB
        API --> BM25
        DB --> RRF
        BM25 --> RRF
        RRF --> RRK --> CACHE
        API --> CP
    end

    W4 -- "POST /internal/ingest/jobs (HMAC-SHA256 + Timestamp + Nonce)" --> ING
```

---

## Real 2C2G Production Benchmark

> **Testbed**: Alibaba Cloud Hangzhou ECS (**2 vCPU / 1.7 GiB RAM / 4.0 GiB Swap**, Ubuntu 24.04.5 LTS) running `Nginx` + single-worker `FastAPI` + `PostgreSQL 16 (pgvector)`. Populated with **2,058 live real jobs** across 22 sources &amp; 10 categories (**2,054** `Qwen/Qwen3-Embedding-8B` 1024-d vectors) and **44** curated interview questions. Measured externally over public HTTP (including client RTT).

| Benchmark Dimension | Scenario | Measured Result |
| :--- | :--- | :--- |
| **Container &amp; Host Memory** | After loading 2,058 jobs + 2.9 MB `bm25s` index | `nginx` **3.1 MiB** / `backend` **248–267 MiB** / `postgres` **192–199 MiB** (**443–468 MiB** total; **858–860 MiB** free host RAM, Swap steady at **85 MiB**) |
| **Initial 45-Job Baseline** | After initial seed ingestion | **422–440 MiB** total across 3 containers (**> 900 MiB** free host RAM, Swap **81 MiB**) |
| **Read-Path Latency** (incl. public RTT) | `GET /api/jobs?page=1&page_size=20` | P50 **97.52 ms** / P95 **111.10 ms** |
| | `GET /api/jobs?page=1&page_size=20&category=tech_rd` | P50 **161.19 ms** / P95 **309.05 ms** |
| | `GET /api/meta/waterline` | P50 **205.49 ms** / P95 **308.66 ms** |
| | `GET /api/companies/interviews/overview` | P50 **193.15 ms** / P95 **310.71 ms** (all P95 &lt; 350 ms) |
| **Hybrid Retrieval &amp; `rec_cache`** (2,058 jobs) | Cold run (incl. `Qwen3-Reranker-8B` 1708 ms, no fallback) | Server **2636 ms** / E2E **2851.56 ms** |
| | Warm `rec_cache` hit (avg of 3) | Server **2 ms** (**-99.92%**, **1318×**) / E2E **99.11 ms** (**-96.5%**, **28.77×**) |
| **45-Job Baseline Comparison** | Cold vs warm cache | Server **2373 ms → 1 ms** (**-99.96%**); E2E **2505.58 ms → 212.74 ms** (**11.78×**) — 45× corpus growth added only +11% cold latency |
| **Copilot SSE Streaming** | 3 consecutive turns on the same session | TTFT **1.40–1.45 s** (avg **1.42 s**) / E2E avg **5.30 s** |
| **Offline Automated Tests** | `pytest tests backend/tests -q` | **122 passed, 0 failed** |

---

## 5-Minute Quickstart

### Prerequisites
- Docker &amp; Docker Compose v2+
- Node.js 18+ (for local frontend dev server)

### Setup

```bash
# 1. Clone the repository and configure environment variables
git clone https://github.com/Wind-ljh/RoleLens.git
cd RoleLens
cp .env.example .env
# Edit .env with your LLM_API_KEY / EMBEDDING_API_KEY / RERANKER_API_KEY and strong random secrets

# 2. Start PostgreSQL 16 (pgvector) and FastAPI (runs `alembic upgrade head` automatically)
docker compose up -d --build

# 3. Seed curated campus interview questions (idempotent: 44 questions / 10 companies)
docker compose exec backend python -m backend.scripts.seed_interview_questions

# 4. Install dependencies and start the frontend dev server at http://localhost:5173
npm install --prefix frontend && npm run dev --prefix frontend
```

<details>
<summary><strong>Advanced Operations &amp; GitHub Actions Scheduled Worker (expand)</strong></summary>

#### 1. Run the Stateless External Worker Manually
```bash
# Offline end-to-end dry run (mock providers, zero API cost)
python -m worker.run_batch --source swu --limit 3 --provider mock --dry-run

# Live scrape + LLM extraction + 1024-d embedding + HMAC-SHA256 signed push
python -m worker.run_batch --source all --live-scrape --extractor llm --provider openai \
  --endpoint http://your-host/internal/ingest/jobs
```

#### 2. GitHub Actions Daily Incremental Ingest (`.github/workflows/ingest.yml`)
Scheduled daily at **06:00 CST (`cron: "0 22 * * *"`)** with manual `workflow_dispatch`. Add these under **Settings → Secrets and variables → Actions**:

- **Required**: `INGEST_API_URL`, `INGEST_HMAC_SECRET`
- **Required for LLM + embedding extraction**: `LLM_BASE_URL`, `LLM_API_KEY`, `EMBEDDING_BASE_URL`, `EMBEDDING_API_KEY`, `EMBEDDING_MODEL` (e.g., `Qwen/Qwen3-Embedding-8B`)

#### 3. 2C2G Production Deployment Notes
- Pre-build `frontend/dist` locally or in CI, serve via Nginx, and set `proxy_buffering off` on `/api/copilot/` for smooth SSE streaming.
- Run `uvicorn --workers 1`, tune PostgreSQL (`shared_buffers=192MB`, `max_connections=30`), and enable a `4G Swap` file.
- Switch `AUTH_COOKIE_SECURE=true` and update `CORS_ORIGINS` once a domain and HTTPS certificate are configured.

#### 4. Documentation
- Architecture source of truth: [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)
- Phase 4 &amp; 5 contracts: [docs/PHASE4_5_SPEC.md](./docs/PHASE4_5_SPEC.md)
- Embedding evaluation report: [docs/EMBEDDING_EVAL_REPORT.md](./docs/EMBEDDING_EVAL_REPORT.md)

</details>

---

## License &amp; Disclaimer

- Licensed under the **[MIT License](./LICENSE)**.
- **Disclaimer**: The scraping and aggregation pipeline in this repository is strictly intended for **educational purposes, technical learning, and academic research**. It applies conservative rate limiting, preserves original source links, and does not replace official university or employer recruitment channels. If any platform or rights holder has concerns, please open an issue and we will address or remove the affected source promptly.
