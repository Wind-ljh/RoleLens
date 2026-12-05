import { useEffect, useState } from "react";
import type { HealthStatus, JobDetail, JobListItem, JobListResponse } from "./types";

const API_BASE = import.meta.env.VITE_API_BASE_URL ?? "";

function formatDate(iso: string | null): string {
  if (!iso) return "未知时间";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString("zh-CN", { hour12: false });
}

export default function App() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [jobs, setJobs] = useState<JobListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize] = useState(15);
  const [platform, setPlatform] = useState<string>("");
  const [keyword, setKeyword] = useState<string>("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<JobDetail | null>(null);
  const [loadingList, setLoadingList] = useState(false);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetch(`${API_BASE}/health`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`Health HTTP ${r.status}`))))
      .then((data: HealthStatus) => setHealth(data))
      .catch((err: Error) => setError(err.message));
  }, []);

  useEffect(() => {
    setLoadingList(true);
    setError(null);
    const params = new URLSearchParams({
      page: String(page),
      page_size: String(pageSize),
    });
    if (platform) params.set("source_platform", platform);
    if (keyword.trim()) params.set("keyword", keyword.trim());

    fetch(`${API_BASE}/api/jobs?${params.toString()}`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`Jobs HTTP ${r.status}`))))
      .then((data: JobListResponse) => {
        setJobs(data.items);
        setTotal(data.total);
        if (data.items.length > 0 && !selectedId) {
          setSelectedId(data.items[0].id);
        }
      })
      .catch((err: Error) => setError(err.message))
      .finally(() => setLoadingList(false));
  }, [page, pageSize, platform, keyword]);

  useEffect(() => {
    if (!selectedId) {
      setDetail(null);
      return;
    }
    setLoadingDetail(true);
    fetch(`${API_BASE}/api/jobs/${selectedId}`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(`Detail HTTP ${r.status}`))))
      .then((data: JobDetail) => setDetail(data))
      .catch((err: Error) => setError(err.message))
      .finally(() => setLoadingDetail(false));
  }, [selectedId]);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  return (
    <div className="min-h-screen flex flex-col">
      <header className="bg-white border-b border-slate-200 px-6 py-3 flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-slate-900">
            JobPilot 真实样本端到端验证页 (Stage 2)
          </h1>
          <p className="text-xs text-slate-500">
            通用多对多数据底座 · 严格保留未抽取 NULL 字段 · PostgreSQL 16 + pgvector
          </p>
        </div>
        <div className="text-xs flex items-center gap-3">
          {health ? (
            <span className="px-2.5 py-1 rounded bg-emerald-50 text-emerald-700 border border-emerald-200">
              DB: {health.database} | pgvector: {health.pgvector_enabled ? "已启用" : "未启用"}
            </span>
          ) : (
            <span className="px-2.5 py-1 rounded bg-amber-50 text-amber-700 border border-amber-200">
              正在检查后端状态...
            </span>
          )}
        </div>
      </header>

      <div className="bg-white border-b border-slate-200 px-6 py-2.5 flex flex-wrap items-center gap-3 text-sm">
        <div className="flex items-center gap-1.5">
          {[
            { label: "全部来源", value: "" },
            { label: "西南大学校招 (swu_cqbys)", value: "swu_cqbys" },
            { label: "V2EX 酷工作 (v2ex_jobs)", value: "v2ex_jobs" },
          ].map((tab) => (
            <button
              key={tab.value}
              type="button"
              onClick={() => {
                setPlatform(tab.value);
                setPage(1);
                setSelectedId(null);
              }}
              className={`px-3 py-1 rounded border text-xs ${
                platform === tab.value
                  ? "bg-slate-900 text-white border-slate-900"
                  : "bg-white text-slate-700 border-slate-300 hover:bg-slate-100"
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <input
          type="text"
          value={keyword}
          onChange={(e) => {
            setKeyword(e.target.value);
            setPage(1);
          }}
          placeholder="按标题关键字过滤..."
          className="border border-slate-300 rounded px-2.5 py-1 text-xs w-56"
        />

        <span className="text-xs text-slate-500 ml-auto">
          共 <strong>{total}</strong> 条记录（第 {page}/{totalPages} 页）
        </span>
      </div>

      {error && (
        <div className="mx-6 mt-3 p-3 rounded bg-red-50 border border-red-200 text-xs text-red-700">
          请求异常：{error}
        </div>
      )}

      <main className="flex-1 grid grid-cols-1 lg:grid-cols-12 gap-4 p-6">
        <section className="lg:col-span-5 bg-white border border-slate-200 rounded flex flex-col">
          <div className="divide-y divide-slate-100 flex-1 overflow-y-auto max-h-[72vh]">
            {loadingList ? (
              <div className="p-6 text-xs text-slate-500">加载列表中...</div>
            ) : jobs.length === 0 ? (
              <div className="p-6 text-xs text-slate-500">暂无匹配记录</div>
            ) : (
              jobs.map((job) => (
                <button
                  key={job.id}
                  type="button"
                  onClick={() => setSelectedId(job.id)}
                  className={`w-full text-left p-3.5 hover:bg-slate-50 transition ${
                    selectedId === job.id ? "bg-slate-100 border-l-4 border-l-slate-900" : ""
                  }`}
                >
                  <div className="font-medium text-sm text-slate-900 line-clamp-2">
                    {job.title}
                  </div>
                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-600">
                    <span className="px-1.5 py-0.5 rounded bg-slate-200 text-slate-800">
                      {job.source_platforms.join(", ") || "unlinked"}
                    </span>
                    <span className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700">
                      {job.source_type}
                    </span>
                    <span className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-700">
                      抽取状态: {job.extraction_status}
                    </span>
                    <span className="ml-auto text-slate-400">
                      {formatDate(job.published_at)}
                    </span>
                  </div>
                </button>
              ))
            )}
          </div>

          <div className="border-t border-slate-200 px-4 py-2.5 flex items-center justify-between text-xs">
            <button
              type="button"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="px-2.5 py-1 border border-slate-300 rounded disabled:opacity-40"
            >
              上一页
            </button>
            <span>
              Page {page} / {totalPages}
            </span>
            <button
              type="button"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              className="px-2.5 py-1 border border-slate-300 rounded disabled:opacity-40"
            >
              下一页
            </button>
          </div>
        </section>

        <section className="lg:col-span-7 bg-white border border-slate-200 rounded p-5 max-h-[78vh] overflow-y-auto">
          {loadingDetail ? (
            <div className="text-xs text-slate-500">正在加载详情...</div>
          ) : !detail ? (
            <div className="text-xs text-slate-500">点击左侧任意记录查看正文详情与关联来源</div>
          ) : (
            <div className="space-y-4">
              <div>
                <h2 className="text-base font-semibold text-slate-900">{detail.title}</h2>
                <div className="mt-2 grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs bg-slate-50 p-3 rounded border border-slate-200">
                  <div>
                    <span className="text-slate-400 block">企业名称</span>
                    <span>{detail.company_name ?? "NULL (待抽取)"}</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">城市</span>
                    <span>{detail.city ?? "NULL (待抽取)"}</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">岗位分类</span>
                    <span>{detail.category ?? "NULL (待抽取)"}</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">原始薪资</span>
                    <span>{detail.salary_raw ?? "NULL (待抽取)"}</span>
                  </div>
                </div>
              </div>

              <div>
                <h3 className="text-xs font-semibold text-slate-700 mb-1.5">
                  关联来源列表 (job_source_links: {detail.sources.length})
                </h3>
                <div className="space-y-1.5">
                  {detail.sources.map((src) => (
                    <div
                      key={src.source_id}
                      className="text-xs p-2.5 rounded border border-slate-200 bg-slate-50 flex flex-wrap items-center justify-between gap-2"
                    >
                      <div>
                        <span className="font-medium text-slate-800">
                          [{src.source_platform} / {src.source_channel}]
                        </span>{" "}
                        <span className="text-slate-500">
                          ext_id={src.external_job_id} | hash={src.content_hash.slice(0, 12)}...
                        </span>
                      </div>
                      <a
                        href={src.url}
                        target="_blank"
                        rel="noreferrer"
                        className="text-blue-600 hover:underline"
                      >
                        查看原始链接 ↗
                      </a>
                    </div>
                  ))}
                </div>
              </div>

              <div>
                <h3 className="text-xs font-semibold text-slate-700 mb-1.5">
                  清洗后正文 (description_clean)
                </h3>
                <pre className="whitespace-pre-wrap break-words text-xs leading-relaxed bg-slate-50 p-4 rounded border border-slate-200 font-sans text-slate-800">
                  {detail.description_clean}
                </pre>
              </div>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
