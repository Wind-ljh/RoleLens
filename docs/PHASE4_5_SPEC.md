# JobPilot Phase 4 & Phase 5 冻结边界与接口规范

本文档承接 [ARCHITECTURE.md](ARCHITECTURE.md)，将后续两个开发阶段的功能范围、接口清单、核心公式与 P0/P1 优先级独立落盘，防止跨阶段需求蔓延或提前过度开发。

---

## 一、 Phase 4：核心推荐闭环与 2C2G 公网部署

### 1.1 内部签名推送与外部无状态 Worker 批处理（Phase 4A 优先落地）
1. **内部推送接口 `POST /internal/ingest/jobs`**：
   - **安全鉴权请求头**：
     - `X-Ingest-Timestamp`：Unix 秒级时间戳，校验与服务器当前 UTC 时间差在 **5 分钟时间窗**（默认 `300s`）内；
     - `X-Ingest-Nonce`：请求唯一随机串，使用后端**进程内内存 `TTLCache`** 拦截时间窗内的重放请求（不新建防重放数据库表、不引入 Redis）；
     - `X-Ingest-Signature`：`HMAC-SHA256(INGEST_HMAC_SECRET, f"{timestamp}.{nonce}.{raw_body}")` 十六进制签名，采用 `hmac.compare_digest` 常量时间比对。
   - **载荷边界**：单批最大条数限制（默认 `<= 50` 条），接收外部 Worker 已完成块级清洗、不可变分块、LangGraph 抽取、三级 `EvidenceVerifier` 核验、质量评分 `Q` 以及 1024 维 ` embedding` 的结构化岗位批次，并支持附带频道级 `checkpoint` 水位线更新。
   - **单事务幂等落库与安全刷索引**：基于 `(source_platform, external_job_id)` 与 `content_hash` 在单事务内幂等写入/更新 `jobs`、`job_sources`、`job_source_links`、`job_versions`、`job_embeddings`、`job_skills` 与 `source_checkpoints`；事务提交后原子替换 `bm25s` 索引引用并显式释放旧对象（`del` + `gc.collect()`）。
2. **外部 Worker 推送客户端与批处理入口**：
   - `worker/pipelines/ingest_client.py`：封装 HMAC 签名构造、自动按 `batch_size <= 50` 切分批次、网络/5xx 指数退避重试。
   - `worker/run_batch.py`：无状态 CLI 入口（支持 `--dry-run` 本地落盘预览与真实远程推送两种模式），兼容本地手工执行、GCP CPU 机定时任务及 GitHub Actions（`schedule` + `workflow_dispatch`）。

### 1.2 三源采集、去重治理与检索推荐核心（Phase 4B）
1. **三源合规接入**：
   - 西南大学就业信息网校招公告（`swu.cqbys.com/campus`）；
   - V2EX 酷工作官方 API（`v2ex_jobs`，启用 `ETag + 304` 协商缓存）；
   - 教育部国家大学生就业服务平台分站实习接口（`swu.ncss.cn/student/api/zeyuanhome/internships/` 免登录公开 JSONP）。
   - 所有采集发布时间统一转换为 `UTC` 入库；前端统计趋势与新鲜度统一按 `Asia/Shanghai` 自然日聚合。
2. **多阶段去重与质量评分 `Q`**：
   - URL / 外部 ID 精确幂等 -> `content_hash` 内容演进版本追踪 -> 跨平台同企同岗近似聚合（依托 `job_source_links` 多对多挂载）；计算完整度与核验覆盖率驱动的数据质量评分 `Q`。
3. **混合检索与 `BGE-Reranker` 优雅降级**：
   - 常规岗位列表与条件过滤直走 PostgreSQL 索引查询（`COUNT(DISTINCT jobs.id)`），**不触发** Reranker；
   - 个性化推荐与语义搜索链路执行：`Tech-Aware bm25s` + `pgvector` (1024d) -> `RRF (k=60)` -> 硅基流动 `Pro/BAAI/bge-reranker-v2-m3` 精排；当 Reranker 超时或限流时自动降级返回 RRF 结果。
