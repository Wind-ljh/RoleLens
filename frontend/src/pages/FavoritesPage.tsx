import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { motion } from "framer-motion";
import { ArrowRight, CircleAlert, Heart, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";

import type { FavoriteJobItem } from "@/types/api";
import { api } from "@/lib/api";
import { CompanyAvatar } from "@/components/CompanyAvatar";
import { Skeleton } from "@/components/ui/skeleton";
import { useToast } from "@/components/ui/toast";

export interface FavoritesPageProps {
  onOpenEvidence: (jobId: string) => void;
  onOpenCompany: (companyName: string) => void;
  onCountLoaded?: (count: number) => void;
}

export function FavoritesPage({
  onOpenEvidence,
  onOpenCompany,
  onCountLoaded,
}: FavoritesPageProps) {
  const { toast } = useToast();
  const [items, setItems] = useState<FavoriteJobItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [removingId, setRemovingId] = useState<string | null>(null);

  const [loadFailed, setLoadFailed] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = () => setRefreshKey((key) => key + 1);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    setLoadFailed(false);
    api.listFavorites(signal)
      .then((res) => {
        if (signal.aborted) return;
        setItems(res.items);
        onCountLoaded?.(res.total);
      })
      .catch(() => {
        if (!signal.aborted) setLoadFailed(true);
      })
      .finally(() => {
        if (!signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refreshKey, onCountLoaded]);

  const handleUnsave = async (item: FavoriteJobItem) => {
    setRemovingId(item.job_id);
    try {
      const res = await api.removeFavorite(item.job_id);
      setItems((prev) => prev.filter((it) => it.job_id !== item.job_id));
      onCountLoaded?.(res.remaining_favorites);
      toast({
        title: "已取消收藏",
        description: item.title,
        variant: "default",
      });
    } catch {
      toast({
        title: "取消收藏失败，请重试",
        variant: "error",
      });
    } finally {
      setRemovingId(null);
    }
  };

  return (
    <div className="flex flex-col min-h-full">
      <header className="sticky top-14 md:top-[var(--workspace-top-offset)] z-20 bg-white/95 backdrop-blur-sm border-b border-[#E2ECE8] px-4 md:px-6 py-3 md:py-3.5 md:min-h-[72px] flex items-center justify-between gap-3">
        <div className="flex flex-col gap-0.5 min-w-0">
          <h1 className="text-lg sm:text-xl md:text-[22px] lg:text-2xl font-bold tracking-tight text-[#0F172A] truncate">
            我的收藏与投递
          </h1>
          <span className="text-xs text-slate-500 truncate">
            {items.length ? `已收藏 ${items.length} 个岗位` : "集中查看心仪岗位和公告更新"}
            {items.some(item => item.version_changed) && (
              <span className="ml-2 font-medium text-amber-700">
                · {items.filter(item => item.version_changed).length} 个公告有更新
              </span>
            )}
          </span>
        </div>
        <button
          type="button"
          onClick={refresh}
          disabled={loading || removingId !== null}
          className="inline-flex items-center gap-1.5 h-10 px-3 md:px-4 text-xs md:text-sm font-semibold rounded-lg border border-hairline bg-white hover:bg-canvas text-slate-700 shrink-0 transition-colors active:scale-[0.98] disabled:opacity-60"
        >
          <RefreshCw className={`h-3.5 w-3.5 md:h-4 md:w-4 ${loading ? "motion-safe:animate-spin" : ""}`} />
          <span>刷新</span>
        </button>
      </header>

      <div aria-busy={loading} className="p-4 sm:p-5 w-full flex flex-col gap-3.5">
        {loadFailed && (
          <div role="alert" className="flex items-center gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
            <CircleAlert className="h-5 w-5 shrink-0" />
            <span className="flex-1">{items.length ? "刷新失败，当前显示上次加载的收藏。" : "收藏加载失败，请检查网络后重试。"}</span>
            <Button variant="outline" onClick={refresh} disabled={removingId !== null}>重试</Button>
          </div>
        )}
        {loading && items.length === 0 ? (
          <>
            <Skeleton className="h-24 rounded-2xl" />
            <Skeleton className="h-24 rounded-2xl" />
          </>
        ) : !loadFailed && items.length === 0 ? (
          <div className="bg-white rounded-2xl border border-hairline px-6 py-12 sm:py-16 flex flex-col items-center gap-3 text-center shadow-card">
            <div className="w-12 h-12 rounded-2xl bg-rose-50 border border-rose-200 flex items-center justify-center">
              <Heart className="h-5 w-5 text-rose-400" />
            </div>
            <p className="text-sm font-semibold text-slate-800">
              暂未收藏任何岗位
            </p>
            <p className="text-sm leading-6 text-slate-500">
              点击岗位上的爱心，就能在这里跟踪公告变化。
            </p>
            <Button asChild size="pill" className="mt-2">
              <Link to="/jobs">去浏览岗位 <ArrowRight /></Link>
            </Button>
          </div>
        ) : (
          items.map((item) => (
            <article
              key={item.feedback_id}
              className="bg-white rounded-2xl border border-[#E2ECE8] hover:border-[#00D68F]/50 hover:shadow-card p-4 sm:p-5 flex flex-col sm:flex-row sm:items-center justify-between gap-3.5 sm:gap-4 transition-all"
            >
              <div className="flex items-center gap-4 min-w-0 flex-1">
                <CompanyAvatar name={item.company_name ?? item.title} size="md" />
                <div className="flex flex-col gap-1 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-sm font-bold text-slate-900 truncate">
                      {item.title}
                    </h2>
                    {item.version_changed && (
                      <span className="px-2 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-amber-800 text-[10px] font-semibold">
                        公告内容已更新
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2.5 text-xs text-slate-500">
                    {item.company_name && (
                      <button
                        type="button"
                        onClick={() => onOpenCompany(item.company_name!)}
                        className="font-medium text-ink-800 hover:underline"
                      >
                        {item.company_name}
                      </button>
                    )}
                    <span>·</span>
                    <span>{item.city || "地点见原文"}</span>
                    <span>·</span>
                    <span>{item.salary_raw || "薪资面议"}</span>
                    <span>·</span>
                    <span>
                      收藏于 {new Date(item.saved_at).toLocaleDateString("zh-CN")}
                    </span>
                  </div>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0 self-end sm:self-auto">
                <motion.button
                  type="button"
                  title="取消收藏"
                  aria-label="取消收藏"
                  disabled={loading || removingId !== null}
                  whileTap={{ scale: 0.85 }}
                  onClick={() => void handleUnsave(item)}
                  className="w-10 h-10 sm:w-8 sm:h-8 rounded-full border border-rose-200 bg-rose-50 hover:bg-rose-100 text-rose-500 flex items-center justify-center transition-colors disabled:opacity-50"
                >
                  <Heart className="h-3.5 w-3.5 fill-current" />
                </motion.button>

                <button
                  type="button"
                  onClick={() => onOpenEvidence(item.job_id)}
                  className="h-10 sm:h-8 px-4 rounded-full bg-mint-50 hover:bg-mint-500 text-ink-800 hover:text-ink-900 text-xs font-semibold inline-flex items-center gap-1 transition-colors active:scale-[0.98]"
                >
                  <span>查看详情</span>
                  <ArrowRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </article>
          ))
        )}
      </div>
    </div>
  );
}
