import { useCallback, useEffect, useState } from "react";
import { motion } from "framer-motion";
import {
  CheckCircle2,
  MessageSquareText,
  NotebookPen,
  RefreshCw,
  ShieldCheck,
  XCircle,
} from "lucide-react";

import type {
  AdminFeedbackItem,
  AdminInterviewItem,
  AdminStatusFilter,
} from "@/types/api";
import { api } from "@/lib/api";
import { useMainScroll } from "@/components/AppLayout";
import { EASE_OUT_EXPO } from "@/lib/motion";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

const STATUS_FILTERS: ReadonlyArray<{ value: AdminStatusFilter; label: string }> = [
  { value: "pending", label: "待审核" },
  { value: "approved", label: "已采纳" },
  { value: "rejected", label: "未采纳" },
  { value: "all", label: "全部" },
];

const FEEDBACK_CATEGORY_LABELS: Record<string, string> = {
  bug_report: "问题反馈",
  feature_request: "功能与体验建议",
  ux_feedback: "使用体验",
  billing_credits: "点数与额度",
  other: "其他",
};

const ROUND_LABELS: Record<string, string> = {
  first: "一面",
  second: "二面",
  third: "三面",
  hr: "HR面",
  written_test: "笔试",
};

const QUESTION_TYPE_LABELS: Record<string, string> = {
  algorithm: "算法题",
  fundamentals: "基础知识",
  project: "项目深挖",
  system_design: "系统设计",
  behavioral: "行为面",
};

function renderStatusChip(status: string, rewardedCredits: number) {
  if (status === "approved" || status === "adopted" || status === "published") {
    return (
      <span className="px-2.5 py-0.5 rounded-full bg-mint-500 text-ink-900 text-[11px] font-bold">
        ✓ 已采纳{rewardedCredits > 0 ? ` +${rewardedCredits} 点` : ""}
      </span>
    );
  }
  if (status === "rejected" || status === "dismissed") {
    return (
      <span className="px-2.5 py-0.5 rounded-full bg-slate-200 text-slate-600 text-[11px] font-medium">
        未采纳
      </span>
    );
  }
  if (status === "resolved") {
    return (
      <span className="px-2.5 py-0.5 rounded-full bg-mint-50 text-ink-800 text-[11px] font-semibold">
        已解决
      </span>
    );
  }
  return (
    <span className="px-2.5 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-amber-800 text-[11px] font-semibold">
      待审核
    </span>
  );
}

export interface AdminReviewPageProps {
  onPendingSummaryChanged?: (counts: {
    feedbackPending: number;
    interviewPending: number;
    totalPending: number;
  }) => void;
}

