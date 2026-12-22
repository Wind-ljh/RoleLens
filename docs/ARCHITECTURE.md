# JobPilot 架构规范与唯一技术真相源（2C2G 主站 + 外部 Worker 推送架构）

> **架构唯一事实来源声明（Single Source of Truth）**
> 本文档自 `v0.1-proposal-baseline` 后正式锁定为仓库唯一架构真相源。
> **正式废弃声明**：彻底废弃旧版“服务器端常驻 `APScheduler` 定时任务 + 服务器端本地爬虫 + 服务器端同步 LLM 抽取/向量化”方案。所有离线采集、清洗分块、LangGraph 抽取、证据核验与向量化统一迁移至**外部无状态 Worker**，主站仅通过签名接口 `POST /internal/ingest/jobs` 接收结构化结果与向量落库。

---

## 1. 总体拓扑与双平面职责分离

**JobPilot**（基于大语言模型智能体的高校实习就业信息聚合与个性化推荐系统）采用**在线服务平面（2C2G 主站）**与**离线数据生产平面（外部无状态 Worker）**物理分离架构：

```text
[外部数据源: 西南大学就业网 / V2EX API / 教育部 NCSS 实习接口]
                     │ (HTTP/JSONP 合规拉取, ETag / 水位线增量)
                     ▼
┌─────────────────────────────────────────────────────────────────┐
│ 离线数据生产平面：外部无状态 Worker (Local / GCP CPU -> GitHub Actions) │
│  1. 多源采集 (时间统一转 UTC) -> 块级感知 HTML 清洗 -> 不可变分块       │
│  2. LangGraph 结构化抽取 (最多 2 次分类有界自修正, 防注入边界隔离)     │
│  3. 三级确定性 EvidenceVerifier + 数据质量评分 Q                    │
│  4. 外部 API 调用 Pro/BAAI/bge-m3 生成 1024 维向量                  │
└────────────────────┬────────────────────────────────────────────┘
                     │ HTTPS + HMAC-SHA256 签名 + 5min 时间窗 + Nonce
                     │ POST /internal/ingest/jobs (单批 <= 50 条)
                     ▼
┌─────────────────────────────────────────────────────────────────┐
│ 在线服务平面：国内内地 2C2G 轻量应用服务器 (纯净 Ubuntu/Debian + Swap) │
│  - Nginx: HTTPS 终结 + 静态托管预构建产物 frontend/dist             │
│  - FastAPI (--workers 1): 验签幂等落库 / 检索推荐 / 简历脱敏 / Copilot │
│  - PostgreSQL 16 + pgvector: 11+ 核心表 + 1024 维 HNSW 索引         │
│  - bm25s 进程内稀疏索引: 原子替换引用 + 显式释放旧对象防内存尖峰        │
└─────────────────────────────────────────────────────────────────┘
```

---

## 2. 已冻结技术栈总表

| 层级 | 选型约束 | 物理运行位置与说明 |
| :--- | :--- | :--- |
| **Web 网关与静态托管** | Nginx (HTTPS) + 预编译 `frontend/dist` | **2C2G 主站**；前端构建必须在本地或 CI 完成，主站仅托管静态产物 |
| **在线后端框架** | Python 3.11+, FastAPI (`--workers 1`), Pydantic v2 | **2C2G 主站**；小连接池，强类型契约，物理隔离 LLM 输出与校验结果 |
| **ORM 与数据库迁移** | SQLAlchemy 2.0 (async) + `asyncpg` + Alembic | **2C2G 主站**；全异步参数化查询，严禁 Text-to-SQL |
| **持久化与稠密检索** | PostgreSQL 16 + `pgvector` (1024 维 HNSW) | **2C2G 主站**；起步 `shared_buffers=128~256MB`, `max_connections=20~30` |
| **稀疏检索与重排** | Tech-Aware `jieba` + `bm25s` + RRF (`k=60`) + `BGE-Reranker` | **2C2G 主站**（`bm25s` 内存原子替换，`BGE-Reranker` 走外部 API 且带 RRF 降级） |
| **采集与批处理流水线** | `httpx` + `BeautifulSoup4/lxml` + Python Pipeline | **外部无状态 Worker**；主站零爬虫、零常驻 `APScheduler` |
| **结构化抽取状态机** | LangGraph + 三级确定性 `EvidenceVerifier` (`rapidfuzz`) | **外部无状态 Worker**；有界分类自修正（最多 2 次） |
| **简历解析与双层脱敏** | `PyMuPDF` (`fitz`) + `python-docx` + 本地确定性脱敏白名单 | **2C2G 主站**；运行日志零 PII + 出域请求前强制抹除个人身份信息 |
| **前端工作台** | React + TypeScript + Vite + Tailwind CSS | 桌面端 Web（HTTPS）主工作台 + Tailwind 移动端响应式适配（不做微信小程序） |