4. **简历出域脱敏、三态门控与双端证据报告**：
   - 简历文本在任何外部 LLM 调用前强制经过本地确定性出域脱敏白名单（剔除姓名、手机号、邮箱、身份证号、精确住址）；
   - 输出归一化推荐基线分 $S_{\text{base}} = 0.45 S_{\text{semantic}} + 0.35 S_{\text{skill}} + 0.20 S_{\text{preference}}$、硬性资格三态门控结果，以及锚定 JD `description_chunks` 与简历 `resume_chunks` 字符区间的双端匹配证据报告。

### 1.3 用户鉴权、商业化轻钩子、React 主工作台与 2C2G 部署（Phase 4C）
1. **`user_profiles` 与商业化轻钩子**：
   - 建立用户鉴权与 `user_profiles` 表，预留 `plan_tier`、`credits`、`daily_llm_calls` 三个字段；
   - 核心 AI 路由挂载 FastAPI 配额校验 Dependency，联合 `llm_trace_logs` 实现单用户调用成本统计。
2. **React Web 主工作台（桌面主端 + Tailwind 移动端响应式适配）**：
   - 岗位聚合探索列表、简历管理与个性化推荐视图；
   - `MatchEvidenceDrawer` 双端证据高亮核验抽屉；
   - 数据源同步状态栏：展示 `source_checkpoints` 最新成功同步时间水位线（`last_success_at` / `last_run_at`）。
3. **2C2G 生产环境部署清单**：
   - 纯净 Ubuntu/Debian + `1~2GB Swap`；
   - 本地/CI 构建 `frontend/dist` 同步至服务器，由 `Nginx` 配置 HTTPS 与反向代理；
   - 收敛版 `PostgreSQL 16`（`shared_buffers=128~256MB`, `max_connections=20~30`）与 `FastAPI`（`--workers 1`）生产启动配置。

### 1.4 投递名片隐私隔离、邮件在线编辑与公司抽屉交互规范（Phase 4D / Phase 5 冻结）
1. **「投递名片」独立存储与严格隔离**：
   - 用户的真实姓名与回信邮箱（`contact_name`、`contact_email` 及可选电话 `contact_phone`）绝不混入 `resumes.parsed_chunks`（简历解析分段仅保存干净的求职背景、教育、技能与项目经历）；
   - 存储采用 `user_profiles` 独立可选字段（或前端浏览器 `localStorage` 本地存储），明确禁止被 `RecommendationService`、Embedding/BM25 检索链路、LLM Prompt 与后端运行日志读取，并支持用户一键清空。
2. **规范邮件标题与 AI 自荐信「占位符出域 + 本地回填（Local Re-hydration）」**：
   - **邮件标题**：纯前端本地拼装（如 `应聘 {岗位名} - {姓名} - {学校/届别} - {可实习时长}`），零 AI 参与；
   - **AI 自荐信首次生成**：后端仅向 LLM 传入脱敏后的 `resume_chunks` 与目标 JD 要点，Prompt 强制要求涉及候选人姓名、邮箱、电话处一律输出固定占位符（`{{CANDIDATE_NAME}}`、`{{CONTACT_EMAIL}}`、`{{CONTACT_PHONE}}`）；前端拿到响应后在渲染/复制前于浏览器本地确定性替换回真实信息。
3. **邮件与自荐信在线编辑、防丢草稿与安全降级**：
   - **在线编辑**：投递弹窗及副驾驶自荐信卡片中的「收件人邮箱」「邮件主题」「邮件/自荐信正文」均使用可编辑控件（`shadcn/ui` 的 `<Input>` 与 `<Textarea>`），支持多提取邮箱切换、字数统计与免费「恢复 AI 初稿」按钮；
   - **本地防丢草稿**：按 `jobpilot_mail_draft_{job_id}` 防抖写入浏览器 `localStorage`（不落库），防止刷新或误关弹窗丢稿；
   - **二次 AI 润色反向脱敏**：若用户手动编辑正文后再次触发 AI 润色，前端在发请求前必须先将真实姓名/邮箱反向替换回占位符，且后端入口仍强制经过 `pii_sanitizer` 二次过滤；
   - **`mailto:` 超长截断保护**：主推「复制完整正文」；点击「唤起本机邮箱」时若编码后 URL 超过安全阈值（如 1800 字符），仅通过 `mailto:` 带入收件人与主题，同时将正文自动复制到剪贴板并给出轻提示。
