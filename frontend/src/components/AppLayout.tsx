import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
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

import type { AuthMeResponse, ResumeSummary, UserProfile } from "@/types/api";
import { BrandLogo } from "@/components/BrandLogo";
import { WorkspaceRightRail } from "@/components/WorkspaceRightRail";
import { SPRING_SNAPPY } from "@/lib/motion";
import { cn } from "@/lib/utils";

interface NavItemDef {
  to: string;
  label: string;
  icon: typeof Sparkles;
  badge?: string;
}

export interface MainScrollContextValue {
  scrollToTop: (behavior?: ScrollBehavior) => void;
  scrollContainerRef: RefObject<HTMLElement | null>;
}

const MainScrollContext = createContext<MainScrollContextValue>({
  scrollToTop: (behavior = "auto") => {
    window.scrollTo({ top: 0, behavior });
  },
  scrollContainerRef: { current: null },
});

export function useMainScroll(): MainScrollContextValue {
  return useContext(MainScrollContext);
}

export interface AppLayoutProps {
  profile: UserProfile | null;
  authUser?: AuthMeResponse | null;
  totalJobsBadge?: number;
  favoritesCount?: number;
  adminPendingCount?: number;
  creditsPulseKey?: number;
  resumes: ResumeSummary[];
  activeResumeId: string | null;
  onSelectResume: (resumeId: string) => Promise<void>;
  onAskCopilot: (context: { resumeId?: string | null; autoSend?: boolean }) => void;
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
  resumes,
  activeResumeId,
  onSelectResume,
  onAskCopilot,
  onOpenGuide,
  onOpenFeedback,
  onOpenCreditsInfo,
  onLogout,
  children,
}: AppLayoutProps) {
  const location = useLocation();
  const isRailRoute = ["/", "/jobs", "/favorites"].includes(location.pathname);
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const mainScrollRef = useRef<HTMLElement | null>(null);

  const scrollToTop = useCallback((behavior: ScrollBehavior = "auto") => {
    const el = mainScrollRef.current;
    if (el) {
      const style = window.getComputedStyle(el);
      const isScrollable =
        style.overflowY === "auto" ||
        style.overflowY === "scroll" ||
        el.scrollTop > 0;
      if (isScrollable) {
        el.scrollTo({ top: 0, behavior });
        return;
      }
    }
    window.scrollTo({ top: 0, behavior });
  }, []);

  const scrollCtx = useMemo<MainScrollContextValue>(
    () => ({ scrollToTop, scrollContainerRef: mainScrollRef }),
    [scrollToTop],
  );

  // Close mobile drawer automatically on route change
  useEffect(() => {
    setMobileMenuOpen(false);
  }, [location.pathname]);

  // Reset main pane / window scroll to top on route or query transitions
  useEffect(() => {
    if (mainScrollRef.current) {
      mainScrollRef.current.scrollTop = 0;
    }
    window.scrollTo(0, 0);
  }, [location.pathname, location.search]);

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

  const credits = profile?.credits ?? authUser?.credits ?? 0;
  const freeDailyRemaining =
    profile?.free_daily_advanced_remaining ?? authUser?.free_daily_advanced_remaining ?? 0;
  const accountName = authUser?.nickname || profile?.username || "我的账号";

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
                ? "text-[#046C4E] font-semibold"
                : "text-slate-600 font-medium hover:bg-[#F3F8F6] hover:text-slate-900",
            )}
          >
            {isActive && (
              <motion.span
                layoutId="sidebarActivePill"
                transition={SPRING_SNAPPY}
                className="absolute inset-0 rounded-lg bg-gradient-to-r from-[#E6FFF5] via-[#F0FBF7] to-[#DDF5EE]"
              />
            )}
            {isActive && (
              <motion.span
                layoutId="sidebarActiveIndicator"
                transition={SPRING_SNAPPY}
                className="absolute left-0 top-2 bottom-2 w-0.5 rounded-full bg-[#00C48C]"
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
      <div
        className={cn(
          "flex items-center justify-between px-2 shrink-0",
          isMobile
            ? "pt-1"
            : "-mx-3.5 px-3.5 md:h-[72px] border-b border-[#E2ECE8]",
        )}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <BrandLogo size="md" className="w-10 h-10 shrink-0 object-contain" />
          <div className="flex min-w-0 flex-col justify-center gap-0.5 leading-tight">
            <div className="flex items-start gap-1.5">
              <img
                src="/brand-wordmark.png?v=1"
                alt="职镜"
                className="h-[22px] w-auto object-contain shrink-0 select-none"
              />
              <span className="text-[10px] leading-none font-semibold px-1.5 py-[3px] rounded-full bg-[#ECFDF5] text-[#047857] border border-[#A7F3D0] mt-0.5 shrink-0">
                Beta
              </span>
            </div>
            <div className="font-['Space_Grotesk','Inter',system-ui,sans-serif] text-[13px] leading-tight font-bold tracking-[0.04em] select-none truncate">
              <span className="text-[#0F172A]">Role</span>
              <span className="text-[#059669]">Lens</span>
            </div>
          </div>
        </div>
        {isMobile && (
          <button
            type="button"
            aria-label="关闭菜单"
            onClick={() => setMobileMenuOpen(false)}
            className="w-10 h-10 rounded-lg border border-[#E5E7EB] flex items-center justify-center text-slate-500 hover:bg-slate-50 shrink-0"
          >
            <X className="h-4 w-4" />
          </button>
        )}
      </div>

      <nav className="flex-1 min-h-0 overflow-y-auto overscroll-contain mt-5 pr-0.5 flex flex-col gap-5">
        {renderGroup("求职工作台", workspaceNav)}
        {renderGroup("备考与画像", profileNav)}
        {isAdmin && renderGroup("管理后台", adminNav)}
      </nav>

      <div className="shrink-0 mt-3 pt-4 border-t border-[#E2ECE8] flex flex-col gap-2">
        {isMobile && (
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
        )}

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

        {isMobile && authUser && (
          <div className="mt-1 pt-2 border-t border-[#E2ECE8] flex items-center justify-between gap-2 px-1.5">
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
    <div className="min-h-[100dvh] md:h-[100dvh] md:min-h-0 bg-[#F3F8F6] flex flex-col md:flex-row overflow-x-clip md:overflow-hidden">
      {/* Mobile compact header bar (< md) */}
      <header className="flex md:hidden sticky top-0 z-40 h-14 bg-white/95 backdrop-blur-sm border-b border-[#E2ECE8] px-4 items-center justify-between gap-3 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <BrandLogo size="sm" className="w-8 h-8 shrink-0 object-contain" />
          <div className="flex items-center gap-1.5 min-w-0">
            <img
              src="/brand-wordmark.png?v=1"
              alt="职镜"
              className="h-[19px] w-auto object-contain shrink-0 select-none"
            />
            <span className="text-[10px] leading-none font-semibold px-1.5 py-[2.5px] rounded-full bg-[#ECFDF5] text-[#047857] border border-[#A7F3D0] shrink-0">
              Beta
            </span>
          </div>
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
              className="relative z-10 w-[min(280px,84vw)] h-[100dvh] bg-white border-r border-[#E5E7EB] p-4 pb-[max(1rem,env(safe-area-inset-bottom))] flex flex-col overflow-hidden shadow-2xl"
            >
              {renderSidebarBody(true)}
            </motion.aside>
          </div>
        )}
      </AnimatePresence>

      {/* Desktop fixed Linear-style narrow sidebar (md+) */}
      <aside className="hidden md:flex w-[216px] shrink-0 bg-white border-r border-[#E2ECE8] p-3.5 flex-col h-full min-h-0 overflow-hidden">
        {renderSidebarBody(false)}
      </aside>

      {/* Independent right-pane scrollable workspace (md+); natural window scroll on mobile */}
      <MainScrollContext.Provider value={scrollCtx}>
        <main
          ref={mainScrollRef}
          className={cn(
            "flex-1 flex flex-col min-w-0 min-h-0 md:h-full md:overflow-y-auto md:overscroll-contain [--workspace-top-offset:56px] md:[--workspace-top-offset:72px]",
            isRailRoute && "xl:[--workspace-top-offset:0px]",
          )}
        >
          <header
            className={cn(
              "hidden md:flex sticky top-0 z-40 md:h-[72px] md:min-h-[72px] shrink-0 items-center justify-between gap-3 border-b border-[#E2ECE8] bg-white/90 md:px-6 md:py-3.5 backdrop-blur-sm",
              isRailRoute && "xl:hidden",
            )}
          >
            <div className="flex items-center gap-2 min-w-0 text-xs font-medium text-slate-500">
              <span className="h-1.5 w-1.5 rounded-full bg-[#00C48C]" />
              <span>求职工作台</span>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <div className="hidden lg:flex min-w-0 flex-col items-end mr-1">
                <span className="max-w-[150px] truncate text-[11px] font-semibold text-[#0F2F27]">
                  {accountName}
                </span>
                <span className="max-w-[180px] truncate text-[10px] text-slate-400">
                  {authUser?.email || profile?.email || "邮箱未填写"}
                </span>
              </div>
              <div className="h-8 w-8 rounded-xl bg-gradient-to-br from-[#00E599] to-[#00C48C] text-[#05251D] text-xs font-bold flex items-center justify-center">
                {accountName.slice(0, 1).toUpperCase()}
              </div>
              {onOpenCreditsInfo && (
                <button
                  type="button"
                  onClick={onOpenCreditsInfo}
                  className="inline-flex h-8 items-center gap-1.5 rounded-full border border-[#BFE8D9] bg-[#E6FFF5] px-3 text-[11px] font-semibold text-[#046C4E] hover:bg-[#D8F7EC] transition-colors"
                >
                  <span>{isAdmin ? "无限额度" : `剩余 ${credits} 点`}</span>
                </button>
              )}
              <button
                type="button"
                title="退出登录"
                aria-label="退出登录"
                onClick={onLogout}
                className="h-8 w-8 rounded-lg text-slate-400 hover:bg-slate-50 hover:text-rose-600 flex items-center justify-center transition-colors"
              >
                <LogOut className="h-3.5 w-3.5" />
              </button>
            </div>
          </header>
          {children}
        </main>
      </MainScrollContext.Provider>

      {isRailRoute && (
        <WorkspaceRightRail
          profile={profile}
          authUser={authUser ?? null}
          resumes={resumes}
          activeResumeId={activeResumeId}
          totalJobsBadge={totalJobsBadge ?? 0}
          creditsPulseKey={creditsPulseKey}
          onSelectResume={onSelectResume}
          onAskCopilot={onAskCopilot}
          onOpenCreditsInfo={() => onOpenCreditsInfo?.()}
          onOpenFeedback={onOpenFeedback}
          onLogout={onLogout}
        />
      )}
    </div>
  );
}