---

## 3. 生产主服务器规格与防 OOM 红线（国内 2C2G 轻量应用服务器）

1. **纯净系统与安全缓冲**：
   - 操作系统采用纯净 `Ubuntu / Debian`，**严禁安装宝塔面板等重型运维面板**。
   - 必须挂载 `1~2GB Swap` 作为突发内存安全缓冲。
   - 主站仅运行三个核心服务组件：`Nginx`、`PostgreSQL 16 + pgvector`、`FastAPI`。
2. **内存与并发收敛参数**：
   - `FastAPI`（Uvicorn）强制使用 **`--workers 1`** 单工作进程 + 受控小数据库连接池，杜绝多进程复制 `bm25s` 索引与 Python 运行时内存。
   - `PostgreSQL 16` 起步参数收敛为 `shared_buffers = 128MB ~ 256MB`、`max_connections = 20 ~ 30`（实际最大并发承载与内存水位上限以论文实验四真实压测数据为准）。
3. **2C2G 服务器硬性禁令**：
   - **严禁在 2C2G 服务器上执行前端编译**（`npm install` / `npm run build` / `tsc` 必须在开发者本地或 CI 流水线完成后，仅将静态 `frontend/dist` 同步至服务器）。
   - **严禁在 2C2G 服务器上运行任何爬虫、Playwright、JD 结构化 LLM 抽取或批量 Embedding 向量化任务**。
4. **`bm25s` 索引刷新内存防尖峰策略**：
   - 当 `POST /internal/ingest/jobs` 完成新数据落库并触发 `bm25s` 索引刷新时，应避免在内存中长期同时驻留新旧两份大索引对象。
   - 刷新规范：构建或加载新索引实例完成后，**立即原子替换服务层索引引用，并显式断开旧引用执行垃圾回收（`del old_index` + `gc.collect()`）**，削平内存毛刺。

---

## 4. 外部无状态 Worker 与内部推送契约（`POST /internal/ingest/jobs`）

### 4.1 外部调度生命周期
- **2027 年 2 月底前**：使用 GCP 试用金 CPU 实例运行多源采集、批量抽取向量化及压测脚本。
- **2027 年 3 月起**：无缝迁移至 **GitHub Actions**（`schedule` 定时 Cron 触发 + `workflow_dispatch` 手动补跑 + Action 失败邮件/Webhook 告警），主站始终保持**零常驻调度进程**。

### 4.2 外部 Worker 严格职责边界
外部 Worker 独立承担全部重计算与外部站点交互步骤：
1. **多源合规采集与时区规范**：拉取高校就业网与公开社区数据；**所有时间戳统一转换为 `UTC` 存储与传输**，前端趋势图表与新鲜度分桶统一按 `Asia/Shanghai` 自然日聚合。
2. **块级清洗与不可变分块**：执行块级感知 HTML 清洗（禁止行内标签断行），生成不可变 `description_chunks`。
3. **LangGraph 有界自修正抽取**：
   - 外部 JD 文本严格置于 `<untrusted_jd_content>...</untrusted_jd_content>` 数据隔离边界内并转义闭合标签防注入。
   - 具备**最多 2 次分类有界自修正**：严格区分 **Schema 结构/类型校验失败** 与 **原文证据未命中（幻觉引文）** 两类错误进行定向反馈重试；超过重试上限仍未通过校验的字段优雅降级为 `unknown` / `unverified`。
