import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import {
  AlertTriangle,
  Briefcase,
  Check,
  ChevronDown,
  Copy,
  Mail,
  MessageSquare,
  RotateCcw,
  Send,
  ShieldCheck,
  Sparkles,
  Square,
  Target,
  X,
} from "lucide-react";

import type {
  CopilotActionType,
  CopilotCardPayload,
  CopilotChatRequest,
  CopilotErrorEvent,
  CoverLetterCardPayload,
  InterviewSprintCardPayload,
  JobDiagnoseCardPayload,
  MockInterviewCardPayload,
  QuestionStarCardPayload,
  QuotaEventPayload,
  ResumeDiffCardPayload,
  SearchContextPatch,
  SearchResultCardPayload,
  SkillGapCardPayload,
  UserProfile,
  ZeroResultCardPayload,
} from "@/types/api";
import { streamCopilotChat } from "@/api/copilot";
import { api } from "@/lib/api";
import { EASE_OUT_EXPO, SPRING_DRAWER } from "@/lib/motion";
import {
  clearMailDraft,
  loadMailDraft,
  MAILTO_SAFE_MAX_LENGTH,
  rehydratePlaceholders,
  resolveDeliveryContact,
  sanitizeBeforeAiPolish,
  saveMailDraft,
} from "@/lib/storage";
import { BrandLogo } from "@/components/BrandLogo";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";

export interface CopilotContext {
  actionType?: CopilotActionType;
  companyName?: string;
  jobId?: string;
  jobTitle?: string;
  resumeId?: string | null;
  questionId?: string;
  questionText?: string;
  searchPatch?: SearchContextPatch;
  initialPrompt?: string;
  autoSend?: boolean;
  triggerKey?: number;
}

type CopilotMessage =
  | { id: string; role: "user"; text: string }
  | {
      id: string;
      role: "mock_intro";
      questionText: string;
      companyName?: string | null;
    }
  | {
      id: string;
      role: "assistant";
      actionType: CopilotActionType;
      boundJobId?: string | null;
      statusText: string;
      streaming: boolean;
      text: string;
      card: CopilotCardPayload | null;
      error: CopilotErrorEvent | null;
      retryReq?: CopilotChatRequest;
    };

const PLACEHOLDER_COMPANIES = new Set([
  "",
  "目标公司",
  "公开招聘信息",
  "未知公司",
  "招聘单位",
]);

function normalizeValidCompany(raw?: string | null): string | null {
  const trimmed = (raw ?? "").trim();
  if (!trimmed || PLACEHOLDER_COMPANIES.has(trimmed)) return null;
  return trimmed;
}

export interface CopilotDrawerProps {
  open: boolean;
  context: CopilotContext;
  activeResumeId: string | null;
  activeResumeLabel?: string;
  profile: UserProfile | null;
  onClose: () => void;
  onApplied?: (jobId: string) => void;
  onQuotaUpdated: (quota: QuotaEventPayload) => void;
  onApplySearchFilterPatch: (patch: SearchContextPatch) => void;
  onOpenJobEvidence: (jobId: string) => void;
  onOpenShareQuestion: (companyName?: string) => void;
  onOpenFeedback: () => void;
  onOpenCreditsInfo?: () => void;
  onInsufficientCredits?: () => void;
}

const RISK_BADGE: Record<"high" | "medium" | "low", { label: string; cls: string }> = {
  high: { label: "高风险必考", cls: "bg-red-50 text-red-700 border-red-200" },
  medium: { label: "高频关注", cls: "bg-amber-50 text-amber-700 border-amber-200" },
  low: { label: "基础巩固", cls: "bg-slate-100 text-slate-600 border-slate-200" },
};

