import { useCallback, useEffect, useState } from "react";
import { motion } from "framer-motion";
import {
  Activity,
  BarChart3,
  Briefcase,
  Cpu,
  Eye,
  RefreshCw,
  Users,
} from "lucide-react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import type {
  AdminAnalyticsOverviewResponse,
  AnalyticsRangeDays,
} from "@/types/api";
import { api } from "@/lib/api";
import { EASE_OUT_EXPO } from "@/lib/motion";
import { Button } from "@/components/ui/button";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

const RANGE_OPTIONS: ReadonlyArray<{ value: AnalyticsRangeDays; label: string }> = [
  { value: 7, label: "近 7 天" },
  { value: 14, label: "近 14 天" },
  { value: 30, label: "近 30 天" },
];

const AI_FEATURE_COLORS: Record<string, string> = {
  resume_parse: "#00C383",
  job_match: "#063D32",
  copilot_chat: "#0EA5E9",
  mock_interview: "#F59E0B",
};

const TOP_PAGE_LABELS: Record<string, string> = {
  "/": "首页 / 推荐工作台",
  "/jobs": "岗位广场",
  "/jobs/:id": "岗位详情",
  "/favorites": "我的收藏与投递",
  "/interviews": "面经题库",
  "/interviews/:id": "面经详情",
  "/resume": "简历中心",
  "/resume/:id": "简历详情",
  "/companies/:name": "公司快查",
  "/login": "登录",
  "/register": "注册",
  "/onboarding": "新手引导",
};

function formatShortDate(isoDate: string): string {
  if (!isoDate || isoDate.length < 10) return isoDate;
  return isoDate.slice(5);
}

function renderDeltaBadge(today: number, yesterday: number) {
  const diff = today - yesterday;
  if (diff === 0) {
    return (
      <span className="text-[11px] font-medium text-slate-500">
        较昨日持平
      </span>
    );
  }
  const isUp = diff > 0;
  return (
    <span
      className={cn(
        "text-[11px] font-semibold",
        isUp ? "text-emerald-700" : "text-slate-500",
      )}
    >
      较昨日 {isUp ? `+${diff}` : diff}
    </span>
  );
}

function formatGeneratedAt(iso: string): string {
  try {
    return new Date(iso).toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso;
  }
}

