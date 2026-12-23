import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MutableRefObject,
} from "react";
import { useNavigate } from "react-router-dom";
import { AnimatePresence, motion } from "framer-motion";
import {
  Check,
  ChevronDown,
  ChevronUp,
  FileText,
  Info,
  Loader2,
  Plus,
  Search,
  SlidersHorizontal,
  Sparkles,
  Upload,
  X,
} from "lucide-react";

import type {
  CopilotActionType,
  JobListItem,
  RecommendationItem,
  RecommendationResponse,
  ResumeSummary,
  SearchContextPatch,
  SkillGapResponse,
  SourceWaterlineItem,
  SourceWaterlineResponse,
  UserProfile,
} from "@/types/api";
import { api } from "@/lib/api";
import { JOB_CATEGORY_LABELS } from "@/lib/jobTaxonomy";
import { useMainScroll } from "@/components/AppLayout";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useToast } from "@/components/ui/toast";
import { PublicJobCard, RecommendedJobCard } from "@/components/JobCard";
import { JobCardSkeleton } from "@/components/JobCardSkeleton";
import { cn } from "@/lib/utils";

const PUBLISH_WINDOWS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "all", label: "全部时间" },
  { value: "3", label: "近 3 天" },
  { value: "7", label: "近 7 天" },
  { value: "14", label: "近 14 天" },
  { value: "30", label: "近 30 天" },
];

const FALLBACK_CATEGORY_OPTIONS: ReadonlyArray<{ value: string; label: string }> =
  Object.entries(JOB_CATEGORY_LABELS)
    .filter(([value]) => value !== "uncategorized")
    .map(([value, label]) => ({ value, label }));

const RERANK_STAGE_MESSAGES: readonly string[] = [
  "正在结合你的简历做深度语义精排，首次匹配约需 2～3 秒，后续翻页秒级响应…",
  "正在核对学历、届别与核心技能原文依据…",
  "正在整理最优匹配排序与亮点，马上呈现…",
];

function formatRelativeSync(iso: string | null): string {
  if (!iso) return "尚未同步";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "已同步";
  const diffMin = Math.max(0, Math.floor((Date.now() - d.getTime()) / 60000));
  if (diffMin < 1) return "刚刚";
  if (diffMin < 60) return `${diffMin} 分钟前`;
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return `${diffHour} 小时前`;
  return `${Math.floor(diffHour / 24)} 天前`;
}

function getLatestSyncSources(sources: SourceWaterlineItem[]): SourceWaterlineItem[] {
  const latestBySource = new Map<string, SourceWaterlineItem>();
  for (const source of sources) {
    const current = latestBySource.get(source.source_name);
    if (!current) {
      latestBySource.set(source.source_name, source);
      continue;
    }
    const currentTime = current.last_success_at ? new Date(current.last_success_at).getTime() : 0;
    const nextTime = source.last_success_at ? new Date(source.last_success_at).getTime() : 0;
    if (nextTime > currentTime) latestBySource.set(source.source_name, source);
  }
  return Array.from(latestBySource.values())
    .sort((a, b) => {
      const aTime = a.last_success_at ? new Date(a.last_success_at).getTime() : 0;
      const bTime = b.last_success_at ? new Date(b.last_success_at).getTime() : 0;
      return bTime - aTime;
    })
    .slice(0, 2);
}

export interface JobFeedPageProps {
  mode: "recommended" | "public";
  profile: UserProfile | null;
  resumes: ResumeSummary[];
  activeResumeId: string | null;
  onSelectResume: (resumeId: string) => Promise<void>;
  onOpenEvidence: (jobId: string, resumeId: string | null, scrollToApply?: boolean) => void;
  onOpenCompany: (companyName: string) => void;
  onAskCopilot: (context: {
    actionType?: CopilotActionType;
    jobTitle?: string;
    jobId?: string;
    companyName?: string;
    resumeId?: string | null;
    searchPatch?: SearchContextPatch;
    prompt?: string;
    autoSend?: boolean;
  }) => void;
  onWaterlineLoaded?: (totalActiveJobs: number) => void;
  onFavoritesChanged?: (count: number) => void;
  onOpenCreditsInfo?: () => void;
  externalFilterCommand?: { patch: SearchContextPatch; seq: number } | null;
  matchingVersion?: number;
  lastLoadedMatchingVersionRef?: MutableRefObject<number>;
}

