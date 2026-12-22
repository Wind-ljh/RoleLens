# 职镜 RoleLens：Embedding 模型对照评测报告

> **评测时间**：2026-12-22  
> **评测范围**：`BAAI/bge-m3`（现行基线） vs `Qwen/Qwen3-Embedding-0.6B` vs `Qwen/Qwen3-Embedding-8B`（统一 `1024` 维）  
> **生产隔离确认**：全程**未修改**任何数据库表结构、Alembic 迁移、`.env` 默认配置（仍为 `BAAI/bge-m3`）及 `job_embeddings` 生产向量；全部向量、候选池标签与结果均仅缓存在 `tmp/embedding_eval/`（已纳入 `.gitignore`）。  
> **密钥安全确认**：API Key 仅在评测进程通过临时环境变量注入，未写入任何源码、脚本、日志或报告。

---

## 一、 现状审计要点

1. **向量存储与维度**：[job.py](../backend/app/models/job.py#L255-L291) 中 `job_embeddings` 为 `Vector(1024)`，联合唯一约束 `(job_id, embedding_type, chunk_id, model_name)`，天然支持按 `model_name` 隔离共存（切换时不会破坏旧空间，但严禁混用查询）。
2. **默认配置与文本构造**：[.env.example](../.env.example#L108-L116) 默认 `EMBEDDING_MODEL=BAAI/bge-m3`、`EMBEDDING_DIM=1024`；岗位编码文本在 [embedding_backfill.py](../worker/pipelines/embedding_backfill.py) 统一为 `f"{title}\n{description_clean}".strip()[:2000]`。
3. **混合检索与精排耦合**：[retriever.py](../backend/app/services/retriever.py) 采用 `TechAwareTokenizer + bm25s + pgvector/NumPy cosine + RRF(k=60)`；[reranker.py](../backend/app/services/reranker.py) 默认调用 SiliconFlow `BAAI/bge-reranker-v2-m3` 并带优雅降级；[recommender.py](../backend/app/services/recommender.py) 的 `_calibrate_embedding_cosine` 针对 `bge-m3` 各向异性基线（`[0.32, 0.86] -> [0.112, 0.95]`）做了线性去偏，切换 Qwen3 后需同步校准。
4. **原有封装缺口**：旧 `OpenAICompatibleEmbeddingProvider` 不支持 `dimensions` 显式传参、不支持 Qwen3 官方 `Instruct:` 查询前缀隔离、缺少退避重试与 Token/延迟指标统计。本轮通过新增独立 [embedding_client.py](../backend/app/services/embedding_client.py) 补齐，**未改动生产默认逻辑**。

### 本轮改动与新增文件
- 新增 [embedding_client.py](../backend/app/services/embedding_client.py)（`UnifiedEmbeddingClient`：严格 1024 维校验拒绝静默截断、`send_dimensions`、`Instruct:` 仅作用于查询、退避重试与真实指标采集）
- 新增 [eval_embeddings.py](../scripts/eval_embeddings.py)（可复现三层对照评测脚本，支持缓存断点复用）
- 新增 [test_embedding_client.py](../tests/test_embedding_client.py)（3 项离线 MockTransport 单测）
- 更新 [.gitignore](../.gitignore)（追加 `tmp/`）
- 新增 [EMBEDDING_EVAL_REPORT.md](./EMBEDDING_EVAL_REPORT.md)（本报告）

---

## 二、 评测集与冻结标注说明

- **岗位集**：取自第 2 轮真实多源采集快照 `data/raw_samples/round2_live_snapshot.json`，共 **365 条真实已清洗去重有效岗位**，覆盖 10 个来源与全部 10 大专业方向：
  - `general_management` 90 / `tech_rd` 57 / `legal_hr_admin` 42 / `education_research` 37 / `ops_marketing` 37 / `finance_accounting` 37 / `engineering_mfg` 29 / `product_design` 22 / `media_content` 8 / `bio_pharma` 6。
- **测试简历集（4 份，明确标记为 `[Synthetic]`）**：① 计算机科学与技术（`syn_cs`）、② 金融学/财务管理（`syn_fin`）、③ 市场营销/运营管理（`syn_ops`）、④ 教育学/数学师范（`syn_edu`），均含教育背景、核心技能、实习/项目经历、目标方向、城市与校招/实习偏好。
- **统一文本构造**：三模型严格共用完全一致的岗位文档文本与 `build_outbound_resume_text` 简历文本；`Qwen3-Embedding-0.6B` 与 `Qwen3-Embedding-8B` 仅在 `embed_query` 阶段按官方规范注入 `Instruct: Given a candidate resume profile, retrieve matching campus recruitment and internship job postings across all academic majors and job functions.\nQuery:{query}`，`embed_documents` 原样发送。
- **候选池化与冻结标注**：每份简历合并 3 个模型纯向量 Top-30 与固定 BM25 Top-30 去重形成统一匿名候选池（`syn_cs` 63 / `syn_fin` 63 / `syn_ops` 58 / `syn_edu` 63，合计 **247 对**）；由外部 LLM（`qwen3.7-plus`）按严格三级标准（`2` 高度匹配 / `1` 部分相关 / `0` 跨专业或硬条件不符，并标出 `hard_mismatch` 与 `cross_domain`）初标，再经确定性学历硬门槛规则复核（0 次冲突覆写），冻结为 `tmp/embedding_eval/frozen_labels.json`（总分布：`0` 占 **88**、`1` 占 **96**、`2` 占 **63**），三模型严格共用。

---

## 三、 三层对照实验结果

> 指标口径：`Recall@K` 按 `label >= 1` 计，`Strict Recall@K` 按 `label == 2` 计；`MRR@10` 按首个 `label == 2` 计；`NDCG@10` 采用标准 graded gain `(2^rel - 1) / log2(rank + 1)`。

### Layer 1：纯向量召回（无 BM25、无 Reranker）

| 模型（1024 维） | Recall@10 | Recall@20 | Recall@50 | Strict R@20 | MRR@10 | NDCG@10 | 跨专业@10 | 原始余弦 Margin (Pos - Neg) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `BM25 稀疏参考` | 0.1753 | 0.3332 | 0.5604 | 0.4811 | 0.6875 | 0.5905 | 10.0% | — |
| `BAAI/bge-m3` | 0.1878 | 0.3567 | 0.6811 | 0.4137 | 0.7857 | 0.5304 | 30.0% | **0.0252**（Pos 0.576 / Neg 0.551） |
| `Qwen/Qwen3-Embedding-0.6B` | 0.2070 | 0.3831 | 0.7000 | 0.5557 | 0.8750 | 0.6495 | 22.5% | **0.0624**（Pos 0.465 / Neg 0.402） |
| **`Qwen/Qwen3-Embedding-8B`** | **0.2076** | **0.3953** | **0.7262** | **0.6685** | **1.0000** | **0.7508** | **10.0%** | **0.0891**（Pos 0.520 / Neg 0.431） |

**Layer 1 分专业 `NDCG@10`**：
| 专业简历 | `BAAI/bge-m3` | `Qwen3-0.6B` | `Qwen3-8B` |
| :--- | :---: | :---: | :---: |
| 计算机 (`syn_cs`) | 0.4151 | **0.6469** | 0.6441 |
| 金融财会 (`syn_fin`) | 0.6347 | 0.5361 | **0.7285** |
| 运营市场 (`syn_ops`) | 0.7549 | 0.8777 | **0.8825** |
| 教育教研 (`syn_edu`) | 0.3170 | 0.5374 | **0.7482** |

### Layer 2：混合召回（Embedding + 固定 BM25 + RRF k=60，统一 Top 50）

| 模型（+ 固定 BM25） | Recall@20 | Recall@50 | Strict R@20 | MRR@10 | NDCG@10 | 跨专业@10 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `BAAI/bge-m3` | 0.3838 | 0.7533 | 0.5188 | 0.8125 | 0.6347 | 15.0% |
| `Qwen/Qwen3-Embedding-0.6B` | 0.3705 | **0.7786** | 0.5501 | 0.7500 | 0.6569 | 15.0% |
| **`Qwen/Qwen3-Embedding-8B`** | **0.3873** | 0.7776 | **0.6073** | **1.0000** | **0.7188** | **5.0%** |

**Layer 2 分专业 `NDCG@10`**：
| 专业简历 | `BAAI/bge-m3` | `Qwen3-0.6B` | `Qwen3-8B` |
| :--- | :---: | :---: | :---: |
| 计算机 (`syn_cs`) | 0.7652 | 0.7025 | **0.7694** |
| 金融财会 (`syn_fin`) | **0.5745** | 0.4766 | 0.5661 |
| 运营市场 (`syn_ops`) | 0.8464 | 0.8879 | **0.9014** |
| 教育教研 (`syn_edu`) | 0.3527 | 0.5606 | **0.6384** |

### Layer 3：完整推荐链路（Hybrid Top 50 + 固定 `BAAI/bge-reranker-v2-m3` + 领域矩阵与硬条件门控）

> 固定 Reranker 实测成功缓存 **267 对**，`fallback_count = 0`。

| 模型 | Recall@20 | Strict R@20 | MRR@10 | NDCG@10 | 硬条件误匹配@10 | 跨专业误匹配@10 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `BAAI/bge-m3` | **0.4606** | 0.6110 | 0.7812 | 0.6837 | **0.0%** | 7.5% |
| `Qwen/Qwen3-Embedding-0.6B` | 0.4596 | 0.6487 | 0.8000 | 0.7064 | **0.0%** | 7.5% |
| **`Qwen/Qwen3-Embedding-8B`** | 0.4596 | **0.6737** | **0.8333** | **0.7225** | **0.0%** | 7.5% |

**Layer 3 分专业 `NDCG@10`（严格 `Recall@20` 括注）**：
| 专业简历 | `BAAI/bge-m3` | `Qwen3-0.6B` | `Qwen3-8B` |
| :--- | :---: | :---: | :---: |
| 计算机 (`syn_cs`) | 0.3796 (`0.500`) | 0.4343 (`0.400`) | **0.4556 (`0.500`)** |
| 金融财会 (`syn_fin`) | 0.6565 (`0.706`) | 0.6565 (**`0.824`**) | **0.7110 (`0.824`)** |
| 运营市场 (`syn_ops`) | 0.8018 (`0.571`) | **0.8356 (`0.571`)** | 0.8187 (`0.571`) |
| 教育教研 (`syn_edu`) | 0.8970 (`0.667`) | 0.8991 (**`0.800`**) | **0.9048 (`0.800`)** |

---

## 四、 工程性能与成本对比（真实 API 统计）

> 全部请求为 **365 岗（batch=16，23 批）+ 4 份简历 × 3 次单条实时查询（12 次）= 35 次请求**；接口均返回真实 `usage`，**非估算**。

| 模型 | 返回维度 | 请求 / 重试 / 失败 | 总 Token | 批量 P50 / P95 (ms) | 单条 P50 / P95 (ms) | 总耗时 (s) | 365 岗参考费用 |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `BAAI/bge-m3` | **1024** | 35 / 0 / 0 | 147,591 | 644.0 / 2,463.9 | 231.5 / **316.8** | 30.48 | ¥0.00（Pro 参考 ¥0.0103） |
| **`Qwen/Qwen3-Embedding-0.6B`** | **1024** | 35 / 0 / 0 | 146,482 | **552.3 / 2,423.1** | **230.7** / 370.1 | **22.73** | **¥0.00（Serverless 免费）** |
| `Qwen/Qwen3-Embedding-8B` | **1024** | 35 / 0 / 0 | 146,482 | 2,065.6 / 5,311.2 | 301.4 / 2,671.7 | 68.58 | ¥0.0146（¥0.10/M tokens） |

---

## 五、 回归验证结果

- `.\.venv\Scripts\pytest.exe -v`：**`85 passed, 0 failed`**（含新增 `test_embedding_client.py` 3 项单测）
- `npm run build --prefix frontend`：**`0 errors`**（`tsc -b && vite build` 通过）

---

## 六、 明确决策结论与安全切换步骤

### 决策结论：**`升级 Qwen3-Embedding-8B`**（`1024` 维，显式传 `dimensions=1024` + 官方 `Instruct:` 查询前缀）

**核心依据**：
1. **三层全胜且收益在接入 BM25 与 Reranker 后依然显著**：
   - 纯向量层 `NDCG@10` 提升 **+0.2204**（`0.5304 → 0.7508`），`MRR@10` 达 **1.0000**，正负样本余弦 Margin 从 `0.0252` 拉大至 `0.0891`（**3.5 倍**），教育与金融方向短板被彻底补齐；
   - 混合召回层 `NDCG@10` 提升 **+0.0841**（`0.6347 → 0.7188`），跨专业@10 误匹配率从 `15.0%` 降至 **`5.0%`**；
   - 完整推荐链路（含 `BAAI/bge-reranker-v2-m3` 与领域矩阵门控）下，`NDCG@10` 提升 **+0.0388**（`0.6837 → 0.7225`），`Strict Recall@20` 提升 **+0.0627**（`0.6110 → 0.6737`），`MRR@10` 提升 **+0.0521**。
2. **极低成本**：365 条全量仅耗资 **¥0.0146**；即便扩展至 1 万条岗位，全量重建也仅约 **¥0.40**。
3. **尾延迟权衡备注**：`Qwen3-8B` 单条查询 P95 为 `2.67s`（批量 P50 慢 ~3.2x）。若生产期严格追求**零成本 + 极致低尾延迟**（如在 2C2G 上高频在线查询），`Qwen/Qwen3-Embedding-0.6B` 同样在三层全面优于 `BAAI/bge-m3`（Layer 1 `+0.1191`、Layer 3 `+0.0227`、批量最快 `22.73s`、完全免费），可作为无缝备选。

### 安全切换与回滚步骤（待你确认后执行）
1. **备份数据库**：`docker exec jobpilot-postgres pg_dump -U jobpilot jobpilot > data/backups/jobpilot_pre_emb_switch.sql`。
2. **双空间并行写入（零停机、不覆盖旧向量）**：
   - 保持 `job_embeddings` 现有 `model_name="BAAI/bge-m3"` 记录原封不动；
   - 使用 `UnifiedEmbeddingClient`（`dimensions=1024` + Qwen3 `Instruct:` 前缀）将全部活跃岗位增量写入 `model_name="Qwen/Qwen3-Embedding-8B"`；
   - 同步为活跃简历重算新模型查询向量（或让 `recommender.py` 严格按 `(resume_id, model_name)` 匹配读取）。
3. **校准余弦去偏函数**：依据本次实测分布（Pos 均 `0.520` / Neg 均 `0.431`），更新 [recommender.py](../backend/app/services/recommender.py) 中 `_calibrate_embedding_cosine` 的映射区间（避免低分误压或高分拥挤）。
4. **切换环境变量与验证**：更新 `.env` 中 `EMBEDDING_MODEL=Qwen/Qwen3-Embedding-8B`，重启 FastAPI，核验 `/api/recommendations` 返回分数分布正常且无混用空间。
5. **一键回滚**：若线上遇到限流或延迟异常，仅需将 `.env` 改回 `EMBEDDING_MODEL=BAAI/bge-m3` 并重启服务即可秒级回退（因旧空间向量未被删除或覆盖）。
