import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import {
  ChevronDown,
  ChevronRight,
  MessageSquare,
  Plus,
  Search,
  Sparkles,
  Target,
} from "lucide-react";

import type {
  CopilotActionType,
  InterviewQuestionItem,
  InterviewQuestionType,
  InterviewRound,
  UserProfile,
} from "@/types/api";
import { api } from "@/lib/api";
import { EASE_OUT_EXPO, SPRING_SNAPPY } from "@/lib/motion";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { CompanyAvatar } from "@/components/CompanyAvatar";
import { cn } from "@/lib/utils";

const ROUND_LABELS: Record<InterviewRound, string> = {
  first: "一面",
  second: "二面",
  third: "三面",
  hr: "HR面",
  written_test: "笔试",
};

const TYPE_LABELS: Record<InterviewQuestionType, string> = {
  project: "项目与经历深挖",
  algorithm: "专业笔试 / 算法",
  fundamentals: "专业基础知识",
  system_design: "业务与方案设计",
  behavioral: "综合行为面",
};

interface CompanyGroupItem {
  name: string;
  updated: string;
  count: number;
  recentAdd?: number;
  desc?: string;
}

const COMPANY_GROUPS: ReadonlyArray<{
  id: string;
  title: string;
  subtitle: string;
  featured: CompanyGroupItem;
  others: CompanyGroupItem[];
}> = [
  {
    id: "ai-frontier",
    title: "AI 与大模型前沿",
    subtitle: "点击任意企业查看全部真题并生成备考突击包",
    featured: {
      name: "星辰智能科技有限公司",
      updated: "1 天前更新",
      count: 12,
      recentAdd: 5,
      desc: "聚焦智能体工作流与企业级检索研发，重点考察大模型应用落地、后端并发服务及检索精度优化实战经验。",
    },
    others: [
      { name: "深度求索", updated: "2 天前更新", count: 24 },
      { name: "智谱 AI", updated: "3 天前更新", count: 19 },
      { name: "月之暗面", updated: "5 天前更新", count: 16 },
      { name: "阿里云通义实验室", updated: "1 周前更新", count: 28 },
    ],
  },
  {
    id: "big-tech",
    title: "互联网、运营与产品综合",
    subtitle: "覆盖产品、运营、市场、设计、职能及技术研发高频题目",
    featured: {
      name: "美团",
      updated: "2 小时前更新",
      count: 68,
      recentAdd: 16,
      desc: "涵盖产品策划、用户运营、市场营销、人力资源、商业分析与研发多职能校招与日常实习面经。",
    },
    others: [
      { name: "字节跳动", updated: "昨天更新", count: 78 },
      { name: "腾讯", updated: "2 天前更新", count: 64 },
      { name: "华为", updated: "3 天前更新", count: 52 },
      { name: "小米", updated: "4 天前更新", count: 33 },
    ],
  },
  {
    id: "soe-finance-edu",
    title: "央国企、金融财务与教研综合",
    subtitle: "覆盖金融财会、法务职能、工程制造、医药与教育科研方向",
    featured: {
      name: "中国核工业 / 央国企综合",
      updated: "1 天前更新",
      count: 34,
      recentAdd: 7,
      desc: "聚焦结构化群面、专业基础知识、公文与综合素质面试，覆盖工程、财会、法务与管培岗位。",
    },
    others: [
      { name: "中信证券", updated: "2 天前更新", count: 29 },
      { name: "招商银行", updated: "3 天前更新", count: 36 },
      { name: "迈瑞医疗", updated: "5 天前更新", count: 21 },
      { name: "新东方 / 高教机构", updated: "1 周前更新", count: 18 },
    ],
  },
];

const LATEST_ALUMNI_SHARES = [
  { company: "字节跳动", type: "项目深挖", time: "2小时前", highlight: false },
  { company: "腾讯", type: "算法题", time: "昨天", highlight: false },
  { company: "星辰智能科技有限公司", type: "系统设计", time: "2天前", highlight: true },
  { company: "美团", type: "基础知识", time: "3天前", highlight: false },
];

