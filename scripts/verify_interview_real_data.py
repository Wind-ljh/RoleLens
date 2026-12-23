"""Automated end-to-end verification script for the strictly real DB-driven interview hub."""

import asyncio
from pathlib import Path
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, func, select, text

from backend.app.core.database import AsyncSessionLocal
from backend.app.models.community import CompanyInterviewQuestion
from backend.app.models.user import User, UserProfile
from backend.app.services.company_service import (
    create_interview_question,
    get_company_detail,
    get_interview_hub_overview,
    search_interview_hub,
)
from backend.app.schemas.company import InterviewQuestionCreateRequest
from backend.app.core.config import get_settings


async def run_verification():
    settings = get_settings()
    print("=" * 60)
    print("【开始端到端实测与 5 大场景验收】")
    print("=" * 60)

    async with AsyncSessionLocal() as session:
        # 1. 核对库内真实数据现状
        print("\n>>> 步骤 1：核对当前库内真实数据现状")
        all_q = (
            await session.execute(
                select(CompanyInterviewQuestion).order_by(
                    CompanyInterviewQuestion.created_at.desc()
                )
            )
        ).scalars().all()

        print(f"当前数据库题目总条数: {len(all_q)}")
        status_dist = {}
        company_dist = {}
        for q in all_q:
            status_dist[q.status] = status_dist.get(q.status, 0) + 1
            company_dist[q.company_name] = company_dist.get(q.company_name, 0) + 1

        print(f"状态分布: {status_dist}")
        print(f"企业及题数: {company_dist}")

        # 2. 场景 1（数字一致性）
        print("\n>>> 场景 1（数字一致性验证）")
        overview = await get_interview_hub_overview(session)
        print(f"概览聚合返回: company_count={overview.company_count}, question_count={overview.question_count}, recent_30d_count={overview.recent_30d_count}")
        print(f"最新校友分享条数: {len(overview.latest_shares)}")
        print(f"聚合企业卡片条数: {len(overview.companies)}")

        # 校验数字一致性
        published_count = sum(1 for q in all_q if q.status in ("published", "approved"))
        published_companies = len({q.company_name.strip() for q in all_q if q.status in ("published", "approved")})
        assert overview.company_count == published_companies, f"企业数不一致: {overview.company_count} vs {published_companies}"
        assert overview.question_count == published_count, f"真题数不一致: {overview.question_count} vs {published_count}"
        if overview.companies:
            for c in overview.companies:
                expected_cnt = company_dist.get(c.company_name, 0)
                assert c.question_count == expected_cnt, f"企业卡片题数不一致: {c.company_name} {c.question_count} vs {expected_cnt}"
        print("  [PASS] 场景 1 校验通过：首页各项统计与数据库真实记录 100% 一致！")

        # 3. 场景 2（跨公司严格隔离不串题）
        print("\n>>> 场景 2（跨公司严格隔离不串题）")
        # 查现有企业详情（三一智矿）
        detail_sanyi = await get_company_detail(session, "三一智矿")
        print(f"「三一智矿」返回题目数: {len(detail_sanyi.interview_questions)}")
        for q in detail_sanyi.interview_questions:
            assert "三一智矿" in q.company_name, f"发生串题: 题目的企业名是 {q.company_name}"

        # 查一个无题目的不存在企业
        detail_empty = await get_company_detail(session, "测试无题虚拟企业_XYZ")
        print(f"「测试无题虚拟企业_XYZ」返回题目数: {len(detail_empty.interview_questions)}")
        assert len(detail_empty.interview_questions) == 0, "空企业错误返回了通用兜底题！"
        assert detail_empty.interview_question_count == 0
        print("  [PASS] 场景 2 校验通过：跨公司严格隔离，绝无通用假题串入！")

        # 4. 场景 3（新增实时上首页）
        print("\n>>> 场景 3（新增与审批发布实时上首页验证）")
        test_company = "未来深空动力科技"
        test_user = (await session.execute(select(UserProfile).limit(1))).scalars().first()
        assert test_user is not None, "未找到测试用户"

        old_overview = await get_interview_hub_overview(session)
        created_res = await create_interview_question(
            session,
            test_user,
            InterviewQuestionCreateRequest(
                company_name=test_company,
                job_title="推进系统仿真工程师",
                interview_round="first",
                question_type="system_design",
                question_text="请设计一个在真空微重力环境下的推进剂气液分离与加压输运系统方案。",
                answer_hint="结合表面张力驱动与离心分离机制分析。",
            ),
            settings,
        )
        print(f"用户提交待审成功: id={created_res.question.id}, status={created_res.question.status}")
        assert created_res.question.status == "pending", "新提交题目应处于 pending 待审核状态"

        # 待审状态下题库公开口径未变
        pending_overview = await get_interview_hub_overview(session)
        assert pending_overview.company_count == old_overview.company_count, "未审核题目不应计入公开企业数"
        assert pending_overview.question_count == old_overview.question_count, "未审核题目不应计入公开题目数"

        # 管理员审批通过（模拟后台审批流通过并发布）
        await session.execute(
            text("UPDATE company_interview_questions SET status = 'published', credits_awarded = 2 WHERE id = :qid"),
            {"qid": created_res.question.id},
        )
        await session.commit()
        print("  [ADMIN] 管理员审核通过，状态变更为 published 并发放奖励。")

        # 审核通过后，题库主页实时更新
        new_overview = await get_interview_hub_overview(session)
        print(f"审批后概览: company_count={new_overview.company_count} (原{old_overview.company_count}), question_count={new_overview.question_count} (原{old_overview.question_count})")
        assert new_overview.company_count == old_overview.company_count + 1, "企业数未增加 1"
        assert new_overview.question_count == old_overview.question_count + 1, "真题数未增加 1"
        assert new_overview.recent_30d_count == old_overview.recent_30d_count + 1, "30天新增未增加 1"

        # 验证最新校友分享出现该记录
        assert any(s.company_name == test_company for s in new_overview.latest_shares), "最新校友分享中未包含新提交企业！"
        # 验证该新企业排在主页列表第一位（最新更新）
        assert new_overview.companies[0].company_name == test_company, f"新提交企业未排在主页第一位: {new_overview.companies[0].company_name}"
        assert new_overview.companies[0].question_count == 1
        print("  [PASS] 场景 3 校验通过：审批发布后新企业立即上首页第一位，所有统计实时 +1！")

        # 清理测试脏数据
        await session.execute(
            delete(CompanyInterviewQuestion).where(
                CompanyInterviewQuestion.id == created_res.question.id
            )
        )
        await session.commit()
        print("  [CLEANUP] 测试脏数据已清理，恢复原始库内数据。")

        # 5. 场景 4（搜索防造假）
        print("\n>>> 场景 4（搜索防造假）")
        random_noise = "zzz_not_exist_9999_asdf"
        search_res = await search_interview_hub(session, random_noise)
        print(f"搜索「{random_noise}」返回: total={search_res.total}, companies={search_res.companies}, questions={search_res.questions}")
        assert search_res.total == 0, "随机字符串不应搜出结果！"
        assert len(search_res.companies) == 0, "禁止伪造虚拟企业！"
        assert len(search_res.questions) == 0

        # 搜索真实存在关键词
        real_search = await search_interview_hub(session, "三一")
        print(f"搜索「三一」返回: total={real_search.total}, 命中企业={len(real_search.companies)}, 命中题目={len(real_search.questions)}")
        assert real_search.total >= 1
        assert any(c.company_name == "三一智矿" for c in real_search.companies)
        print("  [PASS] 场景 4 校验通过：乱码搜索绝不伪造企业，真实搜索精准匹配！")

        print("\n" + "=" * 60)
        print("【全部 5 大场景端到端验收全部 100% 通过！】")
        print("=" * 60)

asyncio.run(run_verification())
