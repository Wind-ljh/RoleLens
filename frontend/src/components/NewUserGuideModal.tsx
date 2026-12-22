import { useEffect, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { Check, X } from "lucide-react";

import { EASE_OUT_EXPO } from "@/lib/motion";
import { isGuideDismissed, setGuideDismissed } from "@/lib/storage";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const GUIDE_STEPS = [
  {
    num: 1,
    title: "第 1 步 · 定好方向，上传简历（30 秒）",
    desc: "填好期望职能、岗位类型、城市与学历届别；上传 PDF/DOCX 时，系统会在本地自动隐藏姓名与联系方式；右上角可随时切换多版本简历并实时重算匹配度。",
  },
  {
    num: 2,
    title: "第 2 步 · 3 秒看懂匹配卡与防坑提示",
    desc: "右侧深色圆环为综合匹配参考分；基本条件明确标注「符合 / 待确认」，明显不符的岗位自动折叠到底部；善用「发布时间」筛选避开老帖，点公司名可查简介与口碑。",
  },
  {
    num: 3,
    title: "第 3 步 · 看原文依据，用 AI 副驾驶提效",
    desc: "点击任意岗位卡片查看匹配详情与原文高亮；点击「✨ 问 AI 副驾驶」即可围绕当前岗位优化项目经历、写自荐信或结合真实面经进行模拟追问。",
  },
  {
    num: 4,
    title: "第 4 步 · 直达官方投递，追踪进度",
    desc: "在抽屉底部直接打开网申链接或在线编辑投递邮件（支持一键复制正文与唤起本机邮箱），投完点击「标记为已投递」自动归档进左侧收藏与投递。",
  },
];

export interface NewUserGuideModalProps {
  open: boolean;
  onClose: () => void;
  onReplayOnboarding?: () => void;
}

export function NewUserGuideModal({
  open,
  onClose,
  onReplayOnboarding,
}: NewUserGuideModalProps) {
  const reduced = useReducedMotion();
  const [dontShowAgain, setDontShowAgain] = useState(() => isGuideDismissed());

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  const handleConfirm = () => {
    setGuideDismissed(dontShowAgain);
    onClose();
  };

  return (
    <AnimatePresence>
      {open && (
        <div
          className="fixed inset-0 z-[60] flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-label="新手指南与点数说明"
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
            className="relative z-10 w-full max-w-[740px] max-h-[90vh] overflow-y-auto rounded-2xl bg-white border border-[#E5E7EB] shadow-2xl flex flex-col"
          >
            {/* Header */}
            <header className="mint-gradient border-b border-[#E5E7EB] px-7 py-5 flex items-start justify-between gap-4">
              <div className="flex flex-col gap-1">
                <span className="px-2.5 py-0.5 rounded-full bg-white/85 border border-emerald-200 text-ink-800 text-[11px] font-semibold w-fit">
                  新手引导手册
                </span>
                <h2 className="text-xl font-bold text-ink-900">
                  欢迎来到 职镜 RoleLens
                </h2>
                <p className="text-xs text-ink-800/85">
                  照见简历与岗位的真实匹配 · 3 分钟上手看证据选岗、定向改简历、高效投递
                </p>
              </div>
              <button
                type="button"
                aria-label="关闭指南"
                onClick={onClose}
                className="w-8 h-8 rounded-lg bg-white border border-[#E5E7EB] text-slate-500 flex items-center justify-center shrink-0"
              >
                <X className="h-4 w-4" />
              </button>
            </header>

            <div className="p-6 flex flex-col gap-4">
              <div className="flex flex-col gap-2.5 text-xs">
                {GUIDE_STEPS.map((st) => (
                  <div
                    key={st.num}
                    className="p-3.5 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] flex items-start gap-3"
                  >
                    <span className="w-6 h-6 rounded-full bg-mint-500 text-ink-900 font-bold flex items-center justify-center shrink-0">
                      {st.num}
                    </span>
                    <div className="flex flex-col gap-1">
                      <span className="text-[13px] font-semibold text-slate-900">
                        {st.title}
                      </span>
                      <p className="text-slate-600 leading-relaxed">{st.desc}</p>
                    </div>
                  </div>
                ))}
              </div>

              {/* Credits rules 3-column summary */}
              <section className="rounded-2xl bg-mint-50 border border-mint-500/35 p-4 flex flex-col gap-3">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-bold text-ink-900">点数说明与免费获取</span>
                  <span className="text-[11px] text-ink-800">
                    新用户默认赠送 10 点，随时可通过共创免费补充
                  </span>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-xs">
                  <div className="rounded-xl bg-white border border-emerald-200/80 p-3 flex flex-col gap-1">
                    <span className="font-bold text-ink-800">
                      每日赠 1 次免费高级体验
                    </span>
                    <p className="text-[11px] text-slate-600 leading-relaxed">
                      北京时间次日 00:00 刷新，不累计。基础搜岗与浏览面经永久免费。
                    </p>
                  </div>
                  <div className="rounded-xl bg-white border border-emerald-200/80 p-3 flex flex-col gap-1">
                    <span className="font-bold text-emerald-700">
                      分享面经 +2 点
                    </span>
                    <p className="text-[11px] text-slate-600 leading-relaxed">
                      在面试题库分享有效校招真题，每条奖励 +2 点，每日最多 3 次。
                    </p>
                  </div>
                  <div className="rounded-xl bg-white border border-emerald-200/80 p-3 flex flex-col gap-1">
                    <span className="font-bold text-emerald-700">
                      反馈被采纳 +5 点
                    </span>
                    <p className="text-[11px] text-slate-600 leading-relaxed">
                      在左下角「反馈与支持」提交有效问题或建议，审核采纳即奖 +5 点。
                    </p>
                  </div>
                </div>
              </section>
            </div>

            <footer className="px-6 py-4 border-t border-[#E5E7EB] bg-white flex items-center justify-between">
              <button
                type="button"
                onClick={() => setDontShowAgain((v) => !v)}
                className="inline-flex items-center gap-2 text-xs text-slate-600"
              >
                <span
                  className={cn(
                    "w-4 h-4 rounded flex items-center justify-center transition-colors",
                    dontShowAgain
                      ? "bg-mint-500 text-ink-900"
                      : "border border-slate-300 bg-white",
                  )}
                >
                  {dontShowAgain && <Check className="h-3 w-3 stroke-[3]" />}
                </span>
                <span>下次不再自动提示</span>
              </button>

              <div className="flex items-center gap-2">
                {onReplayOnboarding && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={onReplayOnboarding}
                    className="h-9 px-4 rounded-xl text-xs"
                  >
                    重新体验 3 步引导
                  </Button>
                )}
                <Button
                  size="sm"
                  onClick={handleConfirm}
                  className="h-9 px-6 rounded-xl font-bold active:scale-[0.98]"
                >
                  我知道了，开始找岗
                </Button>
              </div>
            </footer>
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