const FALLBACK_SAMPLE_QUESTIONS: InterviewQuestionItem[] = [
  {
    id: "sample-1",
    company_name: "星辰智能科技有限公司",
    job_title: "AI Agent 应用开发实习生",
    interview_round: "first",
    question_type: "project",
    question_text:
      "在你的简历推荐系统项目中，你如何避免大模型抽取岗位门槛时出现胡编乱造？如果遇到跨平台标点格式或换行差异，怎么准确定位回原公告里的那句话？",
    answer_hint:
      "先说明不能让模型自己判断抽取是否可信，而是由后置程序按原文精确子串匹配，再对全半角符号与空格做归一化并映射回原文位置；无法完全对上的条件只标为“待确认”，避免误删合适岗位。",
    credits_awarded: 2,
    status: "published",
    created_at: "2026-12-16T10:00:00Z",
  },
  {
    id: "sample-2",
    company_name: "星辰智能科技有限公司",
    job_title: "后端研发实习生",
    interview_round: "second",
    question_type: "system_design",
    question_text:
      "当关键词检索索引需要在低配服务器上定时刷新，同时外部重排服务偶尔出现超时或限流时，如何设计缓存替换与降级链路，保证线上推荐稳定且内存不溢出？",
    answer_hint:
      "数据库事务提交后再触发异步锁串行构建新索引，构建完成立刻替换引用并释放旧索引内存；外部服务设置短超时并捕获限流状态码，异常时无缝回退到基础融合排序，同时在界面温和提示用户。",
    credits_awarded: 2,
    status: "published",
    created_at: "2026-12-12T10:00:00Z",
  },
  {
    id: "sample-3",
    company_name: "星辰智能科技有限公司",
    job_title: "算法工程实习生",
    interview_round: "first",
    question_type: "algorithm",
    question_text:
      "给出一组带时间戳和多个来源标识的岗位列表，要求按有效发布时间取最新一条合并并支持滑窗统计最近 7 天在招岗位，如何写空间复杂度最优的归并去重方案？",
    answer_hint:
      "可使用哈希表按唯一业务键维护最大发布时间戳，再结合双指针或按自然日桶聚合完成 7 天滑窗统计，时间复杂度 O(n)。",
    credits_awarded: 2,
    status: "published",
    created_at: "2026-12-08T10:00:00Z",
  },
];

function useCountUp(target: number, reduced: boolean | null): number {
  const [val, setVal] = useState(reduced ? target : 0);
  useEffect(() => {
    if (reduced) {
      setVal(target);
      return;
    }
    let raf = 0;
    const start = performance.now();
    const duration = 650;
    const step = (now: number) => {
      const p = Math.min(1, (now - start) / duration);
      setVal(Math.round(target * (1 - Math.pow(1 - p, 3))));
      if (p < 1) raf = window.requestAnimationFrame(step);
    };
    raf = window.requestAnimationFrame(step);
    return () => window.cancelAnimationFrame(raf);
  }, [target, reduced]);
  return val;
}

export interface InterviewHubPageProps {
  refreshToken?: number;
  profile: UserProfile | null;
  activeResumeId: string | null;
  activeResumeLabel?: string;
  onShareQuestion: (companyName?: string) => void;
  onAskCopilot: (context: {
    actionType?: CopilotActionType;
    companyName?: string;
    questionId?: string;
    questionText?: string;
    resumeId?: string | null;
    prompt?: string;
    autoSend?: boolean;
  }) => void;
}

