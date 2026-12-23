/**
 * 职镜 RoleLens 前端类型化 API 请求层（对齐最新后端 FastAPI 路由）。
 * 所有路径、方法与请求/响应类型均以 `frontend/src/types/api.ts` 为唯一契约。
 */
import type {
  AdminAnalyticsOverviewResponse,
  AdminFeedbackListResponse,
  AdminFeedbackReviewResponse,
  AdminInterviewListResponse,
  AdminInterviewReviewResponse,
  AdminPendingSummary,
  AdminReviewDecisionRequest,
  AdminStatusFilter,
  AnalyticsRangeDays,
  AuthLoginRequest,
  AuthMeResponse,
  AuthRegisterRequest,
  AuthTokenResponse,
  CompanyDetailResponse,
  CreditsPolicyResponse,
  FavoritesResponse,
  FeedbackRequest,
  FeedbackResponse,
  HealthStatus,
  InterviewHubOverviewResponse,
  InterviewQuestionCreateRequest,
  InterviewQuestionCreateResponse,
  InterviewSearchResponse,
  JobDetail,
  JobListResponse,
  LoginCodeRequest,
  MatchEvidenceDetail,
  MessageResponse,
  ProductFeedbackCreateRequest,
  ProductFeedbackItem,
  ProductFeedbackListResponse,
  RecommendationRequest,
  RecommendationResponse,
  ResetPasswordRequest,
  ResumeDeleteResponse,
  ResumeDetail,
  ResumeListResponse,
  ResumePatchRequest,
  ResumeTextUploadRequest,
  SendCodeRequest,
  SendCodeResponse,
  SessionStateResponse,
  SkillGapResponse,
  SourceWaterlineResponse,
  UserProfile,
  UserProfilePatchRequest,
} from "../types/api";
import { clearAuthToken, loadAuthToken, saveAuthToken } from "./storage";

const API_BASE: string = import.meta.env.VITE_API_BASE_URL ?? "";

let onUnauthorizedCallback: (() => void) | null = null;

export function setUnauthorizedHandler(fn: (() => void) | null): void {
  onUnauthorizedCallback = fn;
}

export function notifyUnauthorized(): void {
  clearAuthToken();
  onUnauthorizedCallback?.();
}

