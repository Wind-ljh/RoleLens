import { useEffect, useState, type ReactNode } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { AnimatePresence, motion } from "framer-motion";
import {
  BarChart3,
  BookOpen,
  FileText,
  Heart,
  LayoutList,
  LogOut,
  Menu,
  MessageSquareText,
  NotebookPen,
  ShieldCheck,
  Sparkles,
  X,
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
  onOpenCreditsInfo?: () => void;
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
  onOpenCreditsInfo,
  onLogout,
  children,
}: AppLayoutProps) {
  const location = useLocation();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  // Close mobile drawer automatically on route change
  useEffect(() => {
    setMobileMenuOpen(false);
  }, [location.pathname]);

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
      to: "/admin/dashboard",
      label: "运营数据看板",
      icon: BarChart3,
    },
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

  const renderSidebarBody = (isMobile = false) => (
    <>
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
          {isMobile ? (
            <button
              type="button"
              aria-label="关闭菜单"
              onClick={() => setMobileMenuOpen(false)}
              className="w-10 h-10 rounded-lg border border-[#E5E7EB] flex items-center justify-center text-slate-500 hover:bg-slate-50 shrink-0"
            >
              <X className="h-4 w-4" />
            </button>
          ) : (
            <span className="px-1.5 py-0.5 rounded text-[10px] font-medium bg-slate-100 text-slate-500 shrink-0">
              Beta
            </span>
          )}
        </div>

        <nav className="flex flex-col gap-5">
          {renderGroup("求职工作台", workspaceNav)}
          {renderGroup("备考与画像", profileNav)}
          {isAdmin && renderGroup("管理后台", adminNav)}
        </nav>
      </div>

      <div className="pt-4 border-t border-[#E5E7EB] flex flex-col gap-2">
        <button
          type="button"
          onClick={() => {
            setMobileMenuOpen(false);
            onOpenCreditsInfo?.();
          }}
          title="点击查看点数说明"
          className="w-full text-left mint-gradient rounded-xl border border-emerald-200/80 hover:border-emerald-300 p-3 flex flex-col gap-1.5 transition-colors active:scale-[0.99]"
        >
          <div className="flex items-center justify-between text-[11px]">
            <span className="font-semibold text-[#031A16]">我的 AI 额度</span>
            <span className="px-1.5 py-0.5 rounded-full bg-white/85 text-[#063D32] text-[10px] font-medium">
              {isAdmin
                ? "管理员"
                : profile?.plan_tier === "pro"
                  ? "专业版"
                  : "点数说明"}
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
        </button>

        <button
          type="button"
          onClick={() => {
            setMobileMenuOpen(false);
            onOpenGuide();
          }}
          className="flex items-center gap-2 px-2.5 py-2.5 md:py-2 rounded-lg text-xs font-medium text-slate-600 hover:bg-slate-50 hover:text-slate-900 transition-colors active:scale-[0.98]"
        >
          <BookOpen className="h-3.5 w-3.5 text-slate-400" />
          <span>新手指南与点数说明</span>
        </button>

        <button
          type="button"
          onClick={() => {
            setMobileMenuOpen(false);
            onOpenFeedback();
          }}
          className="flex items-center justify-between px-2.5 py-2.5 md:py-2 rounded-lg border border-[#E5E7EB] bg-white hover:bg-[#F7F8FA] text-xs font-medium text-slate-700 transition-colors active:scale-[0.98]"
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
              onClick={() => {
                setMobileMenuOpen(false);
                onLogout();
              }}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 md:px-2 md:py-1 rounded-md text-[11px] text-slate-500 hover:bg-slate-100 hover:text-slate-900 shrink-0 transition-colors"
            >
              <LogOut className="h-3 w-3" />
              <span>退出</span>
            </button>
          </div>
        )}
      </div>
    </>
  );

  return (
    <div className="min-h-[100dvh] bg-[#F7F8FA] flex flex-col md:flex-row overflow-x-hidden">
      {/* Mobile compact header bar (< md) */}
      <header className="flex md:hidden sticky top-0 z-40 h-14 bg-white/95 backdrop-blur-sm border-b border-[#E5E7EB] px-4 items-center justify-between gap-3 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <BrandLogo size="sm" />
          <span className="font-bold text-sm text-[#031A16] tracking-tight truncate">
            职镜
          </span>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          {onOpenCreditsInfo && (
            <button
              type="button"
              onClick={onOpenCreditsInfo}
              className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-full bg-[#E6FFF5] border border-emerald-200/80 text-[11px] font-semibold text-[#063D32] active:scale-[0.97] transition-transform"
            >
              <span>{isAdmin ? "无限额度" : `剩余 ${credits} 点`}</span>
            </button>
          )}
          <button
            type="button"
            aria-label="打开导航菜单"
            onClick={() => setMobileMenuOpen(true)}
            className="min-h-[44px] min-w-[44px] -mr-2 rounded-lg flex items-center justify-center text-slate-700 hover:bg-slate-100 active:scale-95 transition-colors"
          >
            <Menu className="h-5 w-5" />
          </button>
        </div>
      </header>

      {/* Mobile slide-over navigation drawer */}
      <AnimatePresence>
        {mobileMenuOpen && (
          <div className="fixed inset-0 z-50 flex md:hidden" role="dialog" aria-modal="true" aria-label="导航菜单">
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: 0.18 }}
              onClick={() => setMobileMenuOpen(false)}
              className="fixed inset-0 bg-[#0F172A]/25 backdrop-blur-[2px]"
            />
            <motion.aside
              initial={{ x: -280 }}
              animate={{ x: 0 }}
              exit={{ x: -280 }}
              transition={{ type: "spring", stiffness: 420, damping: 36 }}
              className="relative z-10 w-[min(280px,84vw)] h-[100dvh] bg-white border-r border-[#E5E7EB] p-4 pb-[max(1rem,env(safe-area-inset-bottom))] flex flex-col justify-between overflow-y-auto shadow-2xl"
            >
              {renderSidebarBody(true)}
            </motion.aside>
          </div>
        )}
      </AnimatePresence>

      {/* Desktop Linear-style narrow sticky sidebar (unchanged on md+) */}
      <aside className="hidden md:flex w-[236px] shrink-0 bg-white border-r border-[#E5E7EB] p-4 flex-col justify-between sticky top-0 h-[100dvh] overflow-y-auto">
        {renderSidebarBody(false)}
      </aside>

      {/* Main scrollable workspace */}
      <main className="flex-1 flex flex-col min-w-0">{children}</main>
    </div>
  );
}
