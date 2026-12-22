import { ArrowRight, Sparkles } from "lucide-react";

import type { CreditsPolicyResponse } from "@/types/api";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";

export interface CreditsInfoDialogProps {
  open: boolean;
  credits: number;
  isUnlimited?: boolean;
  policy: CreditsPolicyResponse | null;
  onOpenChange: (open: boolean) => void;
  onOpenFeedback: () => void;
}

const DEFAULT_RULES = [
  {
    key: "browse_recommend_highlight",
    label: "岗位浏览、智能推荐排序与匹配亮点高亮",
    cost_credits: 0,
    unit: "免费",
    free_daily_trial_eligible: false,
  },
  {
    key: "copilot_qa",
    label: "AI 副驾驶问答 / 对话搜岗 / 短板建议",
    cost_credits: 1,
    unit: "1 点/次",
    free_daily_trial_eligible: false,
  },
  {
    key: "job_diagnose",
    label: "单岗深度诊断 / STAR 答题框架",
    cost_credits: 1,
    unit: "1 点/次",
    free_daily_trial_eligible: false,
  },
  {
    key: "mock_interview",
    label: "模拟面试追问（整场 3 轮）",
    cost_credits: 1,
    unit: "1 点/场",
    free_daily_trial_eligible: false,
  },
  {
    key: "cover_letter",
    label: "HR 自荐邮件生成",
    cost_credits: 1,
    unit: "1 点/次",
    free_daily_trial_eligible: true,
  },
  {
    key: "tailor_resume_sprint",
    label: "定向简历改写 / 面试突击包",
    cost_credits: 2,
    unit: "2 点/次",
    free_daily_trial_eligible: true,
  },
];

export function CreditsInfoDialog({
  open,
  credits,
  isUnlimited = false,
  policy,
  onOpenChange,
  onOpenFeedback,
}: CreditsInfoDialogProps) {
  const rules = policy?.rules?.length ? policy.rules : DEFAULT_RULES;
  const feedbackBonus = policy?.feedback_reward_credits ?? 5;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md p-5 sm:p-6">
        <DialogHeader className="text-left space-y-2">
          <div className="flex items-center gap-2">
            <span className="inline-flex h-8 w-8 items-center justify-center rounded-xl bg-[#E6FFF5] text-[#063D32] shrink-0">
              <Sparkles className="h-4 w-4 text-[#00C383]" />
            </span>
            <DialogTitle className="text-base font-bold text-[#031A16]">
              关于点数说明
            </DialogTitle>
          </div>
          <DialogDescription className="text-xs leading-relaxed text-slate-600 pt-1">
            职镜为个人独立开发维护，由于大模型与语义精排 API
            存在真实算力成本，目前暂通过点数机制防止恶意刷量，暂不开放任何付费充值。
          </DialogDescription>
          <p className="text-xs leading-relaxed text-slate-600">
            初始点数已足够完成多轮简历匹配与诊断；如果用完了，欢迎前往「意见反馈」提交你的使用建议，通过审核后可获赠额外点数。
          </p>
        </DialogHeader>

        {/* Current balance pill */}
        <div className="rounded-xl bg-gradient-to-r from-[#E6FFF5] to-[#D4F7FF] border border-emerald-200/80 px-4 py-2.5 flex items-center justify-between text-xs">
          <span className="font-medium text-[#063D32]">当前可用余额</span>
          <span className="font-bold text-[#031A16] tabular-nums">
            {isUnlimited ? "管理员 · 无限额度" : `${credits} 点`}
          </span>
        </div>

        {/* Consumption rules checklist */}
        <div className="rounded-xl border border-[#E5E7EB] bg-[#F7F8FA] p-3.5 flex flex-col gap-2">
          <div className="text-[11px] font-semibold text-slate-500 pb-1 border-b border-[#E5E7EB]">
            消耗规则（上游异常失败自动免扣）
          </div>
          <ul className="flex flex-col gap-2">
            {rules.map((rule) => (
              <li
                key={rule.key}
                className="flex items-start justify-between gap-3 text-xs"
              >
                <span className="text-slate-700 leading-snug">
                  {rule.label}
                  {rule.free_daily_trial_eligible && (
                    <span className="ml-1.5 inline-block px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 text-[10px] font-medium">
                      可享每日免费体验
                    </span>
                  )}
                </span>
                <span
                  className={
                    rule.cost_credits === 0
                      ? "shrink-0 font-semibold text-emerald-700"
                      : "shrink-0 font-semibold text-[#031A16] tabular-nums"
                  }
                >
                  {rule.unit}
                </span>
              </li>
            ))}
          </ul>
        </div>

        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2.5 pt-1">
          <button
            type="button"
            onClick={() => {
              onOpenChange(false);
              onOpenFeedback();
            }}
            className="inline-flex items-center justify-center sm:justify-start gap-1 text-xs font-semibold text-emerald-700 hover:text-emerald-800 hover:underline py-1"
          >
            <span>前往「意见反馈」领 +{feedbackBonus} 点</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => onOpenChange(false)}
            className="h-9 sm:h-8 rounded-lg"
          >
            我知道了
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
