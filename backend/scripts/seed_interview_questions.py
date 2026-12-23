"""Idempotent seed script to batch import 44 campus interview questions across 10 top companies.

Path: backend/scripts/seed_interview_questions.py
Usage: python -m backend.scripts.seed_interview_questions
"""

import asyncio
import hashlib
from pathlib import Path
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone

# Ensure project root is in sys.path
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from sqlalchemy import func, select

from backend.app.core.database import AsyncSessionLocal
from backend.app.models.community import CompanyInterviewQuestion
from backend.app.models.user import User, UserProfile
from backend.app.services.pii_sanitizer import sanitize_pii_text
from worker.pipelines.dedup import normalize_company_name


def _normalize_question_for_hash(text: str) -> str:
    collapsed = re.sub(r"[\s\W_]+", "", text.strip().lower())
    return collapsed or re.sub(r"\s+", "", text.strip().lower())


# 10 Companies · 44 High-Frequency Real Campus Interview Questions
RAW_SEED_DATA: list[dict] = [
    # =========================================================================
    # 板块一：AI 与大模型前沿（4 家 · 17 题）
    # =========================================================================
    # 1. 深度求索（DeepSeek）· 5 题
    {
        "company_name": "深度求索",
        "job_title": "大模型算法工程师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：困难】MLA（Multi-Head Latent Attention）是如何压缩 KV Cache 显存占用的？对比 GQA 在推理速度和表达能力上有哪些权衡？",
        "answer_hint": "考察要点：低秩键值联合压缩原理、吸收矩阵技巧与显存带宽瓶颈理解。\n参考思路：MLA 将 Key 和 Value 联合投影到极低维度的隐空间（Latent Vector），在生成时仅缓存低维隐向量，大幅削减显存占用；推理前通过矩阵乘法与投影权重结合消除解压延迟；对比 GQA 在极高长文本下拥有更强的多头表征能力与更高的缓存压缩率。",
        "days_ago": 1.2,
    },
    {
        "company_name": "深度求索",
        "job_title": "AI Infra 工程师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：困难】MoE 架构容易出现专家负载不均衡问题，无辅助损失（Auxiliary-Loss-Free）负载均衡策略的核心思想是什么？相比传统 Aux Loss 解决了什么副作用？",
        "answer_hint": "考察要点：动态偏置项调整路由、避免辅助损失干扰主任务梯度的权衡。\n参考思路：传统 Aux Loss 在主损失中强制添加负载均衡惩罚项，容易损害模型语言建模质量；无辅助损失策略直接通过监控各 Expert 负载动态调整 Gate 路由得分的 Bias 偏置项，无需梯度反向传播即可达到自适应平衡。",
        "days_ago": 1.4,
    },
    {
        "company_name": "深度求索",
        "job_title": "大模型算法工程师",
        "interview_round": "first",
        "question_type": "fundamentals",
        "question_text": "【难度：中等】GRPO 相比经典 PPO 省去了独立的 Critic 模型，这会带来怎样的显存收益与梯度方差风险？如何通过组内相对奖励来稳定训练？",
        "answer_hint": "考察要点：Group 采样基线估计、KL 散度约束与策略更新稳定性。\n参考思路：GRPO 省略 Critic 模型节约了等同于 Policy 模型的显存与通信开销；对同一个 Prompt 采样一组多样化候选输出，利用组内平均奖励与标准差进行归一化作为 Advantage 基线估计，结合 Token-level KL 惩罚约束漂移。",
        "days_ago": 1.6,
    },
    {
        "company_name": "深度求索",
        "job_title": "高性能计算工程师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：困难】在大规模多机多卡 MoE 训练中，如何通过计算与通信重叠（Overlap）优化 All-to-All 通信瓶颈？请结合具体流水线调度说明。",
        "answer_hint": "考察要点：EP（专家并行）通信开销、双微批流水与算子异步调度。\n参考思路：利用微批（Micro-batch）双缓冲机制，当上一个微批在执行 FFN 计算时，异步启动下一个微批的 Dispatch All-to-All 通信；计算完成后无缝交叠 Combine 通信与前向计算，有效掩盖跨节点网络抖动。",
        "days_ago": 1.8,
    },
    {
        "company_name": "深度求索",
        "job_title": "大模型算法工程师",
        "interview_round": "first",
        "question_type": "project",
        "question_text": "【难度：中等】选一个你简历中最能体现工程极限优化的项目：你定位到的最大瓶颈是什么？踩过哪些无效方案，最终量化指标提升了多少？",
        "answer_hint": "考察要点：Profiling 定位能力、第一性原理拆解与真实工程深度。\n参考思路：建议围绕真实性能剖析工具（如 Nsight Systems / PyTorch Profiler）展开，说明如何从 GPU 流水线气泡、算子融合或显存带宽命中率切入，客观陈述对照组实验与最终端到端吞吐提升。",
        "days_ago": 2.0,
    },

    # 2. 智谱 AI · 4 题
    {
        "company_name": "智谱 AI",
        "job_title": "Agent 研发工程师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：中等】设计多步 Tool Calling Agent 时，遇到外部工具返回超长 JSON、参数幻觉或工具调用陷入死循环，你会如何设计状态机、上下文裁剪与熔断机制？",
        "answer_hint": "考察要点：Schema 强校验、Observation 压缩、最大步数与错误降级策略。\n参考思路：在工具层引入 Pydantic 结构化校验与容错重试；对工具返回结果执行轻量抽象摘要后塞入上下文；设计硬性循环计数器（Max Loop Count）与全局熔断策略，兜底输出解释。",
        "days_ago": 2.4,
    },
    {
        "company_name": "智谱 AI",
        "job_title": "RAG 算法与工程",
        "interview_round": "first",
        "question_type": "system_design",
        "question_text": "【难度：中等】面对包含大量跨页复杂表格和专有名词的企业级 PDF 文档，固定字数切块会导致召回失真，你会如何重构解析、分块与重排（Rerank）链路？",
        "answer_hint": "考察要点：版面分析、父子文档索引、混合检索（BM25+向量）与 Rerank 精排。\n参考思路：前端采用文档版面分析模型（LayoutLM/PaddleOCR）精准提取表格 Markdown 结构；分块基于章节与自然语义段落；检索端构建 BM25 与密集向量倒排索引混合召回，后接 BGE-Reranker 跨语境交叉精排。",
        "days_ago": 2.7,
    },
    {
        "company_name": "智谱 AI",
        "job_title": "大模型评测算法",
        "interview_round": "first",
        "question_type": "project",
        "question_text": "【难度：中等】当模型在公开榜单分数提升，但真实业务对话体验反而变差（刷榜过拟合）时，你会如何搭建一套贴近真实分布的自动化评测集与回归机制？",
        "answer_hint": "考察要点：业务坏例回流、LLM-as-a-Judge 偏置校准与防数据污染。\n参考思路：建立生产真实线上对话脱敏采样管道，沉淀高频对抗 Badcase 库；采用多模型盲测交叉评估消除位置偏置与长度偏置；设立静态黄金基准集与动态模糊注入集进行持续回归。",
        "days_ago": 3.0,
    },
    {
        "company_name": "智谱 AI",
        "job_title": "AI 产品经理",
        "interview_round": "second",
        "question_type": "behavioral",
        "question_text": "【难度：中等】如果要为高校科研群体设计一款大模型文献助手，你会如何平衡「生成流畅度」与「零幻觉、句句可溯源引用」之间的产品体验冲突？",
        "answer_hint": "考察要点：原文高亮锚点、拒答策略设计及科研用户的真实信任阈值。\n参考思路：科研场景首要属性为「保真度」，产品应以原文依据（Evidence Anchor）为核心，所有核心论断支持悬浮反查原文高亮；设置严格检索阈值与知之为知之拒答机制，牺牲部分过度扩写换取高置信度。",
        "days_ago": 3.3,
    },

    # 3. 月之暗面（Moonshot AI）· 4 题
    {
        "company_name": "月之暗面",
        "job_title": "长上下文算法工程师",
        "interview_round": "second",
        "question_type": "fundamentals",
        "question_text": "【难度：困难】上下文扩展到数十万 Token 后，常出现「中间迷失（Lost in the Middle）」现象，请从位置编码外推（如 RoPE 变体）和注意力衰减两方面分析成因与解法。",
        "answer_hint": "考察要点：高频/低频维度插值、长距离注意力稀释与长文本数据配比。\n参考思路：Transformer 注意力机制偏向首尾位置，长距离由于 Softmax 稀释使得中间信息权重被压缩；成因涉及 RoPE 高频波长截断与未见距离外推误差；解法包括 YaRN 维度自适应插值及精细的长短文本渐进式退火微调。",
        "days_ago": 3.6,
    },
    {
        "company_name": "月之暗面",
        "job_title": "AI 产品经理",
        "interview_round": "second",
        "question_type": "behavioral",
        "question_text": "【难度：中等】长文本解析类 AI 产品如何提升七日留存？除了「上传 PDF 写总结」这类相对低频的场景，你会挖掘哪两个高频使用闭环？",
        "answer_hint": "考察要点：从单次工具向工作流沉淀的迁移能力、高频刚需场景拆解。\n参考思路：方向一：协同知识库/笔记流，将零碎阅读转化为结构化项目大纲并自动关联；方向二：深度调研工作流与互动演训，将静态报告转化为持续交互的辩论式 Copilot 或模拟面试场景。",
        "days_ago": 3.9,
    },
    {
        "company_name": "月之暗面",
        "job_title": "前端开发工程师",
        "interview_round": "first",
        "question_type": "project",
        "question_text": "【难度：中等】开发大模型流式对话（SSE）界面时，高频增量渲染 Markdown（含代码块、LaTeX 公式与表格）易引起页面抖动和卡顿，你会怎么优化渲染性能与滚动体验？",
        "answer_hint": "考察要点：帧率节流/批量更新、增量 AST 解析、用户手动上滑打断自动滚底逻辑。\n参考思路：采用 requestAnimationFrame 帧率缓冲（Batch Update）合并高频 Chunk；未闭合代码块与公式进行语法树自动容错封闭；监听用户主动向上 Wheel 动作打断自动滚动并展示“回到底部”浮标。",
        "days_ago": 4.2,
    },
    {
        "company_name": "月之暗面",
        "job_title": "后端开发工程师",
        "interview_round": "first",
        "question_type": "system_design",
        "question_text": "【难度：中等】在高并发流式推理网关中，如何精准统计每次请求的真实 Token 消耗，并在客户端中途主动断连（Abort）时保证计费与额度扣减的一致性？",
        "answer_hint": "考察要点：SSE 连接取消监听、预扣+结算机制与幂等流水账设计。\n参考思路：前端 AbortController 发送连接重置，网关异步捕获 Cancel 信号并下发给推理后端截断生成；采用额度预占（Hold）加完结流水精确扣除（Settle），生成全局唯一 TraceID 保证计费幂等。",
        "days_ago": 4.5,
    },

    # 4. 阿里云通义实验室 · 4 题
    {
        "company_name": "阿里云通义实验室",
        "job_title": "大模型推理优化工程师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：中等】使用 vLLM 或 SGLang 部署服务时，PagedAttention 和 Prefix Caching 分别解决了什么痛点？在什么业务场景下 Prefix Caching 命中率最高？",
        "answer_hint": "考察要点：显存碎片治理、KV 块复用与多轮对话/固定 System Prompt 场景匹配。\n参考思路：PagedAttention 借鉴操作系统虚拟分页机制，消除了连续显存分配带来的内外碎片；Prefix Caching 实现了多轮对话、固定长系统提示词或几轮 Few-shot 场景下的 KV Cache 全局跨请求复用，首字延迟（TTFT）大幅降低。",
        "days_ago": 4.8,
    },
    {
        "company_name": "阿里云通义实验室",
        "job_title": "云计算后端开发",
        "interview_round": "first",
        "question_type": "system_design",
        "question_text": "【难度：中等】面向多租户开放大模型 API 时，如何设计同时兼顾 RPM（每分钟请求数）与 TPM（每分钟 Token 数）双维度的分布式限流架构？",
        "answer_hint": "考察要点：Redis Lua 滑动窗口/令牌桶、预估 Token 与实际结算修正。\n参考思路：使用 Redis Cluster + Lua 脚本原子执行 RPM 计数器与 TPM 令牌桶扣减；请求到达时按 max_tokens 预扣，流式响应结束后异步上报实际 Token 增减差额并自动平滑补齐。",
        "days_ago": 5.1,
    },
    {
        "company_name": "阿里云通义实验室",
        "job_title": "多模态算法工程师",
        "interview_round": "second",
        "question_type": "fundamentals",
        "question_text": "【难度：困难】视觉语言模型（VLM）处理高分辨率网页截图或密集表格时，动态分辨率切图相比固定 Resize 有哪些优势？会带来什么推理延迟代价？",
        "answer_hint": "考察要点：细节保留、视觉 Token 数量膨胀与全局缩略图融合机制。\n参考思路：固定 Resize 会导致小字号文字与密集线框模糊失真；动态分辨率切图（AnyRes/Dynamic Patching）根据纵横比切分成多块分别送入 ViT，保留微观细节；代价是视觉 Token 数成倍上升，自注意力二次方计算加剧首字延迟。",
        "days_ago": 5.4,
    },
    {
        "company_name": "阿里云通义实验室",
        "job_title": "云原生基础架构",
        "interview_round": "first",
        "question_type": "fundamentals",
        "question_text": "【难度：中等】Kubernetes 集群中推理服务 Pod 频繁出现 OOMKilled 或 CrashLoopBackOff 时，你的标准排查链路是什么？GPU 节点资源配额该如何规划？",
        "answer_hint": "考察要点：事件与退出码排查、容器内存限制与模型加载峰值显存/内存预留。\n参考思路：首先通过 kubectl describe pod 与 logs 查看 ExitCode（137 为 OOM）；模型启动加载时 Host 内存权重通常需要 1.5~2 倍缓冲，需配置合理的 Memory Request/Limit，同时预留 GPU 驱动与 NCCL 通信缓存空间。",
        "days_ago": 5.7,
    },

    # =========================================================================
    # 板块二：互联网、运营与产品综合（4 家 · 19 题）
    # =========================================================================
    # 5. 字节跳动 · 5 题
    {
        "company_name": "字节跳动",
        "job_title": "后端开发 / 算法手撕",
        "interview_round": "written_test",
        "question_type": "algorithm",
        "question_text": "【难度：中等】给定一个包含正负整数的数组和目标整数 k，求总和为 k 的连续子数组个数；如果数组全为正整数，能否进一步将空间复杂度降到 O(1)？",
        "answer_hint": "考察要点：前缀和 + 哈希表（O(n) 时间/空间），全正数退化为双指针滑动窗口。\n参考思路：通用解法采用前缀和 prefix_sum，使用 HashMap 统计历史前缀和出现次数，每遍历一位寻找 prefix_sum - k；若数组元素全为正数，则前缀和严格单调递增，可使用左右双指针滑动窗口在 O(1) 空间下求解。",
        "days_ago": 6.0,
    },
    {
        "company_name": "字节跳动",
        "job_title": "后端开发工程师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：困难】设计千万级热点短视频评论区系统，需支持热门排序、置顶评论与二级楼中楼展开，你会如何设计存储分表、多级缓存与防热点 Key 击穿方案？",
        "answer_hint": "考察要点：本地缓存 + Redis 集群、互斥锁/逻辑过期、读写分离与异步削峰。\n参考思路：主评论按视频 ID 哈希分表，楼中楼按根评论 ID 分表；Redis 采用 ZSet 维护热评榜单；热点评论采用本地内存缓存防击穿，写操作通过 Kafka 消息队列异步削峰入库并批量写刷新缓存。",
        "days_ago": 6.3,
    },
    {
        "company_name": "字节跳动",
        "job_title": "前端开发工程师",
        "interview_round": "first",
        "question_type": "fundamentals",
        "question_text": "【难度：中等】讲讲浏览器事件循环（Event Loop）与 React Fiber 的时间切片协作机制：为什么 Fiber 必须把原本的递归组件树遍历改造成链表结构？",
        "answer_hint": "考察要点：可中断与可恢复渲染、调用栈不可暂停的局限与 child/sibling/return 指针。\n参考思路：原生递归遍历依赖 JS 执行栈，一旦开始无法被中断，主线程长时间占用会导致掉帧；Fiber 采用单链表结构（child/sibling/return）显式记录状态，可在时间片耗尽时主动交出执行权给浏览器的宏/微任务循环。",
        "days_ago": 6.6,
    },
    {
        "company_name": "字节跳动",
        "job_title": "电商产品经理",
        "interview_round": "second",
        "question_type": "behavioral",
        "question_text": "【难度：中等】如果要提升大学生群体在内容电商中的复购率，请从用户分层、核心货盘供给和促活机制三个维度设计方案，并给出北极星指标与护栏指标。",
        "answer_hint": "考察要点：结构化拆解能力、ROI 意识与防刷单/退货率等护栏思维。\n参考思路：分层：根据消费客单价划分宿舍刚需型与潮玩尝鲜型；货盘：聚焦低单价轻量快消与开学季拼单品类；机制：推出拼团返现与学生认证特惠；北极星指标：30 天复购频次，护栏指标：退换货率与补贴 ROI。",
        "days_ago": 6.9,
    },
    {
        "company_name": "字节跳动",
        "job_title": "增长运营",
        "interview_round": "first",
        "question_type": "behavioral",
        "question_text": "【难度：中等】某校园拉新活动页点击率（CTR）高于大盘，但最终注册转化率暴跌 40%，请给出你从漏斗拆解、渠道归因到交互排查的完整分析路径。",
        "answer_hint": "考察要点：分端/分渠道交叉对比、承接页一致性检查与技术埋点异常排除。\n参考思路：第一步确认埋点数据真实性与接口报错率；第二步按操作系统（iOS/Android）、渠道（社群/推文/外部广告）交叉切片，排查是否有特定机型白屏或诱导文案与落地页不符导致的断崖跳出。",
        "days_ago": 7.2,
    },

    # 6. 腾讯 · 5 题
    {
        "company_name": "腾讯",
        "job_title": "后端开发工程师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：困难】即时通讯（IM）在弱网环境（如进电梯、4G/Wi-Fi 切换）下，如何保证消息的「不丢、不重、有序」？请说明客户端与服务端的交互机制。",
        "answer_hint": "考察要点：应用层 ACK + 超时重传、客户端全局唯一 ID 去重、服务端单调递增 seq 排序。\n参考思路：不丢：应用层双向 ACK + 指数退避重传，连接中断时消息暂存本地队列；不重：客户端生成唯一 MsgID，服务端 Redis 去重窗口校验；有序：服务端在会话维度维护单调递增 Sequence ID，客户端按 Seq 排序缓冲渲染。",
        "days_ago": 7.5,
    },
    {
        "company_name": "腾讯",
        "job_title": "后端开发（C++/Go）",
        "interview_round": "first",
        "question_type": "fundamentals",
        "question_text": "【难度：中等】对比 Linux 下的 select、poll 与 epoll：epoll 的边缘触发（ET）模式为什么必须搭配非阻塞 IO 使用？如果一次没把缓冲区读完会发生什么？",
        "answer_hint": "考察要点：事件仅通知一次的特性、避免 read 阻塞线程及循环读至 EAGAIN。\n参考思路：ET 模式只在状态发生变化（无数据变为有数据）时通知一次；若使用阻塞 IO，当循环读取到无数据时 read 将直接挂死线程；若一次未读完且没有后续新数据到达，剩余数据将永远留在缓冲区得不到处理，导致饥饿。",
        "days_ago": 7.8,
    },
    {
        "company_name": "腾讯",
        "job_title": "社交产品经理",
        "interview_round": "second",
        "question_type": "behavioral",
        "question_text": "【难度：中等】在带熟人关系的工具产品中（如阅读、听歌），「好友动态展示」既能拉活又容易制造社交压力，你会如何设计既促活又不引起隐私反感的交互机制？",
        "answer_hint": "考察要点：弱关系与强关系边界、默认隐私保护与单向/双向可见粒度控制。\n参考思路：核心原则为「克制披露与主动授权」；默认开启仅自己可见或模糊状态（如仅展示“好友也在听”不指名道姓）；提供一键无痕隐私模式；动态流以兴趣聚合而非单纯曝光个人习惯。",
        "days_ago": 8.1,
    },
    {
        "company_name": "腾讯",
        "job_title": "测试开发工程师",
        "interview_round": "first",
        "question_type": "project",
        "question_text": "【难度：中等】针对高并发抢红包核心接口，除了基本功能校验，你会如何设计并发压测场景、资金账务一致性校验以及弱网重复提交的异常测试矩阵？",
        "answer_hint": "考察要点：超发/少发边界、幂等性验证、压测梯度与资金对账脚本。\n参考思路：测试场景覆盖瞬时尖峰阶梯压测（模拟春晚零点并发）；异常矩阵涵盖网络超时重试、用户连点攻击；资金链路编写严格的离线与准实时对账脚本，校验总发包金额与拆解入账总和严格相等。",
        "days_ago": 8.4,
    },
    {
        "company_name": "腾讯",
        "job_title": "数据分析师",
        "interview_round": "first",
        "question_type": "behavioral",
        "question_text": "【难度：中等】某内容社区改版后，DAU 上涨 3%，但人均使用时长下降 5%，你会如何判断这是「找内容效率提升（好现象）」还是「内容黏性下降（坏现象）」？",
        "answer_hint": "考察要点：结合次日留存、核心转化率、分用户群（新老用户）下钻综合判定。\n参考思路：不能仅看总时长指标；需下钻核心消费行为（点赞率、收藏率、完播率）；若核心消费转化率上升且次周留存率稳定提升，说明信息分发更高效；反之若空耗跳出率攀升，则属于内容体验受损。",
        "days_ago": 8.7,
    },

    # 7. 美团 · 5 题
    {
        "company_name": "美团",
        "job_title": "Java 后端开发",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：中等】外卖订单支付成功但第三方回调超时时，如何通过「状态机 + 幂等表 + 定时/延迟补偿」保证订单状态、优惠券核销与骑手派单的最终一致性？",
        "answer_hint": "考察要点：有限状态机防乱序跃迁、主动查单兜底与分布式事务最终一致。\n参考思路：设计严密的有限状态机（FSM）防止从已退款逆向回到已支付；数据库唯一流水约束防止重复消费回调；配合消息延迟队列主动轮询第三方支付网关查单，超时未收录则触发可靠补偿取消订单并释放锁券。",
        "days_ago": 9.0,
    },
    {
        "company_name": "美团",
        "job_title": "后端开发工程师",
        "interview_round": "first",
        "question_type": "fundamentals",
        "question_text": "【难度：中等】MySQL InnoDB 在可重复读（RR）隔离级别下，MVCC 和 Next-Key Lock 分别是如何处理快照读与当前读的幻读问题的？什么情况会导致行锁升级或锁范围扩大？",
        "answer_hint": "考察要点：ReadView 机制、间隙锁+记录锁、非索引列更新导致全表扫描加锁。\n参考思路：快照读（普通 SELECT）基于事务启动时的 ReadView 和 Undo Log 链避免幻读；当前读（SELECT FOR UPDATE / UPDATE）基于 Next-Key Lock（记录锁 + 间隙锁）锁死区间防止并发 INSERT；若更新条件无索引则会导致全表所有行及间隙全部被锁。",
        "days_ago": 9.3,
    },
    {
        "company_name": "美团",
        "job_title": "本地生活产品经理",
        "interview_round": "second",
        "question_type": "behavioral",
        "question_text": "【难度：中等】开学季在高校推广校园团餐/拼单业务，相比白领写字楼场景，校园在需求特征与履约交付上有哪些本质差异？你会怎么调整产品设计？",
        "answer_hint": "考察要点：宿舍楼/校门定点集中配送、价格敏感度高、课表驱动的极端波峰。\n参考思路：校园场景具有极端集中的下课下训波峰（12:00 / 17:30）；配送受限无法入户，需采取宿舍楼前定点柜取餐；产品机制主打好友宿舍同城拼单凑起送费与满减，界面凸显预约自提选项缓解运力瞬间挤兑。",
        "days_ago": 9.6,
    },
    {
        "company_name": "美团",
        "job_title": "商业分析师",
        "interview_round": "first",
        "question_type": "project",
        "question_text": "【难度：中等】某城市晚高峰外卖履约超时率突然环比上升 8%，请从供给侧（运力/商家）、需求侧（订单距离/客单）和调度策略三个维度逐层下钻定位。",
        "answer_hint": "考察要点：公式化拆解（出餐时长 + 等餐时长 + 配送时长）与外部天气因素剥离。\n参考思路：拆解公式：履约时长 = 商家出餐耗时 + 骑手到店等餐耗时 + 在途配送耗时；按网格（Grid）分析是否有突发暴雨恶劣天气导致压单；排查商家端是否有爆单压仓，以及调度系统是否分配了过长逆向顺风单。",
        "days_ago": 9.9,
    },
    {
        "company_name": "美团",
        "job_title": "商家运营",
        "interview_round": "first",
        "question_type": "behavioral",
        "question_text": "【难度：中等】面向新入驻的一批区域连锁茶饮商户，在平台补贴预算有限的前提下，如何设计前 30 天的起量与复购方案，避免「一停补贴就掉单」？",
        "answer_hint": "考察要点：用神券/满减抓首单，配合会员储值、评价积累与私域复购留住自然流量。\n参考思路：前 7 天通过精准神券与爆品尝鲜价引爆单量并积累真实 5 星好评；中段通过入会赠饮拉动品牌忠诚会员建立；后期推出“次周二件半价”券锁定二次复购习惯，以服务质量与招牌留住核心客群。",
        "days_ago": 10.2,
    },

    # 8. 小红书 · 4 题
    {
        "company_name": "小红书",
        "job_title": "推荐算法工程师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：困难】双列瀑布流相比单列全屏流，在点击率预估（CTR）与多目标融合（点击、点赞、收藏、评论、停留）上有哪些独特的建模难点与位置偏置问题？",
        "answer_hint": "考察要点：多卡片同屏竞争、封面/标题强相关、曝光定义偏差与多目标权重调优。\n参考思路：单列全屏流属于被动强迫消费，而双列瀑布流为主动点击决策，封面图和标题对初筛影响极大；建模中存在左右列阅读视线偏差与滑屏快速扫过的无效曝光伪负例；多目标需要解耦点击与内容深消费。",
        "days_ago": 10.5,
    },
    {
        "company_name": "小红书",
        "job_title": "社区产品经理",
        "interview_round": "second",
        "question_type": "behavioral",
        "question_text": "【难度：中等】UGC 社区中「隐蔽营销软广」与「真实经验分享」边界模糊，你会如何设计一套兼顾创作者积极性与普通用户信任度的识别治理与流量分级机制？",
        "answer_hint": "考察要点：内容信号+账号行为联合判别、误杀申诉通道与报备商单透明化。\n参考思路：依托文本语义、外部跳转高频词与商户关联网络构建多模态灰产风控；引导正规商业合作打上“赞助合作”透明标并获得流量保底；未报备软广降权限流并向创作者清晰提示违规原因与整改通道。",
        "days_ago": 10.8,
    },
    {
        "company_name": "小红书",
        "job_title": "内容运营",
        "interview_round": "first",
        "question_type": "behavioral",
        "question_text": "【难度：中等】选一个你最熟悉的小红书垂类，拆解近半年兴起的一个细分内容趋势，并策划一期面向高校毕业季的话题活动（需包含激励机制、分发路径与验收指标）。",
        "answer_hint": "考察要点：网感与垂类洞察、UGC 降低创作门槛的设计以及全链路转化指标。\n参考思路：以校园求职/租房避坑垂类为例，策划“毕业第一站真实避坑日记”话题；提供开箱即用笔记模板与官方流量扶持（薯条券奖励）；核心验收指标包括有效发帖数、互动量与话题曝光量。",
        "days_ago": 11.1,
    },
    {
        "company_name": "小红书",
        "job_title": "前端开发工程师",
        "interview_round": "first",
        "question_type": "project",
        "question_text": "【难度：中等】实现双列不等高瀑布流时，如何避免图片高度未知造成的页面剧烈跳动（CLS）？当用户下滑加载上千条笔记时如何做虚拟列表回收防内存溢出？",
        "answer_hint": "考察要点：服务端下发宽高比占位、绝对定位分列计算与视口内外 DOM 回收策略。\n参考思路：服务端接口提前下发封面图片的原始宽高比（aspect_ratio），前端在图片渲染前提前通过 padding-bottom 或 aspect-ratio CSS 占位防抖；引入虚拟长列表机制仅保留可视区域上下两屏 DOM，超限部分移除节点保留高度占位。",
        "days_ago": 11.4,
    },

    # =========================================================================
    # 板块三：硬核科技与智能生态（2 家 · 8 题）
    # =========================================================================
    # 9. 华为 · 4 题
    {
        "company_name": "华为",
        "job_title": "算法与调度工程师",
        "interview_round": "second",
        "question_type": "algorithm",
        "question_text": "【难度：中等】给定一个有向无环图（DAG）表示的微服务编译依赖关系及各服务耗时，在最多支持 M 个并发编译节点的情况下，如何求完成全部编译的最短总时间？",
        "answer_hint": "考察要点：拓扑排序、关键路径（Critical Path）与优先队列模拟任务调度。\n参考思路：首先根据前驱依赖构建入度数组和后继邻接表；利用小顶堆（PriorityQueue）维护当前 M 个并发节点的空闲时间，当前驱任务全部执行完成时动态入堆分配给最早可用的节点。",
        "days_ago": 11.8,
    },
    {
        "company_name": "华为",
        "job_title": "计算机网络工程师",
        "interview_round": "first",
        "question_type": "fundamentals",
        "question_text": "【难度：中等】TCP 拥塞控制中的慢启动、拥塞避免与快速重传是如何协同工作的？在高丢包无线通信场景下，传统基于丢包的拥塞控制算法为什么吞吐会骤降？",
        "answer_hint": "考察要点：误把链路随机丢包当成网络拥塞折半窗口，以及 BBR 等新算法的改进思路。\n参考思路：传统 Reno/Cubic 将数据包丢失作为网络拥塞的唯一信号，一旦丢包直接将拥塞窗口 cwnd 减半，而无线网络经常由于信号衰减出现随机瞬时丢包，导致带宽远未吃满却自我限速；现代算法如 BBR 改为通过测量瓶颈带宽与最小 RTT 来主动控速。",
        "days_ago": 12.1,
    },
    {
        "company_name": "华为",
        "job_title": "C++/嵌入式开发",
        "interview_round": "second",
        "question_type": "fundamentals",
        "question_text": "【难度：困难】多线程无锁队列基于 CAS 实现时常遇到 ABA 问题，请解释其产生原因，并说明在 C++ 高并发或资源受限的嵌入式环境中如何规避。",
        "answer_hint": "考察要点：带版本号/标签的双字 CAS（Tagged Pointer）、内存序与危险指针（Hazard Pointer）。\n参考思路：线程一读取指针 A，在准备 CAS 交换前线程二将 A 修改为 B 又修改回 A，导致线程一误判状态未变；常用规避策略包括将 64 位指针拆分为带版本号递增的 Tagged Pointer 配合双字 CAS，以及配合 RCU 或 Hazard Pointer 管理内存生命周期。",
        "days_ago": 12.4,
    },
    {
        "company_name": "华为",
        "job_title": "通用综合 / 行为面",
        "interview_round": "hr",
        "question_type": "behavioral",
        "question_text": "【难度：中等】讲一次你在团队项目中遇到严重技术分歧或交付临近延期的真实经历：当时你如何推动决策并稳住局面的？复盘来看还有哪些改进空间？",
        "answer_hint": "考察要点：STAR 闭环、抗压沟通能力与主动担当意识。\n参考思路：建议严格围绕 STAR 法则展开，重点讲述如何用客观数据或原型对比替代主观争吵，如何在延期风险下果断砍掉非核心边缘功能保障主链路按时发布，体现狼性执行力与善后复盘意识。",
        "days_ago": 12.7,
    },

    # 10. 小米 · 4 题
    {
        "company_name": "小米",
        "job_title": "客户端 / Android 开发",
        "interview_round": "first",
        "question_type": "fundamentals",
        "question_text": "【难度：中等】Android 主线程的 Looper.loop() 是一个死循环，为什么它本身不会触发 ANR？真正触发 ANR 的条件是什么，线上如何捕获并定位主线程卡顿？",
        "answer_hint": "考察要点：Linux epoll 休眠唤醒机制、输入事件/广播超时阈值与 WatchDog/Choreographer 监控。\n参考思路：Looper.loop() 底层基于 Linux epoll 机制，无消息时主线程进入阻塞睡眠让出 CPU；真正触发 ANR 是因为在某条消息的执行过程中耗时超出了系统阈值（按键 5s，广播 10s）；线上可通过 Choreographer 监听帧率或自定义 WatchDog 线程抓取调用栈堆栈。",
        "days_ago": 13.0,
    },
    {
        "company_name": "小米",
        "job_title": "AIoT / 跨端架构师",
        "interview_round": "second",
        "question_type": "system_design",
        "question_text": "【难度：中等】设计「人车家全生态」的跨设备无缝流转（如手机导航流转至车机、回家自动联动智能家居），在弱网或局域网断外网环境下如何保障低延迟与状态一致？",
        "answer_hint": "考察要点：本地局域网直连发现（mDNS/蓝牙辅助）、离线指令队列与云端状态最终同步。\n参考思路：采用局域网 mDNS/CoAP 与蓝牙双通道快速邻近发现与握手，摆脱对公网中转的强依赖；设计端侧本地消息队列，当设备断网时先执行本地预控，待网络恢复后通过向量时钟或时间戳冲突消解进行云端最终一致性回写。",
        "days_ago": 13.3,
    },
    {
        "company_name": "小米",
        "job_title": "互联网产品经理",
        "interview_round": "second",
        "question_type": "behavioral",
        "question_text": "【难度：中等】手机系统内置应用（如应用商店、日历、浏览器）既背负商业化营收目标，又要保护硬件用户口碑，你会如何设计克制且高效的商业化触点？",
        "answer_hint": "考察要点：场景强相关推荐、频控与一键关闭机制、ARPU 与用户投诉率的平衡。\n参考思路：遵循“场景高度契合与不打扰”原则；推荐位仅在用户有明确意图（如日历行程添加车票时提示叫车）时触达；提供永久清晰的一键关闭开关，设立严格的频控与负反馈扣减机制，保护硬件品牌基本盘。",
        "days_ago": 13.6,
    },
    {
        "company_name": "小米",
        "job_title": "项目经理",
        "interview_round": "hr",
        "question_type": "behavioral",
        "question_text": "【难度：中等】新品软件封板前一周突然暴露一个偶发死机 Bug，研发希望延期、市场要求按期发布、测试坚持不签字，作为负责人你如何推动排障与制定止损预案？",
        "answer_hint": "考察要点：风险量化（复现概率与影响面）、灰度/OTA 兜底预案与跨部门对齐节奏。\n参考思路：首先集中核心技术骨干定位根本原因并用自动化脚本跑压力测试量化复现概率；若属于极端极小概率，制定封板后首日通过静默热更新/Day-1 OTA 修复的预案；拉齐各方认知签署风险受控放行备忘录。",
        "days_ago": 14.0,
    },
]


