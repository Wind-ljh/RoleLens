import { useEffect, useState } from "react";
import { motion } from "framer-motion";
import { Heart, RefreshCw } from "lucide-react";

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

  const load = () => {
    setLoading(true);
    api
      .listFavorites()
      .then((res) => {
        setItems(res.items);
        onCountLoaded?.(res.total);
      })
      .catch(() => setItems([]))
      .finally(() => setLoading(false));
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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
            统一追踪你收藏的心仪岗位，公告内容更新时会自动提醒
          </span>
        </div>
        <button
          type="button"
          onClick={load}
          className="inline-flex items-center gap-1.5 h-9 px-3 md:h-10 md:px-4 text-xs md:text-sm font-semibold rounded-lg border border-[#E2ECE8] bg-white hover:bg-[#F3F8F6] text-slate-700 shrink-0 transition-colors active:scale-[0.98]"
        >
          <RefreshCw className="h-3.5 w-3.5 md:h-4 md:w-4" />
          <span>刷新</span>
        </button>
      </header>

      <div className="p-4 sm:p-5 w-full flex flex-col gap-3.5">
        {loading ? (
          <>
            <Skeleton className="h-24 rounded-2xl" />
            <Skeleton className="h-24 rounded-2xl" />
          </>
        ) : items.length === 0 ? (
          <div className="bg-white rounded-2xl border border-[#E5E7EB] p-14 flex flex-col items-center gap-3 text-center">
            <div className="w-12 h-12 rounded-2xl bg-rose-50 border border-rose-200 flex items-center justify-center">
              <Heart className="h-5 w-5 text-rose-400" />
            </div>
            <p className="text-sm font-semibold text-slate-800">
              暂未收藏任何岗位
            </p>
            <p className="text-xs text-slate-500">
              在推荐岗位或全部公开岗位列表中点击心形按钮收藏，即可在这里集中跟踪进度。
            </p>
          </div>
        ) : (
          items.map((item) => (
            <article
              key={item.feedback_id}
              className="bg-white rounded-2xl border border-[#E2ECE8] hover:border-[#00D68F]/50 hover:shadow-[0_8px_26px_rgba(4,108,78,0.07)] p-5 flex items-center justify-between gap-4 transition-all"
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

              <div className="flex items-center gap-2 shrink-0">
                <motion.button
                  type="button"
                  title="取消收藏"
                  aria-label="取消收藏"
                  disabled={removingId === item.job_id}
                  whileTap={{ scale: 0.85 }}
                  onClick={() => void handleUnsave(item)}
                  className="w-8 h-8 rounded-full border border-rose-200 bg-rose-50 hover:bg-rose-100 text-rose-500 flex items-center justify-center transition-colors disabled:opacity-50"
                >
                  <Heart className="h-3.5 w-3.5 fill-current" />
                </motion.button>

                <button
                  type="button"
                  onClick={() => onOpenEvidence(item.job_id)}
                  className="h-8 px-4 rounded-full bg-mint-50 hover:bg-mint-500 text-ink-800 hover:text-ink-900 text-xs font-semibold transition-colors active:scale-[0.98]"
                >
                  查看详情 →
                </button>
              </div>
            </article>
          ))
        )}
      </div>
    </div>
  );
}