4. **公司详情抽屉的视觉一体化与空简介动态降级（`CompanyDetailDrawer`）**：
   - **Linear 悬浮毛玻璃抽屉**：正式前端不使用厚重灰底遮罩，`<SheetOverlay>` 统一采用极浅冷灰毛玻璃（`bg-[#0F172A]/15 backdrop-blur-[3px]`）；抽屉本体距离屏幕上、右、下各留 `12px` 缝隙，呈带 `rounded-2xl` 圆角与 `1px solid #E5E7EB` 细边框的悬浮卡片；
   - **无公告简介动态降级（`intro_snippets == []`）**：严禁展示“暂无数据”大空框，改为隐藏「公司简介」大卡片，在顶部薄荷渐变 Header 下方无缝接一条约 `44px` 高的单行浅灰/浅薄荷聚合信息条，基于已有结构化字段拼装并附带外查入口（例：`ℹ️ 招聘公告未附带企业长简介 · 当前收录 4 个在招岗位，分布于重庆/成都，聚焦 AI 算法与后端方向` + 右侧 `查天眼查工商档案 ↗`）；
   - **无其他在招岗位兜底**：若该司其他在招岗位数为 `0`，收起「其他在招岗位」区块，将「一键社区口碑与工商直达」2×2 卡片顶上作为主体，并附温和提示文案。

---

## 二、 Phase 5：受控 Copilot Agent 与论文四组评测实验

### 2.0 场景嵌入式 AI 副驾驶能力矩阵与商业化边界（冻结规格）

| 序号 | 场景嵌入式 Tool / 能力 | 阶段与点数口径 | 核心实现约束与事实/隐私边界 |
| :--- | :--- | :--- | :--- |
| 1 | **对话式精准搜岗 & 零结果破局** | **P0 · 免费**（计入每日基础调用配额） | 维护显式 `SearchContext` 多轮局部更新筛选条件；命中 `0` 条时严禁模型擅自删减用户条件，必须调用只读 `COUNT(DISTINCT jobs.id)` 探针测算单维度放宽后的真实命中数，由用户点击确认。 |
| 2 | **单岗匹配证据解读** | **P0 · 基础解读免费**；多轮追问 **-1 点/次** | 读取双端 `[start_offset, end_offset)` 原文证据与三态门控明细，以自然中文解释匹配依据、待确认项与核心亮点；严禁将 `match_score` 表述为“录用概率”。 |
| 3 | **防编造定向简历改写** | **P0 · 核心付费点（-2 点/次）** | 输入脱敏 `resume_chunks` 与目标 JD 已验证要求，输出 `原句 -> 改写建议 -> 对应 JD 原文` 的 Diff 卡片；强制执行事实边界核验，严禁编造简历中不存在的技术栈或虚假指标。 |
| 4 | **跨岗位共性短板洞察** | **P0 · 静默门控提醒免费**；生成 7 天学习清单 **-1 点/次** | 严格按确定性 `Silence Gate`（$R(s) = N_{\text{required}}(s) / K_{\text{valid}}$，$K_{\text{valid}} \ge 3$ 且 $N_{\text{required}}(s) \ge 3$ 且简历无证据）触发，平时静默不弹窗。 |
| 5 | **公司面经突击包、单题作答/3轮模拟追问 & 投递邮件助手** | **P1 · 突击包 -2 点/次**；**投递自荐信 -1 点/次** | 联动 `company_interview_questions` 真题库、脱敏简历与正文提取的 HR 邮箱，支持生成 Top 5 必考突击包、基于真实简历的 STAR 答题框架、上限 3 轮的 AI 面试官追问评分以及规范求职邮件（严格遵循 §1.4 占位符出域与本地回填、在线编辑及防丢草稿规范）。 |

