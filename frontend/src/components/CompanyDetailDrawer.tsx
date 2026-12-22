import { useEffect, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import {
  ArrowUpRight,
  Compass,
  Info,
  MapPin,
  Plus,
  X,
} from "lucide-react";

import type { CompanyDetailResponse } from "@/types/api";
import { api } from "@/lib/api";
import { SPRING_DRAWER } from "@/lib/motion";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { CompanyAvatar } from "@/components/CompanyAvatar";
import { cn } from "@/lib/utils";

const PLATFORM_EMOJI: Record<string, string> = {
  xiaohongshu: "📕",
  nowcoder: "🐮",
  zhihu: "💡",
  tianyancha: "🏢",
};

const PLATFORM_TITLE: Record<string, string> = {
  xiaohongshu: "小红书搜真实体验",
  nowcoder: "牛客网查面经薪资",
  zhihu: "知乎公司评价",
  tianyancha: "天眼查工商核验",
};

export interface CompanyDetailDrawerProps {
  open: boolean;
  companyName: string | null;
  onClose: () => void;
  onOpenJob: (jobId: string) => void;
  onGoToInterviews: (companyName: string) => void;
  onShareQuestion: (companyName: string) => void;
}

export function CompanyDetailDrawer({
  open,
  companyName,
  onClose,
  onOpenJob,
  onGoToInterviews,
  onShareQuestion,
}: CompanyDetailDrawerProps) {
  const reduced = useReducedMotion();
  const [loading, setLoading] = useState(false);
  const [detail, setDetail] = useState<CompanyDetailResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!open || !companyName) return;
    let cancelled = false;
    setLoading(true);
    setErrorMsg(null);
    setDetail(null);

    api
      .getCompanyDetail(companyName)
      .then((res) => {
        if (!cancelled) setDetail(res);
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setErrorMsg(err instanceof Error ? err.message : "加载公司信息失败");
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, companyName]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const tianyanchaLink = detail?.community_search_links.find(
    (l) => l.platform === "tianyancha",
  )?.url;

  const hasIntro = Boolean(detail && detail.intro_snippets.length > 0);
  const hasJobs = Boolean(detail && detail.active_jobs.length > 0);

  return (
    <AnimatePresence>
      {open && companyName && (
        <div
          className="fixed inset-0 z-50 flex justify-end"
          role="dialog"
          aria-modal="true"
          aria-label="公司信息快查"
        >
          {/* Ultra-light frosted glass overlay */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ duration: 0.2 }}
            onClick={onClose}
            className="fixed inset-0 bg-[#0F172A]/15 backdrop-blur-[3px]"
          />

          {/* Floating rounded drawer card (12px gap top/right/bottom) */}
          <motion.div
            initial={reduced ? { opacity: 0 } : { opacity: 0, x: 42 }}
            animate={{ opacity: 1, x: 0 }}
            exit={reduced ? { opacity: 0 } : { opacity: 0, x: 42 }}
            transition={reduced ? { duration: 0.15 } : SPRING_DRAWER}
            className="relative z-10 m-0 sm:m-3 h-[100dvh] sm:h-[calc(100dvh-24px)] w-full sm:w-[min(920px,calc(100vw-24px))] rounded-none sm:rounded-2xl border-0 sm:border border-[#E5E7EB] bg-white shadow-2xl overflow-hidden flex flex-col"
          >
            {/* Mint gradient header */}
            <header className="mint-gradient border-b border-[#E5E7EB] px-4 sm:px-7 py-4 sm:py-5 flex flex-wrap items-center justify-between gap-3 sm:gap-4 shrink-0">
              <div className="flex items-center gap-4 min-w-0">
                <CompanyAvatar name={companyName} size="lg" />
                <div className="flex flex-col gap-1.5 min-w-0">
                  <h2 className="text-xl font-bold text-ink-900 truncate">
                    {companyName}
                  </h2>
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="px-2.5 py-0.5 rounded-full bg-white border border-emerald-200 text-ink-800 font-semibold">
                      在招岗位 {detail?.active_job_count ?? 0}
                    </span>
                    {detail && detail.cities.length > 0 && (
                      <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-white/85 border border-[#E5E7EB] text-slate-700 font-medium">
                        <MapPin className="h-3 w-3 text-slate-400" />
                        <span>{detail.cities.slice(0, 3).join(" · ")}</span>
                      </span>
                    )}
                    {detail && detail.categories.length > 0 && (
                      <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full bg-white/85 border border-[#E5E7EB] text-slate-700 font-medium">
                        <Compass className="h-3 w-3 text-slate-400" />
                        <span>{detail.categories.slice(0, 2).join(" · ")}</span>
                      </span>
                    )}
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-2 shrink-0">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    onClose();
                    onGoToInterviews(companyName);
                  }}
                  className="bg-white rounded-xl text-xs font-semibold active:scale-[0.98]"
                >
                  <span>
                    查看该司 {detail?.interview_question_count ?? 0} 道真实面经 →
                  </span>
                </Button>
                <Button
                  size="sm"
                  onClick={() => onShareQuestion(companyName)}
                  className="rounded-xl text-xs font-semibold active:scale-[0.98]"
                >
                  <Plus className="h-3.5 w-3.5" />
                  <span>分享面试题（+2 点）</span>
                </Button>
                <button
                  type="button"
                  aria-label="关闭抽屉"
                  onClick={onClose}
                  className="h-8 w-8 rounded-lg bg-white border border-[#E5E7EB] hover:bg-slate-50 text-slate-600 flex items-center justify-center"
                >
                  <X className="h-4 w-4" />
                </button>
              </div>
            </header>

            {/* Dynamic single-line summary bar when intro_snippets is empty */}
            {!loading && detail && !hasIntro && (
              <div className="min-h-[44px] px-7 py-2.5 bg-[#F7F8FA] border-b border-[#E5E7EB] flex flex-wrap items-center justify-between gap-3 text-xs shrink-0">
                <div className="flex items-center gap-2 text-slate-600">
                  <Info className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
                  <span>
                    招聘公告未附带企业长简介 · 当前收录{" "}
                    <strong className="text-slate-900">{detail.active_job_count}</strong>{" "}
                    个在招岗位
                    {detail.cities.length > 0
                      ? `，分布于 ${detail.cities.slice(0, 3).join("/")}`
                      : ""}
                    {detail.categories.length > 0
                      ? `，聚焦 ${detail.categories.slice(0, 2).join("与")}方向`
                      : ""}
                  </span>
                </div>
                {tianyanchaLink && (
                  <a
                    href={tianyanchaLink}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 font-semibold text-ink-800 hover:underline shrink-0"
                  >
                    <span>查天眼查工商档案</span>
                    <ArrowUpRight className="h-3.5 w-3.5" />
                  </a>
                )}
              </div>
            )}

            {/* Scrollable body */}
            <div className="flex-1 overflow-y-auto p-7 flex flex-col gap-6">
              {loading ? (
                <div className="flex flex-col gap-5">
                  <Skeleton className="h-28 rounded-2xl" />
                  <Skeleton className="h-44 rounded-2xl" />
                  <div className="grid grid-cols-2 gap-3">
                    <Skeleton className="h-20 rounded-xl" />
                    <Skeleton className="h-20 rounded-xl" />
                    <Skeleton className="h-20 rounded-xl" />
                    <Skeleton className="h-20 rounded-xl" />
                  </div>
                </div>
              ) : errorMsg ? (
                <div className="p-6 rounded-2xl border border-red-200 bg-red-50 text-xs text-red-700 text-center">
                  {errorMsg}
                </div>
              ) : detail ? (
                <>
                  {/* Company intro (shown only when verbatim snippets exist) */}
                  {hasIntro && (
                    <section className="flex flex-col gap-3">
                      <div className="flex items-center justify-between">
                        <h3 className="text-sm font-semibold text-slate-900">
                          公司简介
                        </h3>
                        <span className="text-[11px] text-slate-400">
                          摘自公开校招公告原文
                        </span>
                      </div>
                      <div className="flex flex-col gap-2.5">
                        {detail.intro_snippets.map((sn) => (
                          <div
                            key={`${sn.source_job_id}-${sn.chunk_id}`}
                            className="rounded-2xl border border-[#E5E7EB] bg-[#F7F8FA] p-4 text-[13px] text-slate-700 leading-relaxed"
                          >
                            {sn.text}
                          </div>
                        ))}
                      </div>
                    </section>
                  )}

                  {/* Active jobs section (hidden when 0, elevating community cards) */}
                  {hasJobs && (
                    <section className="flex flex-col gap-3">
                      <div className="flex items-center justify-between">
                        <h3 className="text-sm font-semibold text-slate-900">
                          该公司其他在招岗位
                        </h3>
                        <span className="text-[11px] text-slate-400">
                          按最新发布时间排序
                        </span>
                      </div>
                      <div className="flex flex-col divide-y divide-[#E5E7EB] border border-[#E5E7EB] rounded-2xl overflow-hidden text-xs">
                        {detail.active_jobs.map((job) => (
                          <div
                            key={job.id}
                            className="p-4 bg-white hover:bg-[#F7F8FA] flex items-center justify-between gap-4 transition-colors"
                          >
                            <div className="flex flex-col gap-1 min-w-0">
                              <span className="text-sm font-semibold text-slate-900 truncate">
                                {job.title}
                              </span>
                              <span className="text-slate-500">
                                {[
                                  job.city || "地点见原文",
                                  job.salary_raw || "薪资面议",
                                  job.days_since_published !== null
                                    ? `${job.days_since_published} 天前`
                                    : null,
                                ]
                                  .filter(Boolean)
                                  .join(" · ")}
                              </span>
                            </div>
                            <button
                              type="button"
                              onClick={() => {
                                onClose();
                                onOpenJob(job.id);
                              }}
                              className={cn(
                                "px-3.5 py-1.5 rounded-full font-medium shrink-0 transition-colors active:scale-[0.98]",
                                job.is_potentially_stale
                                  ? "bg-amber-50 text-amber-800 hover:bg-amber-100"
                                  : "bg-mint-50 text-ink-800 hover:bg-mint-500/30",
                              )}
                            >
                              查看详情 →
                            </button>
                          </div>
                        ))}
                      </div>
                    </section>
                  )}

                  {/* 2x2 community & business links (elevated if 0 other jobs) */}
                  <section className="flex flex-col gap-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-sm font-semibold text-slate-900">
                        一键社区口碑与工商直达
                      </h3>
                      {!hasJobs && (
                        <span className="text-[11px] text-slate-500">
                          暂未收录该司其他在招岗位，可通过下方公开渠道进一步了解
                        </span>
                      )}
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                      {detail.community_search_links.map((lk) => (
                        <a
                          key={lk.platform}
                          href={lk.url}
                          target="_blank"
                          rel="noreferrer"
                          className="group p-4 rounded-xl border border-[#E5E7EB] bg-white hover:border-mint-500/80 hover:bg-mint-50/25 flex items-center justify-between gap-3 transition-all duration-200"
                        >
                          <div className="flex flex-col gap-1 min-w-0">
                            <span className="font-semibold text-slate-900">
                              {PLATFORM_EMOJI[lk.platform] ?? "🔗"}{" "}
                              {PLATFORM_TITLE[lk.platform] ?? lk.label}
                            </span>
                            <span className="text-[11px] text-slate-500 truncate">
                              {lk.label}
                            </span>
                          </div>
                          <ArrowUpRight className="h-4 w-4 text-slate-400 group-hover:text-emerald-600 group-hover:translate-x-0.5 group-hover:-translate-y-0.5 transition-all shrink-0" />
                        </a>
                      ))}
                    </div>

                    <p className="text-[11px] text-slate-400 leading-relaxed">
                      {detail.disclaimer}
                    </p>
                  </section>
                </>
              ) : null}
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