export function JobFeedPage({
  mode,
  profile,
  resumes,
  activeResumeId,
  onSelectResume,
  onOpenEvidence,
  onOpenCompany,
  onAskCopilot,
  onWaterlineLoaded,
  onFavoritesChanged,
  onOpenCreditsInfo,
  externalFilterCommand,
  matchingVersion = 0,
  lastLoadedMatchingVersionRef,
}: JobFeedPageProps) {
  const navigate = useNavigate();
  const { toast } = useToast();
  const { scrollToTop, scrollContainerRef } = useMainScroll();

  // Filters
  const [keyword, setKeyword] = useState("");
  const [debouncedKeyword, setDebouncedKeyword] = useState("");
  const [city, setCity] = useState("");
  const [category, setCategory] = useState("all");
  const [sourcePlatform, setSourcePlatform] = useState("all");
  const [publishedWindow, setPublishedWindow] = useState("all");

  // Data
  const [waterline, setWaterline] = useState<SourceWaterlineResponse | null>(null);
  const [recResponse, setRecResponse] = useState<RecommendationResponse | null>(null);
  const [recItems, setRecItems] = useState<RecommendationItem[]>([]);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null);
  const [isDesktopScroll, setIsDesktopScroll] = useState<boolean>(() =>
    typeof window !== "undefined"
      ? window.matchMedia("(min-width: 768px)").matches
      : true,
  );
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const gatedSectionRef = useRef<HTMLDivElement | null>(null);
  const loadMoreInFlightRef = useRef(false);
  const loadMoreAbortRef = useRef<AbortController | null>(null);
  const lastRequestedOffsetRef = useRef<number>(0);
  const recGenerationRef = useRef<number>(0);
  const [publicJobs, setPublicJobs] = useState<JobListItem[]>([]);
  const [publicTotal, setPublicTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [switchingResume, setSwitchingResume] = useState(false);

  // Interactive card states
  const [savedIds, setSavedIds] = useState<Set<string>>(new Set());
  const [dismissedIds, setDismissedIds] = useState<Set<string>>(new Set());
  const [insightDismissed, setInsightDismissed] = useState(false);
  const [gatedOpen, setGatedOpen] = useState(false);
  const [skillGapState, setSkillGapState] = useState<SkillGapResponse | null>(null);

  // Fetch real Silence-Gate common skill gap status from backend
  useEffect(() => {
    if (mode !== "recommended") {
      setSkillGapState(null);
      return;
    }
    let cancelled = false;
    api
      .getSkillGap(activeResumeId)
      .then((res) => {
        if (!cancelled) {
          setSkillGapState(res);
          setInsightDismissed(false);
        }
      })
      .catch(() => {
        if (!cancelled) setSkillGapState(null);
      });
    return () => {
      cancelled = true;
    };
  }, [mode, activeResumeId, matchingVersion]);

  // Apply filter relaxation patches triggered from CopilotDrawer zero-result cards
  useEffect(() => {
    if (!externalFilterCommand) return;
    const { patch } = externalFilterCommand;
    if ("city" in patch) setCity(patch.city ?? "");
    if ("category" in patch) setCategory(patch.category || "all");
    if ("keyword" in patch) {
      setKeyword(patch.keyword ?? "");
      setDebouncedKeyword(patch.keyword ?? "");
    }
    if ("source_platform" in patch) {
      setSourcePlatform(patch.source_platform ?? "all");
    }
    if ("published_within_days" in patch) {
      setPublishedWindow(
        patch.published_within_days ? String(patch.published_within_days) : "all",
      );
    }
    setPage(1);
  }, [externalFilterCommand]);

  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  const [rerankHintStep, setRerankHintStep] = useState(0);

  // Debounce search input
  useEffect(() => {
    const t = window.setTimeout(() => {
      setDebouncedKeyword(keyword.trim());
      setPage(1);
    }, 280);
    return () => window.clearTimeout(t);
  }, [keyword]);

  // Fetch waterline + favorites once
  useEffect(() => {
    api
      .getWaterline()
      .then((res) => {
        setWaterline(res);
        onWaterlineLoaded?.(res.total_active_jobs);
      })
      .catch(() => {
        // Non-blocking
      });

    api
      .listFavorites()
      .then((res) => {
        const ids = new Set(res.items.map((it) => it.job_id));
        setSavedIds(ids);
        onFavoritesChanged?.(res.total);
      })
      .catch(() => {
        // Non-blocking
      });
  }, [onWaterlineLoaded, onFavoritesChanged]);

  const publishedWithinDays = publishedWindow === "all" ? null : Number(publishedWindow);

  const loadFeed = useCallback(async (signal?: AbortSignal) => {
    // Cancel any in-flight infinite-scroll request & reset locks for the new query/resume
    recGenerationRef.current += 1;
    loadMoreAbortRef.current?.abort();
    loadMoreAbortRef.current = null;
    loadMoreInFlightRef.current = false;
    lastRequestedOffsetRef.current = 0;
    setLoadingMore(false);
    setLoadMoreError(null);

    setLoading(true);
    setErrorMsg(null);
    try {
      if (mode === "recommended") {
        if (!activeResumeId) {
          setRecResponse(null);
          setRecItems([]);
          if (!signal?.aborted) setLoading(false);
          return;
        }
        const res = await api.recommend(
          {
            resume_id: activeResumeId,
            top_k: 20,
            offset: 0,
            city: city.trim() || null,
            category: category === "all" ? null : category,
            source_platform: sourcePlatform === "all" ? null : sourcePlatform,
            keyword: debouncedKeyword || null,
            published_within_days: publishedWithinDays,
          },
          signal,
        );
        if (signal?.aborted) return;
        setRecResponse(res);
        setRecItems(res.primary_items ?? []);
        if (
          lastLoadedMatchingVersionRef &&
          matchingVersion > lastLoadedMatchingVersionRef.current
        ) {
          lastLoadedMatchingVersionRef.current = matchingVersion;
          toast({
            title: "已按最新简历更新匹配度",
            variant: "success",
          });
        }
      } else {
        const res = await api.listJobs(
          {
            page,
            page_size: 15,
            source_platform: sourcePlatform === "all" ? null : sourcePlatform,
            category: category === "all" ? null : category,
            keyword: debouncedKeyword || null,
            published_within_days: publishedWithinDays,
          },
          signal,
        );
        if (signal?.aborted) return;
        setPublicJobs(res.items);
        setPublicTotal(res.total);
      }
    } catch (err) {
      if (signal?.aborted || (err instanceof DOMException && err.name === "AbortError")) {
        return;
      }
      setErrorMsg(err instanceof Error ? err.message : "加载岗位失败，请稍后重试");
    } finally {
      if (!signal?.aborted) {
        setLoading(false);
      }
    }
  }, [
    mode,
    activeResumeId,
    city,
    category,
    sourcePlatform,
    debouncedKeyword,
    publishedWithinDays,
    page,
    matchingVersion,
    lastLoadedMatchingVersionRef,
    toast,
  ]);

  const [retryKey, setRetryKey] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    void loadFeed(controller.signal);
    return () => {
      controller.abort();
      loadMoreAbortRef.current?.abort();
      loadMoreAbortRef.current = null;
      loadMoreInFlightRef.current = false;
    };
  }, [loadFeed, retryKey]);

  // Track md+ breakpoint so IntersectionObserver binds `<main>` on desktop and `window` on mobile
  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
      return;
    }
    const mq = window.matchMedia("(min-width: 768px)");
    const sync = () => setIsDesktopScroll(mq.matches);
    sync();
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", sync);
      return () => mq.removeEventListener("change", sync);
    }
    mq.addListener(sync);
    return () => mq.removeListener(sync);
  }, []);

  const activeResume = useMemo(
    () => resumes.find((r) => r.id === activeResumeId) ?? resumes[0] ?? null,
    [resumes, activeResumeId],
  );

  // Dynamically derive source filter options & Chinese display names from backend waterline
  const { sourceOptions, platformLabels, categoryOptions } = useMemo(() => {
    const labelsMap: Record<string, string> = {};
    const seen = new Set<string>();
    const dynSources: Array<{ value: string; label: string }> = [
      { value: "all", label: "全部来源" },
    ];
    for (const s of waterline?.sources ?? []) {
      const label = s.display_name || s.source_name;
      labelsMap[s.source_name] = label;
      if (!seen.has(s.source_name)) {
        seen.add(s.source_name);
        dynSources.push({
          value: s.source_name,
          label: s.active_job_count > 0 ? `${label} (${s.active_job_count})` : label,
        });
      }
    }

    const dynCats: Array<{ value: string; label: string }> = [
      { value: "all", label: "全部方向" },
    ];
    if (waterline?.categories && waterline.categories.length > 0) {
      for (const c of waterline.categories) {
        if (c.code === "uncategorized" && c.active_job_count <= 0) continue;
        dynCats.push({
          value: c.code,
          label: c.label,
        });
      }
    } else {
      for (const c of FALLBACK_CATEGORY_OPTIONS) {
        dynCats.push({ ...c });
      }
    }

    return {
      sourceOptions: dynSources,
      platformLabels: labelsMap,
      categoryOptions: dynCats,
    };
  }, [waterline]);

  const visiblePrimaryItems = useMemo(
    () => recItems.filter((it) => !dismissedIds.has(it.job_id)),
    [recItems, dismissedIds],
  );

  const gatedItems = recResponse?.gated_out_items ?? [];
  const totalPrimary = recResponse?.total_primary ?? recItems.length;
  const totalMatched = recResponse?.total_matched ?? totalPrimary + gatedItems.length;
  const hasMoreRec = Boolean(recResponse?.has_more && recItems.length < totalPrimary);

  const handleLoadMoreRecommended = useCallback(
    async (manualRetry = false) => {
      if (
        mode !== "recommended" ||
        !activeResumeId ||
        loading ||
        !hasMoreRec ||
        loadMoreInFlightRef.current
      ) {
        return;
      }
      if (!manualRetry && loadMoreError) {
        return;
      }
      const nextOffset = recItems.length;
      if (!manualRetry && nextOffset <= lastRequestedOffsetRef.current) {
        return;
      }

      loadMoreInFlightRef.current = true;
      lastRequestedOffsetRef.current = nextOffset;
      setLoadingMore(true);
      setLoadMoreError(null);

      const ctrl = new AbortController();
      loadMoreAbortRef.current = ctrl;
      const gen = recGenerationRef.current;

      try {
        const res = await api.recommend(
          {
            resume_id: activeResumeId,
            top_k: 20,
            offset: nextOffset,
            city: city.trim() || null,
            category: category === "all" ? null : category,
            source_platform: sourcePlatform === "all" ? null : sourcePlatform,
            keyword: debouncedKeyword || null,
            published_within_days: publishedWithinDays,
          },
          ctrl.signal,
        );
        if (ctrl.signal.aborted || gen !== recGenerationRef.current) {
          return;
        }
        setRecResponse(res);
        setRecItems((prev) => {
          const seen = new Set(prev.map((it) => it.job_id));
          const next = [...prev];
          for (const it of res.primary_items ?? []) {
            if (!seen.has(it.job_id)) {
              seen.add(it.job_id);
              next.push(it);
            }
          }
          return next;
        });
      } catch (err) {
        if (
          ctrl.signal.aborted ||
          gen !== recGenerationRef.current ||
          (err instanceof DOMException && err.name === "AbortError")
        ) {
          return;
        }
        // Roll back cursor so manual retry can re-request this exact offset, while stopping auto-loops
        lastRequestedOffsetRef.current = Math.max(0, nextOffset - 1);
        const msg = err instanceof Error ? err.message : "网络波动，请稍后重试";
        setLoadMoreError(msg);
      } finally {
        if (loadMoreAbortRef.current === ctrl) {
          loadMoreAbortRef.current = null;
        }
        loadMoreInFlightRef.current = false;
        if (gen === recGenerationRef.current && !ctrl.signal.aborted) {
          setLoadingMore(false);
        }
      }
    },
    [
      mode,
      activeResumeId,
      loading,
      hasMoreRec,
      loadMoreError,
      recItems.length,
      city,
      category,
      sourcePlatform,
      debouncedKeyword,
      publishedWithinDays,
    ],
  );

  // Automatic infinite scroll for recommended mode only (public mode keeps classic pagination)
  useEffect(() => {
    if (
      mode !== "recommended" ||
      !activeResumeId ||
      !hasMoreRec ||
      loading ||
      loadingMore ||
      Boolean(loadMoreError) ||
      gatedOpen
    ) {
      return;
    }
    const sentinel = sentinelRef.current;
    if (!sentinel || typeof IntersectionObserver === "undefined") {
      return;
    }
    const rootEl = isDesktopScroll ? scrollContainerRef.current : null;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          void handleLoadMoreRecommended(false);
        }
      },
      {
        root: rootEl,
        rootMargin: "320px 0px",
        threshold: 0,
      },
    );
    observer.observe(sentinel);
    return () => {
      observer.disconnect();
    };
  }, [
    mode,
    activeResumeId,
    hasMoreRec,
    loading,
    loadingMore,
    loadMoreError,
    gatedOpen,
    isDesktopScroll,
    scrollContainerRef,
    handleLoadMoreRecommended,
  ]);

  const handleJumpToGated = useCallback(() => {
    setGatedOpen(true);
    window.requestAnimationFrame(() => {
      gatedSectionRef.current?.scrollIntoView({
        behavior: "smooth",
        block: "start",
      });
    });
  }, []);

  const commonSkillGap = useMemo(() => {
    if (mode !== "recommended" || !skillGapState?.triggered || skillGapState.items.length === 0) {
      return null;
    }
    const top = skillGapState.items[0];
    return {
      skill: top.skill_name,
      count: top.required_count,
      validCount: top.valid_job_count,
      ratio: top.ratio,
    };
  }, [mode, skillGapState]);

  const handleResumeSwitch = async (resumeId: string) => {
    if (resumeId === activeResumeId) return;
    setSwitchingResume(true);
    try {
      await onSelectResume(resumeId);
      setDismissedIds(new Set());
      toast({
        title: "已切换简历版本",
        description: "正在按新简历为你重新计算岗位匹配度。",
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

  const handleToggleSave = async (jobId: string, title: string) => {
    const already = savedIds.has(jobId);
    const prevSnapshot = new Set(savedIds);
    const next = new Set(savedIds);
    if (already) {
      next.delete(jobId);
    } else {
      next.add(jobId);
    }
    setSavedIds(next);
    onFavoritesChanged?.(next.size);

    try {
      if (already) {
        const res = await api.removeFavorite(jobId);
        onFavoritesChanged?.(res.remaining_favorites);
        toast({
          title: "已取消收藏",
          description: title,
          variant: "default",
        });
      } else {
        await api.submitFeedback({ job_id: jobId, action: "saved" });
        toast({
          title: "已加入收藏",
          description: title,
          variant: "success",
        });
      }
    } catch {
      setSavedIds(prevSnapshot);
      onFavoritesChanged?.(prevSnapshot.size);
      toast({
        title: already ? "取消收藏失败，请重试" : "收藏失败，请重试",
        variant: "error",
      });
    }
  };

  const handleDismiss = async (jobId: string, title: string) => {
    setDismissedIds((prev) => {
      const next = new Set(prev);
      next.add(jobId);
      return next;
    });

    toast({
      title: "已标记为不匹配并隐藏",
      description: title,
      action: {
        label: "撤销",
        onClick: () => {
          setDismissedIds((prev) => {
            const next = new Set(prev);
            next.delete(jobId);
            return next;
          });
        },
      },
    });

    try {
      await api.submitFeedback({ job_id: jobId, action: "not_matched" });
    } catch {
      // Non-blocking after optimistic collapse
    }
  };

  const totalPages = Math.max(1, Math.ceil(publicTotal / 15));
  const latestSyncSources = useMemo(
    () => getLatestSyncSources(waterline?.sources ?? []),
    [waterline],
  );
  const activeFilterCount =
    (mode === "recommended" && city.trim() ? 1 : 0) +
    (category !== "all" ? 1 : 0) +
    (sourcePlatform !== "all" ? 1 : 0) +
    (publishedWindow !== "all" ? 1 : 0);

  // Progressive status hint during cold-start semantic reranking
  useEffect(() => {
    if (mode !== "recommended" || !(loading || switchingResume)) {
      setRerankHintStep(0);
      return;
    }
    setRerankHintStep(0);
    const t1 = window.setTimeout(() => setRerankHintStep(1), 900);
    const t2 = window.setTimeout(() => setRerankHintStep(2), 2200);
    return () => {
      window.clearTimeout(t1);
      window.clearTimeout(t2);
    };
  }, [mode, loading, switchingResume]);

  return (
    <div className="flex flex-col min-h-full">
      {/* Top sticky header bar */}
      <header className="sticky top-14 md:top-[var(--workspace-top-offset)] z-30 bg-white/95 backdrop-blur-sm border-b border-[#E2ECE8] px-4 md:px-6 py-3 md:py-3.5 md:min-h-[72px] flex items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <h1 className="text-lg sm:text-xl md:text-[22px] lg:text-2xl font-bold tracking-tight text-[#0F172A] shrink-0">
            {mode === "recommended" ? "个性化推荐岗位" : "全部公开岗位"}
          </h1>
          {waterline && (
            <div className="hidden lg:flex min-w-0 max-w-[340px] xl:max-w-[500px] 2xl:max-w-none items-center gap-2 px-3.5 py-1.5 rounded-full bg-[#F3F8F6] border border-[#E2ECE8] text-[13px] text-slate-600">
              <span className="w-2 h-2 shrink-0 rounded-full bg-mint-500" />
              <span className="min-w-0 truncate">
                <span>已同步 {waterline.total_active_jobs} 个在招岗位</span>
                {latestSyncSources.map((src) => (
                  <span key={src.source_name} className="text-slate-500">
                    · {src.display_name || (src.source_name === "swu_cqbys" ? "西南大学校招" : src.source_name === "swu_ncss" ? "SWU 实习" : src.source_name === "v2ex_jobs" ? "V2EX" : src.source_name)}{" "}
                    {formatRelativeSync(src.last_success_at)}
                  </span>
                ))}
              </span>
            </div>
          )}
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          <button
            type="button"
            onClick={() => {
              const currentPatch: SearchContextPatch = {};
              if (city.trim()) currentPatch.city = city.trim();
              if (category.trim()) currentPatch.category = category.trim();
              if (sourcePlatform !== "all") currentPatch.source_platform = sourcePlatform;
              if (publishedWithinDays) currentPatch.published_within_days = publishedWithinDays;
              if (debouncedKeyword) currentPatch.keyword = debouncedKeyword;
              onAskCopilot({
                resumeId: activeResumeId,
                searchPatch: currentPatch,
                autoSend: false,
              });
            }}
            className="inline-flex items-center gap-1.5 h-9 px-3 text-xs md:h-10 md:px-4 md:text-sm font-semibold shrink-0 rounded-full border border-mint-500/50 bg-mint-50/75 hover:bg-mint-50 text-ink-800 transition-all active:scale-[0.98]"
          >
            <Sparkles className="h-3.5 w-3.5 md:h-4 md:w-4 text-emerald-600" />
            <span>问 AI 搜岗</span>
          </button>

          {/* Persistent multi-resume version switcher */}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button
                type="button"
                disabled={switchingResume}
                aria-label={`切换简历：${activeResume?.version_label || activeResume?.file_name || "尚未上传简历"}`}
                className="inline-flex h-9 items-center gap-1.5 px-2.5 min-[480px]:px-3.5 py-1.5 rounded-full border border-[#E2ECE8] bg-white hover:bg-[#F3F8F6] text-xs font-medium text-slate-800 transition-colors active:scale-[0.98] xl:hidden"
              >
                <span
                  className={cn(
                    "w-2 h-2 rounded-full",
                    activeResume ? "bg-mint-500" : "bg-slate-300",
                  )}
                />
                <FileText className="h-3.5 w-3.5 text-slate-500" />
                <span className="hidden min-[480px]:inline max-w-[96px] sm:max-w-[140px] truncate">
                  {activeResume
                    ? activeResume.version_label || activeResume.file_name
                    : "尚未上传简历"}
                </span>
                <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="w-72">
              <DropdownMenuLabel>切换用于推荐的简历版本</DropdownMenuLabel>
              {resumes.length === 0 ? (
                <div className="px-2.5 py-3 text-xs text-slate-500 text-center">
                  暂未上传任何简历
                </div>
              ) : (
                resumes.map((r) => {
                  const isAct = r.id === activeResumeId;
                  return (
                    <DropdownMenuItem
                      key={r.id}
                      onClick={() => void handleResumeSwitch(r.id)}
                      className={cn(
                        "flex items-center justify-between gap-2",
                        isAct && "bg-mint-50/70",
                      )}
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span
                          className={cn(
                            "w-2 h-2 rounded-full shrink-0",
                            isAct ? "bg-mint-500" : "bg-slate-300",
                          )}
                        />
                        <div className="flex flex-col min-w-0">
                          <span className="font-medium text-slate-900 truncate">
                            {r.version_label || r.file_name}
                          </span>
                          <span className="text-[10px] text-slate-500">
                            已识别 {r.skills_count} 项技能
                            {isAct ? " · 当前激活" : ""}
                          </span>
                        </div>
                      </div>
                      {isAct && <Check className="h-3.5 w-3.5 text-emerald-600 shrink-0" />}
                    </DropdownMenuItem>
                  );
                })
              )}
              <DropdownMenuSeparator />
              <DropdownMenuItem onClick={() => navigate("/onboarding?step=2")}>
                <Plus className="h-3.5 w-3.5 text-emerald-600" />
                <span className="font-semibold text-ink-900">上传新版本简历</span>
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>

          {onOpenCreditsInfo && (
            <button
              type="button"
              onClick={onOpenCreditsInfo}
              title="点击查看点数说明与消耗规则"
              className="hidden sm:inline-flex xl:hidden items-center gap-1 px-3 py-1.5 rounded-full bg-[#E6FFF5] hover:bg-emerald-100/80 border border-emerald-200/80 text-xs font-semibold text-[#063D32] transition-colors active:scale-[0.98]"
            >
              <span>
                {profile?.role === "admin" || profile?.is_unlimited
                  ? "管理员 · 无限额度"
                  : `剩余 ${profile?.credits ?? 10} 点`}
              </span>
            </button>
          )}

          {profile?.graduation_cohort && (
            <span className="hidden sm:inline-flex xl:hidden px-3 py-1.5 rounded-full bg-[#F3F8F6] border border-[#E2ECE8] text-xs text-slate-700 font-medium">
              {profile.graduation_cohort.replace(/届$/, "")} 届
              {profile.education_level ? ` · ${profile.education_level}` : ""}
            </span>
          )}
        </div>
      </header>

      <div className="px-4 sm:px-5 py-4 sm:py-5 pb-[max(1.5rem,env(safe-area-inset-bottom))] flex flex-col gap-3.5 sm:gap-4 w-full">
        {/* Graceful lightweight sorting fallback banner */}
        {mode === "recommended" && recResponse?.reranker_fallback && (
          <motion.div
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            className="px-4 py-2.5 rounded-xl border border-amber-200 bg-amber-50/80 flex items-center justify-between gap-3 text-xs text-amber-800"
          >
            <div className="flex items-center gap-2">
              <Info className="h-3.5 w-3.5 shrink-0" />
              <span>
                <strong>智能排序轻量化模式：</strong>
                当前访问量较高，已自动切换为快速排序模式，岗位匹配依据与基本条件核对不受影响。
              </span>
            </div>
            <span className="text-[11px] text-amber-700 shrink-0">
              耗时 {recResponse.timing_ms.total_ms} ms
            </span>
          </motion.div>
        )}

        {/* Linear hairline filter bar (collapsible on mobile so job cards appear above the fold) */}
        <section className="bg-white rounded-xl border border-[#E2ECE8] p-2.5 sm:p-3 flex flex-col md:flex-row md:flex-wrap md:items-center gap-2.5 shadow-[0_4px_18px_rgba(4,108,78,0.03)]">
          <div className="flex items-center gap-2 w-full md:flex-1 md:min-w-[200px]">
            <div className="relative flex-1 min-w-0">
              <Search className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-400" />
              <Input
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
                placeholder="搜索岗位标题或关键词…"
                className="pl-8 bg-[#F7F8FA] text-base md:text-xs h-10 md:h-9"
              />
            </div>
            <button
              type="button"
              onClick={() => setMobileFiltersOpen((v) => !v)}
              className={cn(
                "inline-flex md:hidden items-center gap-1.5 h-10 px-3 rounded-lg border text-xs font-medium shrink-0 transition-colors",
                mobileFiltersOpen || activeFilterCount > 0
                  ? "border-mint-500 bg-mint-50 text-ink-900"
                  : "border-[#E5E7EB] bg-[#F7F8FA] text-slate-700",
              )}
            >
              <SlidersHorizontal className="h-3.5 w-3.5" />
              <span>筛选{activeFilterCount > 0 ? `(${activeFilterCount})` : ""}</span>
            </button>
          </div>

          <div
            className={cn(
              "grid-cols-2 gap-2 md:flex md:flex-wrap md:items-center md:gap-2.5",
              mobileFiltersOpen ? "grid" : "hidden md:flex",
            )}
          >
            {mode === "recommended" && (
              <Input
                value={city}
                onChange={(e) => setCity(e.target.value)}
                placeholder="城市（如 重庆）"
                className="col-span-2 md:col-span-1 w-full md:w-32 bg-white text-base md:text-xs h-10 md:h-9"
              />
            )}

            <Select
              value={category}
              onValueChange={(v) => {
                setCategory(v);
                setPage(1);
              }}
            >
              <SelectTrigger
                className={cn(
                  "w-full md:w-40 h-10 md:h-9",
                  category !== "all" && "border-mint-500 bg-mint-50/60 text-ink-900 font-medium",
                )}
              >
                <SelectValue placeholder="专业方向" />
              </SelectTrigger>
              <SelectContent>
                {categoryOptions.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value}>
                    {opt.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Select
              value={sourcePlatform}
              onValueChange={(v) => {
                setSourcePlatform(v);
                setPage(1);
              }}
            >
              <SelectTrigger className="w-full md:w-44 h-10 md:h-9">
                <SelectValue placeholder="来源平台" />
              </SelectTrigger>
              <SelectContent>
                {sourceOptions.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value}>
                    {opt.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>

            <Select
              value={publishedWindow}
              onValueChange={(v) => {
                setPublishedWindow(v);
                setPage(1);
              }}
            >
              <SelectTrigger
                className={cn(
                  "col-span-2 md:col-span-1 w-full md:w-32 h-10 md:h-9 font-medium",
                  publishedWindow !== "all" && "border-mint-500 bg-mint-50/60 text-ink-900",
                )}
              >
                <SelectValue placeholder="发布时间" />
              </SelectTrigger>
              <SelectContent>
                {PUBLISH_WINDOWS.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value}>
                    {opt.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </section>

        {/* Silence Gate dismissible common skill gap insight capsule */}
        <AnimatePresence>
          {commonSkillGap && !insightDismissed && (
            <motion.div
              initial={{ opacity: 0, y: -6, height: 0 }}
              animate={{ opacity: 1, y: 0, height: "auto" }}
              exit={{ opacity: 0, y: -6, height: 0 }}
              className="overflow-hidden"
            >
              <div className="px-4 py-2.5 rounded-xl border border-mint-500/40 bg-mint-50/80 flex items-center justify-between gap-3 text-xs text-ink-800">
                <button
                  type="button"
                  onClick={() =>
                    onAskCopilot({
                      actionType: "skill_gap",
                      resumeId: activeResumeId,
                      prompt: `近期岗位中高频要求 ${commonSkillGap.skill}，请帮我分析如何结合现有项目经历补齐这一短板`,
                      autoSend: true,
                    })
                  }
                  className="flex items-center gap-2 font-medium hover:underline text-left"
                >
                  <Sparkles className="h-3.5 w-3.5 text-emerald-600 shrink-0" />
                  <span>
                    发现共性短板：当前列表中{" "}
                    <strong>{Math.round(commonSkillGap.ratio * 100)}%</strong>{" "}
                    的岗位要求掌握 <strong>{commonSkillGap.skill}</strong>
                    ，点击查看补齐建议 →
                  </span>
                </button>
                <button
                  type="button"
                  aria-label="关闭提醒"
                  onClick={() => setInsightDismissed(true)}
                  className="w-8 h-8 rounded-md text-ink-800/70 hover:bg-white/70 flex items-center justify-center shrink-0"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </motion.div>
          )}
        </AnimatePresence>

        {/* Error banner */}
        {errorMsg && (
          <div role="alert" className="p-4 rounded-xl border border-amber-200 bg-amber-50 text-sm text-amber-900 flex gap-3 items-center justify-between">
            <span>岗位加载失败。{errorMsg.startsWith("HTTP ") ? "请稍后重试。" : errorMsg}</span>
            <Button variant="outline" className="shrink-0" onClick={() => setRetryKey((k) => k + 1)}>
              重试
            </Button>
          </div>
        )}

        {/* No-resume empty state in recommended mode */}
        {mode === "recommended" && !loading && !activeResumeId && (
          <div className="bg-white rounded-2xl border border-hairline px-6 py-10 sm:p-12 flex flex-col items-center justify-center text-center gap-4 shadow-card">
            <div className="w-14 h-14 rounded-2xl bg-mint-50 border border-emerald-200 flex items-center justify-center">
              <Upload className="h-6 w-6 text-emerald-700" />
            </div>
            <div className="flex flex-col gap-1 max-w-md">
              <h2 className="text-base font-semibold text-slate-900">
                上传简历，看看哪些岗位适合你
              </h2>
              <p className="text-xs text-slate-500 leading-relaxed">
                根据你的技能和项目经历推荐岗位，并标出匹配依据。发送给 AI 前会隐藏姓名和联系方式。
              </p>
            </div>
            <div className="flex w-full flex-col justify-center gap-3 sm:flex-row">
              <Button size="pill" onClick={() => navigate("/onboarding")}>
                上传简历开始匹配
              </Button>
              <Button variant="outline" size="pill" onClick={() => navigate("/jobs")}>
                先浏览全部公开岗位
              </Button>
            </div>
          </div>
        )}

        {/* Feed list or shimmer skeletons with progressive cold-start status */}
        {loading || switchingResume ? (
          <div className="flex flex-col gap-4">
            {mode === "recommended" && (
              <div className="rounded-xl border border-emerald-200/80 bg-gradient-to-r from-[#E6FFF5] via-[#F0FDFA] to-[#EBF8FF] px-4 py-3 flex items-center gap-3">
                <span className="h-2.5 w-2.5 rounded-full bg-[#00C383] animate-pulse shrink-0" />
                <div className="flex flex-col gap-0.5 min-w-0">
                  <span className="text-xs font-semibold text-[#031A16]">
                    {RERANK_STAGE_MESSAGES[rerankHintStep]}
                  </span>
                  <span className="text-[11px] text-[#063D32]/75">
                    步骤 {rerankHintStep + 1} / {RERANK_STAGE_MESSAGES.length} · 正在实时对齐你的激活简历与在招岗位池
                  </span>
                </div>
              </div>
            )}
            <JobCardSkeleton />
            <JobCardSkeleton />
            <JobCardSkeleton />
          </div>
        ) : errorMsg ? null : mode === "recommended" && activeResumeId ? (
          <>
            {/* Result summary bar */}
            <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-600">
              <div className="flex flex-wrap items-center gap-2">
                <span>
                  共匹配 <strong className="text-[#031A16] tabular-nums">{totalMatched}</strong> 个岗位
                </span>
                {gatedItems.length > 0 && (
                  <span className="text-slate-500">
                    （推荐 <strong className="text-slate-700 tabular-nums">{totalPrimary}</strong> 个 ·{" "}
                    <button
                      type="button"
                      onClick={handleJumpToGated}
                      className="text-red-600 hover:underline font-medium tabular-nums"
                    >
                      查看未通过 ({gatedItems.length}) ↓
                    </button>
                    ）
                  </span>
                )}
              </div>
              <span className="text-[11px] text-slate-500 tabular-nums">
                已加载 {recItems.length} / {totalPrimary} 个
              </span>
            </div>

            {visiblePrimaryItems.length === 0 ? (
              <div className="bg-white rounded-2xl border border-[#E5E7EB] p-12 flex flex-col items-center gap-3 text-center">
                <p className="text-sm font-semibold text-slate-800">
                  当前筛选条件下暂无匹配的推荐岗位
                </p>
                <p className="text-xs text-slate-500">
                  可以尝试放宽发布时间或清空关键词筛选，也可以直接问 AI 副驾驶帮你寻找替代机会。
                </p>
                <div className="flex gap-2.5 pt-1">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => {
                      setKeyword("");
                      setCity("");
                      setCategory("all");
                      setSourcePlatform("all");
                      setPublishedWindow("all");
                    }}
                  >
                    清空筛选
                  </Button>
                  <Button
                    size="sm"
                    onClick={() => {
                      const currentPatch: SearchContextPatch = {
                        city: city.trim() || null,
                        category: category === "all" ? null : category,
                        source_platform: sourcePlatform === "all" ? null : sourcePlatform,
                        published_within_days: publishedWithinDays,
                        keyword: debouncedKeyword || null,
                      };
                      onAskCopilot({
                        actionType: "search",
                        resumeId: activeResumeId,
                        searchPatch: currentPatch,
                        prompt: "当前筛选条件下没有找到岗位，帮我建议最值得放宽的条件",
                        autoSend: true,
                      });
                    }}
                  >
                    ✨ 问 AI 副驾驶
                  </Button>
                </div>
              </div>
            ) : (
              <div className="flex flex-col gap-4">
                <AnimatePresence initial={false}>
                  {visiblePrimaryItems.map((item, idx) => (
                    <RecommendedJobCard
                      key={item.job_id}
                      item={item}
                      index={idx % 20}
                      isSaved={savedIds.has(item.job_id)}
                      platformLabels={platformLabels}
                      onOpenEvidence={(jobId, scrollToApply) =>
                        onOpenEvidence(jobId, activeResumeId, scrollToApply)
                      }
                      onOpenCompany={onOpenCompany}
                      onToggleSave={(it) => void handleToggleSave(it.job_id, it.title)}
                      onDismiss={(it) => void handleDismiss(it.job_id, it.title)}
                      onAskCopilot={(it) =>
                        onAskCopilot({
                          jobId: it.job_id,
                          jobTitle: it.title,
                          companyName: it.company_name ?? undefined,
                          resumeId: activeResumeId,
                          autoSend: false,
                        })
                      }
                    />
                  ))}
                </AnimatePresence>

                {/* Infinite-scroll sentinel & compact status bar */}
                <div
                  ref={sentinelRef}
                  className="py-3 flex items-center justify-center text-xs text-slate-500 min-h-[40px]"
                >
                  {loadingMore ? (
                    <span className="inline-flex items-center gap-2 text-slate-500">
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-emerald-600" />
                      <span className="tabular-nums">
                        正在加载更多岗位…（已加载 {recItems.length} / {totalPrimary}）
                      </span>
                    </span>
                  ) : loadMoreError ? (
                    <button
                      type="button"
                      onClick={() => void handleLoadMoreRecommended(true)}
                      className="px-3.5 py-1.5 rounded-full border border-red-200 bg-red-50/70 hover:bg-red-50 text-red-700 text-xs font-medium transition-colors"
                    >
                      加载失败，点击重试
                    </button>
                  ) : hasMoreRec ? (
                    <button
                      type="button"
                      onClick={() => void handleLoadMoreRecommended(true)}
                      className="text-slate-500 hover:text-slate-700 transition-colors tabular-nums"
                    >
                      继续下滑自动加载（剩余 {Math.max(0, totalPrimary - recItems.length)} 个）
                    </button>
                  ) : (
                    <span className="tabular-nums">
                      已展示全部 {recItems.length} 个推荐岗位
                    </span>
                  )}
                </div>
              </div>
            )}

            {/* Collapsible gated-out section */}
            {gatedItems.length > 0 && (
              <div ref={gatedSectionRef} className="scroll-mt-20">
              <Collapsible
                open={gatedOpen}
                onOpenChange={setGatedOpen}
                className="bg-white rounded-xl border border-[#E5E7EB] overflow-hidden"
              >
                <CollapsibleTrigger asChild>
                  <button
                    type="button"
                    className="w-full px-4 py-3 flex items-center justify-between gap-3 text-left hover:bg-[#F7F8FA] transition-colors"
                  >
                    <div className="flex items-center gap-2.5 text-xs">
                      <span className="px-2 py-0.5 rounded-full bg-red-50 border border-red-200 text-red-700 text-[11px] font-semibold">
                        基本条件未通过 ({gatedItems.length})
                      </span>
                      <span className="text-slate-600">
                        以下岗位经原文核验后，学历、届别或实习时长暂不符合你当前档案
                      </span>
                    </div>
                    {gatedOpen ? (
                      <ChevronUp className="h-4 w-4 text-slate-400 shrink-0" />
                    ) : (
                      <ChevronDown className="h-4 w-4 text-slate-400 shrink-0" />
                    )}
                  </button>
                </CollapsibleTrigger>
                <CollapsibleContent className="px-4 pb-4 flex flex-col gap-2.5 border-t border-[#E5E7EB]/70 pt-3">
                  {gatedItems.map((it) => {
                    const failReason = it.gate_checks.find((g) => g.status === "fail")?.reason;
                    return (
                      <button
                        key={it.job_id}
                        type="button"
                        onClick={() => onOpenEvidence(it.job_id, activeResumeId, false)}
                        className="w-full p-3.5 rounded-xl border border-[#E5E7EB] bg-[#F7F8FA] hover:bg-slate-100 flex items-center justify-between gap-4 text-left text-xs transition-colors"
                      >
                        <div className="flex flex-col gap-1 min-w-0">
                          <span className="font-semibold text-slate-800 truncate">
                            {it.company_name ? `${it.company_name} · ` : ""}
                            {it.title}
                          </span>
                          <span className="text-red-700">
                            ✕ {failReason ?? "已核验的基本条件暂不匹配"}
                          </span>
                        </div>
                        <span className="text-slate-500 font-medium shrink-0">
                          参考分 {Math.round(it.match_score * 100)}% · 查看依据 →
                        </span>
                      </button>
                    );
                  })}
                </CollapsibleContent>
              </Collapsible>
              </div>
            )}
          </>
        ) : mode === "public" ? (
          /* Public jobs mode (never calls Reranker) */
          <div className="flex flex-col gap-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2 px-1 text-xs text-slate-600">
              <span>
                共找到 <strong className="text-[#031A16] tabular-nums">{publicTotal}</strong> 个在招岗位
              </span>
              <span className="text-[11px] text-slate-500 tabular-nums">
                第 {page} / {totalPages} 页
              </span>
            </div>
            {publicJobs.filter((j) => !dismissedIds.has(j.id)).length === 0 ? (
              <div className="bg-white rounded-2xl border border-[#E5E7EB] p-12 text-center text-xs text-slate-500">
                暂无符合条件的公开岗位
              </div>
            ) : (
              <AnimatePresence initial={false}>
                {publicJobs
                  .filter((j) => !dismissedIds.has(j.id))
                  .map((job, idx) => (
                    <PublicJobCard
                      key={job.id}
                      item={job}
                      index={idx}
                      isSaved={savedIds.has(job.id)}
                      platformLabels={platformLabels}
                      onOpenDetail={(jobId, scrollToApply) =>
                        onOpenEvidence(jobId, activeResumeId, scrollToApply)
                      }
                      onOpenCompany={onOpenCompany}
                      onToggleSave={(j) => void handleToggleSave(j.id, j.title)}
                      onDismiss={(j) => void handleDismiss(j.id, j.title)}
                    />
                  ))}
              </AnimatePresence>
            )}

            <div className="pt-2 flex items-center justify-between text-xs text-slate-500">
              <span>
                共 <strong className="text-slate-800">{publicTotal}</strong> 条在招岗位
              </span>
              <div className="flex items-center gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={page <= 1}
                  onClick={() => {
                    setPage((p) => Math.max(1, p - 1));
                    scrollToTop("smooth");
                  }}
                >
                  上一页
                </Button>
                <span>
                  {page} / {totalPages}
                </span>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={page >= totalPages}
                  onClick={() => {
                    setPage((p) => Math.min(totalPages, p + 1));
                    scrollToTop("smooth");
                  }}
                >
                  下一页
                </Button>
              </div>
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
}