async def seed_interview_questions():
    print("=" * 65)
    print("【职镜 RoleLens】校招高频精选面试题种子数据批量导入工具")
    print("=" * 65)

    now_utc = datetime.now(timezone.utc)

    async with AsyncSessionLocal() as session:
        # 1. 寻找合适的管理员或系统用户 profile_id 作为官方发布人
        admin_profile = (
            await session.execute(
                select(UserProfile)
                .join(User, User.id == UserProfile.user_id)
                .where(User.role == "admin")
                .limit(1)
            )
        ).scalar_one_or_none()

        if not admin_profile:
            admin_profile = (
                await session.execute(select(UserProfile).limit(1))
            ).scalar_one_or_none()

        if not admin_profile:
            raise RuntimeError("数据库中未找到任何有效用户，无法绑定发布人。")

        seed_user_id = admin_profile.id
        print(f"[*] 绑定官方发布人 Profile ID: {seed_user_id}")

        # 2. 查询当前库中已有的题目 hash 与 (company_name, question_text) 组合
        existing_hashes = set(
            (
                await session.execute(
                    select(CompanyInterviewQuestion.question_hash)
                )
            ).scalars().all()
        )

        existing_pairs = set(
            (
                await session.execute(
                    select(
                        func.trim(CompanyInterviewQuestion.company_name),
                        func.trim(CompanyInterviewQuestion.question_text),
                    )
                )
            ).all()
        )

        print(f"[*] 库内已有记录数: {len(existing_hashes)}")

        # 3. 逐条处理种子数据，计算 hash 并校验幂等性
        inserted_count = 0
        skipped_count = 0
        company_stats: dict[str, int] = {}

        for item in RAW_SEED_DATA:
            comp_name = item["company_name"].strip()
            job_title = item["job_title"].strip()
            raw_q = sanitize_pii_text(item["question_text"].strip())
            raw_hint = (
                sanitize_pii_text(item["answer_hint"].strip())
                if item.get("answer_hint")
                else None
            )

            norm_comp = normalize_company_name(comp_name)
            norm_q = _normalize_question_for_hash(raw_q)
            q_hash = hashlib.sha256(f"{norm_comp}|{norm_q}".encode("utf-8")).hexdigest()

            # 幂等校验：检查 (company_name, question_text) 及 hash
            if (comp_name, raw_q) in existing_pairs or q_hash in existing_hashes:
                skipped_count += 1
                company_stats[comp_name] = company_stats.get(comp_name, 0)
                continue

            created_time = now_utc - timedelta(days=item.get("days_ago", 1.0))

            question_entity = CompanyInterviewQuestion(
                id=uuid.uuid4(),
                user_id=seed_user_id,
                company_name=comp_name,
                normalized_company_name=norm_comp,
                job_title=job_title,
                interview_round=item["interview_round"],
                question_type=item["question_type"],
                question_text=raw_q,
                answer_hint=raw_hint,
                question_hash=q_hash,
                credits_awarded=0,
                status="published",
                admin_reply="校招高频精选真题（官方教研组整理）",
                created_at=created_time,
            )

            session.add(question_entity)
            existing_hashes.add(q_hash)
            existing_pairs.add((comp_name, raw_q))
            inserted_count += 1
            company_stats[comp_name] = company_stats.get(comp_name, 0) + 1

        await session.commit()

        print("-" * 65)
        print(f"[+] 本次新增导入条数: {inserted_count} 条")
        print(f"[-] 本次跳过重复条数: {skipped_count} 条")
        print("-" * 65)
        print("[*] 各企业本次导入明细:")
        for c, count in company_stats.items():
            print(f"    - {c}: 新增 {count} 题")

        # 4. 统计数据库最终各企业总题数
        final_comp_rows = (
            await session.execute(
                select(
                    func.trim(CompanyInterviewQuestion.company_name).label("comp"),
                    func.count(CompanyInterviewQuestion.id).label("total"),
                )
                .where(CompanyInterviewQuestion.status.in_(("published", "approved")))
                .group_by(func.trim(CompanyInterviewQuestion.company_name))
                .order_by(func.count(CompanyInterviewQuestion.id).desc())
            )
        ).all()

        total_published = sum(r.total for r in final_comp_rows)
        print("=" * 65)
        print(f"【库内有效真题总计】: {total_published} 道，覆盖企业 {len(final_comp_rows)} 家")
        print("各企业题库现状:")
        for r in final_comp_rows:
            print(f"    • {r.comp}: {r.total} 道真题")
        print("=" * 65)

    return inserted_count, skipped_count


if __name__ == "__main__":
    asyncio.run(seed_interview_questions())
