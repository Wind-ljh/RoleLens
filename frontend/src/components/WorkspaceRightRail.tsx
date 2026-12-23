import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { motion } from "framer-motion";
import {
  ArrowUpRight,
  Check,
  ChevronDown,
  Clock3,
  Coins,
  FileText,
  GraduationCap,
  LogOut,
  MapPin,
  MessageSquareText,
  RefreshCw,
  Sparkles,
  Target,
  UserRound,
  Zap,
} from "lucide-react";

import type {
  AuthMeResponse,
  ResumeSummary,
  SourceWaterlineItem,
  SourceWaterlineResponse,
  UserProfile,
} from "@/types/api";
import { api } from "@/lib/api";
import { formatJobCategory } from "@/lib/jobTaxonomy";
import { cn } from "@/lib/utils";
import { useToast } from "@/components/ui/toast";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

interface WorkspaceRightRailProps {
  profile: UserProfile | null;
  authUser: AuthMeResponse | null;
  resumes: ResumeSummary[];
  activeResumeId: string | null;
  totalJobsBadge: number;
  creditsPulseKey: number;
  onSelectResume: (resumeId: string) => Promise<void>;
  onAskCopilot: (context: { resumeId?: string | null; autoSend?: boolean }) => void;
  onOpenCreditsInfo: () => void;
  onOpenFeedback: () => void;
  onLogout: () => void;
}

function formatRelativeSync(iso: string | null): string {
  if (!iso) return "尚未同步";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "已同步";
  const diffMinutes = Math.max(0, Math.floor((Date.now() - date.getTime()) / 60000));
  if (diffMinutes < 1) return "刚刚";
  if (diffMinutes < 60) return `${diffMinutes} 分钟前`;
  const diffHours = Math.floor(diffMinutes / 60);
  if (diffHours < 24) return `${diffHours} 小时前`;
  return `${Math.floor(diffHours / 24)} 天前`;
}

function getLatestSource(sources: SourceWaterlineItem[]): SourceWaterlineItem | null {
  return sources.reduce<SourceWaterlineItem | null>((latest, source) => {
    if (!source.last_success_at) return latest;
    if (!latest?.last_success_at) return source;
    return new Date(source.last_success_at).getTime() > new Date(latest.last_success_at).getTime()
      ? source
      : latest;
  }, null);
}

