<p align="center">
  <img src="https://github.com/user-attachments/assets/31038275-88c1-4a37-85c8-a493c906eef5" alt="职镜 RoleLens Logo" height="58" />
  &nbsp;&nbsp;
  <img src="https://github.com/user-attachments/assets/b0cde9d1-52d1-4d3a-81e9-05874730a4ed" alt="职镜" height="44" />
</p>

<h1 align="center">职镜 RoleLens</h1>

<p align="center">
  <strong>面向求职者的开源 AI 岗位匹配、简历脱敏诊断与模拟面试助手</strong>
</p>

<p align="center">
  简体中文 | <a href="./README_EN.md">English</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-0.115+-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/React-18%20%2B%20TypeScript-61DAFB?style=flat-square&logo=react&logoColor=black" alt="React 18 + TypeScript" />
  <img src="https://img.shields.io/badge/PostgreSQL%2016-pgvector-4169E1?style=flat-square&logo=postgresql&logoColor=white" alt="PostgreSQL 16 + pgvector" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-00C48C?style=flat-square" alt="MIT License" /></a>
  <a href="http://47.110.32.97"><img src="https://img.shields.io/badge/Live%20Demo-%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-059669?style=flat-square" alt="Live Demo" /></a>
</p>

<p align="center">
  <a href="http://47.110.32.97"><strong>🚀 立即在线体验：http://47.110.32.97</strong></a><br />
  <sub>当前为公网 HTTP 体验环境，内置简历敏感信息本地自动脱敏（姓名、手机、邮箱与住址不发送给外部大模型）</sub>
</p>

<p align="center">
  <img src="https://github.com/user-attachments/assets/cafb88f8-48a4-43fc-9c0b-6eed46a6cb6e" alt="职镜 RoleLens 核心流程演示" width="900" />
</p>

---

## 核心功能预览

<table>
  <tr>
    <td width="33%" align="center">
      <strong>混合检索与可解释匹配</strong><br /><br />
      <img src="https://github.com/user-attachments/assets/59efb57f-615b-4aac-b183-356d84991641" alt="岗位推荐与原文匹配依据" width="100%" /><br />
      <sub>三维评分拆解、硬性条件三态核对与 JD 原文证据高亮</sub>
    </td>
    <td width="33%" align="center">
      <strong>AI Copilot 流式副驾驶</strong><br /><br />
      <img src="https://github.com/user-attachments/assets/61f1dce8-163c-4bb9-8fe0-f4daf05186f8" alt="AI Copilot 流式对话界面" width="100%" /><br />
      <sub>SSE 流式诊断、定向改写、共性短板分析与自荐信生成</sub>
    </td>
    <td width="33%" align="center">
      <strong>真实大厂校招面试题库</strong><br /><br />
      <img src="https://github.com/user-attachments/assets/a3b36648-f4d1-4e0b-bae2-2407956846ac" alt="真实大厂面试题库" width="100%" /><br />
      <sub>覆盖 10 家头部企业 44 道精选真题与 3 轮模拟追问</sub>
    </td>
  </tr>
</table>

---

## 为什么选择职镜 RoleLens？（五大工程亮点）

| 维度 | 核心设计与工程收益 |
| :--- | :--- |
| **🔒 简历自动脱敏** | 解析 PDF / DOCX / 粘贴文本时，本地正则与规则层先行剥离姓名、手机号、邮箱、身份证号与精确住址；投递名片仅在浏览器端回填邮件落款，**隐私字段绝不进入模型上下文或向量库**。 |
| **🧊 冷热路径物理分离** | 在线主站彻底移除常驻爬虫、定时调度与同步抽取；数据生产交由外部无状态 `worker/`（本地或 GitHub Actions）执行，经 `HMAC-SHA256` 签名批量幂等推送，**2C2G 零后台任务抖动**。 |
| **⚡ 应用层推理优化** | `bm25s` + `pgvector` 1024 维 RRF 混合检索 + `Qwen/Qwen3-Reranker-8B` 精排（超时自动优雅降级 RRF）；有界 `rec_cache` 加速二次访问；Copilot 对齐静态前缀以利 **Prefix Caching** 并限制历史滑动窗口。 |
| **🪶 2C2G 极致内存控制** | 单进程 `FastAPI` (`--workers 1`) + `PostgreSQL 16` 内存调优（`shared_buffers=192MB`、`max_connections=30`）+ 预构建前端静态托管，**2,058 岗位全量规模下三容器常驻仅 ~443–468 MiB**。 |
| **🎯 真实面经与模拟追问** | 聚合多校官方校招网与公开平台（覆盖 10 大专业分类、零 CS 偏置），内置 10 家企业 44 道精选校招真题，支持 3 轮上下文连续追问与 STAR 答题骨架生成。 |

