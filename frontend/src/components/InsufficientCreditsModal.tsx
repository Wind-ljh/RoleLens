import { Sparkles } from "lucide-react";

import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";

export interface InsufficientCreditsModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onOpenFeedback: () => void;
}

export function InsufficientCreditsModal({
  open,
  onOpenChange,
  onOpenFeedback,
}: InsufficientCreditsModalProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md p-5 sm:p-6">
        <DialogHeader className="text-left space-y-2.5">
          <div className="flex items-center gap-2.5">
            <span className="inline-flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-[#031A16] to-[#063D32] text-[#00E599] shrink-0">
              <Sparkles className="h-4 w-4" />
            </span>
            <DialogTitle className="text-base font-bold text-[#031A16]">
              当前体验点数已用完
            </DialogTitle>
          </div>
          <DialogDescription className="text-xs leading-relaxed text-slate-600 pt-1">
            非常开心职镜帮到了你！因为目前是个人自费维护大模型 API，公测期暂未开放额度购买。
          </DialogDescription>
          <p className="text-xs leading-relaxed text-slate-600">
            你可以点击下方「去反馈」提出改进建议来领取补充点数；如果你觉得日常使用额度确实不够用，也欢迎在反馈里直接告诉我们，我们会根据大家的真实需求决定后续的额度扩容与补给方式。
          </p>
        </DialogHeader>

        <div className="rounded-xl bg-[#E6FFF5]/80 border border-emerald-200/80 px-3.5 py-2.5 text-[11px] text-[#063D32] leading-relaxed">
          提示：岗位浏览、基于简历的智能推荐排序与匹配亮点高亮仍可<strong>无限次免费使用</strong>。
        </div>

        <DialogFooter className="flex flex-col-reverse sm:flex-row gap-2 sm:gap-2.5 pt-1">
          <Button
            variant="outline"
            onClick={() => onOpenChange(false)}
            className="h-11 sm:h-9 rounded-xl border-[#E5E7EB] text-slate-600"
          >
            稍后再说
          </Button>
          <Button
            onClick={() => {
              onOpenChange(false);
              onOpenFeedback();
            }}
            className="h-11 sm:h-9 rounded-xl bg-[#00E599] hover:bg-[#00C383] text-[#031A16] font-bold"
          >
            去提交反馈领点数
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