export function AdminReviewPage({ onPendingSummaryChanged }: AdminReviewPageProps) {
  const { toast } = useToast();
  const { scrollToTop } = useMainScroll();

  const [tab, setTab] = useState<"feedbacks" | "interviews">("feedbacks");
  const [statusFilter, setStatusFilter] = useState<AdminStatusFilter>("pending");

  const [feedbacks, setFeedbacks] = useState<AdminFeedbackItem[]>([]);
  const [interviews, setInterviews] = useState<AdminInterviewItem[]>([]);
  const [fbPendingCount, setFbPendingCount] = useState(0);
  const [iqPendingCount, setIqPendingCount] = useState(0);

  const [loading, setLoading] = useState(false);
  const [submittingId, setSubmittingId] = useState<string | null>(null);
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({});

  const refreshSummaryAndList = useCallback(async () => {
    setLoading(true);
    try {
      const [summary, listData] = await Promise.all([
        api.getAdminPendingSummary(),
        tab === "feedbacks"
          ? api.listAdminFeedbacks(statusFilter)
          : api.listAdminInterviewSubmissions(statusFilter),
      ]);
      setFbPendingCount(summary.pending_feedback_count);
      setIqPendingCount(summary.pending_interview_count);
      onPendingSummaryChanged?.({
        feedbackPending: summary.pending_feedback_count,
        interviewPending: summary.pending_interview_count,
        totalPending: summary.total_pending,
      });
      if (tab === "feedbacks") {
        setFeedbacks((listData as { items: AdminFeedbackItem[] }).items);
      } else {
        setInterviews((listData as { items: AdminInterviewItem[] }).items);
      }
    } catch (err) {
      toast({
        title: "加载审核列表失败",
        description: err instanceof Error ? err.message : "请稍后重试",
        variant: "error",
      });
    } finally {
      setLoading(false);
    }
  }, [onPendingSummaryChanged, statusFilter, tab, toast]);

  useEffect(() => {
    void refreshSummaryAndList();
  }, [refreshSummaryAndList]);

  const handleReviewFeedback = async (
    item: AdminFeedbackItem,
    decision: "approve" | "reject",
  ) => {
    setSubmittingId(item.id);
    try {
      const reply = (replyDrafts[item.id] ?? "").trim() || null;
      const res = await api.reviewAdminFeedback(item.id, {
        decision,
        admin_reply: reply,
      });
      toast({
        title:
          decision === "approve"
            ? `已采纳并发放 +${res.rewarded_credits} 点`
            : "已驳回该条反馈",
        description:
          decision === "approve"
            ? `用户当前可用点数为 ${res.submitter_credits} 点`
            : "未发放点数",
        variant: "success",
      });
      setReplyDrafts((prev) => {
        const next = { ...prev };
        delete next[item.id];
        return next;
      });
      await refreshSummaryAndList();
    } catch (err) {
      toast({
        title: "审核操作失败",
        description: err instanceof Error ? err.message : "请刷新列表后重试",
        variant: "error",
      });
    } finally {
      setSubmittingId(null);
    }
  };

  const handleReviewInterview = async (
    item: AdminInterviewItem,
    decision: "approve" | "reject",
  ) => {
    setSubmittingId(item.id);
    try {
      const reply = (replyDrafts[item.id] ?? "").trim() || null;
      const res = await api.reviewAdminInterviewSubmission(item.id, {
        decision,
        admin_reply: reply,
      });
      toast({
        title:
          decision === "approve"
            ? `已审核通过并发布，发放 +${res.rewarded_credits} 点`
            : "已驳回该条面经分享",
        description:
          decision === "approve"
            ? `已公开展示在面试题库，提交者当前可用点数为 ${res.submitter_credits} 点`
            : "未公开展示且未发放点数",
        variant: "success",
      });
      setReplyDrafts((prev) => {
        const next = { ...prev };
        delete next[item.id];
        return next;
      });
      await refreshSummaryAndList();
    } catch (err) {
      toast({
        title: "审核操作失败",
        description: err instanceof Error ? err.message : "请刷新列表后重试",
        variant: "error",
      });
    } finally {
      setSubmittingId(null);
    }
  };

  return (
    <div className="flex-1 px-6 lg:px-8 py-6 max-w-[1160px] w-full mx-auto flex flex-col gap-5">
      {/* Header */}
      <header className="flex flex-wrap items-center justify-between gap-4 md:min-h-[72px]">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-mint-50 border border-emerald-200 flex items-center justify-center text-emerald-700">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div className="flex flex-col">
            <h1 className="text-lg sm:text-xl md:text-[22px] lg:text-2xl font-bold text-[#0F172A] tracking-tight">
              管理员审核台
            </h1>
            <p className="text-xs text-slate-500">
              双轨审核用户反馈与面经分享，采纳后将自动并发放对应点数奖励
            </p>
          </div>
        </div>

        <Button
          variant="outline"
          size="sm"
          disabled={loading}
          onClick={() => void refreshSummaryAndList()}
          className="h-9 px-3 text-xs md:h-10 md:px-4 md:text-sm bg-white"
        >
          <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
          <span>刷新列表</span>
        </Button>
      </header>

      {/* Tabs + Status Filter Bar */}
      <div className="bg-white rounded-2xl border border-[#E5E7EB] p-3 flex flex-wrap items-center justify-between gap-3">
        <div className="inline-flex rounded-xl bg-[#F7F8FA] p-1 gap-1">
          <button
            type="button"
            onClick={() => {
              setTab("feedbacks");
              scrollToTop("smooth");
            }}
            className={cn(
              "px-4 py-2 rounded-lg text-xs inline-flex items-center gap-2 transition-all",
              tab === "feedbacks"
                ? "bg-white text-slate-900 font-semibold shadow-sm"
                : "text-slate-600 hover:text-slate-900",
            )}
          >
            <MessageSquareText className="h-3.5 w-3.5" />
            <span>用户反馈审核（+5 点）</span>
            {fbPendingCount > 0 && (
              <span className="px-1.5 py-0.5 rounded-full bg-mint-500 text-ink-900 text-[10px] font-bold">
                {fbPendingCount}
              </span>
            )}
          </button>

          <button
            type="button"
            onClick={() => {
              setTab("interviews");
              scrollToTop("smooth");
            }}
            className={cn(
              "px-4 py-2 rounded-lg text-xs inline-flex items-center gap-2 transition-all",
              tab === "interviews"
                ? "bg-white text-slate-900 font-semibold shadow-sm"
                : "text-slate-600 hover:text-slate-900",
            )}
          >
            <NotebookPen className="h-3.5 w-3.5" />
            <span>面经分享审核（+2 点）</span>
            {iqPendingCount > 0 && (
              <span className="px-1.5 py-0.5 rounded-full bg-mint-500 text-ink-900 text-[10px] font-bold">
                {iqPendingCount}
              </span>
            )}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {STATUS_FILTERS.map((opt) => {
            const active = statusFilter === opt.value;
            return (
              <button
                key={opt.value}
                type="button"
                onClick={() => {
                  setStatusFilter(opt.value);
                  scrollToTop("smooth");
                }}
                className={cn(
                  "px-3 py-1.5 rounded-full text-xs border transition-colors",
                  active
                    ? "bg-mint-50 border-mint-500 text-ink-900 font-semibold"
                    : "bg-white border-[#E5E7EB] text-slate-600 hover:bg-slate-50",
                )}
              >
                {opt.label}
              </button>
            );
          })}
        </div>
      </div>

      {/* List */}
      <div className="flex flex-col gap-3.5">
        {loading ? (
          <div className="bg-white rounded-2xl border border-[#E5E7EB] p-12 text-center text-xs text-slate-500">
            正在加载审核数据…
          </div>
        ) : tab === "feedbacks" ? (
          feedbacks.length === 0 ? (
            <div className="bg-white rounded-2xl border border-[#E5E7EB] p-12 text-center text-xs text-slate-500">
              当前筛选条件下暂无用户反馈记录
            </div>
          ) : (
            feedbacks.map((item, idx) => {
              const isPending = item.status === "pending";
              const busy = submittingId === item.id;
              return (
                <motion.article
                  key={item.id}
                  initial={{ opacity: 0, y: 8 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{
                    duration: 0.2,
                    delay: Math.min(idx * 0.025, 0.2),
                    ease: EASE_OUT_EXPO,
                  }}
                  className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                      <span className="px-2 py-0.5 rounded-md bg-[#F7F8FA] border border-[#E5E7EB] font-medium text-slate-700">
                        {FEEDBACK_CATEGORY_LABELS[item.category] ?? "其他"}
                      </span>
                      {renderStatusChip(item.status, item.rewarded_credits)}
                      <span className="text-slate-600 font-medium">
                        {item.submitter_nickname || "用户"}
                      </span>
                      {item.submitter_email && (
                        <span className="text-[11px] text-slate-400">
                          ({item.submitter_email})
                        </span>
                      )}
                    </div>
                    <span className="text-[11px] text-slate-400">
                      {new Date(item.created_at).toLocaleString("zh-CN")}
                    </span>
                  </div>

                  <p className="text-xs text-slate-800 leading-relaxed whitespace-pre-wrap">
                    {item.details}
                  </p>

                  {item.contact_email && (
                    <div className="text-[11px] text-slate-500">
                      用户留存联系邮箱：{item.contact_email}
                    </div>
                  )}

                  {isPending ? (
                    <div className="pt-3 border-t border-[#E5E7EB] flex flex-col sm:flex-row items-stretch sm:items-center gap-2.5">
                      <Input
                        value={replyDrafts[item.id] ?? ""}
                        onChange={(e) =>
                          setReplyDrafts((prev) => ({
                            ...prev,
                            [item.id]: e.target.value,
                          }))
                        }
                        placeholder="选填：管理员回复备注（提交者可在「我的记录」中看到）"
                        className="h-9 text-xs bg-[#F7F8FA] flex-1"
                        disabled={busy}
                      />
                      <div className="flex items-center gap-2 shrink-0">
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={busy}
                          onClick={() => void handleReviewFeedback(item, "reject")}
                          className="h-9 px-3.5 text-xs text-slate-700"
                        >
                          <XCircle className="h-3.5 w-3.5" />
                          <span>驳回（不发点）</span>
                        </Button>
                        <Button
                          size="sm"
                          disabled={busy}
                          onClick={() => void handleReviewFeedback(item, "approve")}
                          className="h-9 px-4 text-xs font-bold active:scale-[0.98]"
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" />
                          <span>{busy ? "处理中..." : "采纳并发放 +5 点"}</span>
                        </Button>
                      </div>
                    </div>
                  ) : (
                    item.admin_reply && (
                      <div className="px-3 py-2 rounded-xl bg-mint-50/50 border border-emerald-200/70 text-[11px] text-ink-800">
                        <strong>审核回复：</strong>
                        {item.admin_reply}
                      </div>
                    )
                  )}
                </motion.article>
              );
            })
          )
        ) : interviews.length === 0 ? (
          <div className="bg-white rounded-2xl border border-[#E5E7EB] p-12 text-center text-xs text-slate-500">
            当前筛选条件下暂无面经分享记录
          </div>
        ) : (
          interviews.map((item, idx) => {
            const isPending = item.status === "pending";
            const busy = submittingId === item.id;
            return (
              <motion.article
                key={item.id}
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{
                  duration: 0.2,
                  delay: Math.min(idx * 0.025, 0.2),
                  ease: EASE_OUT_EXPO,
                }}
                className="bg-white rounded-2xl border border-[#E5E7EB] p-5 flex flex-col gap-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="px-2.5 py-0.5 rounded-md bg-slate-900 text-white font-semibold">
                      {item.company_name}
                    </span>
                    <span className="px-2 py-0.5 rounded-md bg-[#F7F8FA] border border-[#E5E7EB] text-slate-700 font-medium">
                      {item.job_title}
                    </span>
                    <span className="px-2 py-0.5 rounded-md bg-mint-50 text-ink-800 text-[11px] font-medium">
                      {ROUND_LABELS[item.interview_round] ?? item.interview_round} ·{" "}
                      {QUESTION_TYPE_LABELS[item.question_type] ?? item.question_type}
                    </span>
                    {renderStatusChip(item.status, item.rewarded_credits)}
                  </div>
                  <span className="text-[11px] text-slate-400">
                    {new Date(item.created_at).toLocaleString("zh-CN")}
                  </span>
                </div>

                <div className="text-[11px] text-slate-500">
                  提交者：{item.submitter_nickname || "同学"}
                  {item.submitter_email ? ` (${item.submitter_email})` : ""}
                </div>

                <div className="p-3.5 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] flex flex-col gap-2 text-xs">
                  <div className="text-slate-900 leading-relaxed whitespace-pre-wrap font-medium">
                    {item.question_text}
                  </div>
                  {item.answer_hint && (
                    <div className="pt-2 border-t border-[#E5E7EB] text-slate-600 leading-relaxed whitespace-pre-wrap">
                      <strong className="text-slate-700">复盘思路：</strong>
                      {item.answer_hint}
                    </div>
                  )}
                </div>

                {isPending ? (
                  <div className="pt-3 border-t border-[#E5E7EB] flex flex-col sm:flex-row items-stretch sm:items-center gap-2.5">
                    <Input
                      value={replyDrafts[item.id] ?? ""}
                      onChange={(e) =>
                        setReplyDrafts((prev) => ({
                          ...prev,
                          [item.id]: e.target.value,
                        }))
                      }
                      placeholder="选填：审核备注（如通过原因或驳回建议）"
                      className="h-9 text-xs bg-[#F7F8FA] flex-1"
                      disabled={busy}
                    />
                    <div className="flex items-center gap-2 shrink-0">
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busy}
                        onClick={() => void handleReviewInterview(item, "reject")}
                        className="h-9 px-3.5 text-xs text-slate-700"
                      >
                        <XCircle className="h-3.5 w-3.5" />
                        <span>驳回（不发点）</span>
                      </Button>
                      <Button
                        size="sm"
                        disabled={busy}
                        onClick={() => void handleReviewInterview(item, "approve")}
                        className="h-9 px-4 text-xs font-bold active:scale-[0.98]"
                      >
                        <CheckCircle2 className="h-3.5 w-3.5" />
                        <span>{busy ? "处理中..." : "采纳并发放 +2 点"}</span>
                      </Button>
                    </div>
                  </div>
                ) : (
                  item.admin_reply && (
                    <div className="px-3 py-2 rounded-xl bg-mint-50/50 border border-emerald-200/70 text-[11px] text-ink-800">
                      <strong>审核备注：</strong>
                      {item.admin_reply}
                    </div>
                  )
                )}
              </motion.article>
            );
          })
        )}
      </div>
    </div>
  );
}
