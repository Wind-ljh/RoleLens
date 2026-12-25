<p align="center">
  <img src="frontend/public/logo-mark.png" alt="职镜 Logo" height="52" />
  &nbsp;
  <img src="frontend/public/brand-wordmark.png" alt="职镜 RoleLens" height="44" />
</p>

# RoleLens (职镜)

**照见简历与岗位的真实匹配** — 基于大语言模型智能体的高校实习就业信息聚合与个性化推荐系统。

## 架构概览（2C2G 在线主站 + 外部无状态 Worker 推送）

系统采用**在线服务平面与离线数据生产平面物理分离**架构，彻底取消主站常驻 `APScheduler`、主站爬虫与主站同步 JD 抽取/向量化：

- **2C2G 在线主站（国内轻量应用服务器）**：仅运行 `Nginx`（HTTPS + 托管本地/CI 预构建静态产物 `frontend/dist`）、`PostgreSQL 16 + pgvector`（1024 维 HNSW）与单进程 `FastAPI`（`--workers 1`），负责接收内部签名推送、混合检索推荐（含 `BGE-Reranker` 超时优雅降级 RRF）、简历双层脱敏及受控 Copilot 交互。
- **外部无状态 Worker（`worker/`）**：独立批处理模块，无服务器端常驻调度进程，可在开发者本地、GCP CPU 实例（2027 年 2 月底前）或 GitHub Actions（2027 年 3 月起，`schedule` + `workflow_dispatch`）运行，完整执行多源采集、块级清洗分块、LangGraph 有界自修正抽取、三级确定性 `EvidenceVerifier` 与 1024 维向量化，并通过 `HMAC-SHA256` 签名接口 `POST /internal/ingest/jobs` 幂等推送入库。

核心规范文档：
- 唯一架构真相源与硬性红线：[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- Phase 4 & Phase 5 冻结边界与接口清单：[docs/PHASE4_5_SPEC.md](docs/PHASE4_5_SPEC.md)

### 目录结构

```text
jobpilot/
├── docs/
│   ├── ARCHITECTURE.md          # 唯一架构真相源（2C2G 红线、推送契约、模型分级）
│   └── PHASE4_5_SPEC.md         # Phase 4 / Phase 5 冻结实施边界与接口清单
├── config/
│   ├── skill_taxonomy.json      # 外置化岗位分类与技能词典（专业无关）
│   └── extraction_prompt.json   # 外置化 JD 结构化抽取 Prompt 模板
├── backend/
│   ├── app/
│   │   ├── api/                 # FastAPI 在线路由与内部签名推送接收端点
│   │   ├── core/                # 配置、异步数据库会话、外部模型客户端封装
│   │   ├── models/              # SQLAlchemy 2.0 通用核心表（M:N 多源关联）
│   │   ├── schemas/             # Pydantic v2 契约（物理隔离 LLM 输出与核验结果）
│   │   ├── services/            # Tech-Aware 混合检索、简历解析与脱敏服务
│   │   └── main.py              # FastAPI 主站入口
│   ├── migrations/              # Alembic 异步数据库迁移
│   └── requirements.txt         # Python 依赖清单
├── worker/                      # 外部无状态批处理模块（本地 / GCP / GitHub Actions 运行）
│   ├── scrapers/                # 多数据源合规采集适配器
│   ├── pipelines/               # 块级清洗、不可变分块、三级 EvidenceVerifier、增量检测与推送客户端
│   └── extractors/              # LangGraph JD 结构化抽取状态机
├── frontend/                    # React + TypeScript + Vite + Tailwind Web 前端（本地/CI 构建 dist）
├── scripts/                     # 数据源探测、种子入库与线上抽测脚本
├── tests/                       # 100% 离线确定性 pytest 单元测试套件
├── data/raw_samples/            # 本地采样数据（已加入 .gitignore）
├── docker-compose.yml           # 本地开发 PostgreSQL (pgvector:pg16) 编排
├── .env.example                 # DEV / PROD 分级环境变量模板
└── README.md
```

## 2C2G 线上实测性能基准（Benchmark）

在阿里云杭州 **2C2G ECS**（Ubuntu 24.04.5 LTS，1.7 GiB 物理内存 + 4.0 GiB Swap，`Nginx` + 单 Worker `FastAPI` + `PostgreSQL 16 + pgvector`）完成首轮真实数据入库（5 大官方/公开渠道共 **45 条真实岗位**、**100% 1024 维 `Qwen/Qwen3-Embedding-8B` 向量**、**44 道校招精选面试真题**）后，经公网 HTTP 链路（含客户端 RTT）实测结果如下：

| 评测维度 | 关键指标 / 场景 | 实测结果 |
| :--- | :--- | :--- |
| **容器与整机内存水位** | `nginx` / `backend` / `postgres` 常驻内存 | 3.1 MiB / 313–329 MiB / 106–108 MiB（合计 **422–440 MiB**；整机可用 **> 900 MiB**，Swap 稳定 81 MiB） |
| **核心只读接口延迟**（各 15 次） | `GET /api/jobs?page=1&page_size=20` | P50 **105.70 ms** / P95 **171.17 ms** |
| | `GET /api/meta/waterline` | P50 **97.76 ms** / P95 **138.38 ms** |
| | `GET /api/companies/interviews/overview` | P50 **193.15 ms** / P95 **310.71 ms** |
| **混合检索与推荐缓存**（`rec_cache`） | 冷启动（含 `Qwen3-Reranker-8B` 重排 2007 ms，无降级） | 服务端 **2373 ms** / 端到端 **2505.58 ms** |
| | 命中 `rec_cache`（3 次均值） | 服务端 **1 ms**（降幅 **99.96%**）/ 端到端 **212.74 ms**（加速 **11.78×**） |
| **Copilot 流式对话**（连续 3 轮 SSE） | 首字延迟 TTFT / 端到端总耗时（均值） | TTFT **1.42 s**（1.40 s–1.45 s）/ 端到端 **5.30 s** |

## 快速开始（本地隔离开发环境）

```powershell
# 1. 创建并激活虚拟环境（使用 uv）
uv venv .venv --python 3.12
.venv\Scripts\Activate.ps1

# 2. 安装依赖
uv pip install -r backend/requirements.txt

# 3. 启动本地 PostgreSQL 16 (pgvector) 容器并执行迁移
docker compose up -d db
.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head

# 4. 运行 100% 离线单元测试套件
.venv\Scripts\pytest.exe -v
```
