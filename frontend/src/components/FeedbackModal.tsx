import { useEffect, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { Check, Sparkles, X } from "lucide-react";

import type {
  ProductFeedbackItem,
  ProductFeedbackStatus,
  ProductFeedbackSubmitCategory,
} from "@/types/api";
import { api } from "@/lib/api";
import { EASE_OUT_EXPO } from "@/lib/motion";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

const FEEDBACK_CATEGORIES: ReadonlyArray<{
  value: ProductFeedbackSubmitCategory;
  label: string;
}> = [
  { value: "bug_report", label: "问题反馈" },
  { value: "feature_request", label: "功能与体验建议" },
  { value: "other", label: "其他" },
];

const CATEGORY_LABEL_MAP: Record<string, string> = {
  bug_report: "问题反馈",
  feature_request: "功能与体验建议",
  ux_feedback: "使用体验",
  billing_credits: "点数与额度",
  other: "其他",
};

function renderStatusBadge(status: ProductFeedbackStatus, creditsAwarded: number) {
  if (status === "approved" || status === "adopted") {
    const pts = creditsAwarded > 0 ? creditsAwarded : 5;
    return (
      <span className="px-2.5 py-0.5 rounded-full bg-mint-500 text-ink-900 font-bold text-[11px]">
        ✓ 已采纳 +{pts} 点
      </span>
    );
  }
  if (status === "resolved") {
    return (
      <span className="px-2.5 py-0.5 rounded-full bg-mint-50 text-ink-800 font-semibold text-[11px]">
        已解决
      </span>
    );
  }
  if (status === "rejected" || status === "dismissed") {
    return (
      <span className="px-2.5 py-0.5 rounded-full bg-slate-200 text-slate-600 font-medium text-[11px]">
        未采纳
      </span>
    );
  }
  return (
    <span className="px-2.5 py-0.5 rounded-full bg-slate-200 text-slate-700 font-medium text-[11px]">
      待审核
    </span>
  );
}

export interface FeedbackModalProps {
  open: boolean;
  pageContext?: string;
  onClose: () => void;
}

export function FeedbackModal({ open, pageContext, onClose }: FeedbackModalProps) {
  const { toast } = useToast();
  const reduced = useReducedMotion();

  const [tab, setTab] = useState<"submit" | "mine">("submit");
  const [category, setCategory] = useState<ProductFeedbackSubmitCategory>("feature_request");
  const [details, setDetails] = useState("");
  const [wantEmail, setWantEmail] = useState(false);
  const [contactEmail, setContactEmail] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const [records, setRecords] = useState<ProductFeedbackItem[]>([]);
  const [loadingMine, setLoadingMine] = useState(false);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open || tab !== "mine") return;
    setLoadingMine(true);
    api
      .listMySupportFeedback()
      .then((res) => setRecords(res.items))
      .catch(() => setRecords([]))
      .finally(() => setLoadingMine(false));
  }, [open, tab]);

  const handleSubmit = async () => {
    const cleaned = details.trim();
    if (cleaned.length < 10 || cleaned.length > 2000) {
      toast({
        title: "请填写 10 至 2000 字的具体描述",
        variant: "warning",
      });
      return;
    }
    setSubmitting(true);
    try {
      await api.submitSupportFeedback({
        category,
        details: cleaned,
        want_email_followup: wantEmail,
        contact_email: wantEmail ? contactEmail.trim() || null : null,
        page_context: pageContext ?? window.location.pathname,
      });
      toast({
        title: "反馈已提交",
        description: "一经采纳，我们将为你自动发放 +5 点数奖励。",
        variant: "success",
      });
      setDetails("");
      setTab("mine");
    } catch (err) {
      toast({
        title: "提交反馈失败",
        description: err instanceof Error ? err.message : "请稍后重试",
        variant: "error",
      });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <AnimatePresence>
      {open && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-label="反馈与支持"
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-[#0F172A]/20 backdrop-blur-[3px]"
          />

          <motion.div
            initial={reduced ? { opacity: 0 } : { opacity: 0, scale: 0.96, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={reduced ? { opacity: 0 } : { opacity: 0, scale: 0.96, y: 8 }}
            transition={{ duration: 0.22, ease: EASE_OUT_EXPO }}
            className="relative z-10 w-full max-w-[540px] max-h-[90vh] overflow-y-auto rounded-2xl bg-white border border-[#E5E7EB] shadow-2xl p-6 flex flex-col gap-4"
          >
            {/* Header + Tabs */}
            <div className="flex items-center justify-between border-b border-[#E5E7EB] pb-3.5">
              <div className="flex items-center gap-4">
                <h2 className="text-base font-bold text-slate-900">反馈与支持</h2>
                <div className="inline-flex rounded-lg bg-slate-100 p-1 text-xs">
                  <button
                    type="button"
                    onClick={() => setTab("submit")}
                    className={cn(
                      "px-3 py-1 rounded-md transition-all",
                      tab === "submit"
                        ? "bg-white text-slate-900 font-semibold shadow-sm"
                        : "text-slate-500 hover:text-slate-800",
                    )}
                  >
                    提交反馈
                  </button>
                  <button
                    type="button"
                    onClick={() => setTab("mine")}
                    className={cn(
                      "px-3 py-1 rounded-md transition-all",
                      tab === "mine"
                        ? "bg-white text-slate-900 font-semibold shadow-sm"
                        : "text-slate-500 hover:text-slate-800",
                    )}
                  >
                    我的记录
                  </button>
                </div>
              </div>
              <button
                type="button"
                aria-label="关闭反馈弹窗"
                onClick={onClose}
                className="w-7 h-7 rounded-lg text-slate-400 hover:bg-slate-100 flex items-center justify-center"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {tab === "submit" ? (
              <>
                <div className="px-4 py-2.5 rounded-xl bg-mint-50 border border-mint-500/35 flex items-center justify-between text-xs text-ink-800">
                  <span className="inline-flex items-center gap-1.5 font-medium">
                    <Sparkles className="h-3.5 w-3.5 text-emerald-600" />
                    有效问题反馈或功能与体验建议一经采纳，将奖励 <strong>+5 点数</strong>
                  </span>
                </div>

                {/* Strictly 3 clean radio cards */}
                <div className="flex flex-col gap-2 text-xs">
                  <label className="font-semibold text-slate-800">
                    请选择反馈类型
                  </label>
                  {FEEDBACK_CATEGORIES.map((opt) => {
                    const active = category === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => setCategory(opt.value)}
                        className={cn(
                          "w-full px-4 py-3 rounded-xl border flex items-center gap-3 text-left transition-all active:scale-[0.99]",
                          active
                            ? "bg-mint-50/45 border-2 border-mint-500 text-ink-900 font-semibold"
                            : "bg-[#F7F8FA] border-[#E5E7EB] text-slate-800 font-medium hover:bg-slate-100",
                        )}
                      >
                        <span
                          className={cn(
                            "w-4 h-4 rounded-full bg-white shrink-0 transition-all",
                            active
                              ? "border-[5px] border-mint-500"
                              : "border border-slate-300",
                          )}
                        />
                        <span>{opt.label}</span>
                      </button>
                    );
                  })}
                </div>

                <div className="flex flex-col gap-1 text-xs">
                  <label className="font-semibold text-slate-800">详细描述</label>
                  <Textarea
                    value={details}
                    onChange={(e) => setDetails(e.target.value)}
                    rows={4}
                    placeholder="请具体描述您遇到的问题、功能与体验建议或其他事项（10 ~ 2000 字）…"
                    className="text-xs bg-[#F7F8FA]"
                  />
                </div>

                <div className="flex flex-col gap-2 text-xs">
                  <button
                    type="button"
                    onClick={() => setWantEmail((v) => !v)}
                    className="inline-flex items-center gap-2.5 text-left"
                  >
                    <span
                      className={cn(
                        "w-4 h-4 rounded flex items-center justify-center shrink-0 transition-colors",
                        wantEmail
                          ? "bg-mint-500 text-ink-900"
                          : "border border-slate-300 bg-white",
                      )}
                    >
                      {wantEmail && <Check className="h-3 w-3 stroke-[3]" />}
                    </span>
                    <span className="font-medium text-slate-800">
                      是的，我希望通过电子邮件获得后续支持
                    </span>
                  </button>
                  {wantEmail && (
                    <Input
                      type="email"
                      value={contactEmail}
                      onChange={(e) => setContactEmail(e.target.value)}
                      placeholder="输入用于接收回复的邮箱"
                      className="h-9 text-xs"
                    />
                  )}
                </div>

                <div className="flex items-center justify-end gap-2.5 pt-2 border-t border-[#E5E7EB]">
                  <Button variant="outline" size="sm" onClick={onClose}>
                    取消
                  </Button>
                  <Button
                    size="sm"
                    disabled={submitting}
                    onClick={() => void handleSubmit()}
                    className="px-7 font-semibold active:scale-[0.98]"
                  >
                    {submitting ? "提交中..." : "提交"}
                  </Button>
                </div>
              </>
            ) : (
              <div className="flex flex-col gap-3 min-h-[220px]">
                {loadingMine ? (
                  <div className="py-12 text-center text-xs text-slate-500">
                    加载记录中…
                  </div>
                ) : records.length === 0 ? (
                  <div className="py-12 text-center text-xs text-slate-500">
                    暂无历史反馈记录
                  </div>
                ) : (
                  records.map((rec) => {
                    const replyText = rec.admin_reply ?? rec.admin_note;
                    const isApproved =
                      rec.status === "approved" || rec.status === "adopted";
                    return (
                      <article
                        key={rec.id}
                        className={cn(
                          "rounded-xl border p-4 flex flex-col gap-2 text-xs",
                          isApproved
                            ? "border-mint-500/50 bg-mint-50/35"
                            : "border-[#E5E7EB] bg-[#F7F8FA]",
                        )}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="px-2 py-0.5 rounded-md bg-white border border-[#E5E7EB] font-medium text-slate-700">
                              {CATEGORY_LABEL_MAP[rec.category] ?? "其他"}
                            </span>
                            {renderStatusBadge(rec.status, rec.credits_awarded)}
                          </div>
                          <span className="text-[11px] text-slate-400">
                            {new Date(rec.created_at).toLocaleDateString("zh-CN")}
                          </span>
                        </div>
                        <p className="text-slate-800 leading-relaxed">{rec.details}</p>
                        {replyText && (
                          <div className="px-3 py-2 rounded-lg bg-white border border-emerald-200 text-[11px] text-ink-800">
                            <strong>管理员回复：</strong>
                            {replyText}
                          </div>
                        )}
                      </article>
                    );
                  })
                )}
              </div>
            )}
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
