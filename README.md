# JobPilot

**基于大语言模型智能体的高校实习就业信息聚合与个性化推荐系统**（开题前零返工基础架构与核心原型阶段）。

## 架构概览

项目采用**配置外置化、专业无关底座 + 确定性证据核验**设计，确保后续无论开题报告如何调整覆盖学科范围或推荐实验权重，底层数据契约与核心流水线均无需返工。详细技术选型与架构红线见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

### 目录结构

```text
jobpilot/
├── docs/
│   └── ARCHITECTURE.md          # 冻结技术栈与硬性架构红线
├── config/
│   └── skill_taxonomy.json      # 外置化技能与岗位分类词典（默认含精简 CS/AI 种子）
├── backend/
│   ├── app/
│   │   ├── api/                 # FastAPI 路由
│   │   ├── core/                # 配置、异步数据库会话、OpenAI 兼容客户端
│   │   ├── models/              # SQLAlchemy 2.0 通用核心表
│   │   ├── schemas/             # Pydantic v2 契约（隔离 LLM 输出与校验结果）
│   │   ├── services/            # 混合检索、简历解析、增量处理服务
│   │   └── main.py              # 后端入口
│   ├── migrations/              # Alembic 数据库迁移
│   └── requirements.txt         # 后端与核心流水线依赖
├── worker/
│   ├── scrapers/                # BaseScraper 与各数据源适配器
│   ├── pipelines/               # 清洗分块、三级 EvidenceVerifier、增量检测
│   └── extractors/              # LangGraph JD 结构化抽取状态机
├── frontend/                    # React + TypeScript + Vite 极简验证前端
├── scripts/                     # 数据源冒烟探测与种子入库脚本
├── tests/                       # pytest 单元测试套件
├── data/raw_samples/            # 真实抓取的原始样本（已加入 .gitignore）
├── .env.example                 # 环境变量模板
└── README.md
```

## 快速开始（本地隔离环境）

```powershell
# 1. 创建并激活虚拟环境（使用 uv）
uv venv .venv --python 3.12
.venv\Scripts\Activate.ps1

# 2. 安装依赖
uv pip install -r backend/requirements.txt

# 3. 执行 Stage 1 双数据源真实冒烟探测
.venv\Scripts\python.exe scripts/smoke_test_sources.py
```