4. **确定性证据核验、质量评分与向量化**：运行三级 `EvidenceVerifier`、计算岗位数据质量评分 `Q`，并调用外部 `Pro/BAAI/bge-m3` 接口生成 1024 维稠密向量，组装成标准化批次载荷推送至主站。

### 4.3 主站推送接口（`POST /internal/ingest/jobs`）职责边界
主站推送接口**绝不同步执行 HTML 清洗、LLM 抽取或 Embedding 推理**，单次请求处理耗时严格控制在**数百毫秒内**，仅执行以下确定性动作：
1. **传输与签名鉴权**：
   - 强制走 `HTTPS`；
   - 校验请求头 `X-Ingest-Timestamp`（**5 分钟时间窗**防过期包）、`X-Ingest-Nonce`（**进程内内存 `TTLCache` 防重放**，不新增防重放数据库表，不引入 Redis）、`X-Ingest-Signature`；
   - 签名原文固定为 `f"{timestamp}.{nonce}.{raw_body_text}"`，使用 `HMAC-SHA256` 与 `hmac.compare_digest` 常量时间比对。
2. **批次上限与契约强校验**：限制单次推送最大岗位数（默认 `<= 50`），通过 Pydantic v2 校验分块、核验偏移量与 1024 维向量维度。
3. **单事务天然幂等落库**：复用 `(source_platform, external_job_id)` 唯一约束与 `content_hash` 版本比对，在一个数据库事务内幂等写入/更新 `jobs`、`job_sources`、`job_source_links`、`job_versions`、`job_embeddings`、`job_skills` 以及频道级水位线 `source_checkpoints`。
4. **轻量索引刷新**：提交事务后触发 `bm25s` 原子替换与旧对象释放。

---

## 5. 模型分级配置（`.env.dev` vs `.env.prod`）与优雅降级

### 5.1 环境分级策略

| 用途模块 | 开发调试环境（`.env.dev`） | 正式评测与线上生产（`.env.prod`） |
| :--- | :--- | :--- |
| **单元测试 (`pytest`)** | 100% 离线 Fake/Mock Provider（零网络、零费用） | CI 回归保持 100% 离线确定性测试 |
| **JD 结构化抽取 LLM** | 开源平台免费档指令模型（*注：冻结 Prompt 前须用正式国产模型抽测 10~20 条真实 JD 校准*） | 阿里云百炼常规大模型 / DeepSeek 常规高性价比档 |
| **Copilot 免费档 LLM** | 开源平台免费档模型 | 阿里云百炼常规大模型 / DeepSeek 常规档 |
| **Copilot 付费档 LLM** | 同开发调试模型或按需联调 | 国内直连旗舰模型（`Qwen-Max` / DeepSeek 旗舰档） |
| **Dense Embedding (1024d)** | 硅基流动免费版 `BAAI/bge-m3` | 硅基流动专业版 `Pro/BAAI/bge-m3`（*切换后评测库与线上库须统一重新向量化*） |
| **Cross-Encoder Reranker** | 硅基流动免费版 `BAAI/bge-reranker-v2-m3` | 硅基流动专业版 `Pro/BAAI/bge-reranker-v2-m3` |

### 5.2 推理触发边界与高可用降级红线
- **按需触发 Reranker**：普通岗位列表浏览、关键词与字段筛选**严禁触发** Reranker；仅在“基于简历的个性化推荐”与“语义混合检索”链路上调用 Reranker。
- **轻量主/备切换与 RRF 降级**：在应用代码层内建轻量超时控制与主/备模型自动切换，**严禁引入独立 LiteLLM 代理容器**；当 `BGE-Reranker` 接口发生超时、限流或服务端错误时，**自动优雅降级为 `RRF (k=60)` 融合排序结果**，保障用户请求不中断。
- **Google 权益严格物理隔离**：
  - **Colab Pro GPU**：仅用于离线批量跑论文四组对比与消融实验；
  - **Google AI Pro 开发者额度**：仅用于论文 `LLM-as-a-Judge` 独立外部裁判、跨模型家族实验对照组或未来海外版技术预研，**严禁绑定在国内线上主站或付费主链路上**。

