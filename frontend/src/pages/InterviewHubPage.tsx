import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import {
  Building2,
  ChevronDown,
  ChevronRight,
  MessageSquare,
  Plus,
  Search,
  Sparkles,
  Target,
  X,
} from "lucide-react";

import type {
  CompanyOverviewItem,
  CopilotActionType,
  InterviewHubOverviewResponse,
  InterviewQuestionItem,
  InterviewQuestionType,
  InterviewRound,
  LatestAlumniShareItem,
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

function CompanyCardGrid({
  companies,
  showLatestBadge,
  reduced,
  onOpen,
}: {
  companies: CompanyOverviewItem[];
  showLatestBadge: boolean;
  reduced: boolean | null;
  onOpen: (name: string) => void;
}) {
  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
      {companies.map((comp, idx) => {
        const updatedText = new Date(comp.latest_updated_at).toLocaleDateString("zh-CN");
        return (
          <motion.button
            key={comp.company_name}
            type="button"
            whileHover={reduced ? undefined : { y: -2 }}
            transition={{ duration: 0.18 }}
            onClick={() => onOpen(comp.company_name)}
            className="text-left rounded-2xl bg-white border border-[#E5E7EB] hover:border-mint-500/70 p-4 flex flex-col justify-between gap-3.5 transition-all shadow-card hover:shadow-card-hover min-w-0"
          >
            <div className="flex items-start gap-3 min-w-0">
              <CompanyAvatar name={comp.company_name} size="sm" />
              <div className="flex flex-col min-w-0 flex-1">
                <div className="flex items-center gap-2 min-w-0">
                  <span className="text-sm font-semibold text-slate-900 truncate flex-1 min-w-0">
                    {comp.company_name}
                  </span>
                  {showLatestBadge && idx === 0 && (
                    <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-[#ECFDF5] text-[#047857] border border-[#A7F3D0] shrink-0">
                      最新更新
                    </span>
                  )}
                </div>
                <span className="text-[11px] text-slate-500 truncate">
                  {updatedText}
                  {(comp.active_job_count ?? 0) > 0 && ` · ${comp.active_job_count}个岗位`}
                </span>
              </div>
            </div>
            <div className="flex items-center justify-between text-xs pt-1 border-t border-slate-100">
              <div className="flex items-center gap-2 min-w-0">
                <span className="text-slate-600 whitespace-nowrap">
                  <strong className="text-slate-900 font-bold">{comp.question_count}</strong> 道真题
                </span>
                {comp.recent_30d_count > 0 && (
                  <span className="text-emerald-600 font-medium text-[11px] whitespace-nowrap">
                    (+{comp.recent_30d_count}新)
                  </span>
                )}
              </div>
              <ChevronRight className="h-3.5 w-3.5 text-slate-400 shrink-0" />
            </div>
          </motion.button>
        );
      })}
    </div>
  );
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

  // Real in-DB overview state
  const [overviewData, setOverviewData] =
    useState<InterviewHubOverviewResponse | null>(null);
  const [loadingOverview, setLoadingOverview] = useState(true);

  // Search keyword on overview
  const [overviewQuery, setOverviewQuery] = useState("");

  // Company question bank detail states
  const [loadingBank, setLoadingBank] = useState(false);
  const [questions, setQuestions] = useState<InterviewQuestionItem[]>([]);
  const [roundFilter, setRoundFilter] = useState<"all" | InterviewRound>("all");
  const [typeFilter, setTypeFilter] =
    useState<"all" | InterviewQuestionType>("all");
  const [detailSearch, setDetailSearch] = useState("");
  const [expandedIds, setExpandedIds] = useState<Set<string>>(new Set());

  const freeDailyRemaining = profile?.free_daily_advanced_remaining ?? 1;

  const [overviewFailed, setOverviewFailed] = useState(false);
  const [overviewRetry, setOverviewRetry] = useState(0);
  const [bankFailed, setBankFailed] = useState(false);
  const [bankRetry, setBankRetry] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setLoadingOverview(true);
    setOverviewFailed(false);
    api.getInterviewOverview(signal)
      .then((data) => { if (!signal.aborted) setOverviewData(data); })
      .catch(() => { if (!signal.aborted) setOverviewFailed(true); })
      .finally(() => { if (!signal.aborted) setLoadingOverview(false); });
    return () => controller.abort();
  }, [overviewRetry, refreshToken]);

  // Animated counters directly bound to real DB aggregation
  const statCompanies = useCountUp(overviewData?.company_count ?? 0, reduced);
  const statQuestions = useCountUp(overviewData?.question_count ?? 0, reduced);
  const statRecent = useCountUp(overviewData?.recent_30d_count ?? 0, reduced);

  // Fetch company question bank strictly from real database
  useEffect(() => {
    if (!selectedCompany) return;
    const controller = new AbortController();
    const { signal } = controller;
    setLoadingBank(true);
    setBankFailed(false);
    setQuestions([]);
    setRoundFilter("all");
    setTypeFilter("all");
    setDetailSearch("");

    api.getCompanyDetail(selectedCompany, signal)
      .then((res) => {
        if (signal.aborted) return;
        const live = res.interview_questions ?? [];
        setQuestions(live);
        setExpandedIds(live[0] ? new Set([live[0].id]) : new Set());
      })
      .catch(() => { if (!signal.aborted) setBankFailed(true); })
      .finally(() => { if (!signal.aborted) setLoadingBank(false); });
    return () => controller.abort();
  }, [selectedCompany, refreshToken, bankRetry]);

  const filteredQuestions = useMemo(() => {
    const q = detailSearch.trim().toLowerCase();
    return questions.filter((item) => {
      if (roundFilter !== "all" && item.interview_round !== roundFilter)
        return false;
      if (typeFilter !== "all" && item.question_type !== typeFilter)
        return false;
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

  // Group real companies by category or display in a consolidated list
  const allCompanies = useMemo(() => {
    return overviewData?.companies ?? [];
  }, [overviewData]);

  const filteredCompanies = useMemo(() => {
    const q = overviewQuery.trim().toLowerCase();
    if (!q) return allCompanies;
    return allCompanies.filter(
      (c) =>
        c.company_name.toLowerCase().includes(q) ||
        c.normalized_company_name.toLowerCase().includes(q) ||
        (c.category && c.category.toLowerCase().includes(q)),
    );
  }, [allCompanies, overviewQuery]);

  const latestShares = useMemo(() => {
    const raw = overviewData?.latest_shares ?? [];
    const seen = new Set<string>();
    const unique: LatestAlumniShareItem[] = [];
    const leftovers: LatestAlumniShareItem[] = [];
    for (const sh of raw) {
      if (seen.has(sh.company_name)) {
        leftovers.push(sh);
      } else {
        seen.add(sh.company_name);
        unique.push(sh);
      }
    }
    const picked = unique.slice(0, 4);
    if (picked.length < 4) {
      picked.push(...leftovers.slice(0, 4 - picked.length));
    }
    return picked;
  }, [overviewData]);

  if (!selectedCompany) {
    const q = overviewQuery.trim();
    const hasSearchQuery = Boolean(q);

    return (
      <div className="flex flex-col min-h-full bg-[#F7F8FA]">
        {/* Top white overview header */}
        <div className="bg-white border-b border-[#E5E7EB] px-4 md:px-6 pt-3.5 pb-4 flex flex-col gap-4 sm:gap-5">
          <div className="flex flex-wrap items-center justify-between gap-5 md:min-h-[72px] max-w-[1220px] w-full mx-auto">
            <div className="flex flex-col gap-1">
              <h1 className="text-lg sm:text-xl md:text-[22px] lg:text-2xl font-bold tracking-tight text-[#0F172A]">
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
                placeholder="搜索已收录的企业或面试真题..."
                className={cn(
                  "pl-10 h-11 rounded-xl bg-[#F7F8FA] text-xs",
                  hasSearchQuery && "pr-11",
                )}
              />
              {hasSearchQuery && (
                <button
                  type="button"
                  onClick={() => setOverviewQuery("")}
                  aria-label="清空搜索"
                  className="absolute right-0.5 top-1/2 -translate-y-1/2 inline-flex h-10 w-10 items-center justify-center rounded-full text-slate-400 hover:text-slate-700 hover:bg-slate-200/70 transition-colors"
                >
                  <X className="h-4 w-4" />
                </button>
              )}
            </div>

            {/* Real latest shares ticker */}
            <div className="flex items-center gap-2 overflow-x-auto pb-0.5 text-xs">
              <span className="text-[11px] font-medium text-slate-500 shrink-0">
                最新校友分享
              </span>
              {latestShares.length > 0 ? (
                latestShares.map((sh) => (
                  <button
                    key={sh.id}
                    type="button"
                    onClick={() => openCompany(sh.company_name)}
                    className="px-3 py-1 rounded-full border whitespace-nowrap transition-colors active:scale-[0.97] bg-mint-50/80 border-mint-500/35 text-ink-800 hover:bg-mint-100/70"
                  >
                    <strong className="text-slate-900">
                      {sh.company_name.replace("科技有限公司", "").replace("有限责任公司", "")}
                    </strong>{" "}
                    · {TYPE_LABELS[sh.question_type] || sh.question_type} ·{" "}
                    {sh.relative_time}
                  </button>
                ))
              ) : (
                <span className="text-slate-500 text-[11px]">
                  暂无最新面经分享，欢迎成为首位校友贡献者
                </span>
              )}
            </div>
          </div>
        </div>

        {/* Real in-DB company cards wall */}
        <div className="p-4 sm:p-6 md:p-8 max-w-[1220px] w-full mx-auto flex flex-col gap-6">
          {loadingOverview ? (
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
              <Skeleton className="h-[112px] rounded-2xl" />
              <Skeleton className="h-[112px] rounded-2xl" />
              <Skeleton className="hidden sm:block h-[112px] rounded-2xl" />
            </div>
          ) : overviewFailed ? (
            <div role="alert" className="flex items-center justify-between gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
              题库加载失败，请检查网络后重试。
              <Button variant="outline" onClick={() => setOverviewRetry((n) => n + 1)}>重试</Button>
            </div>
          ) : allCompanies.length === 0 ? (
            /* Database completely empty */
            <div className="bg-white rounded-2xl border border-[#E5E7EB] p-12 text-center flex flex-col items-center justify-center gap-4 max-w-lg mx-auto my-8">
              <div className="w-12 h-12 rounded-2xl bg-mint-50 flex items-center justify-center text-mint-600">
                <Building2 className="w-6 h-6" />
              </div>
              <div className="flex flex-col gap-1.5">
                <h3 className="text-base font-bold text-slate-900">
                  当前题库暂无已收录真题
                </h3>
                <p className="text-xs text-slate-500 leading-relaxed">
                  分享你经历过的面试真题，不仅能即时获得 +2 点数，还能为更多校友照亮求职之路。
                </p>
              </div>
              <Button
                size="pill"
                onClick={() => onShareQuestion()}
                className="font-semibold active:scale-[0.98]"
              >
                <Plus className="h-3.5 w-3.5" />
                <span>分享首道真题（+2 点数）</span>
              </Button>
            </div>
          ) : filteredCompanies.length === 0 ? (
            <div className="flex flex-col gap-6">
              <div className="bg-white rounded-2xl border border-[#E5E7EB] shadow-sm p-5 sm:p-6 flex flex-col md:flex-row md:items-center justify-between gap-4">
                <div className="flex items-start gap-3.5 min-w-0">
                  <div className="w-10 h-10 rounded-xl bg-slate-100 flex items-center justify-center text-slate-400 shrink-0">
                    <Search className="w-5 h-5" />
                  </div>
                  <div className="flex flex-col gap-1 min-w-0">
                    <h3 className="text-sm sm:text-base font-bold text-slate-900 break-words">
                      暂未收录「{q}」的真实面经
                    </h3>
                    <p className="text-xs text-slate-500 leading-relaxed">
                      你可以率先分享该企业的真实面试题，审核通过即获 +2 点数
                    </p>
                  </div>
                </div>
                <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 shrink-0">
                  <Button
                    size="pill"
                    onClick={() => onShareQuestion(q)}
                    className="h-auto min-h-10 py-2.5 whitespace-normal text-xs sm:text-sm font-semibold active:scale-[0.98]"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    <span>去分享「{q}」的首道真题 (+2 点数)</span>
                  </Button>
                  <Button
                    variant="outline"
                    onClick={() => setOverviewQuery("")}
                    className="rounded-full h-10 px-5 text-xs font-semibold active:scale-[0.98]"
                  >
                    清空搜索
                  </Button>
                </div>
              </div>

              <div className="flex flex-col gap-4">
                <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
                  <h2 className="text-sm font-bold text-slate-900">
                    先看看其他已收录企业
                  </h2>
                  <button
                    type="button"
                    onClick={() => setOverviewQuery("")}
                    className="inline-flex items-center gap-0.5 h-8 px-3 rounded-full border border-[#E5E7EB] bg-white text-xs font-medium text-slate-600 hover:text-emerald-700 hover:border-mint-500/60 transition-colors shrink-0"
                  >
                    <span>查看全部 {allCompanies.length} 家企业</span>
                    <ChevronRight className="h-3.5 w-3.5" />
                  </button>
                </div>
                <CompanyCardGrid
                  companies={allCompanies.slice(0, 6)}
                  showLatestBadge={false}
                  reduced={reduced}
                  onOpen={openCompany}
                />
              </div>
            </div>
          ) : (
            <div className="flex flex-col gap-6">
              <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
                <h2 className="text-sm font-bold text-slate-900">
                  {hasSearchQuery ? `匹配企业（${filteredCompanies.length} 家）` : "已收录真题企业"}
                </h2>
                <span className="hidden sm:inline text-[11px] text-slate-500">
                  点击企业卡片直达真题库并一键生成备考突击包
                </span>
              </div>

              <CompanyCardGrid
                companies={filteredCompanies}
                showLatestBadge={!hasSearchQuery}
                reduced={reduced}
                onOpen={openCompany}
              />
            </div>
          )}
        </div>
      </div>
    );
  }

  /* Company question bank detail view */
  return (
    <div className="flex flex-col min-h-full bg-[#F7F8FA]">
      <header className="sticky top-14 md:top-[var(--workspace-top-offset)] lg:top-0 z-20 bg-white/95 backdrop-blur-sm border-b border-[#E2ECE8] px-4 md:px-6 py-3 md:py-3.5 md:min-h-[72px] flex flex-wrap items-center justify-between gap-3">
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

      <div className="p-4 sm:p-6 md:p-7 max-w-[1160px] w-full mx-auto flex flex-col gap-5">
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
              disabled={questions.length === 0}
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
                {freeDailyRemaining > 0
                  ? `今日免费 ${Math.min(freeDailyRemaining, 1)}/1`
                  : "-2 点"}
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
                className="h-10 md:h-8 pl-8 text-xs bg-[#F7F8FA]"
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
        ) : bankFailed ? (
          <div role="alert" className="flex items-center justify-between gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
            面试题加载失败，请检查网络后重试。
            <Button variant="outline" onClick={() => setBankRetry((n) => n + 1)}>重试</Button>
          </div>
        ) : filteredQuestions.length === 0 ? (
          <div className="bg-white rounded-2xl border border-[#E5E7EB] p-12 text-center flex flex-col items-center justify-center gap-3 text-xs text-slate-500">
            <p>该企业暂无匹配的真实面试题。</p>
            <Button
              variant="outline"
              size="sm"
              onClick={() => onShareQuestion(selectedCompany)}
              className="mt-1"
            >
              <Plus className="h-3.5 w-3.5" />
              <span>成为第一位分享该司面经的校友 (+2 点数)</span>
            </Button>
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
                    <span className="text-slate-500">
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
                    <span className="text-slate-500">真实校友分享</span>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() =>
                          onAskCopilot({
                            actionType: "question_star",
                            companyName: selectedCompany,
                            questionId: q.id,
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
                            questionId: q.id,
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