export function AdminDashboardPage() {
  const { toast } = useToast();

  const [days, setDays] = useState<AnalyticsRangeDays>(14);
  const [growthChartMode, setGrowthChartMode] = useState<"combined" | "breakdown">(
    "combined",
  );
  const [data, setData] = useState<AdminAnalyticsOverviewResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const loadOverview = useCallback(
    async (rangeDays: AnalyticsRangeDays, isManual = false) => {
      setLoading(true);
      setError(null);
      try {
        const res = await api.adminAnalyticsOverview(rangeDays);
        setData(res);
        if (isManual) {
          toast({ title: "已刷新运营数据", variant: "success" });
        }
      } catch (err) {
        const msg =
          err instanceof Error && err.message
            ? err.message
            : "运营数据加载失败，请稍后重试。";
        setError(msg);
      } finally {
        setLoading(false);
      }
    },
    [toast],
  );

  useEffect(() => {
    void loadOverview(days);
  }, [days, loadOverview]);

  const kpis = data?.kpis;
  const trafficSeries = (data?.daily_traffic ?? []).map((pt) => ({
    ...pt,
    label: formatShortDate(pt.date),
  }));
  const growthSeries = (data?.daily_growth_and_ai ?? []).map((pt) => ({
    date: pt.date,
    label: formatShortDate(pt.date),
    new_users: pt.new_users,
    ai_calls: pt.ai_calls,
    resume_parse: pt.ai_breakdown.resume_parse,
    job_match: pt.ai_breakdown.job_match,
    copilot_chat: pt.ai_breakdown.copilot_chat,
    mock_interview: pt.ai_breakdown.mock_interview,
  }));

  const hasTrafficData = trafficSeries.some((pt) => pt.pv > 0 || pt.uv > 0);
  const hasGrowthOrAIData = growthSeries.some(
    (pt) => pt.new_users > 0 || pt.ai_calls > 0,
  );
  const maxFeatureCalls = Math.max(
    1,
    ...(data?.ai_feature_totals.map((f) => f.total_calls) ?? [0]),
  );
  const maxSourceJobs = Math.max(
    1,
    ...(data?.job_pool_summary.by_source.map((s) => s.active_jobs) ?? [0]),
  );
  const maxCategoryJobs = Math.max(
    1,
    ...(data?.job_pool_summary.by_category.map((c) => c.active_jobs) ?? [0]),
  );

  return (
    <div className="min-h-full bg-[#F7F8FA] px-4 py-5 sm:px-6 sm:py-6 lg:px-8 pb-[max(1.5rem,env(safe-area-inset-bottom))]">
      <div className="mx-auto max-w-6xl flex flex-col gap-6">
        {/* Header Toolbar */}
        <motion.div
          initial={{ opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.25, ease: EASE_OUT_EXPO }}
          className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between md:min-h-[72px]"
        >
          <div className="flex items-start gap-3">
            <div className="h-10 w-10 rounded-xl bg-gradient-to-br from-[#031A16] to-[#063D32] flex items-center justify-center shrink-0 shadow-sm">
              <BarChart3 className="h-5 w-5 text-[#00E599]" />
            </div>
            <div>
              <div className="flex items-center gap-2 flex-wrap">
                <h1 className="text-lg sm:text-xl md:text-[22px] lg:text-2xl font-bold text-[#0F172A] tracking-tight">
                  运营数据看板
                </h1>
                <span className="px-2 py-0.5 rounded-full bg-[#E6FFF5] text-[#063D32] text-[11px] font-semibold">
                  仅管理员可见
                </span>
              </div>
              <p className="text-xs text-slate-500 mt-1">
                按北京时间（UTC+8）自然日统计，无数据日期自动补零
                {data?.generated_at
                  ? ` · 更新于 ${formatGeneratedAt(data.generated_at)}`
                  : ""}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            <div className="inline-flex items-center rounded-xl border border-[#E5E7EB] bg-white p-1">
              {RANGE_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  type="button"
                  onClick={() => setDays(opt.value)}
                  className={cn(
                    "px-3 py-1.5 rounded-lg text-xs font-medium transition-colors",
                    days === opt.value
                      ? "bg-[#031A16] text-white"
                      : "text-slate-600 hover:bg-slate-50 hover:text-slate-900",
                  )}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <Button
              variant="outline"
              size="sm"
              disabled={loading}
              onClick={() => void loadOverview(days, true)}
              className="h-9 px-3 text-xs md:h-10 md:px-4 md:text-sm rounded-xl border-[#E5E7EB] bg-white text-slate-700 hover:bg-slate-50"
            >
              <RefreshCw className={cn("h-3.5 w-3.5 mr-1.5", loading && "animate-spin")} />
              刷新
            </Button>
          </div>
        </motion.div>

        {/* Error State */}
        {error && !loading && (
          <div className="rounded-2xl border border-rose-200 bg-rose-50 px-5 py-4 flex items-center justify-between gap-4">
            <p className="text-xs font-medium text-rose-700">{error}</p>
            <Button
              size="sm"
              variant="outline"
              onClick={() => void loadOverview(days)}
              className="border-rose-200 text-rose-700 bg-white hover:bg-rose-50 shrink-0"
            >
              重试
            </Button>
          </div>
        )}

        {/* KPI Cards */}
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3.5">
          {[
            {
              title: "今日浏览量 (PV)",
              value: kpis?.today_pv ?? 0,
              sub: kpis
                ? renderDeltaBadge(kpis.today_pv, kpis.yesterday_pv)
                : null,
              extra: `昨日 ${kpis?.yesterday_pv ?? 0}`,
              icon: Eye,
              accent: false,
            },
            {
              title: "今日访客数 (UV)",
              value: kpis?.today_uv ?? 0,
              sub: kpis
                ? renderDeltaBadge(kpis.today_uv, kpis.yesterday_uv)
                : null,
              extra: `昨日 ${kpis?.yesterday_uv ?? 0}`,
              icon: Activity,
              accent: false,
            },
            {
              title: "累计注册用户",
              value: kpis?.total_users ?? 0,
              sub: (
                <span className="text-[11px] font-semibold text-emerald-700">
                  今日 +{kpis?.today_new_users ?? 0}
                </span>
              ),
              extra: `近 7 日活跃 ${kpis?.active_users_7d ?? 0}`,
              icon: Users,
              accent: false,
            },
            {
              title: "今日 AI 调用量",
              value: kpis?.today_ai_calls ?? 0,
              sub: (
                <span className="text-[11px] font-medium text-slate-600">
                  近 7 日 {kpis?.ai_calls_7d ?? 0} 次
                </span>
              ),
              extra: `近 ${days} 日 ${kpis?.period_ai_calls ?? 0} 次`,
              icon: Cpu,
              accent: true,
            },
            {
              title: "有效在招岗位",
              value: kpis?.active_jobs_count ?? 0,
              sub: (
                <span className="text-[11px] font-medium text-slate-600">
                  已启用 {kpis?.enabled_sources_count ?? 0} 个来源
                </span>
              ),
              extra: "实时去重口径",
              icon: Briefcase,
              accent: false,
            },
          ].map((card) => {
            const Icon = card.icon;
            return (
              <div
                key={card.title}
                className={cn(
                  "rounded-2xl border p-4 flex flex-col justify-between gap-3 transition-shadow",
                  card.accent
                    ? "bg-gradient-to-br from-[#031A16] to-[#063D32] border-[#063D32] text-white"
                    : "bg-white border-[#E5E7EB] text-[#031A16]",
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span
                    className={cn(
                      "text-xs font-medium",
                      card.accent ? "text-emerald-100/80" : "text-slate-500",
                    )}
                  >
                    {card.title}
                  </span>
                  <div
                    className={cn(
                      "h-7 w-7 rounded-lg flex items-center justify-center shrink-0",
                      card.accent
                        ? "bg-white/10 text-[#00E599]"
                        : "bg-[#E6FFF5] text-[#063D32]",
                    )}
                  >
                    <Icon className="h-3.5 w-3.5" />
                  </div>
                </div>
                {loading && !data ? (
                  <div
                    className={cn(
                      "h-8 w-20 rounded-lg animate-pulse",
                      card.accent ? "bg-white/15" : "bg-slate-100",
                    )}
                  />
                ) : (
                  <div className="text-2xl font-bold tracking-tight tabular-nums">
                    {card.value.toLocaleString("zh-CN")}
                  </div>
                )}
                <div className="flex items-center justify-between gap-2 flex-wrap">
                  <span className={card.accent ? "[&_span]:text-[#00E599]" : ""}>
                    {card.sub}
                  </span>
                  <span
                    className={cn(
                      "text-[11px]",
                      card.accent ? "text-emerald-100/70" : "text-slate-400",
                    )}
                  >
                    {card.extra}
                  </span>
                </div>
              </div>
            );
          })}
        </div>

        {/* Dual Trend Charts */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {/* Chart 1: Daily Traffic (PV & UV) */}
          <div className="min-w-0 rounded-2xl border border-[#E5E7EB] bg-white p-4 sm:p-5 flex flex-col gap-4">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-bold text-[#031A16]">
                  每日访问趋势（PV / UV）
                </h2>
                <p className="text-[11px] text-slate-400 mt-0.5">
                  已过滤管理后台路径与常见爬虫流量
                </p>
              </div>
              <span className="px-2 py-0.5 rounded-full bg-slate-100 text-slate-500 text-[10px] font-medium">
                近 {days} 天
              </span>
            </div>

            {loading && !data ? (
              <div className="h-[260px] rounded-xl bg-slate-50 animate-pulse" />
            ) : !hasTrafficData ? (
              <div className="h-[260px] rounded-xl border border-dashed border-[#E5E7EB] bg-[#F7F8FA] flex flex-col items-center justify-center text-center px-4">
                <Eye className="h-6 w-6 text-slate-300 mb-2" />
                <p className="text-xs font-medium text-slate-500">
                  近 {days} 天暂无用户访问记录
                </p>
                <p className="text-[11px] text-slate-400 mt-1">
                  用户浏览推荐岗位、全部岗位或题库页后将自动汇总至此
                </p>
              </div>
            ) : (
              <div className="h-[260px] w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <LineChart
                    data={trafficSeries}
                    margin={{ top: 8, right: 12, left: -12, bottom: 0 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke="#E5E7EB" vertical={false} />
                    <XAxis
                      dataKey="label"
                      tick={{ fontSize: 11, fill: "#64748B" }}
                      axisLine={{ stroke: "#E5E7EB" }}
                      tickLine={false}
                    />
                    <YAxis
                      allowDecimals={false}
                      tick={{ fontSize: 11, fill: "#64748B" }}
                      axisLine={false}
                      tickLine={false}
                    />
                    <Tooltip
                      contentStyle={{
                        backgroundColor: "#FFFFFF",
                        border: "1px solid #E5E7EB",
                        borderRadius: "12px",
                        fontSize: "12px",
                        boxShadow: "0 8px 24px rgba(3, 26, 22, 0.08)",
                      }}
                      labelFormatter={(_label, payload) => {
                        const raw = payload?.[0]?.payload?.date;
                        return raw ? `日期：${raw}` : "";
                      }}
                    />
                    <Legend wrapperStyle={{ fontSize: "12px", paddingTop: "8px" }} />
                    <Line
                      type="monotone"
                      dataKey="pv"
                      name="浏览量 (PV)"
                      stroke="#00C383"
                      strokeWidth={2.5}
                      dot={{ r: 3, fill: "#00C383", strokeWidth: 0 }}
                      activeDot={{ r: 5, fill: "#00E599", stroke: "#031A16", strokeWidth: 1.5 }}
                    />
                    <Line
                      type="monotone"
                      dataKey="uv"
                      name="访客数 (UV)"
                      stroke="#031A16"
                      strokeWidth={2}
                      dot={{ r: 3, fill: "#031A16", strokeWidth: 0 }}
                      activeDot={{ r: 5, fill: "#063D32" }}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            )}
          </div>

          {/* Chart 2: Daily New Users & AI Calls (Dual Y-Axis + Breakdown Toggle) */}
          <div className="min-w-0 rounded-2xl border border-[#E5E7EB] bg-white p-4 sm:p-5 flex flex-col gap-4">
            <div className="flex items-start justify-between gap-2 flex-wrap">
              <div>
                <h2 className="text-sm font-bold text-[#031A16]">
                  每日注册与 AI 调用趋势
                </h2>
                <p className="text-[11px] text-slate-400 mt-0.5">
                  {growthChartMode === "combined"
                    ? "左轴为 AI 调用量，右轴为新增注册用户数"
                    : "按简历解析 / 岗位匹配 / 副驾驶 / 模拟追问分项展示"}
                </p>
              </div>
              <div className="inline-flex rounded-lg border border-[#E5E7EB] bg-[#F7F8FA] p-0.5">
                <button
                  type="button"
                  onClick={() => setGrowthChartMode("combined")}
                  className={cn(
                    "px-2 py-1 rounded-md text-[11px] font-medium transition-colors",
                    growthChartMode === "combined"
                      ? "bg-white text-[#031A16] shadow-xs"
                      : "text-slate-500 hover:text-slate-800",
                  )}
                >
                  总量对比
                </button>
                <button
                  type="button"
                  onClick={() => setGrowthChartMode("breakdown")}
                  className={cn(
                    "px-2 py-1 rounded-md text-[11px] font-medium transition-colors",
                    growthChartMode === "breakdown"
                      ? "bg-white text-[#031A16] shadow-xs"
                      : "text-slate-500 hover:text-slate-800",
                  )}
                >
                  AI 分项
                </button>
              </div>
            </div>

            {loading && !data ? (
              <div className="h-[260px] rounded-xl bg-slate-50 animate-pulse" />
            ) : !hasGrowthOrAIData ? (
              <div className="h-[260px] rounded-xl border border-dashed border-[#E5E7EB] bg-[#F7F8FA] flex flex-col items-center justify-center text-center px-4">
                <Cpu className="h-6 w-6 text-slate-300 mb-2" />
                <p className="text-xs font-medium text-slate-500">
                  近 {days} 天暂无新增注册或 AI 调用记录
                </p>
                <p className="text-[11px] text-slate-400 mt-1">
                  产生新用户注册、简历解析或副驾驶对话后将实时显示
                </p>
              </div>
            ) : (
              <div className="h-[260px] w-full">
                <ResponsiveContainer width="100%" height="100%">
                  {growthChartMode === "combined" ? (
                    <LineChart
                      data={growthSeries}
                      margin={{ top: 8, right: 8, left: -12, bottom: 0 }}
                    >
                      <CartesianGrid strokeDasharray="3 3" stroke="#E5E7EB" vertical={false} />
                      <XAxis
                        dataKey="label"
                        tick={{ fontSize: 11, fill: "#64748B" }}
                        axisLine={{ stroke: "#E5E7EB" }}
                        tickLine={false}
                      />
                      <YAxis
                        yAxisId="left"
                        allowDecimals={false}
                        tick={{ fontSize: 11, fill: "#009966" }}
                        axisLine={false}
                        tickLine={false}
                      />
                      <YAxis
                        yAxisId="right"
                        orientation="right"
                        allowDecimals={false}
                        tick={{ fontSize: 11, fill: "#063D32" }}
                        axisLine={false}
                        tickLine={false}
                      />
                      <Tooltip
                        contentStyle={{
                          backgroundColor: "#FFFFFF",
                          border: "1px solid #E5E7EB",
                          borderRadius: "12px",
                          fontSize: "12px",
                          boxShadow: "0 8px 24px rgba(3, 26, 22, 0.08)",
                        }}
                        labelFormatter={(_label, payload) => {
                          const raw = payload?.[0]?.payload?.date;
                          return raw ? `日期：${raw}` : "";
                        }}
                      />
                      <Legend wrapperStyle={{ fontSize: "12px", paddingTop: "8px" }} />
                      <Line
                        yAxisId="left"
                        type="monotone"
                        dataKey="ai_calls"
                        name="AI 调用次数"
                        stroke="#00C383"
                        strokeWidth={2.5}
                        dot={{ r: 3, fill: "#00C383", strokeWidth: 0 }}
                      />
                      <Line
                        yAxisId="right"
                        type="monotone"
                        dataKey="new_users"
                        name="新增注册用户"
                        stroke="#063D32"
                        strokeWidth={2}
                        strokeDasharray="4 3"
                        dot={{ r: 3, fill: "#063D32", strokeWidth: 0 }}
                      />
                    </LineChart>
                  ) : (
                    <LineChart
                      data={growthSeries}
                      margin={{ top: 8, right: 12, left: -12, bottom: 0 }}
                    >
                      <CartesianGrid strokeDasharray="3 3" stroke="#E5E7EB" vertical={false} />
                      <XAxis
                        dataKey="label"
                        tick={{ fontSize: 11, fill: "#64748B" }}
                        axisLine={{ stroke: "#E5E7EB" }}
                        tickLine={false}
                      />
                      <YAxis
                        allowDecimals={false}
                        tick={{ fontSize: 11, fill: "#64748B" }}
                        axisLine={false}
                        tickLine={false}
                      />
                      <Tooltip
                        contentStyle={{
                          backgroundColor: "#FFFFFF",
                          border: "1px solid #E5E7EB",
                          borderRadius: "12px",
                          fontSize: "12px",
                          boxShadow: "0 8px 24px rgba(3, 26, 22, 0.08)",
                        }}
                        labelFormatter={(_label, payload) => {
                          const raw = payload?.[0]?.payload?.date;
                          return raw ? `日期：${raw}` : "";
                        }}
                      />
                      <Legend wrapperStyle={{ fontSize: "12px", paddingTop: "8px" }} />
                      <Line
                        type="monotone"
                        dataKey="resume_parse"
                        name="简历解析"
                        stroke={AI_FEATURE_COLORS.resume_parse}
                        strokeWidth={2}
                        dot={{ r: 2.5 }}
                      />
                      <Line
                        type="monotone"
                        dataKey="job_match"
                        name="岗位匹配诊断"
                        stroke={AI_FEATURE_COLORS.job_match}
                        strokeWidth={2}
                        dot={{ r: 2.5 }}
                      />
                      <Line
                        type="monotone"
                        dataKey="copilot_chat"
                        name="AI 副驾驶对话"
                        stroke={AI_FEATURE_COLORS.copilot_chat}
                        strokeWidth={2}
                        dot={{ r: 2.5 }}
                      />
                      <Line
                        type="monotone"
                        dataKey="mock_interview"
                        name="模拟面试追问"
                        stroke={AI_FEATURE_COLORS.mock_interview}
                        strokeWidth={2}
                        dot={{ r: 2.5 }}
                      />
                    </LineChart>
                  )}
                </ResponsiveContainer>
              </div>
            )}
          </div>
        </div>

        {/* Bottom Two-Column Operational Details */}
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {/* Left Column: AI Feature Totals + Top Pages */}
          <div className="flex flex-col gap-4">
            <div className="rounded-2xl border border-[#E5E7EB] bg-white p-5 flex flex-col gap-3.5">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-bold text-[#031A16]">
                  AI 核心功能调用分布
                </h2>
                <span className="text-[11px] text-slate-400">
                  近 {days} 天 · 共 {kpis?.period_ai_calls ?? 0} 次
                </span>
              </div>

              <div className="flex flex-col gap-3">
                {(data?.ai_feature_totals ?? []).map((item) => {
                  const pct =
                    item.total_calls > 0
                      ? Math.max(4, Math.round((item.total_calls / maxFeatureCalls) * 100))
                      : 0;
                  const barColor = AI_FEATURE_COLORS[item.feature] ?? "#00C383";
                  return (
                    <div key={item.feature} className="flex flex-col gap-1.5">
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="font-semibold text-[#031A16] flex items-center gap-2">
                          <span
                            className="h-2 w-2 rounded-full shrink-0"
                            style={{ backgroundColor: barColor }}
                          />
                          {item.label}
                        </span>
                        <div className="flex items-center gap-3 text-[11px] tabular-nums">
                          <span className="font-bold text-[#031A16]">
                            {item.total_calls} 次
                          </span>
                          <span className="text-emerald-700 font-medium">
                            {item.total_calls > 0
                              ? `成功率 ${item.success_rate.toFixed(1)}%`
                              : "暂无调用"}
                          </span>
                          {item.avg_latency_ms !== null && (
                            <span className="text-slate-400 hidden sm:inline">
                              均值 {item.avg_latency_ms}ms
                            </span>
                          )}
                        </div>
                      </div>
                      <div className="h-2 rounded-full bg-slate-100 overflow-hidden">
                        <div
                          className="h-full rounded-full transition-all duration-300"
                          style={{
                            width: `${pct}%`,
                            backgroundColor: barColor,
                          }}
                        />
                      </div>
                    </div>
                  );
                })}
                {!loading && (data?.ai_feature_totals?.length ?? 0) === 0 && (
                  <p className="text-xs text-slate-400 py-4 text-center">
                    暂无 AI 调用统计数据
                  </p>
                )}
              </div>
            </div>

            <div className="rounded-2xl border border-[#E5E7EB] bg-white p-5 flex flex-col gap-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-bold text-[#031A16]">
                  热门访问页面 Top 8
                </h2>
                <span className="text-[11px] text-slate-400">近 {days} 天</span>
              </div>

              {(data?.top_pages?.length ?? 0) === 0 ? (
                <div className="rounded-xl border border-dashed border-[#E5E7EB] bg-[#F7F8FA] py-8 text-center text-xs text-slate-400">
                  暂无页面访问排行数据
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-xs">
                    <thead>
                      <tr className="border-b border-[#E5E7EB] text-slate-400">
                        <th className="py-2 text-left font-medium">页面路径</th>
                        <th className="py-2 text-right font-medium w-20">PV</th>
                        <th className="py-2 text-right font-medium w-20">UV</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100">
                      {data?.top_pages.map((row, idx) => {
                        const friendlyLabel = TOP_PAGE_LABELS[row.path];
                        return (
                          <tr key={row.path} className="hover:bg-[#F7F8FA]/80">
                            <td className="py-2.5 pr-3 font-medium text-[#031A16] flex items-center gap-2 min-w-0">
                              <span className="inline-flex h-5 w-5 items-center justify-center rounded-md bg-[#E6FFF5] text-[#063D32] text-[10px] font-bold shrink-0">
                                {idx + 1}
                              </span>
                              {friendlyLabel ? (
                                <div className="flex items-center gap-1.5 min-w-0">
                                  <span className="truncate font-semibold text-[#031A16]">
                                    {friendlyLabel}
                                  </span>
                                  <code
                                    className="text-[11px] font-normal text-slate-400 font-mono truncate max-w-[140px]"
                                    title={row.path}
                                  >
                                    {row.path}
                                  </code>
                                </div>
                              ) : (
                                <span
                                  className="truncate max-w-[260px] font-mono text-slate-700"
                                  title={row.path}
                                >
                                  {row.path}
                                </span>
                              )}
                            </td>
                            <td className="py-2.5 text-right font-semibold tabular-nums text-[#031A16]">
                              {row.pv}
                            </td>
                            <td className="py-2.5 text-right tabular-nums text-slate-500">
                              {row.uv}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>

          {/* Right Column: Job Pool Health */}
          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-5 flex flex-col gap-5">
            <div className="flex items-center justify-between gap-2">
              <div>
                <h2 className="text-sm font-bold text-[#031A16]">
                  岗位池健康度
                </h2>
                <p className="text-[11px] text-slate-400 mt-0.5">
                  当前有效在招 {data?.job_pool_summary.total_active_jobs ?? 0} 岗 ·{" "}
                  {data?.job_pool_summary.enabled_sources_count ?? 0} 个活跃来源
                </p>
              </div>
              <span className="px-2 py-0.5 rounded-full bg-[#E6FFF5] text-[#063D32] text-[10px] font-semibold">
                去重口径
              </span>
            </div>

            {/* By Source */}
            <div className="flex flex-col gap-2.5">
              <h3 className="text-xs font-semibold text-slate-600">
                按招聘来源分布
              </h3>
              {(data?.job_pool_summary.by_source?.length ?? 0) === 0 ? (
                <p className="text-xs text-slate-400 py-3">暂无活跃招聘来源数据</p>
              ) : (
                <div className="flex flex-col gap-2">
                  {data?.job_pool_summary.by_source.map((src) => {
                    const widthPct = Math.max(
                      4,
                      Math.round((src.active_jobs / maxSourceJobs) * 100),
                    );
                    return (
                      <div
                        key={src.source_platform}
                        className="flex items-center gap-3 text-xs"
                      >
                        <span
                          className="w-28 sm:w-36 truncate text-slate-700 font-medium shrink-0"
                          title={`${src.display_name} (${src.source_platform})`}
                        >
                          {src.display_name}
                        </span>
                        <div className="flex-1 h-2.5 rounded-full bg-slate-100 overflow-hidden">
                          <div
                            className="h-full rounded-full bg-[#00C383]"
                            style={{ width: `${widthPct}%` }}
                          />
                        </div>
                        <span className="w-12 text-right font-semibold tabular-nums text-[#031A16] shrink-0">
                          {src.active_jobs}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <div className="border-t border-[#E5E7EB]" />

            {/* By Category */}
            <div className="flex flex-col gap-2.5">
              <h3 className="text-xs font-semibold text-slate-600">
                按岗位方向分布
              </h3>
              {(data?.job_pool_summary.by_category?.length ?? 0) === 0 ? (
                <p className="text-xs text-slate-400 py-3">暂无岗位方向分布数据</p>
              ) : (
                <div className="flex flex-col gap-2">
                  {data?.job_pool_summary.by_category.map((cat) => {
                    const widthPct = Math.max(
                      4,
                      Math.round((cat.active_jobs / maxCategoryJobs) * 100),
                    );
                    return (
                      <div
                        key={cat.category}
                        className="flex items-center gap-3 text-xs"
                      >
                        <span
                          className="w-28 sm:w-36 truncate text-slate-700 font-medium shrink-0"
                          title={cat.label}
                        >
                          {cat.label}
                        </span>
                        <div className="flex-1 h-2.5 rounded-full bg-slate-100 overflow-hidden">
                          <div
                            className="h-full rounded-full bg-[#063D32]"
                            style={{ width: `${widthPct}%` }}
                          />
                        </div>
                        <span className="w-12 text-right font-semibold tabular-nums text-[#031A16] shrink-0">
                          {cat.active_jobs}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