export function WorkspaceRightRail({
  profile,
  authUser,
  resumes,
  activeResumeId,
  totalJobsBadge,
  creditsPulseKey,
  onSelectResume,
  onAskCopilot,
  onOpenCreditsInfo,
  onOpenFeedback,
  onLogout,
}: WorkspaceRightRailProps) {
  const navigate = useNavigate();
  const { toast } = useToast();
  const [waterline, setWaterline] = useState<SourceWaterlineResponse | null>(null);
  const [syncError, setSyncError] = useState(false);
  const [switchingResume, setSwitchingResume] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .getWaterline()
      .then((response) => {
        if (!cancelled) {
          setWaterline(response);
          setSyncError(false);
        }
      })
      .catch(() => {
        if (!cancelled) setSyncError(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const isAdmin =
    profile?.role === "admin" ||
    authUser?.role === "admin" ||
    Boolean(profile?.is_unlimited || authUser?.is_unlimited);
  const displayName = authUser?.nickname || profile?.username || "我的账号";
  const email = authUser?.email || profile?.email || "邮箱未填写";
  const roleLabel = isAdmin ? "管理员" : profile?.plan_tier === "pro" ? "专业版" : "公测用户";
  const credits = profile?.credits ?? authUser?.credits ?? 0;
  const freeDailyRemaining =
    profile?.free_daily_advanced_remaining ?? authUser?.free_daily_advanced_remaining ?? 0;
  const activeResume = resumes.find((resume) => resume.id === activeResumeId) ?? null;
  const activeResumeName = activeResume?.version_label || activeResume?.file_name;
  const latestSource = useMemo(() => getLatestSource(waterline?.sources ?? []), [waterline]);
  const totalJobs = waterline?.total_active_jobs ?? totalJobsBadge;
  const profileTags = [
    profile?.graduation_cohort
      ? `${profile.graduation_cohort.replace(/届$/, "")} 届`
      : null,
    profile?.education_level,
    ...(profile?.target_categories.slice(0, 2).map(formatJobCategory) ?? []),
    ...(profile?.target_cities.slice(0, 2) ?? []),
  ].filter((tag): tag is string => Boolean(tag));

  const handleResumeSwitch = async (resumeId: string) => {
    if (resumeId === activeResumeId) return;
    setSwitchingResume(true);
    try {
      await onSelectResume(resumeId);
      toast({
        title: "已切换激活简历",
        description: "岗位匹配与求职画像已同步更新。",
        variant: "success",
      });
    } catch {
      toast({
        title: "切换简历失败",
        description: "请稍后重试。",
        variant: "error",
      });
    } finally {
      setSwitchingResume(false);
    }
  };

  return (
    <aside className="hidden xl:flex w-[276px] 2xl:w-[296px] shrink-0 h-full min-h-0 overflow-y-auto overscroll-contain border-l border-[#E2ECE8] bg-white/80">
      <div className="w-full p-4 flex flex-col gap-3.5">
        <section className="rounded-2xl border border-[#E2ECE8] bg-white p-4 shadow-[0_8px_28px_rgba(4,108,78,0.05)]">
          <div className="flex items-start gap-3">
            <div className="h-10 w-10 shrink-0 rounded-2xl bg-gradient-to-br from-[#00E599] to-[#00C48C] text-[#041920] text-sm font-bold flex items-center justify-center shadow-[0_6px_16px_rgba(0,196,140,0.22)]">
              {displayName.slice(0, 1).toUpperCase()}
            </div>
            <div className="min-w-0 flex-1 flex flex-col gap-1">
              <div className="flex items-center gap-2">
                <span className="truncate text-sm font-semibold text-[#0F2F27]">{displayName}</span>
                <span className="shrink-0 rounded-full bg-[#E6FFF5] px-2 py-0.5 text-[10px] font-semibold text-[#046C4E]">
                  {roleLabel}
                </span>
              </div>
              <span className="truncate text-[11px] text-slate-500">{email}</span>
            </div>
            <button
              type="button"
              title="退出登录"
              aria-label="退出登录"
              onClick={onLogout}
              className="h-8 w-8 shrink-0 rounded-lg text-slate-400 hover:bg-slate-50 hover:text-rose-600 flex items-center justify-center transition-colors"
            >
              <LogOut className="h-3.5 w-3.5" />
            </button>
          </div>
        </section>

        <section className="overflow-hidden rounded-2xl border border-[#E2ECE8] bg-white shadow-[0_8px_28px_rgba(4,108,78,0.05)]">
          <button
            type="button"
            onClick={onOpenCreditsInfo}
            className="w-full p-4 text-left hover:bg-[#F8FCFA] transition-colors"
          >
            <div className="flex items-center justify-between gap-3">
              <span className="flex items-center gap-2 text-xs font-semibold text-[#0F2F27]">
                <Coins className="h-4 w-4 text-emerald-600" />
                我的 AI 额度
              </span>
              <ArrowUpRight className="h-3.5 w-3.5 text-slate-400" />
            </div>
            <div className="mt-3 flex items-end gap-2">
              {isAdmin ? (
                <span className="text-2xl font-bold tracking-tight text-[#046C4E]">无限额度</span>
              ) : (
                <>
                  <motion.span
                    key={creditsPulseKey}
                    initial={creditsPulseKey > 0 ? { scale: 1.18 } : false}
                    animate={{ scale: 1 }}
                    className="text-3xl font-bold tracking-tight text-[#046C4E] tabular-nums"
                  >
                    {credits}
                  </motion.span>
                  <span className="pb-1 text-xs font-medium text-slate-500">点可用</span>
                </>
              )}
            </div>
            <p className="mt-2 text-[11px] text-slate-500">
              {isAdmin ? "管理员账户不限 AI 使用次数" : `今日免费高级体验剩余 ${freeDailyRemaining}/1 次`}
            </p>
          </button>
          <button
            type="button"
            onClick={onOpenFeedback}
            className="w-full bg-gradient-to-r from-[#D8FF72] to-[#A8F582] px-4 py-2.5 flex items-center justify-between gap-2 text-left text-[#154D28] hover:brightness-[1.02] transition-all"
          >
            <span className="flex items-center gap-2 text-[11px] font-semibold">
              <MessageSquareText className="h-3.5 w-3.5" />
              提反馈领 +5 点数
            </span>
            <ArrowUpRight className="h-3.5 w-3.5" />
          </button>
        </section>

        <section className="rounded-2xl border border-[#E2ECE8] bg-white p-4 shadow-[0_8px_28px_rgba(4,108,78,0.05)]">
          <div className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-2 text-xs font-semibold text-[#0F2F27]">
              <FileText className="h-4 w-4 text-emerald-600" />
              激活简历与求职画像
            </span>
            <button
              type="button"
              onClick={() => navigate("/resume")}
              className="text-[11px] font-medium text-[#046C4E] hover:underline shrink-0"
            >
              管理
            </button>
          </div>

          {resumes.length > 0 ? (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button
                  type="button"
                  disabled={switchingResume}
                  className="mt-3 w-full rounded-xl border border-[#E2ECE8] bg-[#F8FCFA] px-3 py-2.5 flex items-center gap-2 text-left hover:border-[#00D68F]/50 transition-colors disabled:opacity-60"
                >
                  <span className="h-2 w-2 rounded-full bg-[#00C48C] shrink-0" />
                  <span className="min-w-0 flex-1 truncate text-xs font-semibold text-[#0F2F27]">
                    {activeResumeName || "选择激活简历"}
                  </span>
                  <ChevronDown className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="start" className="w-64">
                <DropdownMenuLabel>切换用于推荐的简历版本</DropdownMenuLabel>
                {resumes.map((resume) => {
                  const isActive = resume.id === activeResume?.id;
                  return (
                    <DropdownMenuItem
                      key={resume.id}
                      onClick={() => void handleResumeSwitch(resume.id)}
                      className={cn("items-center", isActive && "bg-emerald-50")}
                    >
                      <span className="min-w-0 flex-1 flex flex-col">
                        <span className="truncate font-medium text-slate-900">
                          {resume.version_label || resume.file_name}
                        </span>
                        <span className="text-[10px] text-slate-500">
                          已识别 {resume.skills_count} 项技能
                        </span>
                      </span>
                      {isActive && <Check className="h-3.5 w-3.5 text-emerald-600" />}
                    </DropdownMenuItem>
                  );
                })}
                <DropdownMenuSeparator />
                <DropdownMenuItem onClick={() => navigate("/resume")}>
                  前往简历管理
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          ) : (
            <button
              type="button"
              onClick={() => navigate("/resume")}
              className="mt-3 w-full rounded-xl border border-dashed border-[#B9D9CD] bg-[#F8FCFA] px-3 py-3 text-xs font-medium text-[#046C4E] hover:border-[#00D68F] transition-colors"
            >
              上传简历，开启个性化匹配
            </button>
          )}

          <div className="mt-3 flex flex-wrap gap-1.5">
            {profileTags.length > 0 ? (
              profileTags.map((tag) => (
                <span
                  key={tag}
                  className="inline-flex items-center gap-1 rounded-lg bg-[#F1F8F5] px-2 py-1 text-[10px] font-medium text-[#346455]"
                >
                  {tag.includes("届") ? (
                    <GraduationCap className="h-3 w-3" />
                  ) : profile?.target_cities.includes(tag) ? (
                    <MapPin className="h-3 w-3" />
                  ) : (
                    <Target className="h-3 w-3" />
                  )}
                  {tag}
                </span>
              ))
            ) : (
              <span className="text-[11px] text-slate-400">完善画像后获得更精准的岗位推荐</span>
            )}
          </div>
        </section>

        <section className="relative overflow-hidden rounded-2xl border border-[#BFE8D9] bg-gradient-to-br from-[#F3FBF7] via-white to-[#ECF8F5] p-4 shadow-[0_10px_30px_rgba(4,108,78,0.07)]">
          <div className="absolute -right-8 -top-10 h-28 w-28 rounded-full bg-[#D8FF72]/25 blur-2xl" />
          <div className="relative flex items-center justify-between gap-2">
            <span className="flex items-center gap-2 text-xs font-semibold text-[#0F2F27]">
              <Zap className="h-4 w-4 text-[#00A86B]" />
              AI 副驾驶
            </span>
            <span className="inline-flex items-center gap-1 rounded-full bg-white/80 px-2 py-0.5 text-[10px] font-medium text-[#046C4E] ring-1 ring-[#BFE8D9]">
              <span
                className={cn(
                  "h-1.5 w-1.5 rounded-full",
                  waterline ? "bg-[#00C48C]" : syncError ? "bg-amber-400" : "bg-slate-300",
                )}
              />
              {waterline ? "岗位池已连接" : syncError ? "同步暂不可用" : "正在连接岗位池"}
            </span>
          </div>
          <div className="relative mt-3 flex items-end justify-between gap-3">
            <div>
              <div className="text-2xl font-bold tracking-tight text-[#0A3440] tabular-nums">
                {totalJobs > 0 ? totalJobs.toLocaleString("zh-CN") : "—"}
              </div>
              <div className="mt-0.5 text-[11px] text-slate-500">当前在招岗位</div>
            </div>
            <div className="text-right text-[10px] text-slate-500 flex flex-col gap-1">
              <span className="inline-flex items-center justify-end gap-1">
                <Clock3 className="h-3 w-3" />
                {formatRelativeSync(latestSource?.last_success_at ?? null)}
              </span>
              <span className="max-w-[130px] truncate">
                {latestSource?.display_name || latestSource?.source_name || "同步状态待获取"}
              </span>
            </div>
          </div>
          {syncError && (
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="relative mt-2 inline-flex items-center gap-1 text-[10px] text-amber-700 hover:underline"
            >
              <RefreshCw className="h-3 w-3" />
              同步状态获取失败，点击刷新
            </button>
          )}
          <button
            type="button"
            onClick={() => onAskCopilot({ resumeId: activeResumeId, autoSend: false })}
            className="relative mt-3.5 w-full h-9 rounded-xl bg-gradient-to-r from-[#00E599] to-[#00C48C] hover:from-[#00D98F] hover:to-[#00B37E] text-[#05251D] text-xs font-semibold inline-flex items-center justify-center gap-1.5 shadow-[0_6px_16px_rgba(0,196,140,0.2)] transition-all active:scale-[0.98]"
          >
            <Sparkles className="h-3.5 w-3.5" />
            唤起 AI 副驾驶
          </button>
        </section>

        <div className="px-1 pt-1 flex items-center gap-1.5 text-[10px] text-slate-400">
          <UserRound className="h-3 w-3" />
          数据来自当前账号与岗位池接口
        </div>
      </div>
    </aside>
  );
}