---

## 系统架构（冷热分离）

```mermaid
flowchart TB
    subgraph OFFLINE["离线无状态 Worker 层（本地 / GitHub Actions）"]
        W1["多源合规采集（高校校招 / 央国企 / 大厂 / 公开源）"]
        W2["块级清洗与不可变分块（空文本短路降本）"]
        W3["qwen3.7-plus 结构化抽取 + EvidenceVerifier 原文核验"]
        W4["Qwen/Qwen3-Embedding-8B（1024 维向量）"]
        W1 --> W2 --> W3 --> W4
    end

    subgraph ONLINE["在线 2C2G 服务层（阿里云 ECS）"]
        FE["React 18 + Vite 静态产物"]
        NGX["Nginx（静态托管 + SSE 零缓冲反代）"]
        API["FastAPI 单进程（--workers 1）"]
        ING["HMAC-SHA256 签名接收与幂等入库"]
        DB["PostgreSQL 16 + pgvector（1024-d）"]
        BM25["bm25s 全文检索索引（2.9 MB 落盘）"]
        RRF["混合召回 + RRF 融合"]
        RRK["Qwen/Qwen3-Reranker-8B（超时自动降级 RRF）"]
        CACHE["有界 rec_cache 推荐缓存"]
        CP["Copilot SSE 流式对话（Prefix Caching + 历史滑动窗口）"]

        FE --> NGX --> API
        API --> ING --> DB
        API --> DB
        API --> BM25
        DB --> RRF
        BM25 --> RRF
        RRF --> RRK --> CACHE
        API --> CP
    end

    W4 -- "POST /internal/ingest/jobs（HMAC-SHA256 + Timestamp + Nonce）" --> ING
```

---

## 2C2G 线上实测 Benchmark

> **测试规格**：阿里云杭州 ECS（**2 vCPU / 1.7 GiB 物理内存 / 4.0 GiB Swap**，Ubuntu 24.04.5 LTS），部署 `Nginx` + 单进程 `FastAPI` + `PostgreSQL 16 (pgvector)`。数据规模为 **2,058 条真实多源岗位**（22 个渠道、10 大分类、2,054 条 `Qwen/Qwen3-Embedding-8B` 1024 维向量）与 **44 道精选面试真题**。所有延迟均为外部客户端经公网 HTTP 实测（含公网 RTT）。

| 评测维度 | 测试场景 | 实测结果 |
| :--- | :--- | :--- |
| **容器与整机内存水位** | 2,058 岗 + 全量 `bm25s` 索引（2.9 MB）加载后 | `nginx` **3.1 MiB** / `backend` **248–267 MiB** / `postgres` **192–199 MiB**（合计 **443–468 MiB**；整机可用 **858–860 MiB**，Swap 稳定 **85 MiB**） |
| **冷机基线水位** | 45 岗首轮入库基线 | 三容器合计 **422–440 MiB**（整机可用 **> 900 MiB**，Swap 稳定 **81 MiB**） |
| **核心只读接口延迟**（含公网 RTT） | `GET /api/jobs?page=1&page_size=20` | P50 **97.52 ms** / P95 **111.10 ms** |
| | `GET /api/jobs?page=1&page_size=20&category=tech_rd` | P50 **161.19 ms** / P95 **309.05 ms** |
| | `GET /api/meta/waterline` | P50 **205.49 ms** / P95 **308.66 ms** |
| | `GET /api/companies/interviews/overview` | P50 **193.15 ms** / P95 **310.71 ms**（P95 均 < 350 ms） |
| **混合检索与 `rec_cache` 加速**（2,058 岗全量召回） | 冷启动（含 `Qwen3-Reranker-8B` 精排 1708 ms，无降级） | 服务端 **2636 ms** / 端到端 **2851.56 ms** |
| | 命中 `rec_cache`（3 次均值） | 服务端 **2 ms**（降幅 **99.92%**，**1318×**）/ 端到端 **99.11 ms**（降幅 **96.5%**，**28.77×**） |
| **45 岗基线对比** | 冷启动 vs 命中缓存 | 服务端 **2373 ms → 1 ms**（**99.96%**）；端到端 **2505.58 ms → 212.74 ms**（**11.78×**）— 岗位规模扩大 45 倍冷启动仅增 11% |
| **Copilot SSE 流式对话** | 连续 3 轮同会话问答（TTFT / E2E） | 首字延迟 **1.40–1.45 s**（均值 **1.42 s**）/ 平均端到端 **5.30 s** |
| **离线自动化测试基线** | `pytest tests backend/tests -q` | **122 passed, 0 failed** |