function CoverLetterEditorCard({
  card,
  jobId,
  profile,
  onApplied,
  onPolishRequest,
}: {
  card: CoverLetterCardPayload;
  jobId: string;
  profile: UserProfile | null;
  onApplied?: (jobId: string) => void;
  onPolishRequest: (sanitizedDraft: string) => void;
}) {
  const { toast } = useToast();
  const contact = useMemo(() => resolveDeliveryContact(profile), [profile]);

  // Local re-hydration strictly inside browser before rendering / copying
  const rehydratedSubject = useMemo(
    () => rehydratePlaceholders(card.subject_template, contact),
    [card.subject_template, contact],
  );
  const rehydratedBody = useMemo(
    () => rehydratePlaceholders(card.body, contact),
    [card.body, contact],
  );

  const [to, setTo] = useState(
    () => card.recipient_email ?? loadMailDraft(jobId, profile?.id)?.to ?? "",
  );
  const [subject, setSubject] = useState(() =>
    card.is_polished
      ? rehydratedSubject
      : (loadMailDraft(jobId, profile?.id)?.subject ?? rehydratedSubject),
  );
  const [body, setBody] = useState(() =>
    card.is_polished
      ? rehydratedBody
      : (loadMailDraft(jobId, profile?.id)?.body ?? rehydratedBody),
  );
  const [copied, setCopied] = useState(false);
  const [applied, setApplied] = useState(false);
  const hasUserEditedRef = useRef(false);

  // Sync newly generated / re-polished card content cleanly
  useEffect(() => {
    hasUserEditedRef.current = false;
    setSubject(rehydratedSubject);
    setBody(rehydratedBody);
    if (card.recipient_email) {
      setTo(card.recipient_email);
    }
  }, [rehydratedSubject, rehydratedBody, card.recipient_email]);

  // Try fetching extracted HR email from the bound job detail once if card payload lacks one
  useEffect(() => {
    if (card.recipient_email || to.trim() || !jobId || jobId === "general") return;
    let cancelled = false;
    api
      .getJob(jobId)
      .then((d) => {
        if (cancelled) return;
        const firstEmail = d.apply_channels.apply_emails[0];
        if (firstEmail) setTo(firstEmail);
      })
      .catch(() => {
        // Non-blocking
      });
    return () => {
      cancelled = true;
    };
  }, [card.recipient_email, jobId, to]);

  // Debounced localStorage autosave only after explicit user edits (scoped per user & job)
  useEffect(() => {
    if (!jobId || jobId === "general" || !hasUserEditedRef.current) return;
    const t = window.setTimeout(() => {
      saveMailDraft(jobId, { to, subject, body }, profile?.id);
    }, 450);
    return () => window.clearTimeout(t);
  }, [jobId, to, subject, body, profile?.id]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(body);
      setCopied(true);
      toast({ title: "已复制完整自荐信正文", variant: "success" });
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      toast({ title: "复制失败，请手动复制", variant: "warning" });
    }
  };

  const handleMailto = async () => {
    const encSubject = encodeURIComponent(subject);
    const encBody = encodeURIComponent(body);
    const full = `mailto:${to.trim()}?subject=${encSubject}&body=${encBody}`;
    if (full.length > MAILTO_SAFE_MAX_LENGTH) {
      try {
        await navigator.clipboard.writeText(body);
      } catch {
        // Ignore
      }
      toast({
        title: "正文较长，已自动复制到剪贴板",
        description: "已带入收件人与主题唤起本机邮箱，粘贴即可发送。",
        variant: "warning",
      });
      window.location.href = `mailto:${to.trim()}?subject=${encSubject}`;
      return;
    }
    window.location.href = full;
  };

  const handleRestore = () => {
    if (jobId) clearMailDraft(jobId, profile?.id);
    setSubject(rehydratedSubject);
    setBody(rehydratedBody);
    toast({ title: "已恢复 AI 初稿", variant: "default" });
  };

  const handlePolish = () => {
    // Strictly reverse-replace real contact info back to placeholders before sending
    const sanitized = sanitizeBeforeAiPolish(body, contact);
    onPolishRequest(sanitized);
  };

  const handleMarkApplied = async () => {
    if (!jobId || jobId === "general") {
      toast({ title: "请先关联具体岗位后再标记投递", variant: "warning" });
      return;
    }
    try {
      await api.submitFeedback({ job_id: jobId, action: "applied" });
      setApplied(true);
      onApplied?.(jobId);
      toast({ title: "已标记为已投递", variant: "success" });
    } catch {
      toast({ title: "标记失败，请稍后重试", variant: "error" });
    }
  };

  return (
    <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-sm font-bold text-slate-900">
            HR 自荐信与投递邮件
          </span>
          <span className="px-2 py-0.5 rounded-full bg-mint-50 text-ink-800 text-[10px] font-bold">
            {card.is_polished ? "已完成润色 · 本地回填" : "本地已回填名片"}
          </span>
        </div>
        <div className="flex items-center gap-1.5">
          <span className="px-2 py-0.5 rounded-full bg-[#F7F8FA] border border-[#E5E7EB] text-[10px] text-slate-500">
            可自由编辑
          </span>
          <button
            type="button"
            onClick={handleRestore}
            className="inline-flex items-center gap-1 px-2 py-1 rounded-lg bg-white border border-[#E5E7EB] text-[11px] text-slate-700 hover:bg-slate-50"
          >
            <RotateCcw className="h-3 w-3" />
            <span>恢复 AI 初稿</span>
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-12 gap-2">
        <div className="sm:col-span-5 flex flex-col gap-1">
          <label className="text-[11px] text-slate-500">收件人邮箱</label>
          <Input
            value={to}
            onChange={(e) => {
              hasUserEditedRef.current = true;
              setTo(e.target.value);
            }}
            placeholder="hr@company.com"
            className="h-8 text-xs bg-[#F7F8FA]"
          />
        </div>
        <div className="sm:col-span-7 flex flex-col gap-1">
          <label className="text-[11px] text-slate-500">邮件主题</label>
          <Input
            value={subject}
            onChange={(e) => {
              hasUserEditedRef.current = true;
              setSubject(e.target.value);
            }}
            className="h-8 text-xs bg-[#F7F8FA]"
          />
        </div>
      </div>

      <div className="flex flex-col gap-1">
        <div className="flex items-center justify-between text-[11px] text-slate-500">
          <label>自荐信正文</label>
          <span>{body.length} 字 · 本地草稿已自动保存</span>
        </div>
        <Textarea
          value={body}
          onChange={(e) => {
            hasUserEditedRef.current = true;
            setBody(e.target.value);
          }}
          rows={6}
          className="text-xs leading-relaxed"
        />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[#E5E7EB]">
        <button
          type="button"
          onClick={handlePolish}
          className="text-[11px] font-medium text-emerald-700 hover:underline inline-flex items-center gap-1"
        >
          <Sparkles className="h-3 w-3" />
          <span>再次 AI 润色（已自动隐藏联系方式）</span>
        </button>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            onClick={() => void handleCopy()}
            className="h-8 px-3 text-xs active:scale-[0.98]"
          >
            {copied ? (
              <>
                <Check className="h-3 w-3" />
                <span>已复制</span>
              </>
            ) : (
              <>
                <Copy className="h-3 w-3" />
                <span>复制完整正文</span>
              </>
            )}
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={() => void handleMailto()}
            className="h-8 px-3 text-xs active:scale-[0.98]"
          >
            <Mail className="h-3 w-3" />
            <span>唤起本机邮箱</span>
          </Button>
          <Button
            variant="dark"
            size="sm"
            disabled={applied}
            onClick={() => void handleMarkApplied()}
            className="h-8 px-3 text-xs active:scale-[0.98]"
          >
            <Check className="h-3 w-3" />
            <span>{applied ? "已投递" : "标记为已投递"}</span>
          </Button>
        </div>
      </div>
    </div>
  );
}

