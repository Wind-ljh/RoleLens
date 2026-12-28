import { useEffect, useId, useState } from "react";
import { motion, useReducedMotion } from "framer-motion";

import type { GateStatus } from "@/types/api";
import { EASE_OUT_EXPO } from "@/lib/motion";
import { cn } from "@/lib/utils";

interface TierStyle {
  bgClass: string;
  label: string;
  gradStart: string;
  gradEnd: string;
  ringBorderClass: string;
  labelClass: string;
  ringGlowFilter?: string;
}

function getTierStyle(score: number): TierStyle {
  if (score >= 0.88) {
    return {
      bgClass: "match-card-strong",
      label: "强烈匹配",
      gradStart: "#6EFFD2",
      gradEnd: "#00E599",
      ringBorderClass:
        "ring-[#00F0A8]/55 shadow-[0_8px_24px_rgba(0,229,153,0.22)]",
      labelClass: "text-[#D8FFF0]",
      ringGlowFilter: "drop-shadow(0 0 6px rgba(0, 229, 153, 0.55))",
    };
  }
  if (score >= 0.75) {
    return {
      bgClass: "match-card-high",
      label: "高度匹配",
      gradStart: "#67E8F9",
      gradEnd: "#00E599",
      ringBorderClass:
        "ring-[#2DD4BF]/40 shadow-[0_6px_18px_rgba(13,85,75,0.22)]",
      labelClass: "text-emerald-50",
      ringGlowFilter: "drop-shadow(0 0 4px rgba(45, 212, 191, 0.35))",
    };
  }
  if (score >= 0.62) {
    return {
      bgClass: "match-card-good",
      label: "良好匹配",
      gradStart: "#38BDF8",
      gradEnd: "#2DD4BF",
      ringBorderClass: "ring-[#38BDF8]/28",
      labelClass: "text-sky-50",
    };
  }
  if (score >= 0.45) {
    return {
      bgClass: "match-card-fair",
      label: "基础匹配",
      gradStart: "#94A3B8",
      gradEnd: "#34D399",
      ringBorderClass: "ring-white/15",
      labelClass: "text-slate-100",
    };
  }
  if (score >= 0.30) {
    return {
      bgClass: "match-card-low",
      label: "低匹配",
      gradStart: "#64748B",
      gradEnd: "#94A3B8",
      ringBorderClass: "ring-white/10",
      labelClass: "text-slate-300",
    };
  }
  return {
    bgClass: "match-card-low",
    label: "方向不符",
    gradStart: "#475569",
    gradEnd: "#64748B",
    ringBorderClass: "ring-white/10",
    labelClass: "text-slate-400",
  };
}

function useAnimatedPercent(target: number, reduced: boolean | null): number {
  const [value, setValue] = useState(reduced ? target : 0);

  useEffect(() => {
    if (reduced) {
      setValue(target);
      return;
    }
    let frameId = 0;
    const durationMs = 680;
    const start = performance.now();
    const from = 0;

    const tick = (now: number) => {
      const progress = Math.min(1, (now - start) / durationMs);
      const eased = 1 - Math.pow(1 - progress, 3);
      setValue(Math.round(from + (target - from) * eased));
      if (progress < 1) {
        frameId = window.requestAnimationFrame(tick);
      }
    };
    frameId = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(frameId);
  }, [target, reduced]);

  return value;
}

export interface MatchScoreRingProps {
  /** Normalized [0, 1] match score */
  score: number;
  gateStatus?: GateStatus;
  unknownCount?: number;
  variant?: "card" | "compact";
  summaryText?: string;
  onClick?: () => void;
  className?: string;
}