---

## 6. 数据隐私、统计口径与商业化轻钩子预留

1. **简历双层隐私脱敏红线**：
   - **日志层脱敏（已落地）**：运行日志仅允许记录 `file_hash` 前缀、文件字节数与分区块数，零原文、零 PII。
   - **出域前确定性白名单脱敏（强制防线）**：凡需将简历信息发送至外部 LLM API 前，必须先经过本地确定性出域脱敏器——抹除姓名、手机号、电子邮箱、身份证号、精确家庭/宿舍住址等身份标识，**仅允许匿名化后的教育经历、技能栈、项目经历与实习经历文本出域**。
2. **防 M:N 关联统计膨胀铁律**：
   - 鉴于 `jobs` 与 `job_sources`（经 `job_source_links`）、`job_skills` 均为一对多/多对多关系，所有统计看板计数、分类聚合以及 Copilot 零结果只读探针，**必须强制使用 `COUNT(DISTINCT jobs.id)`**，严禁裸 `COUNT(*)` 造成重复计数。
3. **交付端形态与商业化轻钩子预留**：
   - **客户端形态**：聚焦桌面端 React Web（HTTPS）主工作台 + Tailwind CSS 移动端浏览器响应式适配，**不做微信小程序**。
   - **商业化轻钩子（Phase 4/5 落地）**：在 `user_profiles` 表预留 `plan_tier`（套餐档位）、`credits`（剩余点数）、`daily_llm_calls`（当日调用计数）三个字段；核心 AI 路由统一挂载 FastAPI 配额校验 Dependency，并依托 `llm_trace_logs` 核算单用户 Token 消耗与推理成本。

---

## 7. 长期冻结的架构铁律与推荐基线公式

1. **严禁引入的技术与功能黑名单**：
   - 严禁引入：Redis、Celery、Kafka、Elasticsearch、Neo4j、自托管版 Langfuse、生产环境 Playwright、独立 LiteLLM 容器、服务器端常驻 `APScheduler`。
   - 严禁实现：Text-to-SQL、自动投递简历、绕过登录门禁或破解强反爬（如 WebFont 字体混淆/验证码）、第一版在线动态权重学习。
2. **专业无关与禁止 LLM 自证铁律**：
   - 岗位分类、技能词典（`config/skill_taxonomy.json`）与抽取 Prompt（`config/extraction_prompt.json`）全部外置化，底层表结构对全校任意专业通用。
   - LLM 输出 Schema 中绝对禁止包含 `is_verified` 字段；仅纯 Python `EvidenceVerifier` Tier 1（精确匹配）与 Tier 2（空白/全半角标点归一化映射）可标为 `verified`，Tier 3（`rapidfuzz` 模糊对齐）仅标 `needs_review` 且硬性门槛不生效。
3. **个性化推荐基线公式与三态硬性门控**：
   - 软性匹配基线总分公式冻结为：
     $$S_{\text{base}} = 0.45 \cdot S_{\text{semantic}} + 0.35 \cdot S_{\text{skill}} + 0.20 \cdot S_{\text{preference}}$$
     其中语义相似度 $S_{\text{semantic}}$、技能匹配度 $S_{\text{skill}}$、偏好契合度 $S_{\text{preference}}$ 均归一化至 `[0, 1]` 区间。
   - 硬性资格条件（学历要求、毕业届别、最低实习月数等）采用**三态门控分离**（`pass` 满足 / `unknown_or_review` 待核验或未提及 / `fail` 明确不满足），独立于软性打分展示与过滤，绝不用软性高分掩盖硬性资格不符。

后续 Phase 4 与 Phase 5 的实施边界详见同目录下的 [PHASE4_5_SPEC.md](PHASE4_5_SPEC.md)。