function InterviewSprintCard({ card }: { card: InterviewSprintCardPayload }) {
  const [openIdx, setOpenIdx] = useState<number | null>(0);
  return (
    <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Target className="h-4 w-4 text-emerald-600" />
          <span className="text-sm font-bold text-slate-900">
            {card.company_name} · Top {card.items.length} 必考突击包
          </span>
        </div>
        <span className="px-2 py-0.5 rounded-full bg-[#F7F8FA] border border-[#E5E7EB] text-[10px] text-slate-500">
          参考 {card.question_count_used} 道站内面经
        </span>
      </div>

      <div className="flex flex-col gap-2">
        {card.items.map((item, idx) => {
          const isOpen = openIdx === idx;
          const badge = RISK_BADGE[item.risk_level] ?? RISK_BADGE.medium;
          return (
            <div
              key={`${item.rank}-${item.topic}`}
              className="rounded-xl border border-[#E5E7EB] bg-[#F7F8FA]/70 overflow-hidden"
            >
              <button
                type="button"
                onClick={() => setOpenIdx(isOpen ? null : idx)}
                className="w-full px-3.5 py-2.5 flex items-center justify-between gap-2 text-left hover:bg-slate-100/70 transition-colors"
              >
                <div className="flex items-center gap-2 min-w-0">
                  <span className="w-5 h-5 rounded-md bg-ink-900 text-white text-[10px] font-bold flex items-center justify-center shrink-0">
                    {item.rank}
                  </span>
                  <span className="font-semibold text-slate-800 truncate">
                    {item.topic}
                  </span>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <span
                    className={cn(
                      "px-2 py-0.5 rounded-full border text-[10px] font-medium",
                      badge.cls,
                    )}
                  >
                    {badge.label}
                  </span>
                  <ChevronDown
                    className={cn(
                      "h-3.5 w-3.5 text-slate-400 transition-transform",
                      isOpen && "rotate-180",
                    )}
                  />
                </div>
              </button>
              <AnimatePresence initial={false}>
                {isOpen && (
                  <motion.div
                    initial={{ height: 0, opacity: 0 }}
                    animate={{ height: "auto", opacity: 1 }}
                    exit={{ height: 0, opacity: 0 }}
                    transition={{ duration: 0.2, ease: EASE_OUT_EXPO }}
                    className="overflow-hidden"
                  >
                    <div className="px-3.5 pb-3 pt-2 border-t border-[#E5E7EB]/60 flex flex-col gap-1.5 text-slate-600 leading-relaxed">
                      {item.source_hint && (
                        <div>
                          <span className="font-semibold text-slate-700">考察依据：</span>
                          {item.source_hint}
                        </div>
                      )}
                      {item.prep_action && (
                        <div>
                          <span className="font-semibold text-emerald-700">备考建议：</span>
                          {item.prep_action}
                        </div>
                      )}
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function CopilotDrawer({
  open,
  context,
  activeResumeId,
  activeResumeLabel,
  profile,
  onClose,
  onApplied,
  onQuotaUpdated,
  onApplySearchFilterPatch,
  onOpenJobEvidence,
  onOpenShareQuestion,
  onOpenFeedback,
  onOpenCreditsInfo,
  onInsufficientCredits,
}: CopilotDrawerProps) {
  const { toast } = useToast();
  const reduced = useReducedMotion();
  const listEndRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const lastTriggerKeyRef = useRef<number | undefined>(undefined);
  const activeJobKeyRef = useRef<string | null | undefined>(undefined);

  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<CopilotMessage[]>([]);
  const [inputValue, setInputValue] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [copiedDiffKey, setCopiedDiffKey] = useState<string | null>(null);
  const [activeMockState, setActiveMockState] = useState<{
    questionText: string;
    questionId?: string | null;
    companyName?: string | null;
    round: number;
    maxRounds: number;
    completed: boolean;
  } | null>(null);

  const isUnlimited =
    profile?.role === "admin" || Boolean(profile?.is_unlimited);
  const freeDailyRemaining = profile?.free_daily_advanced_remaining ?? 1;
  const credits = profile?.credits ?? 10;
  const effectiveResumeId = context.resumeId ?? activeResumeId ?? null;

  const stopStreaming = useCallback(() => {
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    setStreaming(false);
    setMessages((prev) =>
      prev.map((m) =>
        m.role === "assistant" && m.streaming
          ? { ...m, streaming: false, statusText: m.text ? "已停止生成" : "已取消本次回复" }
          : m,
      ),
    );
  }, []);

  // Wait for the initial StrictMode cleanup before starting a billable auto-send.
  const [ready, setReady] = useState(false);
  useEffect(() => {
    setReady(true);
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    listEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, streaming]);

  const enterMockInterviewMode = useCallback(
    (opts: {
      questionText: string;
      questionId?: string | null;
      companyName?: string | null;
      clearMessages?: boolean;
    }) => {
      if (abortRef.current) {
        abortRef.current.abort();
        abortRef.current = null;
      }
      setStreaming(false);
      setSessionId(null);
      setInputValue("");
      setActiveMockState({
        questionText: opts.questionText,
        questionId: opts.questionId ?? null,
        companyName: normalizeValidCompany(opts.companyName),
        round: 0,
        maxRounds: 3,
        completed: false,
      });
      const introMsg: CopilotMessage = {
        id: `mock-intro-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`,
        role: "mock_intro",
        questionText: opts.questionText,
        companyName: normalizeValidCompany(opts.companyName),
      };
      setMessages((prev) => (opts.clearMessages ? [introMsg] : [...prev, introMsg]));
      window.setTimeout(() => {
        inputRef.current?.focus();
      }, 60);
    },
    [],
  );

  const exitMockInterviewMode = useCallback(() => {
    setActiveMockState(null);
    setSessionId(null);
    toast({
      title: "已退出模拟追问",
      description: "已切回普通自由问答模式。",
      variant: "default",
    });
  }, [toast]);

  const sendCopilotRequest = useCallback(
    async (
      req: CopilotChatRequest,
      displayUserText: string,
      options?: { skipUserBubble?: boolean; forceNewSession?: boolean },
    ) => {
      // Pre-flight local balance check so users immediately see the friendly interception modal
      if (!isUnlimited) {
        const isMockFollowup =
          req.action_type === "mock_interview" &&
          !req.reset_mock &&
          Boolean(activeMockState && !activeMockState.completed && activeMockState.round > 0);
        const isAdv =
          req.action_type === "tailor_resume" ||
          req.action_type === "interview_sprint" ||
          req.action_type === "cover_letter";
        let neededCredits = 1;
        if (isMockFollowup) {
          neededCredits = 0;
        } else if (isAdv && freeDailyRemaining > 0) {
          neededCredits = 0;
        } else if (
          req.action_type === "tailor_resume" ||
          req.action_type === "interview_sprint"
        ) {
          neededCredits = 2;
        }
        if (neededCredits > 0 && credits < neededCredits) {
          onInsufficientCredits?.();
          return;
        }
      }

      // Cancel any prior in-flight stream cleanly
      if (abortRef.current) {
        abortRef.current.abort();
      }
      const controller = new AbortController();
      abortRef.current = controller;

      const assistantId = `a-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`;
      const newMessages: CopilotMessage[] = [];
      if (!options?.skipUserBubble && displayUserText.trim()) {
        newMessages.push({
          id: `u-${Date.now()}`,
          role: "user",
          text: displayUserText.trim(),
        });
      }
      newMessages.push({
        id: assistantId,
        role: "assistant",
        actionType: req.action_type,
        boundJobId: req.job_id ?? null,
        statusText: "正在连接求职副驾驶…",
        streaming: true,
        text: "",
        card: null,
        error: null,
        retryReq: req,
      });

      setMessages((prev) =>
        options?.forceNewSession ? newMessages : [...prev, ...newMessages],
      );
      setStreaming(true);

      const payload: CopilotChatRequest = {
        ...req,
        session_id: options?.forceNewSession
          ? (req.session_id ?? null)
          : (req.session_id ?? sessionId),
      };

      await streamCopilotChat(
        payload,
        {
          onStatus: (ev) => {
            if (ev.session_id) setSessionId(ev.session_id);
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId && m.role === "assistant"
                  ? { ...m, statusText: ev.message }
                  : m,
              ),
            );
          },
          onDelta: (ev) => {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId && m.role === "assistant"
                  ? { ...m, text: m.text + ev.text }
                  : m,
              ),
            );
          },
          onCard: (card) => {
            if (card.card_type === "mock_interview") {
              setActiveMockState((prev) => ({
                questionText: prev?.questionText ?? "",
                questionId: prev?.questionId ?? null,
                companyName: prev?.companyName ?? null,
                round: card.round,
                maxRounds: card.max_rounds,
                completed: card.is_final || card.already_completed,
              }));
            }
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId && m.role === "assistant" ? { ...m, card } : m,
              ),
            );
          },
          onQuota: (quota) => {
            onQuotaUpdated(quota);
            if (quota.used_credit_rollover && quota.notice) {
              toast({
                title: quota.notice,
                description: `当前剩余 ${quota.credits} 点。`,
                variant: "warning",
              });
            } else if (quota.used_free_daily_quota) {
              toast({
                title: "已使用今日免费高级体验（未扣除点数）",
                description: `当前剩余 ${quota.credits} 点，明日 00:00 刷新免费次数。`,
                variant: "success",
              });
            }
          },
          onDone: (ev) => {
            if (ev.session_id) setSessionId(ev.session_id);
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId && m.role === "assistant"
                  ? { ...m, streaming: false, statusText: "已完成分析" }
                  : m,
              ),
            );
          },
          onError: (err) => {
            const isCreditsExhausted =
              err.error_code === "INSUFFICIENT_CREDITS" ||
              err.status === 402 ||
              (err.code === "quota_exceeded" && err.reason === "insufficient_credits");
            if (isCreditsExhausted && onInsufficientCredits) {
              setMessages((prev) => prev.filter((m) => m.id !== assistantId));
              onInsufficientCredits();
              return;
            }
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId && m.role === "assistant"
                  ? {
                      ...m,
                      streaming: false,
                      statusText:
                        err.code === "quota_exceeded" ? "额度提示" : "暂时未能完成",
                      error: err,
                    }
                  : m,
              ),
            );
          },
        },
        controller.signal,
      );

      if (abortRef.current === controller) {
        abortRef.current = null;
        setStreaming(false);
      }
    },
    [
      sessionId,
      onQuotaUpdated,
      toast,
      isUnlimited,
      activeMockState,
      freeDailyRemaining,
      credits,
      onInsufficientCredits,
    ],
  );

  // React to embedded page trigger clicks and isolate job switches cleanly
  useEffect(() => {
    if (!open || !ready) return;
    const nextJobKey = context.jobId ?? null;
    const prevJobKey = activeJobKeyRef.current;
    const jobChanged =
      prevJobKey !== undefined &&
      nextJobKey !== prevJobKey &&
      Boolean(nextJobKey);
    activeJobKeyRef.current = nextJobKey;

    if (jobChanged) {
      if (abortRef.current) {
        abortRef.current.abort();
        abortRef.current = null;
      }
      setStreaming(false);
      setSessionId(null);
      setActiveMockState(null);
      setMessages([]);
    }

    if (
      context.triggerKey !== undefined &&
      context.triggerKey === lastTriggerKeyRef.current
    ) {
      return;
    }
    lastTriggerKeyRef.current = context.triggerKey;

    // Mock interview entry MUST show the interviewer intro card locally WITHOUT calling LLM!
    if (context.actionType === "mock_interview") {
      enterMockInterviewMode({
        questionText:
          context.questionText?.trim() || "请介绍你最有代表性的项目经历与核心技术决策。",
        questionId: context.questionId ?? null,
        companyName: context.companyName ?? null,
        clearMessages: true,
      });
      return;
    }

    if (context.actionType && context.autoSend) {
      const validCompany = normalizeValidCompany(context.companyName);
      const sprintTarget = validCompany ?? context.jobTitle ?? "当前岗位";
      const prompt =
        context.initialPrompt?.trim() ||
        (context.actionType === "job_diagnose"
          ? `帮我深度解读「${context.jobTitle ?? "当前岗位"}」的匹配亮点、短板和待确认项`
          : context.actionType === "interview_sprint"
            ? `请结合「${sprintTarget}」的岗位要求与我的简历，生成 Top 5 必考突击包`
            : context.actionType === "question_star"
              ? context.questionText ?? "请结合我的真实经历整理 STAR 答题框架"
              : context.actionType === "skill_gap"
                ? "看看我当前关注的岗位中，最常缺的核心技能是什么"
                : context.actionType === "cover_letter"
                  ? "帮我写一封针对当前岗位的 HR 自荐邮件"
                  : context.actionType === "tailor_resume"
                    ? "针对当前岗位，帮我优化一段项目经历描述"
                    : "帮我筛选近 7 天新发、适合我的岗位");

      void sendCopilotRequest(
        {
          action_type: context.actionType,
          message: prompt,
          job_id: context.jobId ?? null,
          resume_id: effectiveResumeId,
          company_name: validCompany,
          question_id: context.questionId ?? null,
          search_patch: context.searchPatch ?? null,
        },
        prompt,
        { forceNewSession: jobChanged },
      );
      return;
    }

    if (context.initialPrompt) {
      setInputValue(context.initialPrompt);
    }
  }, [ready, open, context, effectiveResumeId, sendCopilotRequest, enterMockInterviewMode]);

  const contextLabel = useMemo(() => {
    const parts: string[] = [];
    if (context.companyName) parts.push(context.companyName);
    if (context.jobTitle) parts.push(context.jobTitle);
    if (activeResumeLabel) parts.push(activeResumeLabel);
    return parts.length > 0 ? `已关联：${parts.join(" · ")}` : "通用求职会话";
  }, [context.companyName, context.jobTitle, activeResumeLabel]);

  const inferActionTypeFromPrompt = (): CopilotActionType => {
    if (activeMockState && !activeMockState.completed) return "mock_interview";
    return "auto";
  };

  const handleComposerSend = (
    rawPrompt?: string,
    explicitAction?: CopilotActionType,
    extraSearchPatch?: SearchContextPatch | null,
  ) => {
    const prompt = (rawPrompt ?? inputValue).trim();
    if (!prompt || streaming) return;
    setInputValue("");

    const actionType = explicitAction ?? inferActionTypeFromPrompt();
    if (actionType === "mock_interview" && activeMockState && !activeMockState.completed) {
      const isFirstAnswer = activeMockState.round === 0;
      void sendCopilotRequest(
        {
          action_type: "mock_interview",
          message: prompt,
          mock_question: isFirstAnswer ? activeMockState.questionText : null,
          job_id: context.jobId ?? null,
          resume_id: effectiveResumeId,
          company_name:
            activeMockState.companyName ?? normalizeValidCompany(context.companyName),
          question_id: activeMockState.questionId ?? context.questionId ?? null,
          reset_mock: isFirstAnswer,
          session_id: isFirstAnswer ? null : sessionId,
        },
        prompt,
      );
      return;
    }

    void sendCopilotRequest(
      {
        action_type: actionType,
        message: prompt,
        job_id: context.jobId ?? null,
        resume_id: effectiveResumeId,
        company_name: normalizeValidCompany(context.companyName),
        question_id: context.questionId ?? null,
        search_patch: extraSearchPatch ?? null,
        is_followup:
          actionType === "job_diagnose" &&
          messages.some((m) => m.role === "assistant"),
      },
      prompt,
    );
  };

  const handleRelaxationClick = (
    opt: ZeroResultCardPayload["relaxation_options"][number],
  ) => {
    onApplySearchFilterPatch(opt.apply_patch);
    toast({
      title: `已为你${opt.label}`,
      description: `已同步刷新主列表，预计命中约 ${opt.resulting_count} 个岗位。`,
      variant: "success",
    });
    void sendCopilotRequest(
      {
        action_type: "search",
        message: `${opt.label}`,
        search_patch: opt.apply_patch,
        resume_id: effectiveResumeId,
      },
      opt.label,
    );
  };

  const quickActions: ReadonlyArray<{
    title: string;
    prompt: string;
    actionType: CopilotActionType;
    badge: string;
    highlight?: boolean;
    needsJob?: boolean;
    searchPatch?: SearchContextPatch;
  }> = context.jobId
    ? [
        {
          title: "深度解读这个岗位的匹配亮点、短板和待确认项",
          prompt: "深度解读这个岗位的匹配亮点、短板和待确认项",
          actionType: "job_diagnose",
          badge: isUnlimited ? "无限额度" : "-1 点",
          needsJob: true,
        },
        {
          title: "结合我的简历，这个岗位我最该提前补齐哪些短板？",
          prompt: "结合我的简历，这个岗位我最该提前补齐哪些短板？",
          actionType: "skill_gap",
          badge: isUnlimited ? "无限额度" : "-1 点",
          needsJob: true,
        },
        {
          title: "生成该岗位的 Top 5 必考面试突击包",
          prompt: `生成「${normalizeValidCompany(context.companyName) ?? context.jobTitle ?? "当前岗位"}」的 Top 5 必考面试突击包`,
          actionType: "interview_sprint",
          badge: isUnlimited ? "无限额度" : freeDailyRemaining > 0 ? "今日免费 1/1" : "-2 点",
          highlight: true,
          needsJob: true,
        },
        {
          title: "帮我写一封贴合这个岗位的 HR 自荐邮件",
          prompt: "帮我写一封贴合这个岗位的 HR 自荐邮件",
          actionType: "cover_letter",
          badge: isUnlimited ? "无限额度" : freeDailyRemaining > 0 ? "今日免费 1/1" : "-1 点",
          needsJob: true,
        },
      ]
    : [
        {
          title: "帮我筛选近 7 天新发、匹配度高的岗位",
          prompt: "帮我筛选近 7 天新发、匹配度高的岗位",
          actionType: "search",
          searchPatch: { published_within_days: 7 },
          badge: isUnlimited ? "无限额度" : "-1 点",
          highlight: true,
        },
        {
          title: "结合我的简历，告诉我现阶段最需要补齐哪些知识？",
          prompt: "结合我的简历，告诉我现阶段最需要补齐哪些知识？",
          actionType: "skill_gap",
          badge: isUnlimited ? "无限额度" : "-1 点",
        },
        {
          title: "按我的求职偏好，推荐最值得优先投递的 3 类方向",
          prompt: "按我的求职偏好，推荐最值得优先投递的 3 类方向",
          actionType: "general_qa",
          badge: isUnlimited ? "无限额度" : "-1 点",
        },
      ];

  const renderCard = (
    card: CopilotCardPayload,
    msgId: string,
    boundJobId?: string | null,
  ) => {
    switch (card.card_type) {
      case "zero_result": {
        const z = card as ZeroResultCardPayload;
        return (
          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
            <span className="font-medium text-slate-800">{z.message}</span>
            <div className="flex flex-wrap gap-2">
              {z.relaxation_options.map((opt) => (
                <button
                  key={`${opt.field}-${opt.label}`}
                  type="button"
                  disabled={streaming}
                  onClick={() => handleRelaxationClick(opt)}
                  className="px-3 py-1.5 rounded-full bg-mint-50 border border-mint-500/60 text-ink-800 font-medium hover:bg-mint-500/20 transition-colors disabled:opacity-60"
                >
                  {opt.label} · 约 {opt.resulting_count} 岗
                </button>
              ))}
            </div>
          </div>
        );
      }

      case "search_results": {
        const sr = card as SearchResultCardPayload;
        return (
          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
            <div className="flex items-center justify-between">
              <span className="font-bold text-slate-900">
                共找到 {sr.total_matched} 个匹配岗位
              </span>
              <span className="text-[11px] text-slate-400">点击查看详情</span>
            </div>
            <div className="flex flex-col gap-2">
              {sr.items.slice(0, 5).map((it) => (
                <button
                  key={it.job_id}
                  type="button"
                  onClick={() => onOpenJobEvidence(it.job_id)}
                  className="p-2.5 rounded-xl border border-[#E5E7EB] bg-[#F7F8FA]/70 hover:bg-mint-50/50 hover:border-mint-500/50 text-left flex items-center justify-between gap-2 transition-colors"
                >
                  <div className="min-w-0 flex flex-col gap-0.5">
                    <span className="font-semibold text-slate-900 truncate">
                      {it.title}
                    </span>
                    <span className="text-[11px] text-slate-500 truncate">
                      {[it.company_name, it.city, it.salary_raw]
                        .filter(Boolean)
                        .join(" · ") || "公开招聘信息"}
                    </span>
                  </div>
                  <Briefcase className="h-3.5 w-3.5 text-slate-400 shrink-0" />
                </button>
              ))}
            </div>
            {sr.exploration_suggestions.length > 0 && (
              <div className="flex flex-wrap gap-1.5 pt-1 border-t border-[#E5E7EB]/60">
                {sr.exploration_suggestions.map((sug) => (
                  <button
                    key={sug}
                    type="button"
                    disabled={streaming}
                    onClick={() =>
                      handleComposerSend(
                        sug,
                        sug.includes("7 天") ? "search" : undefined,
                      )
                    }
                    className="px-2.5 py-1 rounded-full bg-[#F7F8FA] border border-[#E5E7EB] text-[11px] text-slate-600 hover:bg-slate-100"
                  >
                    {sug}
                  </button>
                ))}
              </div>
            )}
          </div>
        );
      }

      case "job_diagnose": {
        const jd = card as JobDiagnoseCardPayload;
        return (
          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <div className="font-bold text-slate-900 truncate">{jd.title}</div>
                {jd.company_name && (
                  <div className="text-[11px] text-slate-500">{jd.company_name}</div>
                )}
              </div>
              <span className="px-2.5 py-1 rounded-full bg-ink-900 text-mint-50 font-bold shrink-0">
                匹配参考 {jd.match_percent}%
              </span>
            </div>
            {jd.matched_skills.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {jd.matched_skills.map((s) => (
                  <span
                    key={s}
                    className="px-2 py-0.5 rounded-full bg-mint-50 text-ink-800 border border-emerald-200/70 text-[11px]"
                  >
                    ✓ {s}
                  </span>
                ))}
              </div>
            )}
            {jd.missing_required_skills.length > 0 && (
              <div className="flex flex-wrap gap-1.5">
                {jd.missing_required_skills.map((s) => (
                  <span
                    key={s}
                    className="px-2 py-0.5 rounded-full bg-amber-50 text-amber-800 border border-amber-200 text-[11px]"
                  >
                    待补齐：{s}
                  </span>
                ))}
              </div>
            )}
          </div>
        );
      }

      case "resume_diff": {
        const rd = card as ResumeDiffCardPayload;
        return (
          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-bold text-slate-900">
                项目经历优化对比
              </span>
              <span
                className={cn(
                  "inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[10px] font-medium",
                  rd.all_checks_passed
                    ? "bg-mint-50 border-emerald-200 text-ink-800"
                    : "bg-amber-50 border-amber-200 text-amber-800",
                )}
              >
                <ShieldCheck className="h-3 w-3" />
                {rd.all_checks_passed
                  ? "已核验：未新增虚假技能或指标"
                  : "部分内容需你人工核实"}
              </span>
            </div>

            {rd.items.map((item, idx) => {
              const copyKey = `${rd.resume_id ?? "r"}-${idx}`;
              return (
                <div
                  key={copyKey}
                  className="p-3 rounded-xl border border-[#E5E7EB] flex flex-col gap-2 bg-[#F7F8FA]/40"
                >
                  <div className="p-2.5 rounded-lg bg-[#F7F8FA] border border-[#E5E7EB]">
                    <span className="text-[10px] font-semibold text-slate-500">
                      原简历表述
                    </span>
                    <p className="text-slate-600 leading-relaxed mt-0.5">
                      {item.original_text}
                    </p>
                  </div>
                  <div
                    className={cn(
                      "p-2.5 rounded-lg border",
                      item.fact_check_passed
                        ? "bg-mint-50/60 border-mint-500/40"
                        : "bg-amber-50/70 border-amber-300",
                    )}
                  >
                    <span className="text-[10px] font-semibold text-ink-800">
                      推荐改写写法
                    </span>
                    <p className="text-ink-900 leading-relaxed mt-0.5">
                      {item.suggested_text}
                    </p>
                  </div>
                  {item.warning && (
                    <div className="flex items-start gap-1.5 text-[11px] text-amber-800 bg-amber-50 rounded-lg px-2.5 py-1.5 border border-amber-200">
                      <AlertTriangle className="h-3.5 w-3.5 shrink-0 mt-0.5" />
                      <span>{item.warning}</span>
                    </div>
                  )}
                  <div className="flex items-center justify-between gap-2 pt-0.5">
                    <span className="text-[11px] text-slate-500 truncate">
                      依据：{item.matched_jd_evidence || "目标岗位职责"}
                    </span>
                    <Button
                      variant="dark"
                      size="sm"
                      onClick={() => {
                        void navigator.clipboard.writeText(item.suggested_text);
                        setCopiedDiffKey(copyKey);
                        toast({ title: "已复制改写表述", variant: "success" });
                        window.setTimeout(() => setCopiedDiffKey(null), 1800);
                      }}
                      className="h-7 px-3 text-[11px] shrink-0"
                    >
                      {copiedDiffKey === copyKey ? "✓ 已复制" : "一键复制改写"}
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        );
      }

      case "skill_gap": {
        const sg = card as SkillGapCardPayload;
        return (
          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-bold text-slate-900">
                共性技能短板洞察
              </span>
              <span className="text-[11px] text-slate-500">
                基于 {sg.valid_job_count} 个有效岗位
              </span>
            </div>

            {sg.items.length > 0 && (
              <div className="flex flex-col gap-1.5">
                {sg.items.map((it) => (
                  <div
                    key={it.skill_name}
                    className="flex items-center justify-between px-3 py-2 rounded-lg bg-[#F7F8FA] border border-[#E5E7EB]"
                  >
                    <span className="font-semibold text-slate-800">
                      {it.skill_name}
                    </span>
                    <span className="text-[11px] text-emerald-700 font-medium">
                      {it.required_count}/{it.valid_job_count} 岗要求（
                      {Math.round(it.ratio * 100)}%）
                    </span>
                  </div>
                ))}
              </div>
            )}

            {sg.study_plan.length > 0 ? (
              <div className="flex flex-col gap-2 pt-2 border-t border-[#E5E7EB]">
                <span className="font-semibold text-slate-800">7 天补齐学习清单</span>
                {sg.study_plan.map((d) => (
                  <div
                    key={d.day}
                    className="p-2.5 rounded-lg bg-mint-50/45 border border-emerald-200/70"
                  >
                    <div className="font-semibold text-ink-900">
                      {d.day} · {d.focus}
                    </div>
                    <ul className="list-disc list-inside text-[11px] text-slate-600 mt-1 space-y-0.5">
                      {d.tasks.map((t) => (
                        <li key={t}>{t}</li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
            ) : (
              sg.triggered && (
                <Button
                  size="sm"
                  disabled={streaming}
                  onClick={() =>
                    void sendCopilotRequest(
                      {
                        action_type: "skill_gap",
                        include_study_plan: true,
                        resume_id: effectiveResumeId,
                        message: "请为上述高频缺失技能生成 7 天可执行复习计划",
                      },
                      "生成 7 天学习清单",
                    )
                  }
                  className="h-8 w-fit text-xs"
                >
                  生成 7 天学习清单（-1 点）
                </Button>
              )
            )}
          </div>
        );
      }

      case "interview_sprint":
        return <InterviewSprintCard card={card as InterviewSprintCardPayload} />;

      case "question_star": {
        const st = card as QuestionStarCardPayload;
        return (
          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
            <span className="text-sm font-bold text-slate-900">
              STAR 答题框架（基于真实简历）
            </span>
            <div className="grid grid-cols-1 gap-2">
              {[
                { label: "S · 情境背景", value: st.situation },
                { label: "T · 核心任务", value: st.task },
                { label: "A · 采取行动", value: st.action },
                { label: "R · 可核验结果", value: st.result },
              ].map((row) => (
                <div
                  key={row.label}
                  className="p-2.5 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB]"
                >
                  <span className="text-[11px] font-semibold text-ink-800">
                    {row.label}
                  </span>
                  <p className="text-slate-700 leading-relaxed mt-0.5">{row.value}</p>
                </div>
              ))}
            </div>
            {st.followup_questions.length > 0 && (
              <div className="flex flex-col gap-1.5 pt-2 border-t border-[#E5E7EB]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[11px] font-semibold text-slate-500">
                    面试官高频追问（点击开启模拟练习）
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-[10px] font-semibold text-amber-800">
                    本场 3 轮模拟共 1 点（首次作答扣减）
                  </span>
                </div>
                {st.followup_questions.map((fq) => (
                  <button
                    key={fq}
                    type="button"
                    disabled={streaming}
                    onClick={() =>
                      enterMockInterviewMode({
                        questionText: fq,
                        companyName: context.companyName ?? null,
                        questionId: null,
                      })
                    }
                    className="text-left px-3 py-2 rounded-lg bg-mint-50/50 border border-emerald-200/70 text-ink-800 hover:bg-mint-50 transition-colors"
                  >
                    💬 {fq}
                  </button>
                ))}
              </div>
            )}
          </div>
        );
      }

      case "mock_interview": {
        const mk = card as MockInterviewCardPayload;
        return (
          <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 flex flex-col gap-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 font-bold text-slate-900">
                <MessageSquare className="h-4 w-4 text-emerald-600" />
                模拟追问 {mk.round}/{mk.max_rounds} 轮
              </span>
              {mk.is_final ? (
                <span className="px-2.5 py-0.5 rounded-full bg-ink-900 text-mint-50 text-[11px] font-bold">
                  综合得分 {mk.score ?? "--"} 分
                </span>
              ) : (
                <span className="px-2 py-0.5 rounded-full bg-mint-50 text-ink-800 text-[10px] font-semibold">
                  请在下方输入框作答
                </span>
              )}
            </div>

            {!mk.is_final ? (
              <div className="p-3 rounded-xl bg-[#F7F8FA] border border-[#E5E7EB] text-slate-800 leading-relaxed font-medium">
                {mk.interviewer_prompt}
              </div>
            ) : (
              <div className="flex flex-col gap-2.5">
                {mk.summary && (
                  <p className="text-slate-700 leading-relaxed">{mk.summary}</p>
                )}
                {mk.strengths.length > 0 && (
                  <div className="p-3 rounded-xl bg-mint-50/60 border border-emerald-200/80">
                    <div className="font-semibold text-ink-900 mb-1">表现亮点</div>
                    <ul className="list-disc list-inside text-slate-700 space-y-0.5">
                      {mk.strengths.map((s) => (
                        <li key={s}>{s}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {mk.missed_points.length > 0 && (
                  <div className="p-3 rounded-xl bg-amber-50/70 border border-amber-200">
                    <div className="font-semibold text-amber-900 mb-1">
                      漏答要点复盘
                    </div>
                    <ul className="list-disc list-inside text-amber-900/90 space-y-0.5">
                      {mk.missed_points.map((m) => (
                        <li key={m}>{m}</li>
                      ))}
                    </ul>
                  </div>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  disabled={streaming}
                  onClick={() =>
                    enterMockInterviewMode({
                      questionText:
                        activeMockState?.questionText ||
                        context.questionText ||
                        "请介绍你最有代表性的项目经历与核心技术决策。",
                      companyName:
                        activeMockState?.companyName ?? context.companyName ?? null,
                      questionId: activeMockState?.questionId ?? context.questionId ?? null,
                    })
                  }
                  className="h-8 w-fit text-xs"
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>重新开启 3 轮模拟</span>
                </Button>
              </div>
            )}
          </div>
        );
      }

      case "cover_letter": {
        const clCard = card as CoverLetterCardPayload;
        const cardJobId =
          clCard.job_id ?? boundJobId ?? context.jobId ?? "general";
        return (
          <CoverLetterEditorCard
            key={`${cardJobId}-${msgId}`}
            card={clCard}
            jobId={cardJobId}
            profile={profile}
            onApplied={onApplied}
            onPolishRequest={(sanitizedDraft) =>
              void sendCopilotRequest(
                {
                  action_type: "cover_letter",
                  job_id: cardJobId === "general" ? null : cardJobId,
                  resume_id: effectiveResumeId,
                  draft_text: sanitizedDraft,
                  message: "请保持原意与占位符，将这篇自荐信润色得更专业简练。",
                },
                "隐私安全二次润色自荐信",
              )
            }
          />
        );
      }

      default:
        return null;
    }
  };

  return (
    <AnimatePresence>
      {open && (
        <div
          className="fixed inset-0 z-50 flex justify-end"
          role="dialog"
          aria-modal="true"
          aria-label="AI 求职副驾驶"
        >
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            onClick={onClose}
            className="fixed inset-0 bg-[#0F172A]/15 backdrop-blur-[3px]"
          />

          <motion.div
            initial={reduced ? { opacity: 0 } : { opacity: 0, x: 42 }}
            animate={{ opacity: 1, x: 0 }}
            exit={reduced ? { opacity: 0 } : { opacity: 0, x: 42 }}
            transition={reduced ? { duration: 0.15 } : SPRING_DRAWER}
            className="relative z-10 m-0 sm:m-3 h-[100dvh] sm:h-[calc(100dvh-24px)] w-full sm:w-[min(460px,calc(100vw-24px))] md:w-[min(660px,calc(100vw-24px))] rounded-none sm:rounded-2xl border-0 sm:border border-[#E5E7EB] bg-white shadow-2xl overflow-hidden flex flex-col"
          >
            {/* Header */}
            <header className="px-4 sm:px-5 py-3.5 sm:py-4 border-b border-[#E5E7EB] flex items-center justify-between gap-2 sm:gap-3 shrink-0">
              <div className="flex items-center gap-2 min-w-0">
                <span className="inline-flex items-center gap-1.5 text-sm font-bold text-[#031A16] shrink-0">
                  <BrandLogo size="xs" />
                  职镜 AI 副驾驶
                </span>
                <span className="px-2.5 py-0.5 rounded-full bg-[#F7F8FA] border border-[#E5E7EB] text-[11px] text-slate-600 truncate">
                  {contextLabel}
                </span>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                {isUnlimited ? (
                  <span className="px-2.5 py-0.5 rounded-full bg-mint-50 border border-emerald-200/80 text-ink-900 text-[11px] font-semibold">
                    管理员 · 无限额度
                  </span>
                ) : (
                  <>
                    <span className="hidden sm:inline-flex px-2 py-0.5 rounded-full bg-emerald-50 border border-emerald-200/80 text-emerald-800 text-[10px] font-semibold">
                      {freeDailyRemaining > 0 ? "今日免费 1/1" : "免费已用"}
                    </span>
                    <button
                      type="button"
                      onClick={() => onOpenCreditsInfo?.()}
                      title="点击查看点数说明"
                      className="px-2.5 py-0.5 rounded-full bg-mint-50 hover:bg-emerald-100/80 border border-emerald-200/70 text-ink-800 text-[11px] font-semibold transition-colors"
                    >
                      剩余 {credits} 点
                    </button>
                  </>
                )}
                <button
                  type="button"
                  aria-label="关闭副驾驶"
                  onClick={onClose}
                  className="w-7 h-7 rounded-lg border border-hairline bg-white hover:bg-slate-50 text-slate-500 flex items-center justify-center"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
            </header>

            {/* Body */}
            <div className="flex-1 overflow-y-auto p-5 flex flex-col gap-4 bg-[#F7F8FA]/40">
              {activeMockState && !activeMockState.completed && (
                <div className="px-3.5 py-2 rounded-xl bg-mint-50 border border-mint-500/40 flex items-center justify-between gap-2 text-xs text-ink-900">
                  <span className="font-semibold">
                    {activeMockState.round === 0
                      ? "模拟追问已就绪（共 3 轮，提交首次作答时扣 1 点）"
                      : `当前正在进行模拟追问（第 ${activeMockState.round}/${activeMockState.maxRounds} 轮 · 后续追问不重复扣点）`}
                  </span>
                  <button
                    type="button"
                    onClick={exitMockInterviewMode}
                    className="text-[11px] text-slate-600 hover:text-slate-900 shrink-0 underline-offset-2 hover:underline"
                  >
                    退出模拟
                  </button>
                </div>
              )}

              {messages.length === 0 ? (
                <div className="flex flex-col gap-4">
                  <div className="rounded-2xl mint-gradient border border-emerald-200/70 p-5 flex flex-col gap-1.5">
                    <span className="text-sm font-bold text-ink-900">
                      Hi，我是职镜（RoleLens）求职副驾驶
                    </span>
                    <p className="text-xs leading-relaxed text-ink-800/85">
                      已读取你当前激活的简历要点与选中的岗位/面经上下文。点下面任意一条指令即可实时体验：
                    </p>
                  </div>

                  <div className="flex flex-col gap-2.5">
                    <span className="text-xs font-semibold text-slate-500">
                      {context.jobId ? "针对当前岗位，你可以这样问" : "快捷提问"}
                    </span>
                    {quickActions.map((act) => (
                      <button
                        key={act.title}
                        type="button"
                        onClick={() => {
                          if (act.needsJob && !context.jobId) {
                            toast({
                              title: "请先选择一个岗位",
                              description: "从推荐列表卡片或详情抽屉点开副驾驶即可自动关联岗位。",
                              variant: "warning",
                            });
                            return;
                          }
                          handleComposerSend(
                            act.prompt,
                            act.actionType,
                            act.searchPatch ?? null,
                          );
                        }}
                        className={cn(
                          "w-full p-3.5 rounded-xl border text-left flex items-center justify-between gap-3 transition-all active:scale-[0.99]",
                          act.highlight
                            ? "border-mint-500/50 bg-mint-50/45 hover:bg-mint-50"
                            : "border-[#E5E7EB] bg-white hover:bg-mint-50/30",
                        )}
                      >
                        <span className="text-xs font-medium text-slate-800">
                          {act.title}
                        </span>
                        <span
                          className={cn(
                            "px-2 py-0.5 rounded-full text-[10px] font-semibold shrink-0",
                            act.highlight
                              ? "bg-mint-500 text-ink-900"
                              : "bg-[#F7F8FA] border border-[#E5E7EB] text-slate-600",
                          )}
                        >
                          {act.badge}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                messages.map((msg) =>
                  msg.role === "user" ? (
                    <motion.div
                      key={msg.id}
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      className="self-end max-w-[85%] px-3.5 py-2.5 rounded-2xl bg-[#0F172A] text-white text-xs leading-relaxed"
                    >
                      {msg.text}
                    </motion.div>
                  ) : msg.role === "mock_intro" ? (
                    <motion.div
                      key={msg.id}
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{ duration: 0.22, ease: EASE_OUT_EXPO }}
                      className="rounded-2xl border border-emerald-200/80 bg-white p-4 flex flex-col gap-3 text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 font-bold text-slate-900">
                          <MessageSquare className="h-4 w-4 text-emerald-600" />
                          AI 面试官提问 · 准备开始（共 3 轮追问，提交首次作答时扣 1 点）
                        </span>
                        <span className="px-2 py-0.5 rounded-full bg-amber-50 border border-amber-200 text-amber-800 text-[10px] font-semibold">
                          本场 3 轮共 1 点
                        </span>
                      </div>
                      <div className="p-3 rounded-xl bg-mint-50/45 border border-emerald-200/70 text-slate-900 font-medium leading-relaxed">
                        {msg.questionText}
                      </div>
                      <p className="text-[11px] text-slate-500 leading-relaxed">
                        请在下方输入框输入你的回答，提交后面试官将结合你的回答逐层追问（同场第 2、3 轮不重复扣点）。
                      </p>
                    </motion.div>
                  ) : (
                    <motion.div
                      key={msg.id}
                      initial={{ opacity: 0, y: 8 }}
                      animate={{ opacity: 1, y: 0 }}
                      transition={{ duration: 0.22, ease: EASE_OUT_EXPO }}
                      className="flex flex-col gap-2"
                    >
                      {/* Pulsing status pill while streaming, converges cleanly when done */}
                      <div
                        className={cn(
                          "px-3 py-1.5 rounded-lg border text-[11px] font-medium inline-flex items-center gap-1.5 w-fit",
                          msg.error
                            ? "bg-amber-50 border-amber-200 text-amber-800"
                            : "bg-mint-50/80 border-emerald-200/70 text-ink-800",
                        )}
                      >
                        {msg.streaming ? (
                          <span className="w-2 h-2 rounded-full bg-mint-500 animate-pulse" />
                        ) : msg.error ? (
                          <AlertTriangle className="h-3 w-3 text-amber-600" />
                        ) : (
                          <Check className="h-3 w-3 text-emerald-600" />
                        )}
                        <span>{msg.statusText}</span>
                      </div>

                      {msg.text && msg.card?.card_type !== "mock_interview" && (
                        <div className="rounded-2xl border border-[#E5E7EB] bg-white p-4 text-xs text-slate-700 leading-relaxed whitespace-pre-wrap">
                          {msg.text}
                          {msg.streaming && (
                            <span className="inline-block w-1.5 h-3.5 ml-1 align-middle bg-mint-500 animate-pulse" />
                          )}
                        </div>
                      )}

                      {msg.card && renderCard(msg.card, msg.id, msg.boundJobId)}

                      {msg.error &&
                        (msg.error.code === "quota_exceeded" ? (
                          <div className="rounded-2xl border border-emerald-200 bg-mint-50/60 p-4 flex flex-col gap-3 text-xs">
                            <div className="font-bold text-ink-900">
                              今日体验或可用点数已用完
                            </div>
                            <p className="text-ink-800/90 leading-relaxed">
                              {msg.error.message}
                            </p>
                            <div className="flex flex-wrap items-center gap-2">
                              <Button
                                size="sm"
                                onClick={() =>
                                  onOpenShareQuestion(context.companyName)
                                }
                                className="h-8 text-xs"
                              >
                                + 分享真实面试题（+2 点）
                              </Button>
                              <Button
                                variant="outline"
                                size="sm"
                                onClick={onOpenFeedback}
                                className="h-8 text-xs bg-white"
                              >
                                提交有效反馈（+5 点）
                              </Button>
                            </div>
                          </div>
                        ) : (
                          <div className="rounded-2xl border border-amber-200 bg-amber-50/80 p-4 flex flex-col gap-2.5 text-xs text-amber-900">
                            <p className="leading-relaxed">{msg.error.message}</p>
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-[11px] text-amber-800/80">
                                本次未扣除任何免费次数或点数
                              </span>
                              {msg.retryReq && (
                                <Button
                                  variant="outline"
                                  size="sm"
                                  disabled={streaming}
                                  onClick={() =>
                                    void sendCopilotRequest(
                                      msg.retryReq!,
                                      msg.retryReq!.message ?? "",
                                      { skipUserBubble: true },
                                    )
                                  }
                                  className="h-7 px-3 text-[11px] bg-white"
                                >
                                  重试
                                </Button>
                              )}
                            </div>
                          </div>
                        ))}
                    </motion.div>
                  ),
                )
              )}
              <div ref={listEndRef} />
            </div>

            {/* Footer composer */}
            {(() => {
              const validCompany = normalizeValidCompany(context.companyName);
              const showSprintChip = Boolean(validCompany || context.jobId);
              const showCoverLetterChip = Boolean(context.jobId);
              const showQuickChips = showSprintChip || showCoverLetterChip;
              return (
                <div className="border-t border-[#E5E7EB] bg-white p-3 sm:p-3.5 pb-[max(0.75rem,env(safe-area-inset-bottom))] flex flex-col gap-2.5 shrink-0">
                  {showQuickChips && (
                    <div className="flex flex-wrap items-center gap-2 text-[11px]">
                      {showSprintChip && (
                        <button
                          type="button"
                          disabled={streaming}
                          onClick={() => {
                            const targetLabel =
                              validCompany ?? context.jobTitle ?? "当前岗位";
                            const prompt = `请生成「${targetLabel}」的 Top 5 必考面试突击包`;
                            void sendCopilotRequest(
                              {
                                action_type: "interview_sprint",
                                message: prompt,
                                job_id: context.jobId ?? null,
                                resume_id: effectiveResumeId,
                                company_name: validCompany,
                              },
                              prompt,
                            );
                          }}
                          className="px-2.5 py-1 rounded-full bg-mint-50 border border-mint-500/45 text-ink-800 font-medium hover:bg-mint-500/20 disabled:opacity-50"
                        >
                          🎯 生成面试突击包（
                          {isUnlimited
                            ? "无限额度"
                            : freeDailyRemaining > 0
                              ? "今日免费 1/1"
                              : "-2 点"}
                          ）
                        </button>
                      )}
                      {showCoverLetterChip && (
                        <button
                          type="button"
                          disabled={streaming}
                          onClick={() => {
                            handleComposerSend("一键写 HR 自荐邮件", "cover_letter");
                          }}
                          className="px-2.5 py-1 rounded-full bg-[#F7F8FA] border border-[#E5E7EB] text-slate-700 font-medium hover:bg-slate-100 disabled:opacity-50"
                        >
                          ✉️ 一键写 HR 自荐邮件（
                          {isUnlimited
                            ? "无限额度"
                            : freeDailyRemaining > 0
                              ? "今日免费 1/1"
                              : "-1 点"}
                          ）
                        </button>
                      )}
                    </div>
                  )}
              <div className="flex items-center gap-2">
                <Input
                  ref={inputRef}
                  value={inputValue}
                  onChange={(e) => setInputValue(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      handleComposerSend();
                    }
                  }}
                  placeholder={
                    activeMockState && !activeMockState.completed
                      ? activeMockState.round === 0
                        ? "请输入你对这道面试题的回答…"
                        : `请输入第 ${activeMockState.round + 1}/${activeMockState.maxRounds} 轮模拟面试回答…`
                      : "输入你的求职问题，如“优化这段项目经历”…"
                  }
                  className="flex-1 h-11 sm:h-10 text-base md:text-xs bg-[#F7F8FA]"
                />
                {activeMockState && !activeMockState.completed && !streaming && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={exitMockInterviewMode}
                    className="h-11 sm:h-10 px-3 shrink-0 text-xs text-slate-600"
                  >
                    退出模拟
                  </Button>
                )}
                {streaming ? (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={stopStreaming}
                    className="h-11 sm:h-10 px-4 shrink-0 border-red-200 text-red-700 hover:bg-red-50"
                  >
                    <Square className="h-3 w-3 fill-current" />
                    <span>停止生成</span>
                  </Button>
                ) : (
                  <Button
                    size="sm"
                    disabled={!inputValue.trim()}
                    onClick={() => handleComposerSend()}
                    className="h-11 sm:h-10 px-4 shrink-0 active:scale-[0.98]"
                  >
                    <Send className="h-3.5 w-3.5" />
                    <span>发送</span>
                  </Button>
                )}
              </div>
            </div>
              );
            })()}
          </motion.div>
        </div>
      )}
    </AnimatePresence>
  );
}
