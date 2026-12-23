import { motion } from "framer-motion";
import {
  AlertTriangle,
  Ban,
  Briefcase,
  Building2,
  Coins,
  ExternalLink,
  GraduationCap,
  Heart,
  MapPin,
  Sparkles,
} from "lucide-react";

import type { JobListItem, RecommendationItem } from "@/types/api";
import { formatJobCategory } from "@/lib/jobTaxonomy";
import { feedCardVariants } from "@/lib/motion";
import { CompanyAvatar } from "@/components/CompanyAvatar";
import { MatchScoreRing } from "@/components/MatchScoreRing";
import { cn } from "@/lib/utils";

const DEFAULT_PLATFORM_LABELS: Record<string, string> = {
  ncss_national: "国家大学生就业服务平台",
  swu_cqbys: "西南大学校招网",
  cqu_cqbys: "重庆大学校招网",
  swupl_cqbys: "西南政法大学校招网",
  cqnu_cqbys: "重庆师范大学校招网",
  cqupt_cqbys: "重庆邮电大学校招网",
  whu_bysjy: "武汉大学校招网",
  meituan_campus: "美团校招官网",
  iguopin: "国聘央国企平台",
  swu_ncss: "SWU 实习分站",
  v2ex_jobs: "V2EX 酷工作",
};

function formatPlatform(raw: string, dynamicLabels?: Record<string, string>): string {
  return dynamicLabels?.[raw] ?? DEFAULT_PLATFORM_LABELS[raw] ?? raw;
}

function formatFreshness(days: number | null | undefined, stale: boolean): string {
  if (days === null || days === undefined) return "发布时间待核实";
  if (days === 0) return "今天发布";
  if (stale) return `发布于 ${days} 天前 · 建议核实是否在招`;
  return `${days} 天前`;
}

export interface RecommendedJobCardProps {
  item: RecommendationItem;
  index: number;
  isSaved: boolean;
  platformLabels?: Record<string, string>;
  onOpenEvidence: (jobId: string, scrollToApply?: boolean) => void;
  onOpenCompany: (companyName: string) => void;
  onToggleSave: (item: RecommendationItem) => void;
  onDismiss: (item: RecommendationItem) => void;
  onAskCopilot: (item: RecommendationItem) => void;
}

