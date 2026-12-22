import type { ReactNode } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { motion } from "framer-motion";
import {
  BookOpen,
  FileText,
  Heart,
  LayoutList,
  LogOut,
  MessageSquareText,
  NotebookPen,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

import type { AuthMeResponse, UserProfile } from "@/types/api";
import { BrandLogo } from "@/components/BrandLogo";
import { SPRING_SNAPPY } from "@/lib/motion";
import { cn } from "@/lib/utils";

interface NavItemDef {
  to: string;
  label: string;
  icon: typeof Sparkles;
  badge?: string;
}

export interface AppLayoutProps {
  profile: UserProfile | null;
  authUser?: AuthMeResponse | null;
  totalJobsBadge?: number;
  favoritesCount?: number;
  adminPendingCount?: number;
  creditsPulseKey?: number;
  onOpenGuide: () => void;
  onOpenFeedback: () => void;
  onLogout: () => void;
  children: ReactNode;
}

export function AppLayout({
  profile,
  authUser,
  totalJobsBadge,
  favoritesCount,
  adminPendingCount = 0,
  creditsPulseKey = 0,
  onOpenGuide,
  onOpenFeedback,
  onLogout,
  children,
}: AppLayoutProps) {
  const location = useLocation();

  const workspaceNav: NavItemDef[] = [
    {
      to: "/",
      label: "推荐岗位",
      icon: Sparkles,
      badge: totalJobsBadge && totalJobsBadge > 0 ? String(totalJobsBadge) : undefined,
    },
    { to: "/jobs", label: "全部公开岗位", icon: LayoutList },
    {
      to: "/favorites",
      label: "我的收藏与投递",
      icon: Heart,
      badge: favoritesCount && favoritesCount > 0 ? String(favoritesCount) : undefined,
    },
  ];

  const profileNav: NavItemDef[] = [
    { to: "/resume", label: "简历与求职画像", icon: FileText },
    { to: "/interviews", label: "面试题库", icon: NotebookPen, badge: "新" },
  ];

  const isAdmin =
    profile?.role === "admin" ||
    authUser?.role === "admin" ||
    Boolean(profile?.is_unlimited || authUser?.is_unlimited);

  const adminNav: NavItemDef[] = [
    {
      to: "/admin/reviews",
      label: "审核台",
      icon: ShieldCheck,
      badge: adminPendingCount > 0 ? String(adminPendingCount) : undefined,
    },
  ];

  const credits = profile?.credits ?? 10;
  const freeDailyRemaining = profile?.free_daily_advanced_remaining ?? 1;

  const renderGroup = (title: string, items: NavItemDef[]) => (
    <div className="flex flex-col gap-1">
      <span className="px-2.5 pb-1 text-[11px] font-medium text-slate-400">
        {title}
      </span>
      {items.map((item) => {
        const isActive =
          item.to === "/"
            ? location.pathname === "/"
            : location.pathname.startsWith(item.to);
        const Icon = item.icon;
        return (
          <NavLink
            key={item.to}
            to={item.to}
            className={cn(
              "relative flex items-center justify-between px-2.5 py-2.5 rounded-lg text-xs transition-colors",
              isActive
                ? "text-ink-900 font-semibold"
                : "text-slate-600 font-medium hover:bg-slate-50 hover:text-slate-900",
            )}
          >
            {isActive && (
              <motion.span
                layoutId="sidebarActivePill"
                transition={SPRING_SNAPPY}
                className="absolute inset-0 rounded-lg bg-mint-50"
              />
            )}
            <span className="relative z-10 flex items-center gap-2">
              <Icon
                className={cn(
                  "h-3.5 w-3.5",
                  isActive ? "text-emerald-600" : "text-slate-400",
                )}
              />
              <span>{item.label}</span>
            </span>
            {item.badge && (
              <span
                className={cn(
                  "relative z-10 px-1.5 py-0.5 rounded-full text-[10px] font-semibold",
                  isActive
                    ? "bg-white text-ink-800"
                    : item.badge === "新"
                      ? "bg-mint-50 text-ink-800"
                      : "bg-slate-100 text-slate-500",
                )}
              >
                {item.badge}
              </span>
            )}
          </NavLink>
        );
      })}
    </div>
  );

  return (
    <div className="min-h-screen bg-[#F7F8FA] flex flex-row">
      {/* Left Linear-style narrow sticky sidebar */}
      <aside className="w-[236px] shrink-0 bg-white border-r border-[#E5E7EB] p-4 flex flex-col justify-between sticky top-0 h-screen overflow-y-auto">
        <div className="flex flex-col gap-6">
          <div className="flex items-center justify-between px-2 pt-1">
            <div className="flex items-center gap-2.5 min-w-0">
              <BrandLogo size="sm" />
              <div className="flex items-baseline gap-1.5 min-w-0">
                <span className="font-bold text-sm text-[#031A16] tracking-tight shrink-0">
                  职镜
                </span>
                <span className="hidden sm:inline text-[11px] font-medium text-slate-400 tracking-tight truncate">
                  RoleLens
                </span>
              </div>
            </div>
            <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-slate-100 text-slate-500 shrink-0">
              Beta
            </span>
          </div>

          <nav className="flex flex-col gap-5">
            {renderGroup("求职工作台", workspaceNav)}
            {renderGroup("备考与画像", profileNav)}
            {isAdmin && renderGroup("管理后台", adminNav)}
          </nav>
        </div>

        <div className="pt-4 border-t border-[#E5E7EB] flex flex-col gap-2">
          <div className="mint-gradient rounded-xl border border-emerald-200/80 p-3 flex flex-col gap-1.5">
            <div className="flex items-center justify-between text-[11px]">
              <span className="font-semibold text-[#031A16]">我的 AI 额度</span>
              <span className="px-1.5 py-0.5 rounded-full bg-white/85 text-[#063D32] text-[10px] font-medium">
                {isAdmin
                  ? "管理员"
                  : profile?.plan_tier === "pro"
                    ? "专业版"
                    : "免费版"}
              </span>
            </div>
            {isAdmin ? (
              <div className="text-[11px] text-[#031A16] font-semibold leading-snug">
                管理员 · 无限额度
              </div>
            ) : (
              <div className="text-[11px] text-[#063D32] font-medium leading-snug flex flex-wrap items-center gap-1">
                <span>可用点数</span>
                <motion.span
                  key={creditsPulseKey}
                  initial={creditsPulseKey > 0 ? { scale: 1.35, color: "#00C383" } : false}
                  animate={{ scale: 1, color: "#031A16" }}
                  transition={{ type: "spring", stiffness: 460, damping: 20 }}
                  className="inline-block font-bold px-1 rounded bg-white/75"
                >
                  {credits}
                </motion.span>
                <span>点 · 今日免费高级体验</span>
                <strong>{freeDailyRemaining}/1</strong>
              </div>
            )}
          </div>

          <button
            type="button"
            onClick={onOpenGuide}
            className="flex items-center gap-2 px-2.5 py-2 rounded-lg text-xs font-medium text-slate-600 hover:bg-slate-50 hover:text-slate-900 transition-colors active:scale-[0.98]"
          >
            <BookOpen className="h-3.5 w-3.5 text-slate-400" />
            <span>新手指南与点数说明</span>
          </button>

          <button
            type="button"
            onClick={onOpenFeedback}
            className="flex items-center justify-between px-2.5 py-2 rounded-lg border border-[#E5E7EB] bg-white hover:bg-[#F7F8FA] text-xs font-medium text-slate-700 transition-colors active:scale-[0.98]"
          >
            <span className="flex items-center gap-2">
              <MessageSquareText className="h-3.5 w-3.5 text-slate-500" />
              <span>反馈与支持</span>
            </span>
            <span className="px-1.5 py-0.5 rounded bg-mint-50 text-ink-800 text-[10px] font-semibold">
              +5点数
            </span>
          </button>

          {authUser && (
            <div className="mt-1 pt-2 border-t border-[#E5E7EB] flex items-center justify-between gap-2 px-1.5">
              <div className="min-w-0 flex flex-col">
                <span className="text-[11px] font-semibold text-slate-800 truncate">
                  {authUser.nickname}
                </span>
                <span className="text-[10px] text-slate-400 truncate">
                  {authUser.email}
                </span>
              </div>
              <button
                type="button"
                title="退出登录"
                onClick={onLogout}
                className="inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] text-slate-500 hover:bg-slate-100 hover:text-slate-900 shrink-0 transition-colors"
              >
                <LogOut className="h-3 w-3" />
                <span>退出</span>
              </button>
            </div>
          )}
        </div>
      </aside>

      {/* Main scrollable workspace */}
      <main className="flex-1 flex flex-col min-w-0">{children}</main>
    </div>
  );
}