export function InterviewHubPage({
  refreshToken = 0,
  profile,
  activeResumeId,
  activeResumeLabel,
  onShareQuestion,
  onAskCopilot,
}: InterviewHubPageProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const reduced = useReducedMotion();

  const selectedCompany = searchParams.get("company")?.trim() || null;

  // Overview search
  const [overviewQuery, setOverviewQuery] = useState("");

  // Company bank states
  const [loadingBank, setLoadingBank] = useState(false);
  const [questions, setQuestions] = useState<InterviewQuestionItem[]>([]);
  const [roundFilter, setRoundFilter] = useState<"all" | InterviewRound>("all");
  const [typeFilter, setTypeFilter] = useState<"all" | InterviewQuestionType>("all");
  const [detailSearch, setDetailSearch] = useState("");
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());

  const freeDailyRemaining = profile?.free_daily_advanced_remaining ?? 1;

  const statCompanies = useCountUp(58, reduced);
  const statQuestions = useCountUp(420, reduced);
  const statRecent = useCountUp(86, reduced);

  useEffect(() => {
    if (!selectedCompany) return;
    let cancelled = false;
    setLoadingBank(true);
    setRoundFilter("all");
    setTypeFilter("all");
    setDetailSearch("");

    api
      .getCompanyDetail(selectedCompany)
      .then((res) => {
        if (cancelled) return;
        const live = res.interview_questions ?? [];
        const merged =
          live.length > 0
            ? live
            : FALLBACK_SAMPLE_QUESTIONS.map((q) => ({
                ...q,
                company_name: selectedCompany,
              }));
        setQuestions(merged);
        setExpandedIds(merged[0] ? new Set([merged[0].id]) : new Set());
      })
      .catch(() => {
        if (cancelled) return;
        const fallback = FALLBACK_SAMPLE_QUESTIONS.map((q) => ({
          ...q,
          company_name: selectedCompany,
        }));
        setQuestions(fallback);
        setExpandedIds(new Set([fallback[0].id]));
      })
      .finally(() => {
        if (!cancelled) setLoadingBank(false);
      });

    return () => {
      cancelled = true;
    };
  }, [selectedCompany, refreshToken]);

  const filteredQuestions = useMemo(() => {
    const q = detailSearch.trim().toLowerCase();
    return questions.filter((item) => {
      if (roundFilter !== "all" && item.interview_round !== roundFilter) return false;
      if (typeFilter !== "all" && item.question_type !== typeFilter) return false;
      if (
        q &&
        !item.question_text.toLowerCase().includes(q) &&
        !item.job_title.toLowerCase().includes(q)
      ) {
        return false;
      }
      return true;
    });
  }, [questions, roundFilter, typeFilter, detailSearch]);

  const openCompany = (name: string) => {
    setSearchParams({ company: name });
  };

  const toggleAccordion = (id: string) => {
    setExpandedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  if (!selectedCompany) {
    const q = overviewQuery.trim().toLowerCase();
    return (
      <div className="flex flex-col min-h-[100dvh] bg-[#F7F8FA]">
        {/* Top white overview header */}
        <div className="bg-white border-b border-[#E5E7EB] px-4 sm:px-8 pt-5 sm:pt-7 pb-5 sm:pb-6 flex flex-col gap-4 sm:gap-5">
          <div className="flex flex-wrap items-center justify-between gap-5 max-w-[1220px] w-full mx-auto">
            <div className="flex flex-col gap-1">
              <h1 className="text-2xl font-bold tracking-tight text-slate-900">
                真实面试题库
              </h1>
              <p className="text-xs text-slate-500">
                来自校友与求职者分享的校招高频真题，结合你的简历智能备考
              </p>
            </div>

            <div className="flex flex-wrap items-center gap-4">
              <div className="px-5 py-2.5 rounded-xl border border-[#E5E7EB] bg-[#F7F8FA] flex items-center gap-6">
                <div className="flex flex-col items-center">
                  <span className="text-base font-bold text-slate-900">
                    {statCompanies}
                  </span>
                  <span className="text-[11px] text-slate-500">家企业</span>
                </div>
                <div className="w-px h-7 bg-[#E5E7EB]" />
                <div className="flex flex-col items-center">
                  <span className="text-base font-bold text-slate-900">
                    {statQuestions}
                  </span>
                  <span className="text-[11px] text-slate-500">道真题</span>
                </div>
                <div className="w-px h-7 bg-[#E5E7EB]" />
                <div className="flex flex-col items-center">
                  <span className="text-base font-bold text-emerald-600">
                    +{statRecent}
                  </span>
                  <span className="text-[11px] text-slate-500">近30天新增</span>
                </div>
              </div>

              <Button
                size="pill"
                onClick={() => onShareQuestion()}
                className="font-semibold active:scale-[0.98]"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>分享面试题（+2 点数）</span>
              </Button>
            </div>
          </div>

          <div className="max-w-[1220px] w-full mx-auto flex flex-col gap-3.5">
            <div className="relative">
              <Search className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 h-4 w-4 text-slate-400" />
              <Input
                value={overviewQuery}
                onChange={(e) => setOverviewQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && overviewQuery.trim()) {
                    openCompany(overviewQuery.trim());
                  }
                }}
                placeholder="搜索公司名称直达真题库，回车可查任意企业…"
                className="pl-10 h-11 rounded-xl bg-[#F7F8FA] text-xs"
              />
            </div>

            <div className="flex items-center gap-2 overflow-x-auto pb-0.5 text-xs">
              <span className="text-[11px] font-medium text-slate-400 shrink-0">
                最新校友分享
              </span>
              {LATEST_ALUMNI_SHARES.map((sh) => (
                <button
                  key={`${sh.company}-${sh.type}`}
                  type="button"
                  onClick={() => openCompany(sh.company)}
                  className={cn(
                    "px-3 py-1 rounded-full border whitespace-nowrap transition-colors active:scale-[0.97]",
                    sh.highlight
                      ? "bg-mint-50 border-mint-500/40 text-ink-800"
                      : "bg-[#F7F8FA] border-[#E5E7EB] text-slate-700 hover:bg-slate-100",
                  )}
                >
                  <strong className="text-slate-900">
                    {sh.company.replace("科技有限公司", "")}
                  </strong>{" "}
                  · {sh.type} · {sh.time}
                </button>
              ))}
            </div>
          </div>
        </div>

        {/* Grouped company wall */}
        <div className="p-8 max-w-[1220px] w-full mx-auto flex flex-col gap-8">
          {COMPANY_GROUPS.map((group) => {
            const matchFeatured = !q || group.featured.name.toLowerCase().includes(q);
            const matchedOthers = q
              ? group.others.filter((o) => o.name.toLowerCase().includes(q))
              : group.others;
            if (!matchFeatured && matchedOthers.length === 0) return null;

            return (
              <section key={group.id} className="flex flex-col gap-3.5">
                <div className="flex items-center justify-between">
                  <h2 className="text-sm font-bold text-slate-900">
                    {group.title}
                  </h2>
                  <span className="text-[11px] text-slate-400">
                    {group.subtitle}
                  </span>
                </div>

                <div className="flex flex-col lg:flex-row gap-4 items-stretch">
                  {matchFeatured && (
                    <motion.button
                      type="button"
                      whileHover={reduced ? undefined : { y: -3 }}
                      transition={{ duration: 0.2 }}
                      onClick={() => openCompany(group.featured.name)}
                      className="lg:w-[400px] shrink-0 text-left rounded-2xl mint-gradient border border-emerald-200/80 p-6 flex flex-col justify-between gap-6 transition-shadow hover:shadow-[0_10px_28px_rgba(3,26,22,0.06)]"
                    >
                      <div className="flex flex-col gap-3.5">
                        <div className="flex items-center justify-between">
                          <div className="flex items-center gap-3">
                            <CompanyAvatar name={group.featured.name} size="md" />
                            <span className="text-lg font-bold text-ink-900">
                              {group.featured.name.replace("科技有限公司", "")}
                            </span>
                          </div>
                          <span className="text-[11px] text-slate-500">
                            {group.featured.updated}
                          </span>
                        </div>
                        <p className="text-xs leading-relaxed text-slate-600">
                          {group.featured.desc}
                        </p>
                      </div>

                      <div className="flex items-end gap-10">
                        <div className="flex flex-col">
                          <span className="text-2xl font-bold text-ink-900">
                            {group.featured.count}
                          </span>
                          <span className="text-[10px] font-medium text-slate-500">
                            累计真题
                          </span>
                        </div>
                        {group.featured.recentAdd && (
                          <div className="flex flex-col">
                            <span className="text-2xl font-bold text-emerald-600">
                              +{group.featured.recentAdd}
                            </span>
                            <span className="text-[10px] font-medium text-slate-500">
                              近30天新增
                            </span>
                          </div>
                        )}
                      </div>
                    </motion.button>
                  )}

                  <div className="flex-1 grid grid-cols-1 sm:grid-cols-2 gap-3.5">
                    {matchedOthers.map((comp) => (
                      <motion.button
                        key={comp.name}
                        type="button"
                        whileHover={reduced ? undefined : { y: -2 }}
                        transition={{ duration: 0.18 }}
                        onClick={() => openCompany(comp.name)}
                        className="text-left rounded-2xl bg-white border border-[#E5E7EB] hover:border-mint-500/70 p-4 flex flex-col justify-between gap-3 transition-all"
                      >
                        <div className="flex items-center gap-3">
                          <CompanyAvatar name={comp.name} size="sm" />
                          <div className="flex flex-col min-w-0">
                            <span className="text-sm font-semibold text-slate-900 truncate">
                              {comp.name}
                            </span>
                            <span className="text-[11px] text-slate-400">
                              {comp.updated}
                            </span>
                          </div>
                        </div>
                        <div className="flex items-center justify-between text-xs pt-1">
                          <span className="text-slate-600">
                            <strong className="text-slate-900">{comp.count}</strong>{" "}
                            道真题
                          </span>
                          <ChevronRight className="h-3.5 w-3.5 text-slate-400" />
                        </div>
                      </motion.button>
                    ))}
                  </div>
                </div>
              </section>
            );
          })}
        </div>
      </div>
    );
  }

  /* Company question bank detail view */
  return (
    <div className="flex flex-col min-h-[100dvh] bg-[#F7F8FA]">
      <header className="sticky top-14 md:top-0 z-20 bg-white/95 backdrop-blur-sm border-b border-[#E5E7EB] px-4 sm:px-8 py-3 sm:py-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2 text-xs">
          <button
            type="button"
            onClick={() => setSearchParams({})}
            className="text-slate-500 hover:text-slate-900 font-medium"
          >
            面试题库
          </button>
          <span className="text-slate-300">/</span>
          <span className="font-semibold text-slate-900">{selectedCompany}</span>
        </div>
        {activeResumeLabel && (
          <span className="text-xs text-slate-500">
            当前备考关联简历：{activeResumeLabel}
          </span>
        )}
      </header>

      <div className="p-7 max-w-[1160px] w-full mx-auto flex flex-col gap-5">
        {/* Company mint banner */}
        <section className="rounded-2xl mint-gradient border border-emerald-200/80 p-6 flex flex-wrap items-center justify-between gap-5">
          <div className="flex items-center gap-4 min-w-0">
            <CompanyAvatar name={selectedCompany} size="lg" />
            <div className="flex flex-col gap-1.5 min-w-0">
              <div className="flex flex-wrap items-center gap-2.5">
                <h1 className="text-xl font-bold text-ink-900">
                  {selectedCompany}
                </h1>
                <span className="px-2.5 py-0.5 rounded-full bg-white border border-emerald-200 text-ink-800 text-xs font-semibold">
                  {questions.length} 道真实面经
                </span>
              </div>
              <span className="text-xs text-slate-600">
                结合该司高频真题与你的简历短板，快速生成针对性备考方案
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 shrink-0">
            <Button
              variant="outline"
              onClick={() => onShareQuestion(selectedCompany)}
              className="rounded-xl bg-white text-xs font-semibold active:scale-[0.98]"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>分享一道该司面试题（+2 点数）</span>
            </Button>
            <Button
              onClick={() =>
                onAskCopilot({
                  actionType: "interview_sprint",
                  companyName: selectedCompany,
                  resumeId: activeResumeId,
                  prompt: `请结合 ${selectedCompany} 的高频真题与我的简历，生成 Top 5 必考突击包`,
                  autoSend: true,
                })
              }
              className="rounded-xl text-xs font-bold active:scale-[0.98]"
            >
              <Target className="h-3.5 w-3.5" />
              <span>生成我的专属突击包</span>
              <span className="ml-1 px-1.5 py-0.5 rounded-full bg-white/80 text-ink-900 text-[10px] font-semibold">
                {freeDailyRemaining > 0 ? "今日免费 1/1" : "-2 点"}
              </span>
            </Button>
          </div>
        </section>

        {/* Smooth layoutId pill filters */}
        <section className="bg-white rounded-xl border border-[#E5E7EB] p-3.5 flex flex-col gap-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="text-slate-400 mr-1">面试轮次</span>
              {(["all", "first", "second", "third", "hr", "written_test"] as const).map(
                (r) => {
                  const active = roundFilter === r;
                  return (
                    <button
                      key={r}
                      type="button"
                      onClick={() => setRoundFilter(r)}
                      className={cn(
                        "relative px-3 py-1 rounded-full transition-colors",
                        active
                          ? "text-white font-medium"
                          : "text-slate-700 bg-[#F7F8FA] border border-hairline hover:bg-slate-100",
                      )}
                    >
                      {active && (
                        <motion.span
                          layoutId="roundFilterPill"
                          transition={SPRING_SNAPPY}
                          className="absolute inset-0 rounded-full bg-[#0F172A]"
                        />
                      )}
                      <span className="relative z-10">
                        {r === "all" ? "全部" : ROUND_LABELS[r]}
                      </span>
                    </button>
                  );
                },
              )}
            </div>

            <div className="relative w-64">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400" />
              <Input
                value={detailSearch}
                onChange={(e) => setDetailSearch(e.target.value)}
                placeholder="在该司真题中搜索关键词…"
                className="h-8 pl-8 text-xs bg-[#F7F8FA]"
              />
            </div>
          </div>

          <div className="flex items-center gap-1.5 flex-wrap pt-2 border-t border-[#E5E7EB]/70">
            <span className="text-slate-400 mr-1">考察题型</span>
            {(
              ["all", "project", "algorithm", "fundamentals", "system_design", "behavioral"] as const
            ).map((t) => {
              const active = typeFilter === t;
              return (
                <button
                  key={t}
                  type="button"
                  onClick={() => setTypeFilter(t)}
                  className={cn(
                    "relative px-3 py-1 rounded-full transition-colors",
                    active
                      ? "text-ink-900 font-semibold"
                      : "text-slate-700 bg-[#F7F8FA] border border-hairline hover:bg-slate-100",
                  )}
                >
                  {active && (
                    <motion.span
                      layoutId="typeFilterPill"
                      transition={SPRING_SNAPPY}
                      className="absolute inset-0 rounded-full bg-mint-50 border border-mint-500/60"
                    />
                  )}
                  <span className="relative z-10">
                    {t === "all" ? "全部" : TYPE_LABELS[t]}
                  </span>
                </button>
              );
            })}
          </div>
        </section>

        {/* Questions list with smooth Accordion */}
        {loadingBank ? (
          <div className="flex flex-col gap-4">
            <Skeleton className="h-44 rounded-2xl" />
            <Skeleton className="h-44 rounded-2xl" />
          </div>
        ) : filteredQuestions.length === 0 ? (
          <div className="bg-white rounded-2xl border border-[#E5E7EB] p-12 text-center text-xs text-slate-500">
            当前筛选条件下暂无面试题，试试切换筛选或分享一道你遇到的真题。
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            {filteredQuestions.map((q) => {
              const expanded = expandedIds.has(q.id);
              return (
                <article
                  key={q.id}
                  className="bg-white rounded-2xl border border-[#E5E7EB] p-6 flex flex-col gap-4 transition-colors hover:border-slate-300"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="px-2.5 py-0.5 rounded-full bg-mint-50 text-ink-800 font-semibold">
                        {ROUND_LABELS[q.interview_round]} ·{" "}
                        {TYPE_LABELS[q.question_type]}
                      </span>
                      <span className="px-2.5 py-0.5 rounded-full bg-slate-100 text-slate-700 font-medium">
                        {q.job_title}
                      </span>
                    </div>
                    <span className="text-slate-400">
                      {new Date(q.created_at).toLocaleDateString("zh-CN")}
                    </span>
                  </div>

                  <p className="text-[14px] font-semibold text-slate-900 leading-relaxed">
                    “{q.question_text}”
                  </p>

                  {/* Accordion review hint */}
                  {q.answer_hint && (
                    <div className="rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] overflow-hidden text-xs">
                      <button
                        type="button"
                        onClick={() => toggleAccordion(q.id)}
                        className="w-full px-4 py-3 flex items-center justify-between text-left hover:bg-slate-100/70 transition-colors"
                      >
                        <span className="font-semibold text-slate-700">
                          校友复盘思路
                        </span>
                        <span className="inline-flex items-center gap-1 text-slate-500">
                          <span>{expanded ? "收起" : "点击展开"}</span>
                          <ChevronDown
                            className={cn(
                              "h-3.5 w-3.5 transition-transform duration-200",
                              expanded && "rotate-180",
                            )}
                          />
                        </span>
                      </button>
                      <AnimatePresence initial={false}>
                        {expanded && (
                          <motion.div
                            initial={{ height: 0, opacity: 0 }}
                            animate={{ height: "auto", opacity: 1 }}
                            exit={{ height: 0, opacity: 0 }}
                            transition={{ duration: 0.24, ease: EASE_OUT_EXPO }}
                            className="overflow-hidden"
                          >
                            <p className="px-4 pb-3.5 text-slate-600 leading-relaxed border-t border-[#E5E7EB]/60 pt-2.5">
                              {q.answer_hint}
                            </p>
                          </motion.div>
                        )}
                      </AnimatePresence>
                    </div>
                  )}

                  <div className="pt-3 border-t border-[#E5E7EB]/80 flex flex-wrap items-center justify-between gap-3 text-xs">
                    <span className="text-slate-400">匿名校友分享</span>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() =>
                          onAskCopilot({
                            actionType: "question_star",
                            companyName: selectedCompany,
                            questionId: q.id.startsWith("sample-") ? undefined : q.id,
                            questionText: q.question_text,
                            resumeId: activeResumeId,
                            prompt: q.question_text,
                            autoSend: true,
                          })
                        }
                        className="h-8 px-3.5 rounded-lg bg-mint-50 border border-mint-500/45 text-ink-800 font-semibold inline-flex items-center gap-1.5 hover:bg-mint-500/20 transition-colors active:scale-[0.98]"
                      >
                        <Sparkles className="h-3.5 w-3.5 text-emerald-600" />
                        <span>结合我的简历作答</span>
                      </button>
                      <button
                        type="button"
                        onClick={() =>
                          onAskCopilot({
                            actionType: "mock_interview",
                            companyName: selectedCompany,
                            questionId: q.id.startsWith("sample-") ? undefined : q.id,
                            questionText: q.question_text,
                            resumeId: activeResumeId,
                            autoSend: false,
                          })
                        }
                        className="h-8 px-3.5 rounded-lg bg-white border border-[#E5E7EB] text-slate-700 font-medium inline-flex items-center gap-1.5 hover:bg-slate-50 transition-colors active:scale-[0.98]"
                      >
                        <MessageSquare className="h-3.5 w-3.5 text-slate-500" />
                        <span>AI 模拟追问（3轮）</span>
                      </button>
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