export function MatchScoreRing({
  score,
  gateStatus = "unknown",
  unknownCount = 0,
  variant = "card",
  summaryText,
  onClick,
  className,
}: MatchScoreRingProps) {
  const clamped = Math.max(0, Math.min(1, score));
  const targetPct = Math.round(clamped * 100);
  const reduced = useReducedMotion();
  const displayPct = useAnimatedPercent(targetPct, reduced);
  const gradId = useId();
  const tier = getTierStyle(clamped);

  const radius = variant === "compact" ? 35 : 33;
  const size = variant === "compact" ? 84 : 78;
  const center = size / 2;
  const strokeWidth = variant === "compact" ? 6 : 4.5;
  const circumference = 2 * Math.PI * radius;
  const targetOffset = circumference * (1 - clamped);

  const statusLine =
    gateStatus === "pass"
      ? { text: "✓ 基本条件符合", cls: "text-emerald-200" }
      : gateStatus === "fail"
        ? { text: "✕ 基本条件不符", cls: "text-rose-200" }
        : {
            text: unknownCount > 0 ? `▲ ${unknownCount} 项条件待确认` : "▲ 部分条件待确认",
            cls: "text-[#FBBF24]",
          };

  const ringSvg = (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="shrink-0">
      <defs>
        <linearGradient id={gradId} x1="0" y1="0" x2="0.2" y2="1">
          <stop offset="0%" stopColor={tier.gradStart} />
          <stop offset="100%" stopColor={tier.gradEnd} />
        </linearGradient>
      </defs>
      <circle
        cx={center}
        cy={center}
        r={radius}
        fill="none"
        stroke="rgba(255,255,255,0.14)"
        strokeWidth={strokeWidth}
      />
      <motion.circle
        cx={center}
        cy={center}
        r={radius}
        fill="none"
        stroke={`url(#${gradId})`}
        strokeWidth={strokeWidth}
        strokeLinecap="round"
        strokeDasharray={circumference}
        initial={reduced ? { strokeDashoffset: targetOffset } : { strokeDashoffset: circumference }}
        animate={{ strokeDashoffset: targetOffset }}
        transition={{ duration: reduced ? 0 : 0.72, ease: EASE_OUT_EXPO }}
        transform={`rotate(-90 ${center} ${center})`}
        style={tier.ringGlowFilter ? { filter: tier.ringGlowFilter } : undefined}
      />
      <text
        x={center}
        y={center + 6}
        textAnchor="middle"
        fill="#FFFFFF"
        fontWeight="600"
      >
        <tspan fontSize={variant === "compact" ? 21 : 20}>{displayPct}</tspan>
        <tspan fontSize={11} dx={1}>
          %
        </tspan>
      </text>
    </svg>
  );

  if (variant === "compact") {
    return (
      <div
        className={cn(
          tier.bgClass,
          "rounded-2xl ring-1 ring-inset p-5 text-white flex flex-col gap-3.5",
          tier.ringBorderClass,
          className,
        )}
      >
        <div className="flex items-center gap-4">
          {ringSvg}
          <div className="flex flex-col gap-1.5 min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <span className={cn("text-lg font-semibold", tier.labelClass)}>
                {tier.label}
              </span>
              <span
                className={cn(
                  "px-2 py-0.5 rounded-full text-[11px] font-medium border",
                  targetPct >= 85
                    ? "bg-[#D8FF72]/20 text-[#D8FF72] border-[#D8FF72]/30"
                    : targetPct >= 45
                      ? "bg-[#00E599]/20 text-[#6EE7B7] border-[#00E599]/30"
                      : "bg-white/10 text-slate-200 border-white/20",
                )}
              >
                {targetPct >= 85
                  ? "建议优先投递"
                  : targetPct >= 62
                    ? "可重点关注"
                    : targetPct >= 45
                      ? "建议核对要求"
                      : "方向差异较大"}
              </span>
            </div>
            <p className="text-xs leading-relaxed text-emerald-100/85">
              {summaryText ?? "综合评估简历经历、核心技能与求职偏好生成的参考匹配分。"}
            </p>
          </div>
        </div>
        <div className="pt-2.5 border-t border-white/10 flex items-center justify-between text-[11px] text-emerald-100/75">
          <span>{statusLine.text}</span>
          <span>自动评估，仅供参考</span>
        </div>
      </div>
    );
  }

  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        tier.bgClass,
        "w-[184px] shrink-0 rounded-2xl ring-1 ring-inset p-4 text-white flex flex-col items-center justify-between text-center transition-transform duration-150 hover:brightness-110 active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-mint-500",
        tier.ringBorderClass,
        className,
      )}
    >
      <div className="flex flex-col items-center gap-1.5 pt-1">
        {ringSvg}
        <span className={cn("text-xs font-semibold", tier.labelClass)}>
          {tier.label}
        </span>
      </div>
      <div className="w-full pt-2.5 border-t border-white/15 flex flex-col gap-1 text-[11px]">
        <span className={statusLine.cls}>{statusLine.text}</span>
        <span className="text-white/70">点击查看匹配详情 ›</span>
      </div>
    </button>
  );
}
