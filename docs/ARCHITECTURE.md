# JobPilot 架构规范与技术红线（开题前零返工底座阶段）

## 1. 项目定位与当前阶段策略

**JobPilot**（基于大语言模型智能体的高校实习就业信息聚合与个性化推荐系统）当前处于**开题前零返工基础架构与核心技术原型阶段**。

由于开题报告在“覆盖专业范围（仅计算机/AI 还是全校多专业）”、“具体推荐打分权重”以及“论文消融/对比实验组设计”上仍可能根据导师意见微调，当前阶段遵循**严格最小可复用集原则**：
- 只沉淀无论开题如何调整都 **100% 可复用** 的数据底座、采集增量机制、证据可核验抽取流水线与混合检索核心模块。
- 严格物理隔离易变策略（专业分类、技能词表、Prompt 模板外置化；精细 UI、求职 Copilot Agent、论文评测集延后）。

---

## 2. 已冻结技术栈

| 层级 | 选型约束 | 说明 |
| :--- | :--- | :--- |
| **后端框架** | Python 3.11+, FastAPI, Pydantic v2 | 强类型契约，物理隔离 LLM 输出 Schema 与校验入库 Schema |
| **ORM 与迁移** | SQLAlchemy 2.0 (async) + `asyncpg` + Alembic | 全异步数据库访问与可追溯 Schema 演进 |
| **存储与向量检索** | PostgreSQL 16 + `pgvector` | 主力向量固定 `BAAI/bge-m3`（1024 维 Dense Embedding） |
| **稀疏检索与分词** | `bm25s` + 自定义保护词典 `jieba` + RRF (`k=60`) | 保护 `C++`、`Node.js`、`PyTorch` 等专业术语不被切碎 |
| **采集层** | `httpx` + `BeautifulSoup4` / `lxml` | 轻量可控 HTTP 采集，支持 `ETag` / `Last-Modified` 协商缓存 |
| **工作流与状态机** | 普通 Python Pipeline + LangGraph | 普通 Pipeline 负责清洗/分块/Hash/去重/证据校验；**LangGraph 仅用于结构化抽取状态机** |
| **模型推理** | OpenAI 兼容外部 API（LLM / Embedding） | 严禁在本地运行重型推理模型 |
| **前端验证层** | React + TypeScript + Vite + Tailwind CSS | 当前仅构建极简列表/详情验证页，不做重度交互美化 |
| **容器编排** | Docker Compose | 仅编排 `pgvector/pgvector:pg16` 与 `backend` |

---

## 3. 硬性架构红线（不可违背）

### 3.1 禁止引入的技术组件
- **严禁引入**：Redis、Celery、Kafka、Elasticsearch、Neo4j、自托管版 Langfuse、生产环境 Playwright。

### 3.2 禁止写死单一专业逻辑（专业无关性）
- 数据库底层表结构与业务代码必须对**全校任意专业通用**，禁止硬编码 `CS/AI` 专属枚举或字段。
- 岗位类别体系（`category`）、技能词典（`config/skill_taxonomy.json`）以及结构化抽取 Prompt 必须**全部配置外置化**。初期仅将精简版 CS/AI 词表作为默认测试种子。

### 3.3 禁止 LLM 自证证据（确定性证据核验铁律）
- **Schema 物理隔离**：供 LLM 结构化输出的 Pydantic Schema 中**绝对禁止包含 `is_verified`、`verification_tier` 等自证字段**；LLM 仅允许输出提取值及原文引用片段（`quote` / `chunk_id`）。
- **确定性三级校验（`EvidenceVerifier`）**：必须由纯 Python 确定性算法在原文切片上计算左闭右开区间 `[start_offset, end_offset)`：
  - **Tier 1（精确子串匹配）** -> 标记 `verified`
  - **Tier 2（空白符/中英文标点归一化匹配）** -> 标记 `verified`
  - **Tier 3（局部模糊匹配）** -> **仅标记 `needs_review`** 供人工/前端辅助定位，绝不冒充已核验事实；未命中标记 `unverified`。
- **防提示词注入**：外部抓取的 JD 文本必须包裹在明确的数据隔离边界内，严禁将其直接拼接为高优先级系统指令。

### 3.4 安全、合规与隐私红线
- **禁止使用 Text-to-SQL**（所有数据库查询必须经由受控 ORM 参数化构造）。
- **禁止自动投递简历**、**禁止绕过登录认证或强反爬机制**（如验证码、加密签名破解）。
- **简历隐私隔离**：PDF/DOCX 解析出的 `resume_chunks` 与原始个人信息严禁打印至普通应用日志（INFO/DEBUG）。

---

## 4. 阶段范围边界

### 当前阶段交付范围（Stage 1 ~ Stage 3）
1. **Stage 1（仓库骨架 + 双数据源冒烟验证）**：初始化标准化工程结构，完成高校官方就业网（西南大学就业信息网公开页）与公开非结构化源（V2EX 酷工作 API）连通性、增量响应头（`ETag` / `Last-Modified`）与原始样本结构探测。
2. **Stage 2（通用底座 + 最小全栈闭环）**：落地通用可扩展核心表（`jobs`、`job_sources`、`job_versions`、`job_embeddings`、`skills`、`job_skills`、`resumes`、`resume_embeddings`、`llm_trace_logs`）、Alembic 初始迁移、Docker Compose 与最小 FastAPI + React 验证列表页。
3. **Stage 3（核心技术原型 + 单元测试）**：段落分块器、增量 `content_hash` 检测、LangGraph 结构化抽取 + 三级 `EvidenceVerifier`、PDF/DOCX 简历分段解析、`bm25s` + `pgvector` + RRF (`k=60`) 混合检索原型及完整 `pytest` 测试套件。

### 明确延后项（待开题定稿后再启动）
- 复杂双栏证据高亮抽屉（`MatchEvidenceDrawer`）、ECharts 统计看板、shadcn/ui 深度视觉美化。
- 求职助手对话 Agent（`CopilotDrawer` 及 Tool Calling）。
- 大规模人工标注评测集与 4 组论文对比/消融实验脚本（`evaluation/`）。
- 用户显隐式反馈动态调权、跨源复杂近似去重阈值调优、Nginx/HTTPS 生产部署。