export function RecommendedJobCard({
  item,
  index,
  isSaved,
  platformLabels,
  onOpenEvidence,
  onOpenCompany,
  onToggleSave,
  onDismiss,
  onAskCopilot,
}: RecommendedJobCardProps) {
  const unknownCount = item.gate_checks.filter((g) => g.status === "unknown").length;
  const degreeCheck = item.gate_checks.find((g) => g.dimension === "education");
  const cohortCheck = item.gate_checks.find((g) => g.dimension === "graduation_cohort");
  const qualSummary = [degreeCheck?.job_requirement, cohortCheck?.job_requirement]
    .filter(Boolean)
    .join(" · ");

  return (
    <motion.article
      layout
      custom={index}
      variants={feedCardVariants}
      initial="hidden"
      animate="visible"
      exit="exit"
      className="group bg-white rounded-2xl border border-[#E2ECE8] p-4 sm:p-5 flex flex-col md:flex-row items-stretch justify-between gap-4 sm:gap-5 transition-all duration-200 hover:-translate-y-0.5 hover:border-[#00D68F]/50 hover:shadow-[0_10px_30px_rgba(4,108,78,0.08)] overflow-hidden"
    >
      {/* Left main job details */}
      <div className="flex-1 flex flex-col justify-between gap-3.5 min-w-0">
        <div
          role="button"
          tabIndex={0}
          onClick={() => onOpenEvidence(item.job_id, false)}
          onKeyDown={(e) => {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              onOpenEvidence(item.job_id, false);
            }
          }}
          className="flex flex-col gap-3.5 cursor-pointer text-left focus-visible:outline-none"
        >
          <div className="flex flex-row items-start gap-4">
            <CompanyAvatar name={item.company_name ?? item.title} size="lg" />
            <div className="flex-1 flex flex-col gap-1.5 min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <span
                  className={cn(
                    "inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-medium",
                    item.is_potentially_stale
                      ? "bg-amber-50 border border-amber-200 text-amber-800 font-semibold"
                      : item.days_since_published === 0
                        ? "bg-[#EEFFCC] text-[#154D28] font-semibold"
                        : "bg-mint-50 text-ink-800",
                  )}
                >
                  {item.is_potentially_stale && (
                    <AlertTriangle className="h-3 w-3 shrink-0" />
                  )}
                  {formatFreshness(item.days_since_published, item.is_potentially_stale)}
                </span>
                {item.source_platforms.slice(0, 2).map((plat) => (
                  <span
                    key={plat}
                    className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 text-[11px]"
                  >
                    {formatPlatform(plat, platformLabels)}
                  </span>
                ))}
              </div>

              <h2 className="text-[15px] font-bold text-slate-900 group-hover:text-ink-800 transition-colors line-clamp-2 sm:line-clamp-1">
                {item.title}
              </h2>

              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs min-w-0">
                {item.company_name ? (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      onOpenCompany(item.company_name!);
                    }}
                    className="inline-flex items-center gap-1 font-medium text-ink-800 hover:underline"
                  >
                    <Building2 className="h-3 w-3 text-emerald-600" />
                    <span>{item.company_name}</span>
                  </button>
                ) : (
                  <span className="text-slate-400">企业信息待核实</span>
                )}
                {item.category && (
                  <>
                    <span className="text-slate-300">·</span>
                    <span className="text-slate-500">{formatJobCategory(item.category)}</span>
                  </>
                )}
              </div>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-y-1.5 gap-x-6 text-xs text-slate-600 sm:pl-[72px]">
            <span className="inline-flex items-center gap-1.5 truncate">
              <MapPin className="h-3.5 w-3.5 text-slate-400 shrink-0" />
              <span>{item.city || "工作地点见原文"}</span>
            </span>
            <span className="inline-flex items-center gap-1.5 truncate">
              <Briefcase className="h-3.5 w-3.5 text-slate-400 shrink-0" />
              <span>{formatJobCategory(item.category)}</span>
            </span>
            <span className="inline-flex items-center gap-1.5 truncate">
              <Coins className="h-3.5 w-3.5 text-slate-400 shrink-0" />
              <span>{item.salary_raw || "薪资待遇面议"}</span>
            </span>
            <span className="inline-flex items-center gap-1.5 truncate">
              <GraduationCap className="h-3.5 w-3.5 text-slate-400 shrink-0" />
              <span>{qualSummary || "学历与届别见原文"}</span>
            </span>
          </div>
        </div>

        {/* Bottom skills + strictly 4 restrained controls */}
        <div className="flex flex-wrap items-center justify-between gap-3 pt-2.5 border-t border-hairline/70 sm:pl-[72px]">
          <div className="flex flex-wrap items-center gap-1.5 min-w-0">
            {item.matched_skills.slice(0, 4).map((sk) => (
              <span
                key={sk}
                className="px-2 py-0.5 rounded-md bg-mint-50 text-ink-800 text-[11px] font-medium"
              >
                ✓ {sk}
              </span>
            ))}
            {item.missing_required_skills.slice(0, 2).map((sk) => (
              <span
                key={`req-${sk}`}
                className="px-2 py-0.5 rounded-md bg-amber-50 text-amber-800 text-[11px]"
              >
                待补 {sk}
              </span>
            ))}
            {item.matched_skills.length === 0 &&
              item.missing_required_skills.length === 0 &&
              item.missing_preferred_skills.slice(0, 2).map((sk) => (
                <span
                  key={`pref-${sk}`}
                  className="px-2 py-0.5 rounded-md bg-slate-100 text-slate-500 text-[11px]"
                >
                  加分 {sk}
                </span>
              ))}
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0 w-full sm:w-auto">
            <button
              type="button"
              title="不匹配"
              aria-label="标记为不匹配"
              onClick={() => onDismiss(item)}
              className="w-11 h-11 sm:w-8 sm:h-8 rounded-full border border-hairline bg-white text-slate-500 hover:bg-slate-50 hover:text-rose-600 hover:border-rose-200 flex items-center justify-center transition-all active:scale-[0.94] shrink-0"
            >
              <Ban className="h-4 w-4 sm:h-3.5 sm:w-3.5" />
            </button>

            <motion.button
              type="button"
              title={isSaved ? "已收藏" : "收藏岗位"}
              aria-label={isSaved ? "已收藏岗位" : "收藏岗位"}
              whileTap={{ scale: 0.85 }}
              animate={isSaved ? { scale: [1, 1.2, 1] } : { scale: 1 }}
              transition={{ duration: 0.28 }}
              onClick={() => onToggleSave(item)}
              className={cn(
                "w-11 h-11 sm:w-8 sm:h-8 rounded-full border flex items-center justify-center transition-colors shrink-0",
                isSaved
                  ? "border-rose-200 bg-rose-50 text-rose-500"
                  : "border-hairline bg-white text-slate-500 hover:bg-slate-50 hover:text-rose-500",
              )}
            >
              <Heart className={cn("h-4 w-4 sm:h-3.5 sm:w-3.5", isSaved && "fill-current")} />
            </motion.button>

            <button
              type="button"
              onClick={() => onAskCopilot(item)}
              className="h-11 sm:h-8 px-3.5 sm:px-3 flex-1 sm:flex-initial justify-center rounded-full border border-hairline bg-[#F9FAFB] hover:bg-mint-50 hover:border-emerald-200 text-xs font-medium text-slate-800 inline-flex items-center gap-1.5 transition-all active:scale-[0.98] whitespace-nowrap"
            >
              <Sparkles className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
              <span>问 AI 副驾驶</span>
            </button>

            <button
              type="button"
              onClick={() => onOpenEvidence(item.job_id, true)}
              className="h-11 sm:h-8 px-4 flex-1 sm:flex-initial justify-center rounded-full bg-gradient-to-r from-[#00E599] to-[#00C48C] hover:from-[#00D98F] hover:to-[#00B37E] text-[#05251D] text-xs font-semibold inline-flex items-center gap-1 shadow-[0_4px_12px_rgba(0,196,140,0.18)] transition-all active:scale-[0.98] whitespace-nowrap"
            >
              <span>去投递</span>
              <ExternalLink className="h-3 w-3 shrink-0" />
            </button>
          </div>
        </div>
      </div>

      {/* Right dark match ring card */}
      <MatchScoreRing
        score={item.match_score}
        gateStatus={item.gate_status}
        unknownCount={unknownCount}
        onClick={() => onOpenEvidence(item.job_id, false)}
        className="w-full md:w-[184px]"
      />
    </motion.article>
  );
}