**明确不做的 2 条产品红线**：
- **不做浏览器插件自动填表 / 自动代投**：严禁开发面向第三方招聘/校招系统的自动化填表或自动投递脚本；坚持“正文投递链接/邮箱提取 + 一键复制 + 站内投递回流追踪”。
- **不做脱离简历原事实的一键整份编造重写**：严禁跨事实无中生有生成项目经历或量化业绩，所有改写必须可溯源至用户原脱敏简历切片。

### 2.1 P0 核心必做项
1. **会话持久化与三态 Partial Patch（`search_sessions`）**：
   - Alembic 新增 `search_sessions` 表维护受控求职会话上下文 `SearchContext`；
   - 利用 Pydantic v2 `model_fields_set` 实现精确**三态 Partial Patch**：严格区分“本轮未提及（保持原筛选值）”、“显式赋予新值（更新条件）”与“显式置 `null`（清空该筛选维度）”；
   - 数据库层采用基于版本号/更新时间条件更新（Optimistic Concurrency），防止并发请求互相覆盖上下文。
2. **`Pending / Committed` 长期画像确认分离**：
   - 对话过程中推断出的用户意向或技能补充仅写入会话态 `Pending` 缓冲区，需前端用户显式点击确认后才合并入 `Committed` 长期画像（`user_profiles` / 简历画像），杜绝临时试探性提问污染长期推荐基线。
3. **零结果只读探针（Zero-Result Read-Only Probe）**：
   - 当组合筛选命中 0 条岗位时，使用受控 ORM 参数化查询与强制 `COUNT(DISTINCT jobs.id)`（严禁 Text-to-SQL）逐维探测放宽各筛选条件后的候选集规模，给出基于真实库表计数的放宽建议。
4. **FastAPI `SSE` 分阶段流式输出**：
   - 通过 Server-Sent Events 按明确阶段推送事件（意图解析与条件变更事件 -> 检索/探针统计摘要 -> 回答文本流 -> 结构化后续引导载荷）。
5. **确定性 `Silence Gate`（沉默门控）**：
   - 严禁 Agent 每轮机械追问或无根据编造技能差距；仅通过确定性统计指标控制技能缺失提示：
     $$R(s) = \frac{N_{\text{required}}(s)}{K_{\text{valid}}}$$
   - **触发充要条件**：有效核验候选岗位数 $K_{\text{valid}} \ge 3$，且其中明确要求技能 $s$（经 `verified` 核验）的岗位数 $N_{\text{required}}(s) \ge 3$，同时当前用户简历中无技能 $s$ 的证据时，才按比例 $R(s)$ 触发共性缺失技能提示；否则 `Silence Gate` 保持静默。
6. **`Post-Query Exploration` 结构化载荷引导**：
   - 每轮检索响应尾部附带确定性校验过的结构化探索建议芯片（如一键放宽城市/薪资、聚焦高频关联技能），驱动可控交互闭环。
7. **离线评测集与论文四组核心实验（`evaluation/`）**：
   - 构建 `20~30` 条离线可复现的 Agent Golden Set；
   - 落地四组论文评测与消融实验脚本（① 结构化抽取与三级证据核验准确率/幻觉拦截率实验；② Tech-Aware `bm25s` + `pgvector` + RRF + Reranker 混合检索消融实验；③ 受控 Copilot Agent 三态 Patch、`Silence Gate` 与零结果探针交互评测；④ 2C2G 资源约束下的内存水位、推送吞吐与端到端延迟压测实验）。
   - 批量离线实验在 Colab Pro GPU 上运行；如需外部模型裁判（`LLM-as-a-Judge`）或跨家族对照，隔离使用 Google AI Pro 额度。

### 2.2 P1 增强项（P0 验收稳定后实施）
1. **有界 `Undo` 快照栈**：在 `search_sessions` 中维护固定长度上限的历史 `SearchContext` 快照，支持用户一键撤销上一轮筛选变更。
2. **门控冷却抑制（Cooldown Suppression）**：同一会话内对已提示过或用户已忽略的技能差距项设置冷却轮次，避免重复打扰。
3. **岗位收藏读时版本比对（`saved_version_id`）**：用户收藏岗位时记录当时的 `saved_version_id`，打开收藏列表时读时比对 `job_versions` 最新版本，轻量标记“JD 已更新”。