export class ApiError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown) {
    super(typeof detail === "string" ? detail : `HTTP ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

/**
 * 将登录/注册场景的后端错误（字符串、校验数组或网络中断）转换为清晰可读的中文提示。
 */
export function formatAuthError(err: unknown, mode: "login" | "register"): string {
  if (err instanceof ApiError) {
    // 优先展示后端显式返回的业务 detail 字符串（如 SMTP 失败原因、限流提示等）
    if (typeof err.detail === "string" && err.detail.trim()) {
      return err.detail.trim();
    }

    if (
      err.detail &&
      typeof err.detail === "object" &&
      "message" in err.detail &&
      typeof (err.detail as { message?: unknown }).message === "string"
    ) {
      const msg = (err.detail as { message: string }).message.trim();
      if (msg) return msg;
    }

    if (Array.isArray(err.detail) && err.detail.length > 0) {
      const first = err.detail[0] as {
        loc?: unknown[];
        type?: string;
        msg?: string;
        ctx?: { min_length?: number; max_length?: number };
      };
      const field = Array.isArray(first.loc)
        ? String(first.loc[first.loc.length - 1] ?? "")
        : "";
      if (field === "password") {
        if (first.type === "string_too_short") {
          const minLen = first.ctx?.min_length ?? 6;
          return `密码长度需至少 ${minLen} 位字符。`;
        }
        if (first.type === "string_too_long") {
          return "密码长度超出允许范围，请适当缩短。";
        }
        return "请输入有效的密码。";
      }
      if (field === "email") {
        return "请输入有效的邮箱地址。";
      }
      if (field === "nickname") {
        return "昵称长度超出限制，请精简后重试。";
      }
      return "输入信息格式有误，请检查邮箱与密码后重试。";
    }

    // 仅当 status === 0（真正无法建立网络连接/DNS 失败）才提示后端未启动
    if (err.status === 0) {
      return "服务器连接异常，请确认后端服务已启动后重试。";
    }

    if (err.status === 504 || err.status === 408) {
      return "请求超时，请稍后重试。";
    }

    if (err.status === 502) {
      return "网关服务响应异常，请稍后重试。";
    }

    if (err.status === 503) {
      return "邮件或验证服务暂时不可用，请稍后重试。";
    }

    if (err.status >= 500) {
      return "服务处理异常，请稍后重试。";
    }
  }

  return mode === "login"
    ? "登录失败，请检查邮箱和密码后重试。"
    : "注册失败，请检查输入信息后重试。";
}

type Query = Record<string, string | number | boolean | null | undefined>;

function buildUrl(path: string, query?: Query): string {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query ?? {})) {
    if (v !== null && v !== undefined && v !== "") params.set(k, String(v));
  }
  const qs = params.toString();
  return `${API_BASE}${path}${qs ? `?${qs}` : ""}`;
}

const AUTH_NO_REFRESH_PATHS = new Set<string>([
  "/api/auth/login",
  "/api/auth/login-code",
  "/api/auth/register",
  "/api/auth/send-code",
  "/api/auth/reset-password",
  "/api/auth/refresh",
  "/api/auth/logout",
]);

const REQUEST_TIMEOUT = 15_000;
const PROCESSING_TIMEOUT = 60_000;

async function fetchJson<T>(url: string, init: RequestInit, timeoutMs: number): Promise<T> {
  const controller = new AbortController();
  const cancel = () => controller.abort();
  if (init.signal?.aborted) cancel();
  init.signal?.addEventListener("abort", cancel, { once: true });
  const timer = window.setTimeout(cancel, timeoutMs);
  try {
    const resp = await fetch(url, { ...init, signal: controller.signal });
    if (!resp.ok) {
      const error = await resp.json().catch(() => null);
      throw new ApiError(resp.status, error?.detail ?? null);
    }
    return (await resp.json()) as T;
  } catch (err) {
    if (init.signal?.aborted || err instanceof ApiError) throw err;
    if (controller.signal.aborted || (err instanceof DOMException && err.name === "TimeoutError")) {
      throw new ApiError(504, "请求超时，请稍后重试。");
    }
    if (err instanceof SyntaxError) throw new ApiError(502, "服务器响应异常，请稍后重试。");
    throw new ApiError(0, "无法连接到服务器，请检查网络后重试。");
  } finally {
    window.clearTimeout(timer);
    init.signal?.removeEventListener("abort", cancel);
  }
}

let inFlightRefreshPromise: Promise<AuthTokenResponse | null> | null = null;

/**
 * Single-flight silent session refresh backed by the `HttpOnly` Refresh Token cookie.
 * Concurrent 401 responses share one `/api/auth/refresh` request to avoid rotation races.
 */
export function refreshSessionSingleFlight(): Promise<AuthTokenResponse | null> {
  if (inFlightRefreshPromise) return inFlightRefreshPromise;
  inFlightRefreshPromise = (async () => {
    try {
      const data = await fetchJson<AuthTokenResponse>(
        `${API_BASE}/api/auth/refresh`,
        { method: "POST", credentials: "include" },
        REQUEST_TIMEOUT,
      );
      if (!data?.access_token) return null;
      saveAuthToken(data.access_token);
      return data;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return null;
      throw err;
    } finally {
      inFlightRefreshPromise = null;
    }
  })();
  return inFlightRefreshPromise;
}

async function request<T>(
  method: "GET" | "POST" | "PATCH" | "DELETE",
  path: string,
  options: {
    query?: Query;
    json?: unknown;
    form?: FormData;
    signal?: AbortSignal;
    _retried?: boolean;
  } = {},
): Promise<T> {
  const headers: Record<string, string> = {};
  const token = loadAuthToken();
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  let body: BodyInit | undefined;
  if (options.form) {
    body = options.form;
  } else if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.json);
  }
  const processing = path === "/api/recommendations" ||
    (path.startsWith("/api/resumes/") && (method === "POST" || method === "PATCH"));
  try {
    return await fetchJson<T>(
      buildUrl(path, options.query),
      { method, headers, body, credentials: "include", signal: options.signal },
      processing ? PROCESSING_TIMEOUT : REQUEST_TIMEOUT,
    );
  } catch (err) {
    if (err instanceof ApiError && err.status === 401 && !AUTH_NO_REFRESH_PATHS.has(path)) {
      if (!options._retried && await refreshSessionSingleFlight()) {
        return request<T>(method, path, { ...options, _retried: true });
      }
      notifyUnauthorized();
    }
    throw err;
  }
}

export interface ListJobsParams {
  page?: number;
  page_size?: number;
  source_platform?: string | null;
  source_type?: string | null;
  category?: string | null;
  keyword?: string | null;
  /** 3 / 7 / 14 / 30；不传表示全部 */
  published_within_days?: number | null;
}

export const api = {
  health: () => request<HealthStatus>("GET", "/health"),

  // Auth (JWT + SMTP email verification + Refresh Token rotation)
  sendCode: (req: SendCodeRequest) =>
    request<SendCodeResponse>("POST", "/api/auth/send-code", { json: req }),
  register: (req: AuthRegisterRequest) =>
    request<AuthTokenResponse>("POST", "/api/auth/register", { json: req }),
  login: (req: AuthLoginRequest) =>
    request<AuthTokenResponse>("POST", "/api/auth/login", { json: req }),
  loginWithCode: (req: LoginCodeRequest) =>
    request<AuthTokenResponse>("POST", "/api/auth/login-code", { json: req }),
  resetPassword: (req: ResetPasswordRequest) =>
    request<MessageResponse>("POST", "/api/auth/reset-password", { json: req }),
  refresh: () => refreshSessionSingleFlight(),
  logout: () => request<MessageResponse>("POST", "/api/auth/logout"),
  authMe: () => request<AuthMeResponse>("GET", "/api/auth/me"),

  // Jobs（普通列表绝不触发 Reranker）
  listJobs: (params: ListJobsParams = {}, signal?: AbortSignal) =>
    request<JobListResponse>("GET", "/api/jobs", { query: { ...params }, signal }),
  getJob: (jobId: string) => request<JobDetail>("GET", `/api/jobs/${jobId}`),

  // Resumes（多版本管理）
  listResumes: () => request<ResumeListResponse>("GET", "/api/resumes"),
  uploadResume: (
    file: File,
    fields: { major?: string; graduation_cohort?: string; version_label?: string } = {},
  ) => {
    const form = new FormData();
    form.append("file", file);
    for (const [k, v] of Object.entries(fields)) {
      if (v) form.append(k, v);
    }
    return request<ResumeDetail>("POST", "/api/resumes/upload", { form });
  },
  uploadResumeText: (body: ResumeTextUploadRequest) =>
    request<ResumeDetail>("POST", "/api/resumes/upload-text", { json: body }),
  getResume: (resumeId: string, signal?: AbortSignal) =>
    request<ResumeDetail>("GET", `/api/resumes/${resumeId}`, { signal }),
  patchResume: (resumeId: string, patch: ResumePatchRequest) =>
    request<ResumeDetail>("PATCH", `/api/resumes/${resumeId}`, { json: patch }),
  activateResume: (resumeId: string) =>
    request<ResumeDetail>("POST", `/api/resumes/${resumeId}/activate`),
  reparseResume: (resumeId: string) =>
    request<ResumeDetail>("POST", `/api/resumes/${resumeId}/reparse`),
  deleteResume: (resumeId: string) =>
    request<ResumeDeleteResponse>("DELETE", `/api/resumes/${resumeId}`),

  // Profile
  getProfile: () => request<UserProfile>("GET", "/api/profile"),
  patchProfile: (patch: UserProfilePatchRequest) =>
    request<UserProfile>("PATCH", "/api/profile", { json: patch }),
  completeOnboarding: (patch?: UserProfilePatchRequest) =>
    request<UserProfile>("POST", "/api/profile/onboarding/complete", {
      json: patch ?? {},
    }),

  // Recommendations & evidence
  recommend: (req: RecommendationRequest, signal?: AbortSignal) =>
    request<RecommendationResponse>("POST", "/api/recommendations", { json: req, signal }),
  getEvidence: (jobId: string, resumeId: string) =>
    request<MatchEvidenceDetail>("GET", `/api/recommendations/${jobId}/evidence`, {
      query: { resume_id: resumeId },
    }),

  // Job feedback & favorites
  submitFeedback: (req: FeedbackRequest) =>
    request<FeedbackResponse>("POST", "/api/feedback", { json: req }),
  listFavorites: (signal?: AbortSignal) => request<FavoritesResponse>("GET", "/api/favorites", { signal }),
  removeFavorite: (jobId: string) =>
    request<{ job_id: string; removed: boolean; remaining_favorites: number }>(
      "DELETE",
      `/api/favorites/${jobId}`,
    ),

  // Meta
  getWaterline: () => request<SourceWaterlineResponse>("GET", "/api/meta/waterline"),
  getCreditsPolicy: () =>
    request<CreditsPolicyResponse>("GET", "/api/meta/credits-policy"),

  // Companies & interview questions
  getInterviewOverview: (signal?: AbortSignal) =>
    request<InterviewHubOverviewResponse>("GET", "/api/companies/interviews/overview", { signal }),
  searchInterviewHub: (q: string) =>
    request<InterviewSearchResponse>("GET", "/api/companies/interviews/search", { query: { q } }),
  getCompanyDetail: (name: string, signal?: AbortSignal) =>
    request<CompanyDetailResponse>("GET", "/api/companies/detail", { query: { name }, signal }),
  shareInterviewQuestion: (req: InterviewQuestionCreateRequest) =>
    request<InterviewQuestionCreateResponse>("POST", "/api/companies/questions", { json: req }),

  // Product support feedback
  submitSupportFeedback: (req: ProductFeedbackCreateRequest) =>
    request<ProductFeedbackItem>("POST", "/api/support-feedback", { json: req }),
  listMySupportFeedback: () =>
    request<ProductFeedbackListResponse>("GET", "/api/support-feedback/mine"),

  // Copilot helpers
  getSkillGap: (resumeId?: string | null) =>
    request<SkillGapResponse>("GET", "/api/copilot/skill-gap", {
      query: { resume_id: resumeId ?? undefined },
    }),
  getCopilotSession: (sessionId: string) =>
    request<SessionStateResponse>("GET", `/api/copilot/sessions/${sessionId}`),

  // Admin review workbench
  getAdminPendingSummary: () =>
    request<AdminPendingSummary>("GET", "/api/admin/pending-summary"),
  listAdminFeedbacks: (status: AdminStatusFilter = "pending") =>
    request<AdminFeedbackListResponse>("GET", "/api/admin/feedbacks", {
      query: { status },
    }),
  reviewAdminFeedback: (feedbackId: string, body: AdminReviewDecisionRequest) =>
    request<AdminFeedbackReviewResponse>(
      "POST",
      `/api/admin/feedbacks/${feedbackId}/review`,
      { json: body },
    ),
  listAdminInterviewSubmissions: (status: AdminStatusFilter = "pending") =>
    request<AdminInterviewListResponse>("GET", "/api/admin/interview-submissions", {
      query: { status },
    }),
  reviewAdminInterviewSubmission: (
    submissionId: string,
    body: AdminReviewDecisionRequest,
  ) =>
    request<AdminInterviewReviewResponse>(
      "POST",
      `/api/admin/interview-submissions/${submissionId}/review`,
      { json: body },
    ),

  // Admin operational analytics
  adminAnalyticsOverview: (days: AnalyticsRangeDays = 14) =>
    request<AdminAnalyticsOverviewResponse>("GET", "/api/admin/analytics/overview", {
      query: { days },
    }),
};

/**
 * Silent fire-and-forget page view beacon.
 * NEVER throws, NEVER triggers `notifyUnauthorized()`, and NEVER shows user-facing errors.
 */
export function trackPageViewSilent(visitorId: string, path: string): void {
  try {
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
    };
    const token = loadAuthToken();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    void fetch(`${API_BASE}/api/analytics/pageview`, {
      method: "POST",
      headers,
      body: JSON.stringify({ visitor_id: visitorId, path }),
      keepalive: true,
    }).catch(() => {
      // Silently swallow network errors
    });
  } catch {
    // Silently swallow runtime errors
  }
}
