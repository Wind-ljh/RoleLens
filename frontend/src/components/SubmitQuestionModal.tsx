import { useEffect, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { Check, ShieldCheck, Sparkles, X } from "lucide-react";

import type { InterviewQuestionType, InterviewRound } from "@/types/api";
import { api } from "@/lib/api";
import { EASE_OUT_EXPO } from "@/lib/motion";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

const ROUND_OPTIONS: ReadonlyArray<{ value: InterviewRound; label: string }> = [
  { value: "first", label: "一面" },
  { value: "second", label: "二面" },
  { value: "third", label: "三面" },
  { value: "hr", label: "HR面" },
  { value: "written_test", label: "笔试" },
];

const TYPE_OPTIONS: ReadonlyArray<{ value: InterviewQuestionType; label: string }> = [
  { value: "project", label: "项目与经历深挖" },
  { value: "algorithm", label: "专业笔试 / 算法" },
  { value: "fundamentals", label: "专业基础知识" },
  { value: "system_design", label: "业务与方案设计" },
  { value: "behavioral", label: "综合行为面" },
];

export interface SubmitQuestionModalProps {
  open: boolean;
  defaultCompanyName?: string;
  onClose: () => void;
  onSubmitted: (payload: {
    companyName: string;
    currentCredits: number;
    creditsAwarded: number;
    remainingDailyRewards: number;
  }) => void;
}

export function SubmitQuestionModal({
  open,
  defaultCompanyName = "",
  onClose,
  onSubmitted,
}: SubmitQuestionModalProps) {
  const { toast } = useToast();
  const reduced = useReducedMotion();

  const [companyName, setCompanyName] = useState(defaultCompanyName);
  const [jobTitle, setJobTitle] = useState("");
  const [round, setRound] = useState<InterviewRound>("first");
  const [qType, setQType] = useState<InterviewQuestionType>("project");
  const [questionText, setQuestionText] = useState("");
  const [answerHint, setAnswerHint] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!open) return;
    setCompanyName(defaultCompanyName);
    setJobTitle("");
    setRound("first");
    setQType("project");
    setQuestionText("");
    setAnswerHint("");
  }, [open, defaultCompanyName]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const handleSubmit = async () => {
    const comp = companyName.trim();
    const role = jobTitle.trim();
    const q = questionText.trim();
    if (!comp || !role) {
      toast({ title: "请填写公司名称与面试岗位", variant: "warning" });
      return;
    }
    if (q.length < 15 || q.length > 1000) {
      toast({
        title: "面试题目长度需在 15 至 1000 字之间",
        variant: "warning",
      });
      return;
    }
    setSubmitting(true);
    try {
      const resp = await api.shareInterviewQuestion({
        company_name: comp,
        job_title: role,
        interview_round: round,
        question_type: qType,
        question_text: q,
        answer_hint: answerHint.trim() || null,
      });
      onSubmitted({
        companyName: comp,
        currentCredits: resp.current_credits,
        creditsAwarded: resp.credits_awarded,
        remainingDailyRewards: resp.remaining_daily_rewards,
      });
      toast({
        title: "提交成功，待管理员审核",
        description:
          resp.message ?? "提交成功，管理员审核通过后将自动发放 +2 点",
        variant: "success",
      });
      onClose();
    } catch (err) {
      toast({
        title: "提交失败",
        description: err instanceof Error ? err.message : "请检查内容后重试",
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
          aria-label="分享真实面试题"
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
            className="relative z-10 w-full max-w-[660px] max-h-[90vh] overflow-y-auto rounded-2xl bg-white border border-[#E5E7EB] shadow-2xl p-6 flex flex-col gap-4"
          >
            {/* Header */}
            <div className="flex items-center justify-between border-b border-[#E5E7EB] pb-3.5">
              <div className="flex flex-col gap-0.5">
                <h2 className="text-base font-bold text-slate-900">
                  分享真实面试题
                </h2>
                <span className="text-xs text-slate-500">
                  你的真实校招面经将帮助更多同学精准准备面试
                </span>
              </div>
              <button
                type="button"
                aria-label="关闭弹窗"
                onClick={onClose}
                className="w-8 h-8 rounded-lg border border-hairline bg-white hover:bg-slate-50 text-slate-500 flex items-center justify-center"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            {/* Incentive banner */}
            <div className="px-4 py-2.5 rounded-xl bg-mint-50 border border-mint-500/35 flex flex-wrap items-center justify-between gap-2 text-xs text-ink-800">
              <span className="inline-flex items-center gap-1.5 font-medium">
                <Sparkles className="h-3.5 w-3.5 text-emerald-600" />
                审核通过后自动发放 <strong>+2 点数</strong>，每日最多 3 次
              </span>
              <span className="px-2 py-0.5 rounded-full bg-white text-[11px] font-semibold text-emerald-700">
                审核通过后公开收录
              </span>
            </div>

            {/* Form */}
            <div className="flex flex-col gap-3.5 text-xs">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div className="flex flex-col gap-1">
                  <label className="font-semibold text-slate-800">
                    <span className="text-rose-500">*</span> 公司名称
                  </label>
                  <Input
                    value={companyName}
                    onChange={(e) => setCompanyName(e.target.value)}
                    placeholder="如：字节跳动 / 星辰智能"
                    className="h-10 text-xs bg-[#F7F8FA]"
                  />
                </div>
                <div className="flex flex-col gap-1">
                  <label className="font-semibold text-slate-800">
                    <span className="text-rose-500">*</span> 面试岗位
                  </label>
                  <Input
                    value={jobTitle}
                    onChange={(e) => setJobTitle(e.target.value)}
                    placeholder="如：AI 应用开发实习生"
                    className="h-10 text-xs bg-[#F7F8FA]"
                  />
                </div>
              </div>

              <div className="flex flex-col gap-1.5">
                <label className="font-semibold text-slate-800">
                  <span className="text-rose-500">*</span> 面试轮次
                </label>
                <div className="flex flex-wrap gap-2">
                  {ROUND_OPTIONS.map((opt) => {
                    const active = round === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => setRound(opt.value)}
                        className={cn(
                          "px-3.5 py-1.5 rounded-full border inline-flex items-center gap-1 transition-all active:scale-[0.97]",
                          active
                            ? "bg-mint-50 border-mint-500 text-ink-900 font-semibold"
                            : "bg-[#F7F8FA] border-hairline text-slate-700 hover:bg-slate-100",
                        )}
                      >
                        {active && <Check className="h-3 w-3 text-emerald-600" />}
                        <span>{opt.label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="flex flex-col gap-1.5">
                <label className="font-semibold text-slate-800">
                  <span className="text-rose-500">*</span> 考察题型
                </label>
                <div className="flex flex-wrap gap-2">
                  {TYPE_OPTIONS.map((opt) => {
                    const active = qType === opt.value;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        onClick={() => setQType(opt.value)}
                        className={cn(
                          "px-3.5 py-1.5 rounded-full border inline-flex items-center gap-1 transition-all active:scale-[0.97]",
                          active
                            ? "bg-mint-50 border-mint-500 text-ink-900 font-semibold"
                            : "bg-[#F7F8FA] border-hairline text-slate-700 hover:bg-slate-100",
                        )}
                      >
                        {active && <Check className="h-3 w-3 text-emerald-600" />}
                        <span>{opt.label}</span>
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="flex flex-col gap-1">
                <div className="flex items-center justify-between">
                  <label className="font-semibold text-slate-800">
                    <span className="text-rose-500">*</span> 面试题目内容
                  </label>
                  <span className="text-[11px] text-slate-400">
                    {questionText.trim().length} / 1000（至少 15 字）
                  </span>
                </div>
                <Textarea
                  value={questionText}
                  onChange={(e) => setQuestionText(e.target.value)}
                  rows={4}
                  placeholder="请描述面试官提出的具体问题或业务场景（15~1000字）…"
                  className="text-xs bg-[#F7F8FA]"
                />
              </div>

              <div className="flex flex-col gap-1">
                <label className="font-semibold text-slate-800">
                  个人复盘思路（选填）
                </label>
                <Textarea
                  value={answerHint}
                  onChange={(e) => setAnswerHint(e.target.value)}
                  rows={3}
                  placeholder="分享你的作答要点或避坑经验，帮助其他同学准备…"
                  className="text-xs bg-[#F7F8FA]"
                />
              </div>
            </div>

            {/* Footer */}
            <div className="pt-3 border-t border-[#E5E7EB] flex flex-wrap items-center justify-between gap-3">
              <span className="inline-flex items-center gap-1.5 text-[11px] text-slate-500">
                <ShieldCheck className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
                系统会自动隐藏手机号、邮箱等个人隐私，请勿提交涉密内容
              </span>
              <div className="flex items-center gap-2 shrink-0">
                <Button variant="outline" size="sm" onClick={onClose}>
                  取消
                </Button>
                <Button
                  size="sm"
                  disabled={submitting}
                  onClick={() => void handleSubmit()}
                  className="px-5 font-bold active:scale-[0.98]"
                >
                  {submitting ? "提交中..." : "提交审核（通过奖 +2 点）"}
                </Button>
              </div>
            </div>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