---

## 5 分钟一键 Quickstart

### 前置依赖
- Docker & Docker Compose v2+
- Node.js 18+（仅用于启动本地前端开发服务器）

### 启动步骤

```bash
# 1. 克隆仓库并准备环境变量模板
git clone https://github.com/Wind-ljh/RoleLens.git
cd RoleLens
cp .env.example .env
# 编辑 .env，填入外部 LLM_API_KEY / EMBEDDING_API_KEY / RERANKER_API_KEY，并替换内部随机强密钥

# 2. 启动 PostgreSQL 16 (pgvector) 与 FastAPI 后端（容器启动时自动执行 alembic upgrade head）
docker compose up -d --build

# 3. 导入精选真实校招面试种子题（幂等，44 道真题 / 10 家企业）
docker compose exec backend python -m backend.scripts.seed_interview_questions

# 4. 安装依赖并启动前端开发服务器，浏览器访问 http://localhost:5173
npm install --prefix frontend && npm run dev --prefix frontend
```

<details>
<summary><strong>进阶运维与 GitHub Actions 定时 Worker 配置（点击展开）</strong></summary>

#### 1. 手动运行外部无状态 Worker 推送岗位
```bash
# 离线全链路自检（Mock 模型，零 API 消耗）
python -m worker.run_batch --source swu --limit 3 --provider mock --dry-run

# 真实多源采集 + 结构化抽取 + 1024 维向量化 + HMAC-SHA256 签名推送
python -m worker.run_batch --source all --live-scrape --extractor llm --provider openai \
  --endpoint http://your-host/internal/ingest/jobs
```

#### 2. 配置 GitHub Actions 每日自动增量采集（`.github/workflows/ingest.yml`）
工作流默认于每日 **06:00 CST（`cron: "0 22 * * *"`）** 触发，也支持手动 `workflow_dispatch`。在仓库 **Settings → Secrets and variables → Actions** 中配置：

- **必填**：`INGEST_API_URL`、`INGEST_HMAC_SECRET`
- **启用 LLM 抽取与向量化时必填**：`LLM_BASE_URL`、`LLM_API_KEY`、`EMBEDDING_BASE_URL`、`EMBEDDING_API_KEY`、`EMBEDDING_MODEL`（如 `Qwen/Qwen3-Embedding-8B`）

#### 3. 2C2G 生产部署建议
- 在前端本地或 CI 预构建 `frontend/dist`，由 Nginx 托管静态资源并为 `/api/copilot/` 关闭响应缓冲（`proxy_buffering off`）以支持 SSE 流式输出；
- 生产环境使用 `uvicorn --workers 1`，PostgreSQL 建议配置 `shared_buffers=192MB`、`max_connections=30`，并启用 `4G Swap`；
- 绑定域名并开启 HTTPS 后，请将生产 `.env` 中的 `AUTH_COOKIE_SECURE` 设为 `true` 并更新 `CORS_ORIGINS`。

#### 4. 相关文档
- 唯一架构真相源：[docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md)
- 接口边界与契约规范：[docs/PHASE4_5_SPEC.md](./docs/PHASE4_5_SPEC.md)
- 向量模型评测报告：[docs/EMBEDDING_EVAL_REPORT.md](./docs/EMBEDDING_EVAL_REPORT.md)

</details>

---

## 开源协议与免责声明

- 本项目基于 **[MIT License](./LICENSE)** 开源。
- **采集与使用免责声明**：本项目中涉及的岗位与校招数据采集模块仅用于**技术学习、公开招聘信息聚合展示与学术研究**，严格遵循克制的访问频率控制并保留原始来源链接；不存储或传播非公开隐私数据，也不替代各用人单位与高校官方渠道。如相关平台或权益方认为内容涉及权益问题，请通过 Issue 联系，我们将在第一时间配合处理或下架。