export interface PublicJobCardProps {
  item: JobListItem;
  index: number;
  isSaved: boolean;
  platformLabels?: Record<string, string>;
  onOpenDetail: (jobId: string, scrollToApply?: boolean) => void;
  onOpenCompany: (companyName: string) => void;
  onToggleSave: (item: JobListItem) => void;
  onDismiss: (item: JobListItem) => void;
}

export function PublicJobCard({
  item,
  index,
  isSaved,
  platformLabels,
  onOpenDetail,
  onOpenCompany,
  onToggleSave,
  onDismiss,
}: PublicJobCardProps) {
  return (
    <motion.article
      layout
      custom={index}
      variants={feedCardVariants}
      initial="hidden"
      animate="visible"
      exit="exit"
      onClick={() => onOpenDetail(item.id, false)}
      className="group bg-white rounded-2xl border border-[#E2ECE8] p-4 sm:p-5 flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3.5 sm:gap-4 cursor-pointer transition-all duration-200 hover:-translate-y-0.5 hover:border-[#00D68F]/50 hover:shadow-[0_10px_30px_rgba(4,108,78,0.07)] overflow-hidden"
    >
      <div className="flex items-start gap-4 min-w-0 flex-1">
        <CompanyAvatar name={item.company_name ?? item.title} size="md" />
        <div className="flex flex-col gap-1.5 min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span
              className={cn(
                "inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-medium",
                item.is_potentially_stale
                  ? "bg-amber-50 border border-amber-200 text-amber-800 font-semibold"
                  : item.days_since_published === 0
                    ? "bg-[#EEFFCC] text-[#154D28] font-semibold"
                    : "bg-mint-50 text-ink-800",
              )}
            >
              {item.is_potentially_stale && <AlertTriangle className="h-3 w-3" />}
              {formatFreshness(item.days_since_published, item.is_potentially_stale)}
            </span>
            {item.source_platforms.map((p) => (
              <span
                key={p}
                className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-600 text-[11px]"
              >
                {formatPlatform(p, platformLabels)}
              </span>
            ))}
          </div>
          <h2 className="text-[15px] font-semibold text-slate-900 group-hover:text-ink-800 line-clamp-2 sm:truncate">
            {item.title}
          </h2>
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-slate-500">
            {item.company_name ? (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onOpenCompany(item.company_name!);
                }}
                className="font-medium text-ink-800 hover:underline"
              >
                {item.company_name}
              </button>
            ) : (
              <span>企业待整理</span>
            )}
            <span>·</span>
            <span>{item.city || "地点见原文"}</span>
            {item.salary_raw && (
              <>
                <span>·</span>
                <span>{item.salary_raw}</span>
              </>
            )}
          </div>
        </div>
      </div>

      <div
        className="flex items-center gap-2 shrink-0 w-full sm:w-auto pt-2 sm:pt-0 border-t sm:border-t-0 border-hairline/70"
        onClick={(e) => e.stopPropagation()}
      >
        <button
          type="button"
          title="不匹配，屏蔽该岗位"
          aria-label="不匹配，屏蔽该岗位"
          onClick={() => onDismiss(item)}
          className="w-11 h-11 sm:w-8 sm:h-8 rounded-full border border-hairline bg-white hover:bg-slate-50 text-slate-400 hover:text-slate-700 flex items-center justify-center transition-colors active:scale-95 shrink-0"
        >
          <Ban className="h-4 w-4 sm:h-3.5 sm:w-3.5" />
        </button>

        <motion.button
          type="button"
          title={isSaved ? "取消收藏" : "收藏岗位"}
          aria-label={isSaved ? "取消收藏" : "收藏岗位"}
          whileTap={{ scale: 0.85 }}
          onClick={() => onToggleSave(item)}
          className={cn(
            "w-11 h-11 sm:w-8 sm:h-8 rounded-full border flex items-center justify-center transition-colors shrink-0",
            isSaved
              ? "border-rose-200 bg-rose-50 text-rose-500"
              : "border-hairline bg-white text-slate-500 hover:bg-slate-50 hover:text-rose-500",
          )}
        >
          <Heart className={cn("h-4 w-4 sm:h-3.5 sm:w-3.5", isSaved && "fill-current")} />
        </motion.button>

        <button
          type="button"
          onClick={() => onOpenDetail(item.id, true)}
          className="h-11 sm:h-8 px-4 flex-1 sm:flex-initial justify-center rounded-full bg-gradient-to-r from-[#00E599] to-[#00C48C] hover:from-[#00D98F] hover:to-[#00B37E] text-[#05251D] text-xs font-semibold shadow-[0_4px_12px_rgba(0,196,140,0.16)] transition-all active:scale-[0.98] whitespace-nowrap"
        >
          查看详情
        </button>
      </div>
    </motion.article>
  );
}
